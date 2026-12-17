"""Dubbing API routes. Mirrors the structure of `app/api/burn.py`."""
import logging
from uuid import uuid4
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from app.core.config import settings
from app.core.events import emit_event, task_event_snapshot
from app.core.file_security import AUDIO_EXTENSIONS, MAX_CLONE_BYTES, save_upload, validate_file_component
from app.core.history import history_manager
from app.services.dubbing_documents import DocumentConflict
from app.services.dubbing_service import dubbing_service, DubbingCancelled
from app.services.dubbing_service import _is_kokoro_mode
from app.services.pipeline_service import pipeline_service
from app.services.translation_review_service import TranslationReviewService, translation_busy
from app.services.dubbing_service import NATURAL_MAX_KOKORO_TEMPO, NATURAL_MAX_EDGE_TEMPO
from app.services.tts.registry import is_korean_language, resolve_tts_route
from app.services.tts.voice_selection import resolve_available_voice

logger = logging.getLogger(__name__)
router = APIRouter()


class DubbingRequest(BaseModel):
    task_id: str
    target_lang: Optional[str] = None  # which subtitle language to dub; None = translated first
    voice: str  # preset voice id or clone voice name
    speed: float = 1.0
    clone_sample_path: Optional[str] = None  # server path of uploaded clone sample


def _requested_language(task: dict, target_lang: Optional[str]) -> str:
    value = task.get("language") if target_lang == "source" else target_lang
    if not value:
        value = task.get("target_lang") or ""
    return str(value).strip().lower()


def _is_korean(language: str) -> bool:
    return is_korean_language(language)


def _run_dubbing_task(
    task_id: str,
    target_lang: Optional[str],
    voice: str,
    speed: float,
    clone_sample_path: Optional[str],
):
    before = history_manager.get_task(task_id)
    try:
        # The service atomically publishes success/failure with its generation owner.
        dubbing_service.dub(task_id, target_lang, voice, speed, clone_sample_path)
    except (DocumentConflict, DubbingCancelled):
        return
    except Exception as exc:
        logger.exception(f"Background dubbing task failed for {task_id}")
        # Only pre-generation validation failures retain the entry revision.
        latest = history_manager.get_task(task_id)
        if before and latest and latest.get("direct_dubbing_request") == before.get("direct_dubbing_request") and latest.get("dubbing_generation_token") == before.get("dubbing_generation_token"):
            saved = history_manager.compare_and_update_task(task_id, latest.get("state_revision", 0), {
                "status": "failed", "dubbing_status": "failed", "dubbing_error": str(exc),
                "message": str(exc), "failed_stage": "dubbing",
            })
            if saved:
                emit_event(task_id, task_event_snapshot(saved))


