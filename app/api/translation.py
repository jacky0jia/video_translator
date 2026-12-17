from app.services.dubbing_documents import Documents, DocumentConflict
import json
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import FileResponse

from app.core.config import settings
from app.core.output_paths import to_output_url, output_reference_path
from app.core.history import history_manager
from app.core.task_run import current_task_run
from app.services.pipeline_service import pipeline_service
from app.core.events import emit_event, task_event_snapshot
from app.services.translation_review_service import TranslationReviewService, exclusive_translation, translation_busy
from app.core.schemas import TranscriptionResult, TranscriptionSegment
from app.core.file_security import validate_file_component
from app.services.formatter_service import subtitle_formatter
from app.services.translation_service import translation_service
from app.services.subtitle_timing_versions import SubtitleTimingVersions

router = APIRouter()

LANG_CODE_MAP = {
    'chinese': ['zh', 'zh-cn', 'zh-tw', 'chinese', '中文'],
    'english': ['en', 'english', 'eng'],
    'japanese': ['ja', 'jp', 'japanese', '日语', '日本語'],
    'korean': ['ko', 'korean', '韩语', '한국어'],
}


def is_same_language(detected_lang: str, target_lang: str) -> bool:
    if not detected_lang or not target_lang:
        return False
    detected = detected_lang.lower().strip()
    target = target_lang.lower().strip()
    if detected == target:
        return True
    for aliases in LANG_CODE_MAP.values():
        if target in aliases:
            return detected in aliases
    return False


def _resolve_fs_path(path_str: Optional[str]) -> Optional[Path]:
    """Convert a URL path to a filesystem Path within OUTPUT_DIR."""
    if not path_str:
        return None
    if path_str.startswith("/static/output/"):
        target = output_reference_path(path_str)
        if target is None:
            return None
    else:
        target = settings.OUTPUT_DIR / path_str

    try:
        resolved = target.resolve(strict=False)
        resolved.relative_to(settings.OUTPUT_DIR.resolve())
        if resolved.is_file():
            return resolved
    except (ValueError, RuntimeError, OSError):
        pass
    return None


