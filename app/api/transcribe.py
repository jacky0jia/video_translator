import asyncio
import logging
from dataclasses import replace
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, UploadFile

from app.core.config import settings
from app.core.history import history_manager
from app.core.events import emit_event
from app.core.schemas import TranscriptionResult
from app.core.file_security import MEDIA_EXTENSIONS, MAX_MEDIA_BYTES, save_upload, validate_file_component
from app.services.asr_cleanup import clean_asr_rows
from app.services.asr_service import asr_service
from app.services.audio_service import audio_service
from app.services.chunking_service import chunking_service, deduplicate_segments, bound_segments_to_duration
from app.services.subtitle_timing_versions import write_subtitle_snapshot, record_transcription_timing
from app.services.subtitle_timing import plan_subtitle_timing, apply_timing_plan

router = APIRouter()


async def run_transcription_task(
    task_id: str, input_source: str, filename: str, language: Optional[str]
):
    """
    Background task to handle the full transcription pipeline.
    Supports audio chunking for long videos.
    """
    audio_path = None
    chunk_paths = []
    try:
        emit_event(task_id, {"status": "extracting_audio", "message": "正在从视频中提取音频...", "progress_percent": 5})

        # 1. Extract Audio
        audio_path = await audio_service.extract_audio(input_source)

        emit_event(task_id, {"status": "transcribing", "message": "正在运行语音识别...", "progress_percent": 10})

        # 2. Keep all chunks inside one injectable ASR provider lifecycle.
        async with asr_service.stage(task_id):
            duration = chunking_service.get_audio_duration(audio_path)
            threshold_seconds = settings.CHUNKING_THRESHOLD_MINUTES * 60

            if duration > threshold_seconds:
                logging.info(
                    f"Audio duration {duration:.1f}s exceeds threshold {threshold_seconds}s, "
                    f"splitting into chunks with {settings.CHUNK_OVERLAP_SECONDS}s overlap."
                )
                emit_event(task_id, {"status": "transcribing", "message": f"音频时长 {duration:.0f} 秒，正在分块...", "progress_percent": 12})
                chunks = chunking_service.split_audio(
                    audio_path,
                    settings.CHUNKING_THRESHOLD_MINUTES,
                    settings.CHUNK_OVERLAP_SECONDS,
                )
                chunk_paths = [c[0] for c in chunks]

                all_segments = []
                detected_language = None
                total_chunks = len(chunks)
                for idx, (chunk_path, offset) in enumerate(chunks):
                    pct = 15 + int(((idx + 1) / total_chunks) * 80)
                    emit_event(task_id, {"status": "transcribing", "message": f"正在转录第 {idx + 1}/{total_chunks} 段...", "progress_percent": pct})
                    result = await asr_service.transcribe(
                        audio_path=chunk_path, language=language
                    )
                    if detected_language is None:
                        detected_language = result.language
                    # Offset timestamps back to original audio timeline
                    for seg in result.segments:
                        seg.start += offset
                        seg.end += offset
                    all_segments.extend(result.segments)

                # Deduplicate overlap regions
                all_segments = deduplicate_segments(all_segments)
                transcription_result = TranscriptionResult(
                    video_source=str(audio_path),
                    language=detected_language or "auto",
                    segments=all_segments,
                )
            else:
                # Standard single-pass transcription
                emit_event(task_id, {"status": "transcribing", "message": "正在转录音频...", "progress_percent": 50})
                transcription_result = await asr_service.transcribe(
                    audio_path=audio_path, language=language
                )

            finalizing = {"status": "transcribing", "message": "识别完成，正在整理结果...",
                          "progress_percent": 98}
            history_manager.update_task(task_id, finalizing)
            emit_event(task_id, finalizing)

        # 3. Save as intermediate JSON
        transcription_result.segments = bound_segments_to_duration(
            transcription_result.segments, duration
        )
        prior_task = history_manager.get_task(task_id) or {}
        if not (prior_task.get('translation_path') or prior_task.get('translations')):
            transcription_result.segments = await asyncio.to_thread(
                clean_asr_rows, transcription_result.segments, audio_path
            )
        # Preserve completed ASR before later user edits/timing repair. This is
        # after chunk assembly/duration bounding, not raw decoder token storage.
        original_path = write_subtitle_snapshot(
            settings.OUTPUT_DIR, transcription_result.model_dump_json(indent=4).encode('utf-8')
        )
        originals = list(prior_task.get('transcription_original_versions') or [])
        originals.append(original_path)
        timing_plan = plan_subtitle_timing(transcription_result)
        if prior_task.get('translation_path') or prior_task.get('translations'):
            # Recovery with existing translations must not retime only source.
            # Normal new tasks/retries have no translation binding yet.
            timing_plan = replace(timing_plan, changes=())
        if timing_plan.changes:
            transcription_result = apply_timing_plan(transcription_result, (), timing_plan)[0]
        saving = {"status": "transcribing", "message": "转录完成，正在保存结果...",
                  "progress_percent": 99}
        history_manager.update_task(task_id, saving)
        emit_event(task_id, saving)
        output_filename = f"{Path(filename).stem}_transcription_{task_id}_{Path(original_path).stem[-32:]}"
        if timing_plan.changes:
            output_filename = f"subtitle-version-{task_id}-{Path(original_path).stem[-32:]}"
        output_path = asr_service.save_to_json(transcription_result, output_filename)
        timing_updates = record_transcription_timing(prior_task, original_path, output_path, timing_plan)

        # 4. Update history
        completed = {"status": "transcribed", "message": "转录完成！", "progress_percent": 100,
                     "transcription_path": str(output_path), "language": transcription_result.language,
                     "transcription_original_path": original_path, "transcription_original_versions": originals,
                     "transcription_duration": duration, **timing_updates}
        history_manager.update_task(task_id, completed)
        emit_event(task_id, completed)

    except Exception as e:
        error_msg = str(e)
        logging.error(f"Task {task_id} failed: {error_msg}")
        history_manager.update_task(task_id, {"status": "failed", "message": error_msg})
        emit_event(task_id, {"status": "failed", "message": error_msg})
    finally:
        if audio_path:
            await audio_service.cleanup_audio(audio_path)
        if chunk_paths:
            chunking_service.cleanup_chunks(chunk_paths)