@router.post("/dubbing")
async def start_dubbing(request: DubbingRequest, background_tasks: BackgroundTasks):
    task = history_manager.get_task(request.task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    if pipeline_service.is_busy(request.task_id) or translation_busy(request.task_id):
        raise HTTPException(status_code=409, detail="Pipeline is still processing or stopping")
    if request.target_lang != "source" and task.get("translation_reviews") and not (task.get("dubbing_documents") or {}).get(request.target_lang or task.get("target_lang"), {}).get("path"):
        if not TranslationReviewService(history_manager).is_approved(request.task_id, request.target_lang or task.get("target_lang")):
            raise HTTPException(status_code=409, detail="Review the current subtitles before dubbing")
    video_path = task.get("upload_path") or task.get("source_path")
    if not video_path:
        raise HTTPException(status_code=400, detail="Source video path not found")
    if not Path(video_path).exists():
        raise HTTPException(status_code=400, detail="Source video file not found")

    # Must have some subtitle to dub
    has_subtitle = bool(
        task.get("transcription_path")
        or task.get("translation_path")
        or task.get("translations")
    )
    if not has_subtitle:
        raise HTTPException(status_code=400, detail="No subtitle available for dubbing")

    if task.get("dubbing_status") == "processing":
        raise HTTPException(status_code=409, detail="Dubbing already in progress")

    if settings.TTS_MODE == "speaches" and not settings.TTS_API_URL:
        raise HTTPException(status_code=400, detail="TTS_API_URL not configured")

    requested_language = _requested_language(task, request.target_lang)
    route = resolve_tts_route(settings.TTS_MODE, requested_language)
    voice = request.voice
    if route.provider_id == "kokoro" and _is_korean(requested_language):
        raise HTTPException(
            status_code=400,
            detail="Kokoro 不支持韩语配音；请选择中文、英文或日文，或切换到 Edge/Qwen。",
        )
    if route.provider_id == "edge":
        if request.clone_sample_path:
            raise HTTPException(status_code=400, detail="Edge 在线配音不支持语音克隆")
    if not (0.25 <= request.speed <= 4.0):
        raise HTTPException(status_code=400, detail="speed must be in [0.25, 4.0]")
    if route.provider_id == "kokoro" and not (0.5 <= request.speed <= 2.0):
        raise HTTPException(status_code=400, detail="Kokoro speed must be in [0.5, 2.0]")
    if route.provider_id == "kokoro" and request.speed > NATURAL_MAX_KOKORO_TEMPO:
        raise HTTPException(status_code=400, detail="Kokoro speech speed exceeds its 1.40x limit")
    if route.provider_id == "edge" and request.speed > NATURAL_MAX_EDGE_TEMPO:
        raise HTTPException(status_code=400, detail="Edge speech speed exceeds its 1.40x limit")
    if route.provider_id in {"cosyvoice", "qwen"}:
        if request.speed != 1.0:
            raise HTTPException(status_code=400, detail="Local cloned-voice generation speed must be 1.0")
        if request.clone_sample_path:
            raise HTTPException(
                status_code=400,
                detail="当前本地 Base 模型仅支持应用预置音色，不接受用户克隆样本。",
            )

    if route.provider_id in {"kokoro", "cosyvoice", "qwen", "edge"}:
        try:
            voice = await resolve_available_voice(
                dubbing_service.tts_registry, route, voice, requested_language
            )
        except Exception as exc:
            logger.warning("Voice selection failed for %s: %s", route.provider_id, exc)
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Voice discovery above may yield to a simultaneous pipeline start.
    if pipeline_service.is_busy(request.task_id) or translation_busy(request.task_id):
        raise HTTPException(status_code=409, detail="Pipeline is still processing or stopping")
    task = history_manager.get_task(request.task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.get("burn_status") == "processing" or task.get("dubbing_status") == "processing":
        raise HTTPException(status_code=409, detail="Task is still processing or stopping")
    if request.target_lang != "source" and task.get("translation_reviews") and not (task.get("dubbing_documents") or {}).get(request.target_lang or task.get("target_lang"), {}).get("path"):
        if not TranslationReviewService(history_manager).is_approved(request.task_id, request.target_lang or task.get("target_lang")):
            raise HTTPException(status_code=409, detail="Review the current subtitles before dubbing")
    # Reserve before handing work to a thread: edits/translation/approval must
    # not slip into the response-to-worker-start gap.
    history_manager.update_task(request.task_id, {"status": "dubbing", "dubbing_status": "processing",
                                                "dubbing_error": None, "progress_percent": 0,
                                                "pipeline_status": None, "pipeline_stage": None,
                                                "last_process_route": "dubbing", "direct_dubbing_request": uuid4().hex})
    background_tasks.add_task(
        _run_dubbing_task,
        request.task_id,
        request.target_lang,
        voice,
        request.speed,
        request.clone_sample_path,
    )
    return {"status": "started", "task_id": request.task_id}


# NOTE: static path segments (/voices, /clone-sample) MUST be declared before the
# {task_id} path parameter, otherwise "voices" would be captured as a task_id.
@router.get("/dubbing/voices")
async def list_voices():
    """Return available TTS voices.

    In local mode (TTS_MODE=local) returns the static Kokoro voice catalogue
    with language/gender metadata.  In speaches mode, proxies Speaches
    /v1/audio/voices so the frontend doesn't connect directly.
    """
    registry = dubbing_service.tts_registry
    edge_voices = []
    edge_error = None
    if settings.TTS_MODE == "edge":
        try:
            edge_voices = [asdict(voice) for voice in await registry.create("edge").list_voices()]
        except Exception as exc:
            edge_error = str(exc)
            logger.warning("Failed to fetch Edge voices: %s", exc)
    if _is_kokoro_mode():
        kokoro_voices = [
            asdict(voice) for voice in await registry.create("kokoro").list_voices()
        ]
        return {
            "voices": kokoro_voices,
            "tts_mode": "kokoro",
            "supported_languages": ["Chinese", "English", "Japanese"],
            "unsupported_languages": ["ko"],
            "online_languages": [],
        }
    if settings.TTS_MODE == "edge":
        return {
            "voices": edge_voices,
            "tts_mode": "edge",
            "supported_languages": ["Chinese", "English", "Japanese", "Korean"],
            "unsupported_languages": [] if edge_voices else ["zh", "en", "ja", "ko"],
            "online_languages": ["zh", "en", "ja", "ko"],
            "privacy_notice": "配音文本会发送到 Microsoft Edge 在线语音服务。",
            "edge_error": edge_error,
        }
    if settings.TTS_MODE == "cosyvoice":
        try:
            voices = [
                asdict(voice)
                for voice in await registry.create("cosyvoice").list_voices()
            ]
            error = None
        except Exception as exc:
            logger.warning("CosyVoice bundle is unavailable: %s", exc)
            voices, error = [], str(exc)
        response = {
            "voices": voices + edge_voices,
            "tts_mode": "cosyvoice_edge",
            "unsupported_languages": [] if edge_voices else ["ko"],
            "online_languages": ["ko"],
            "privacy_notice": "韩语文本会发送到 Microsoft Edge 在线语音服务。",
            "edge_error": edge_error,
        }
        if error:
            response["error"] = error
        return response
    if settings.TTS_MODE == "qwen":
        try:
            voices = [asdict(voice) for voice in await registry.create("qwen").list_voices()]
            error = None
        except Exception as exc:
            logger.warning("Qwen3-TTS bundle is unavailable: %s", exc)
            voices, error = [], str(exc)
        response = {
            "voices": voices,
            "tts_mode": "qwen",
            "supported_languages": ["Chinese", "English", "Japanese", "Korean"],
            "unsupported_languages": [],
            "online_languages": [],
            "privacy_notice": "Qwen3-TTS 配音完全在本机处理。",
        }
        if error:
            response["error"] = error
        return response
    if not settings.TTS_API_URL:
        return {"voices": [], "error": "TTS_API_URL not configured"}
    kokoro_voices = [
        asdict(voice) for voice in await registry.create("kokoro").list_voices()
    ]
    try:
        voices = [
            asdict(voice)
            for voice in await registry.create("speaches").list_voices()
        ] or kokoro_voices
        return {
            "voices": voices + edge_voices,
            "tts_mode": "speaches_edge",
            "unsupported_languages": [],
            "online_languages": ["ko"],
            "privacy_notice": "韩语文本会发送到 Microsoft Edge 在线语音服务。",
        }
    except Exception as e:
        logger.warning(f"Failed to fetch voices from Speaches: {e}")
        return {"voices": kokoro_voices + edge_voices, "error": str(e), "online_languages": ["ko"]}


@router.post("/dubbing/clone-sample")
async def upload_clone_sample(task_id: str = Form(...), file: UploadFile = File(...)):
    validate_file_component(task_id, 'task ID')
    task = history_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    sample_dir = settings.UPLOAD_DIR / "voice_samples" / task_id
    dest, safe_name = await save_upload(file, sample_dir, AUDIO_EXTENSIONS, MAX_CLONE_BYTES)
    return {"path": str(dest), "filename": safe_name}


@router.get("/dubbing/{task_id}")
async def get_dubbing_status(task_id: str):
    task = history_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return {
        "dubbing_status": task.get("dubbing_status"),
        "dubbing_audio_path": task.get("dubbing_audio_path"),
        "dubbing_video_path": task.get("dubbing_video_path"),
        "dubbing_error": task.get("dubbing_error"),
    }