@router.post("/translate")
@exclusive_translation
async def translate_transcription(
    json_path: str = Form(...), target_lang: str = Form("Chinese"), task_id: Optional[str] = Form(None),
    pipeline: bool = False,
):
    """
    Translates an existing transcription JSON file using LLM with sliding window.
    If task_id is provided, resolves the real file path from history manager.
    """
    if task_id and not current_task_run(task_id) and pipeline_service.is_busy(task_id):
        raise HTTPException(status_code=409, detail="Pipeline is still processing or stopping")
    validate_file_component(target_lang, 'target language')
    if task_id:
        validate_file_component(task_id, 'task ID')
    resolved_path = json_path
    if task_id:
        task = history_manager.get_task(task_id)
        if (task and not current_task_run(task_id)
                and (task.get("dubbing_status") == "processing" or task.get("burn_status") == "processing")):
            raise HTTPException(status_code=409, detail="Task is still processing or stopping")
        if task and task.get("transcription_path"):
            resolved_path = task["transcription_path"]

    path = _resolve_fs_path(resolved_path)
    if path is None or path.suffix.lower() != '.json':
        raise HTTPException(
            status_code=404, detail="Transcription JSON file not found."
        )

    try:
        if task_id:
            history_manager.update_task(
                task_id, {"status": "translating"}
            )
            emit_event(task_id, {"status": "translating", "message": "started", "target_lang": target_lang, "progress_percent": 5})

        # 1. Load the original transcription result
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            result = TranscriptionResult(**data)

        # 2. Perform translation using sliding window
        if is_same_language(result.language, target_lang):
            translated_result = TranscriptionResult(
                video_source=result.video_source,
                language=target_lang,
                segments=[
                    TranscriptionSegment(
                        start=seg.start,
                        end=seg.end,
                        text=seg.text,
                        confidence=seg.confidence,
                    )
                    for seg in result.segments
                ],
            )
            if task_id:
                emit_event(task_id, {"status": "translating", "message": "skipped", "target_lang": target_lang, "progress_percent": 95})
        else:
            async def _progress_callback(batch_done, total_batches):
                pct = 5 + int((batch_done / total_batches) * 90)
                progress = {
                    "status": "translating",
                    "message": f"{batch_done}/{total_batches}",
                    "target_lang": target_lang,
                    "progress_percent": pct,
                }
                # SSE may reconnect or the page may reload during a long
                # translation. Persist the same progress that we emit so the
                # task does not appear stuck at provider model switching.
                history_manager.update_task(task_id, progress)
                emit_event(task_id, progress)

            translated_result = await translation_service.translate_full_result(
                result=result, target_lang=target_lang,
                progress_callback=_progress_callback if task_id else None,
                task_id=task_id,
                # The integrated pipeline is the dubbing workflow. Its visible
                # translation is also the spoken script, so fit it before TTS.
                # Standalone subtitle translation keeps the faithful-text mode.
                fit_to_duration=pipeline,
            )

        # 3. Check for translation failures
        if len(translated_result.segments) != len(result.segments):
            raise RuntimeError("Translation row count does not match source")
        failure_markers = {"Translation error", "[Translation failed]"}
        failed_segments = [
            index for index, seg in enumerate(translated_result.segments)
            if (not seg.text.strip() and result.segments[index].text.strip())
            or seg.text.strip() in failure_markers
        ]
        if failed_segments:
            err_msg = (
                "Translation failed for segment(s): "
                + ", ".join(str(index + 1) for index in failed_segments)
                + ". The previous valid translation was kept."
            )
            if task_id:
                history_manager.update_task(
                    task_id, {"status": "translation_failed", "message": err_msg}
                )
                emit_event(task_id, {"status": "translation_failed", "message": err_msg})
            raise RuntimeError(err_msg)

        # 4. Save the translated result as a new JSON file (language-specific)
        output_filename = f"{path.stem}_translated_{target_lang}_{task_id or 'standalone'}"
        output_path = settings.OUTPUT_DIR / f"{output_filename}.json"
        settings.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        encoded_translation = translated_result.model_dump_json(indent=4).encode('utf-8')
        timing_updates = {}
        if task_id:
            timing_updates = SubtitleTimingVersions(history_manager, settings.OUTPUT_DIR).include_generated_translation(
                history_manager.get_task(task_id) or {}, target_lang, output_path, encoded_translation)
        if task_id:
            Documents(history_manager, settings.OUTPUT_DIR).protect_legacy(task_id, target_lang)
        output_path.write_bytes(encoded_translation)

        # 5. Update history if task_id is provided
        if task_id:
            task = history_manager.get_task(task_id) or {}
            translations = dict(task.get("translations") or {})
            translations[target_lang] = str(output_path)
            translation_profiles = dict(task.get("translation_profiles") or {})
            translation_profiles[target_lang] = "dubbing" if pipeline else "subtitles"
            pipeline_translation_targets = list(task.get("pipeline_translation_targets") or [])
            if pipeline and target_lang not in pipeline_translation_targets:
                pipeline_translation_targets.append(target_lang)
            alignment_review = dict(task.get("translation_alignment_review") or {})
            alignment_review[target_lang] = {
                "rows": translated_result.alignment_review_rows,
                "check_incomplete": translated_result.alignment_check_incomplete,
            }
            final_status = "pipeline_translated" if pipeline else "completed"
            history_manager.update_task(
                task_id,
                {
                    "status": final_status,
                    "translation_path": str(output_path),
                    "target_lang": target_lang,
                    "translations": translations,
                    "translation_subtitle_outputs": {**(task.get("translation_subtitle_outputs") or {}), target_lang: {}},
                    "translation_profiles": translation_profiles,
                    "pipeline_translation_targets": pipeline_translation_targets,
                    "translation_alignment_review": alignment_review,
                    "dubbing_review": {**task["dubbing_review"], "needs_recheck": True} if task.get("dubbing_review") else None,
                    **timing_updates,
                },
            )
            emit_event(task_id, {"status": final_status, "message": "completed", "target_lang": target_lang,
                                 "alignment_review_rows": translated_result.alignment_review_rows,
                                 "alignment_check_incomplete": translated_result.alignment_check_incomplete})
            reviews = TranslationReviewService(history_manager)
            reviews.request(task_id, target_lang)
            if not pipeline or not current_task_run(task_id):
                reviews.pause(task_id, target_lang)
                emit_event(task_id, task_event_snapshot(history_manager.get_task(task_id)))

        return {
            "status": "success",
            "translated_file": str(output_path),
            "target_language": target_lang,
            "review_required": bool(task_id),
            "state_revision": (history_manager.get_task(task_id) or {}).get("state_revision") if task_id else None,
            "review": ((history_manager.get_task(task_id) or {}).get("translation_reviews") or {}).get(target_lang) if task_id else None,
        }

    except Exception as e:
        err_msg = str(e)
        if task_id:
            history_manager.update_task(task_id, {"status": "translation_failed", "message": err_msg})
            emit_event(task_id, {"status": "translation_failed", "message": err_msg})
        raise HTTPException(status_code=500, detail=f"Translation failed: {err_msg}")