@router.post("/transcribe")
async def transcribe_video(
    background_tasks: BackgroundTasks,
    file: Optional[UploadFile] = File(None),
    local_path: Optional[str] = Form(None),
    language: Optional[str] = Form(None),
    target_lang: str = Form("Chinese"),
):
    """
    Triggers a background transcription task.
    """
    if not file and not local_path:
        raise HTTPException(
            status_code=400,
            detail="Please provide either a video file upload or a valid local path.",
        )

    validate_file_component(target_lang, 'target language')
    if local_path and not file:
        path = Path(local_path)
        if str(local_path).startswith(('\\\\', '//')) or not path.is_file():
            raise HTTPException(400, 'Local media file is unavailable')

    processed_source = local_path
    filename = Path(local_path).name if local_path else "unknown_video"

    if file:
        upload_path, safe_filename = await save_upload(file, settings.UPLOAD_DIR, MEDIA_EXTENSIONS, MAX_MEDIA_BYTES)
        processed_source = str(upload_path)
        filename = safe_filename

    # Create history task
    source_type = "upload" if file else "local"
    task_id = history_manager.create_task(
        filename,
        source_type,
        source_path=processed_source,
        target_lang=target_lang,
    )

    # Start background task
    background_tasks.add_task(
        run_transcription_task, task_id, processed_source, filename, language
    )

    return {
        "status": "success",
        "task_id": task_id,
        "message": "转录任务已在后台启动，请在任务列表中查看进度。",
    }