@router.post("/export")
async def export_subtitles(
    json_path: str = Form(...),
    format: str = Form("srt"),  # srt, vtt, ass
    task_id: Optional[str] = Form(None),
    mode: str = Form("translated"),  # translated, original, bilingual
    extra_json_paths: Optional[str] = Form(None),
    source_color: Optional[str] = Form(None),
    target_color: Optional[str] = Form(None),
    font_size: Optional[int] = Form(None),
    offset_y: Optional[int] = Form(None),
    bold: Optional[bool] = Form(None),
    font_family: Optional[str] = Form(None),
    download: bool = Form(True),
    process_route: str = Form("subtitles"),
    burn_enabled: bool = Form(False),
    document_context: str = Form("translation"),
    target_lang: Optional[str] = Form(None),
):
    """
    Exports a transcription JSON to a specific subtitle format.
    mode: translated (default), original, bilingual
    extra_json_paths: comma-separated list of additional translation JSON paths for multilingual export
    Returns the file as a downloadable response.
    """
    if task_id and not current_task_run(task_id) and pipeline_service.is_busy(task_id):
        raise HTTPException(status_code=409, detail="Pipeline is still processing or stopping")
    task = None
    if task_id:
        task = history_manager.get_task(task_id)

    if task_id and translation_busy(task_id):
        raise HTTPException(status_code=409, detail="Translation is still processing")
    if (task and not current_task_run(task_id)
            and (task.get("dubbing_status") == "processing" or task.get("burn_status") == "processing")):
        raise HTTPException(status_code=409, detail="Task is still processing or stopping")
    document_context = document_context if isinstance(document_context, str) else "translation"
    target_lang = target_lang if isinstance(target_lang, str) else None
    if document_context not in {"translation", "dubbing"}:
        raise HTTPException(status_code=400, detail="Unknown document context")
    if task and document_context == "translation" and mode != "original" and task.get("translation_reviews"):
        if not TranslationReviewService(history_manager).is_approved(task_id, target_lang or task.get("target_lang")):
            raise HTTPException(status_code=409, detail="Review the current subtitles before exporting")

    # Resolve paths based on mode
    resolved_path = json_path
    original_path = None

    if task:
        if mode == "original" and task.get("transcription_path"):
            resolved_path = task["transcription_path"]
        elif target_lang:
            resolved_path = (task.get("translations") or {}).get(target_lang)
        elif task.get("translation_path"):
            resolved_path = task["translation_path"]
        if mode == "bilingual" and task.get("transcription_path"):
            original_path = task["transcription_path"]

    selected_language = target_lang or (task or {}).get("target_lang") or "source"
    if task and document_context == "dubbing":
        documents = Documents(history_manager, settings.OUTPUT_DIR)
        try:
            bound_data = documents.result(task_id, selected_language, "dubbing", require_current=True)
        except (DocumentConflict, KeyError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        resolved_path = documents.state(task, selected_language)["path"]
    path = _resolve_fs_path(resolved_path)
    if not path or not path.exists():
        raise HTTPException(status_code=404, detail="JSON file not found.")

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            result = TranscriptionResult(**(bound_data if task and document_context == "dubbing" else data))
            if task and document_context == 'dubbing' and mode == 'original':
                if not all('source_text' in row for row in bound_data['segments']):
                    raise HTTPException(400, 'Grouped source reference unavailable for this manuscript')
                result = TranscriptionResult(**{**bound_data, 'segments': [{**row, 'text': row['source_text']} for row in bound_data['segments']]})

        original_result = None
        if original_path:
            orig_fs = _resolve_fs_path(original_path)
            if orig_fs and orig_fs.exists():
                with open(orig_fs, "r", encoding="utf-8") as f:
                    orig_data = json.load(f)
                    original_result = TranscriptionResult(**orig_data)

        if task and document_context == "dubbing" and original_result:
            if all('source_text' in row for row in bound_data['segments']):
                original_result = TranscriptionResult(**{**bound_data, 'segments': [{**row, 'text': row['source_text']} for row in bound_data['segments']]})
            for original, row in zip(original_result.segments, result.segments):
                original.start, original.end = row.start, row.end
        if document_context == "dubbing" and extra_json_paths:
            raise HTTPException(status_code=400, detail="Dubbed exports require one matching document")
        # Load extra translations for multilingual export
        extra_results = []
        if extra_json_paths:
            for ep in extra_json_paths.split(","):
                ep = ep.strip()
                if not ep:
                    continue
                ep_fs = _resolve_fs_path(ep)
                if ep_fs and ep_fs.exists():
                    with open(ep_fs, "r", encoding="utf-8") as f:
                        extra_data = json.load(f)
                        extra_results.append(TranscriptionResult(**extra_data))

        has_extra = len(extra_results) > 0

        # 1. Format content based on chosen type
        if format.lower() == "srt":
            content = subtitle_formatter.to_srt(result, original_result, extra_results)
            ext = "srt"
        elif format.lower() == "vtt":
            content = subtitle_formatter.to_vtt(result, original_result, extra_results)
            ext = "vtt"
        elif format.lower() == "ass":
            content = subtitle_formatter.to_ass(
                result, original_result, extra_results,
                source_color=source_color, target_color=target_color,
                font_size=font_size, offset_y=offset_y,
                bold=bold, font_family=font_family,
            )
            ext = "ass"
        else:
            raise HTTPException(
                status_code=400, detail="Unsupported format. Use srt, vtt, or ass."
            )

        # 2. Save to file
        if has_extra:
            suffix = "_multilingual"
        else:
            suffix = f"_{mode}" if mode in ("original", "bilingual") else ""
        target_lang = selected_language
        filename = path.stem.replace("_translated", "").replace(f"_{target_lang}", "") + suffix
        if task:
            from uuid import uuid4
            filename += "_" + document_context + "_" + selected_language + "_" + uuid4().hex
        out_path = subtitle_formatter.save_to_file(content, filename, ext)

        output_url = to_output_url(out_path)
        if task_id and task:
            if document_context == "dubbing":
                latest = documents.task(task_id)
                state = documents.state(latest, selected_language)
                if state["revision"] != documents.state(task, selected_language)["revision"]:
                    raise HTTPException(status_code=409, detail="Document changed during export")
                documents.publish(latest, selected_language, {**state,
                    "subtitle_outputs": {**state.get("subtitle_outputs", {}), ext: str(out_path)},
                    "exports_revision": state["revision"]})
            else:
                latest = history_manager.get_task(task_id)
                outputs = dict(latest.get("translation_subtitle_outputs") or {})
                outputs[selected_language] = {**outputs.get(selected_language, {}), ext: str(out_path)}
                history_manager.update_task(task_id, {"translation_subtitle_outputs": outputs})
            subtitle_outputs = dict(task.get("subtitle_outputs") or {})
            subtitle_outputs[ext] = str(out_path)
            history_manager.update_task(
                task_id,
                {
                    "subtitle_outputs": subtitle_outputs,
                    "last_subtitle_format": ext,
                    "last_process_route": "dubbing" if process_route == "dubbing" else "subtitles",
                    "last_burn_enabled": bool(burn_enabled) if process_route != "dubbing" else False,
                    **({"status": "completed", "pipeline_status": None, "progress_percent": 100}
                       if process_route == "subtitles" and not burn_enabled else {}),
                },
            )

        if not download:
            return {
                "status": "success",
                "format": ext,
                "filename": f"{filename}.{ext}",
                "output_path": output_url,
            }

        # 3. Return as downloadable file
        media_types = {
            "srt": "text/plain",
            "vtt": "text/vtt",
            "ass": "text/plain",
        }
        return FileResponse(
            out_path,
            filename=f"{filename}.{ext}",
            media_type=media_types.get(ext, "application/octet-stream"),
        )

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Export failed: {str(e)}")
