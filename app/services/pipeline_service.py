"""Integrated ASR -> translation -> dubbing state machine."""
from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Awaitable, Callable
from uuid import uuid4

from app.core.config import settings
from app.core.output_paths import output_reference_path
from app.core.events import emit_event, task_event_snapshot
from app.core.history import history_manager
from app.core.task_run import TaskRun, current_task_run, task_run_scope
from app.services.translation_review_service import TranslationReviewService, translation_busy
from app.services.dubbing_review import dubbing_review_record
from app.services.dubbing_documents import Documents

logger = logging.getLogger(__name__)


class PipelineService:
    def __init__(self, *, transcribe_stage: Callable | None = None, translate_stage: Callable | None = None, export_stage: Callable | None = None, dub_stage: Callable | None = None, burn_stage: Callable | None = None):
        self._transcribe_stage = transcribe_stage
        self._translate_stage = translate_stage
        self._export_stage = export_stage
        self._dub_stage = dub_stage
        self._burn_stage = burn_stage
        self._tasks: dict[str, asyncio.Task] = {}
        self._workers: dict[str, set[asyncio.Task]] = {}
        self._runs: dict[str, TaskRun] = {}

    def is_busy(self, task_id: str) -> bool:
        task = self._tasks.get(task_id)
        return bool((task and not task.done()) or any(
            not worker.done() for worker in self._workers.get(task_id, ())
        ))

    def _finish_cleanup(self, task_id: str, run: TaskRun | None) -> None:
        if not run or any(not worker.done() for worker in self._workers.get(task_id, ())):
            return
        try:
            with run.lock:
                state = history_manager.finish_pipeline_cleanup(task_id, run.run_id)
                if state:
                    # This is the controller's compare-and-set cleanup, not a
                    # revoked worker regaining permission to write.
                    with task_run_scope(None):
                        emit_event(task_id, task_event_snapshot(state))
        except Exception:
            logger.exception("Unable to publish pipeline cleanup for %s", task_id)

    async def _run_thread_stage(self, task_id: str, function: Callable, *args) -> Any:
        # Cancelling an asyncio waiter does not stop a Python worker thread.
        # Keep its future alive and owned until the real function exits.
        run = current_task_run(task_id)

        def invoke():
            if run:
                with run.lock:
                    if not run.active:
                        raise RuntimeError("Pipeline stage was cancelled before the worker started")
            return function(*args)

        worker = asyncio.create_task(asyncio.to_thread(invoke))
        workers = self._workers.setdefault(task_id, set())
        workers.add(worker)

        def finished(completed):
            workers.discard(completed)
            if not workers and self._workers.get(task_id) is workers:
                self._workers.pop(task_id, None)
            if not completed.cancelled():
                completed.exception()  # retrieve a late exception after cancellation
            self._finish_cleanup(task_id, run)

        worker.add_done_callback(finished)
        return await asyncio.shield(worker)

    async def _run_owned(self, run: TaskRun, *args) -> None:
        with task_run_scope(run):
            run.started = True
            try:
                await self.run(run.task_id, *args)
            finally:
                with run.lock:
                    run.active = False
                if self._tasks.get(run.task_id) is asyncio.current_task():
                    self._tasks.pop(run.task_id, None)

    def _set_stage(self, task_id: str, stage: str, message: str, progress: int) -> None:
        data = {
            "status": stage,
            "pipeline_status": "processing",
            "pipeline_stage": stage,
            "message": message,
            "progress_percent": progress,
        }
        history_manager.update_task(task_id, data)
        emit_event(task_id, data)

    @staticmethod
    def _error_message(exc: Exception, task: dict | None = None) -> str:
        detail = getattr(exc, "detail", None)
        if isinstance(detail, str) and detail.strip():
            return detail
        message = str(exc).strip()
        if message:
            return message
        persisted = str((task or {}).get("message") or "").strip()
        return persisted or exc.__class__.__name__

    @classmethod
    def _artifact_exists(cls, value: str | None) -> bool:
        """Require a regular nonempty file, not merely an existing path."""
        try:
            path = cls._artifact_path(value)
            return bool(path and path.is_file() and path.stat().st_size > 0)
        except (OSError, ValueError):
            return False

    @staticmethod
    def _artifact_path(value: str | None) -> Path | None:
        return output_reference_path(value)

    @classmethod
    def _can_reuse_dubbing(
        cls, task: dict, target_lang: str, voice: str, speed: float
    ) -> bool:
        # Completed tracks made with the cache must also match the current
        # engine/model/assets. Legacy outputs retain their existing behavior.
        state = (task.get("dubbing_documents") or {}).get(target_lang, {})
        if state.get("path") and ((state.get("audio_speech"), state.get("audio_nominal")) != (state.get("speech"), state.get("nominal"))):
            return False
        if task.get("dubbing_provider_signature"):
            from app.services.tts.registry import resolve_tts_route
            from app.services.tts.speech_cache import synthesis_signature
            provider = resolve_tts_route(settings.TTS_MODE, target_lang).provider_id
            if task["dubbing_provider_signature"] != synthesis_signature(provider):
                return False
        recovered_render_failure = (
            task.get("failed_stage") == "pipeline_rendering" and bool(state.get("audio_id"))
            and bool(state.get("path") and state.get("speech") and state.get("nominal"))
            and cls._artifact_exists(state.get("audio_path"))
            and cls._artifact_exists(state.get("raw_video_path"))
            and cls._artifact_path(state.get("audio_path")) == cls._artifact_path(task.get("dubbing_audio_path"))
            and cls._artifact_path(state.get("raw_video_path")) == cls._artifact_path(task.get("dubbing_raw_video_path"))
        )
        return (
            (task.get("dubbing_status") == "completed" or recovered_render_failure) and not task.get("dubbing_review")
            and task.get("dubbing_target_lang") == target_lang
            and task.get("dubbing_voice") == voice
            and abs(float(task.get("dubbing_speed", -1)) - float(speed)) < 0.0001
            and cls._artifact_exists(task.get("dubbing_audio_path"))
            and cls._artifact_exists(task.get("dubbing_raw_video_path") or task.get("dubbing_video_path"))
        )

    async def _default_transcribe(self, task_id: str, task: dict) -> None:
        from app.api.transcribe import run_transcription_task
        source = task.get("source_path") or task.get("upload_path")
        await run_transcription_task(task_id, source, task.get("filename", Path(source).name), task.get("language"))
        updated = history_manager.get_task(task_id) or {}
        if not updated.get("transcription_path"):
            raise RuntimeError(updated.get("message") or "Transcription did not produce an output")

    async def _default_translate(self, task_id: str, target_lang: str) -> None:
        from app.api.translation import translate_transcription
        task = history_manager.get_task(task_id) or {}
        await translate_transcription(
            json_path=task.get("transcription_path", ""), target_lang=target_lang,
            task_id=task_id, pipeline=True,
        )

    async def _default_export(self, task_id: str, target_lang: str, subtitle_format: str, document_context="translation") -> None:
        import json
        from app.core.schemas import TranscriptionResult
        from app.services.formatter_service import subtitle_formatter

        task = history_manager.get_task(task_id) or {}
        documents = Documents(history_manager, settings.OUTPUT_DIR)
        document_state = documents.state(task, target_lang)
        dubbed = document_context == "dubbing"
        translation_path = document_state.get("path") if dubbed else (task.get("transcription_path") if target_lang == "source" else (task.get("translations") or {}).get(target_lang))
        if not translation_path or not Path(translation_path).exists():
            raise RuntimeError("Translation did not produce an exportable subtitle source")
        with open(translation_path, "r", encoding="utf-8") as source:
            data = json.load(source)
            result = TranscriptionResult(**(documents.result(task_id, target_lang, "dubbing", require_current=True) if dubbed else data))
        ext = subtitle_format.lower()
        content = {
            "srt": subtitle_formatter.to_srt,
            "vtt": subtitle_formatter.to_vtt,
            "ass": subtitle_formatter.to_ass,
        }[ext](result)
        output_name = f"{Path(translation_path).stem}_{task_id}_{uuid4().hex}"
        output_path = subtitle_formatter.save_to_file(content, output_name, ext)
        if dubbed:
            documents.publish(task, target_lang, {**document_state,
                "subtitle_outputs": {**document_state.get("subtitle_outputs", {}), ext: str(output_path)},
                "exports_revision": document_state["revision"]})
        else:
            outputs = dict(task.get("translation_subtitle_outputs") or {})
            outputs[target_lang] = {**outputs.get(target_lang, {}), ext: str(output_path)}
            history_manager.update_task(task_id, {"translation_subtitle_outputs": outputs})
        subtitle_outputs = dict(task.get("subtitle_outputs") or {})
        subtitle_outputs[ext] = str(output_path)
        history_manager.update_task(
            task_id,
            {"subtitle_outputs": subtitle_outputs, "last_subtitle_format": ext},
        )

    async def _default_dub(self, task_id: str, target_lang: str, voice: str, speed: float) -> None:
        from app.services.dubbing_service import dubbing_service
        await self._run_thread_stage(task_id, dubbing_service.dub, task_id, target_lang, voice, speed, None)

    async def _compress_translation(self, task_id: str, target_lang: str) -> None:
        import json
        from app.core.schemas import TranscriptionResult
        from app.services.translation_service import translation_service

        task = history_manager.get_task(task_id) or {}
        request = task.get("compression_request") or {}
        source_path = Path(task.get("transcription_path") or "")
        documents = Documents(history_manager, settings.OUTPUT_DIR)
        translation_path = Path(documents.ensure(task_id, target_lang))
        if not source_path.is_file() or not translation_path.is_file():
            raise RuntimeError("压缩前的转录或译文文件已丢失；原译文未修改")
        source = TranscriptionResult(**json.loads(source_path.read_text(encoding="utf-8")))
        current = TranscriptionResult(**json.loads(translation_path.read_text(encoding="utf-8")))
        manuscript_data = json.loads(translation_path.read_text(encoding='utf-8'))
        if all('source_text' in row for row in manuscript_data['segments']):
            source = current.model_copy(update={'segments': [row.model_copy(update={'text': raw['source_text']}) for row, raw in zip(current.segments, manuscript_data['segments'])]})
        view = documents.read(task_id, target_lang, "dubbing")
        compressed, changed = await translation_service.compress_for_dubbing(
            source, current, request.get("segment_indices") or [], target_lang, task_id
        )
        attempt = int(task.get("compression_attempts") or 0) + 1
        documents.save(task_id, target_lang, "dubbing", view["revision"],
                       [dict(index=i, target_text=row.text) for i, row in enumerate(compressed.segments)])
        revisions = list(task.get("compression_revisions") or [])
        revisions.append({"previous_path": str(translation_path),
                          "compressed_path": documents.state(documents.task(task_id), target_lang)["path"],
                          "changed_indices": changed})
        history_manager.update_task(task_id, {"compression_attempts": attempt,
            "compression_revisions": revisions, "compression_request": None,
            "dubbing_review": {**task["dubbing_review"], "needs_recheck": True} if task.get("dubbing_review") else None})

    async def _default_burn(
        self,
        task_id: str,
        target_lang: str,
        show_source: bool,
        show_target: bool,
        subtitle_style: dict[str, Any],
        video_path: Path,
        end_note_enabled: bool,
        output_options: dict | None = None,
    ) -> None:
        from app.services.video_burn_service import video_burn_service
        await self._run_thread_stage(
            task_id,
            video_burn_service.burn,
            task_id,
            show_source,
            show_target,
            subtitle_style,
            target_lang,
            str(video_path),
            "dubbing_video_path",
            end_note_enabled,
            output_options,
        )

    def _review_translation(self, task_id: str, target_lang: str, *, regenerated=False) -> bool:
        if regenerated:
            TranslationReviewService(history_manager).request(task_id, target_lang)
        if TranslationReviewService(history_manager).pause(task_id, target_lang):
            emit_event(task_id, task_event_snapshot(history_manager.get_task(task_id)))
            return True
        return False

    async def run(
        self,
        task_id: str,
        target_lang: str,
        voice: str,
        speed: float = 1.0,
        burn_subtitles: bool = False,
        show_source: bool = False,
        show_target: bool = True,
        subtitle_style: dict[str, Any] | None = None,
        subtitle_format: str = "srt",
        force_translate: bool = False,
        force_dub: bool = False,
        compress_translation: bool = False,
        end_note_enabled: bool = False,
        output_options: dict | None = None,
    ) -> None:
        try:
            task = history_manager.get_task(task_id)
            if not task:
                raise RuntimeError("Task not found")

            if not task.get("transcription_path") or not Path(task["transcription_path"]).exists():
                self._set_stage(task_id, "pipeline_transcribing", "正在转写...", 5)
                stage = self._transcribe_stage or self._default_transcribe
                await stage(task_id, task)

            task = history_manager.get_task(task_id) or {}
            translation_path = task.get("transcription_path") if target_lang == "source" else (task.get("translations") or {}).get(target_lang)
            source_driven = self._translate_stage is None and self._dub_stage is None
            if source_driven and force_translate:
                from app.services.dubbing_manuscript import generate_from_source
                documents = Documents(history_manager, settings.OUTPUT_DIR)
                await generate_from_source(documents, task_id, target_lang, documents.state(task, target_lang).get('revision', '0'))
            regenerated = False
            if (
                not source_driven and (
                (force_translate and target_lang != "source")
                or not translation_path
                or not Path(translation_path).exists()
                )
            ):
                self._set_stage(task_id, "pipeline_translating", "正在翻译...", 40)
                stage = self._translate_stage or self._default_translate
                await stage(task_id, target_lang)
                regenerated = True

            if compress_translation:
                self._set_stage(task_id, "pipeline_translating", "正在精简已确认的译文...", 60)
                await self._compress_translation(task_id, target_lang)
                regenerated = True

            manuscript_exists = bool(Documents(history_manager, settings.OUTPUT_DIR).state(history_manager.get_task(task_id), target_lang).get("path"))
            if not source_driven and target_lang != "source" and not manuscript_exists and self._review_translation(task_id, target_lang, regenerated=regenerated):
                return

            task = history_manager.get_task(task_id) or {}
            subtitle_path = (task.get("subtitle_outputs") or {}).get(subtitle_format)
            if task.get("translation_path") and (
                force_translate or compress_translation or not self._artifact_exists(subtitle_path)
            ):
                stage = self._export_stage or self._default_export
                await stage(task_id, target_lang, subtitle_format)

            task = history_manager.get_task(task_id) or {}
            if force_dub or not self._can_reuse_dubbing(task, target_lang, voice, speed):
                self._set_stage(task_id, "pipeline_dubbing", "正在配音并合并视频...", 75)
                stage = self._dub_stage or self._default_dub
                await stage(task_id, target_lang, voice, speed)

            task = history_manager.get_task(task_id) or {}
            if self._export_stage is None and Documents(history_manager, settings.OUTPUT_DIR).state(task, target_lang).get("audio_id"):
                await self._default_export(task_id, target_lang, subtitle_format, "dubbing")
                task = history_manager.get_task(task_id) or {}
            document_state = Documents(history_manager, settings.OUTPUT_DIR).state(task, target_lang)
            raw_video_value = document_state.get("raw_video_path") or task.get("dubbing_raw_video_path") or task.get("dubbing_video_path")
            raw_video = self._artifact_path(raw_video_value)
            if not self._artifact_exists(raw_video_value):
                raise RuntimeError("Dubbing did not produce a non-empty video output")
            if not self._artifact_exists(task.get("dubbing_audio_path")):
                raise RuntimeError("Dubbing did not produce a non-empty audio output")

            if burn_subtitles or end_note_enabled:
                self._set_stage(task_id, "pipeline_rendering", "正在渲染最终视频...", 90)
                stage = self._burn_stage or self._default_burn
                await stage(
                    task_id,
                    target_lang,
                    show_source if burn_subtitles else False,
                    show_target if burn_subtitles else False,
                    subtitle_style or {},
                    raw_video,
                    end_note_enabled,
                    **({'output_options': output_options} if output_options is not None else {}),
                )
                history_manager.update_task(task_id, {
                    "dubbing_burn_subtitles": burn_subtitles,
                    "dubbing_end_note_enabled": end_note_enabled,
                })
            else:
                history_manager.update_task(
                    task_id,
                    {
                        "dubbing_video_path": raw_video_value,
                        "dubbing_burn_subtitles": False,
                        "dubbing_end_note_enabled": False,
                    },
                )

            task = history_manager.get_task(task_id) or {}
            for field, label in (("dubbing_audio_path", "audio"), ("dubbing_video_path", "video")):
                if not self._artifact_exists(task.get(field)):
                    raise RuntimeError(f"Pipeline did not produce a non-empty {label} output")

            data = {
                "status": "completed", "pipeline_status": "completed",
                "pipeline_stage": "completed", "message": "完整流水线处理完成",
                "progress_percent": 100,
                "failed_stage": None,
                "cancelled_stage": None,
                "outputs_stale": False,
                "dubbing_review": None,
            }
            history_manager.update_task(task_id, data)
            emit_event(task_id, data)
        except asyncio.CancelledError:
            run = current_task_run(task_id)
            # Publish cancellation and close the write lease under one lock;
            # no retiring worker can publish a later success/failure/progress.
            with run.lock if run else nullcontext():
                persisted = history_manager.get_task(task_id) or {}
                data = {
                    "status": "cancelled", "pipeline_status": "cancelled",
                    "message": "流水线已取消", "cancelled_stage": persisted.get("pipeline_stage"),
                }
                pending = any(not worker.done() for worker in self._workers.get(task_id, ()))
                data["pipeline_cleanup_pending"] = pending
                if pending:
                    data.update({"status": "pipeline_cancelling", "pipeline_status": "cancelling",
                                 "message": "已请求取消，正在等待后台工作线程退出，请稍候..."})
                for stage in ("dubbing", "burn"):
                    if persisted.get(f"{stage}_status") == "processing":
                        data[f"{stage}_status"] = "cancelled"
                        data[f"{stage}_error"] = "流水线已取消"
                history_manager.update_task(task_id, data)
                emit_event(task_id, data)
                if run:
                    run.active = False
            raise
        except Exception as exc:
            from app.services.dubbing_service import DubbingCompressionRequired
            if isinstance(exc, DubbingCompressionRequired):
                task = history_manager.get_task(task_id) or {}
                review = dubbing_review_record(exc, target_lang)
                if int(task.get("compression_attempts") or 0) < 2 and exc.segment_indices:
                    data = {
                        "status": "awaiting_compression", "pipeline_status": "awaiting_compression",
                        "pipeline_stage": "pipeline_dubbing", "message": str(exc),
                        "dubbing_review": review,
                        "compression_request": {
                            "segment_indices": exc.segment_indices, "target_lang": target_lang,
                            "voice": voice, "speed": speed, "burn_subtitles": burn_subtitles,
                            "show_source": show_source, "show_target": show_target,
                            "subtitle_style": subtitle_style or {}, "subtitle_format": subtitle_format,
                            "end_note_enabled": end_note_enabled,
                            "output_options": output_options,
                        },
                    }
                    history_manager.update_task(task_id, data)
                    emit_event(task_id, data)
                    return
                if int(task.get("compression_attempts") or 0) >= 2:
                    data = {
                        "status": "awaiting_dubbing_edit", "pipeline_status": "awaiting_dubbing_edit",
                        "pipeline_stage": None, "gpu_stage": None, "progress_percent": 0,
                        "dubbing_status": "awaiting_edit", "dubbing_review": review,
                        "compression_request": None, "failed_stage": None,
                        "message": "两轮精简后仍有配音同步问题。请修改标记的字幕，再点击继续重新测量。",
                    }
                    history_manager.update_task(task_id, data)
                    emit_event(task_id, data)
                    return
            logger.exception("Pipeline failed for task %s", task_id)
            task = history_manager.get_task(task_id) or {}
            data = {
                "status": "failed", "pipeline_status": "failed",
                "message": self._error_message(exc, task),
                "failed_stage": task.get("pipeline_stage"),
                "dubbing_status": ("completed" if task.get("pipeline_stage") == "pipeline_rendering"
                                   and self._can_reuse_dubbing(task, target_lang, voice, speed) else "failed"),
                "compression_request": None,
            }
            history_manager.update_task(task_id, data)
            emit_event(task_id, data)
        finally:
            if self._tasks.get(task_id) is asyncio.current_task():
                self._tasks.pop(task_id, None)

    def start(
        self,
        task_id: str,
        target_lang: str,
        voice: str,
        speed: float = 1.0,
        burn_subtitles: bool = False,
        show_source: bool = False,
        show_target: bool = True,
        subtitle_style: dict[str, Any] | None = None,
        subtitle_format: str = "srt",
        force_translate: bool = False,
        force_dub: bool = False,
        compress_translation: bool = False,
        end_note_enabled: bool = False,
        output_options: dict | None = None,
    ) -> asyncio.Task:
        current = self._tasks.get(task_id)
        if current and not current.done():
            raise RuntimeError("Pipeline already running")
        if any(not worker.done() for worker in self._workers.get(task_id, ())):
            raise RuntimeError("Previous pipeline stage is still stopping; retry after it finishes")
        persisted = history_manager.get_task(task_id)
        if not persisted:
            raise RuntimeError("Task not found")
        if persisted.get("burn_status") == "processing" or persisted.get("dubbing_status") == "processing":
            raise RuntimeError("Previous task stage is still stopping or processing")
        if translation_busy(task_id):
            raise RuntimeError("Translation is still processing")
        loop = asyncio.get_running_loop()
        run = TaskRun(task_id, uuid4().hex)
        # A successful start response must never expose the previous terminal
        # snapshot, even before the scheduled coroutine gets its first turn.
        starting = {
            "status": "pipeline_starting", "pipeline_status": "processing",
            "pipeline_stage": None, "gpu_stage": None,
            "message": "正在启动流水线...", "progress_percent": 0,
            "failed_stage": None, "cancelled_stage": None,
            "pipeline_run_id": run.run_id, "direct_dubbing_request": None,
            "pipeline_cleanup_pending": False,
            "last_process_route": "dubbing", "last_subtitle_format": subtitle_format.lower(),
            "dubbing_burn_subtitles": burn_subtitles, "last_end_note_enabled": end_note_enabled,
            "video_output_options": dict(output_options or {}),
        }
        if persisted.get("failed_stage") == "pipeline_rendering" and self._can_reuse_dubbing(persisted, target_lang, voice, speed):
            # Repair old snapshots before clearing their failed-stage evidence.
            starting["dubbing_status"] = "completed"
        state = history_manager.update_task(task_id, starting)
        if isinstance(state, dict):
            starting["state_revision"] = state["state_revision"]
        task = loop.create_task(
            self._run_owned(
                run,
                target_lang,
                voice,
                speed,
                burn_subtitles,
                show_source,
                show_target,
                subtitle_style,
                subtitle_format,
                force_translate,
                force_dub,
                compress_translation,
                end_note_enabled,
                output_options,
            ),
            name=f"pipeline-{task_id}",
        )
        self._tasks[task_id] = task
        self._runs[task_id] = run

        def finished(completed):
            with run.lock:
                run.active = False
            if self._tasks.get(task_id) is completed:
                self._tasks.pop(task_id, None)
            if self._runs.get(task_id) is run:
                self._runs.pop(task_id, None)

        task.add_done_callback(finished)
        emit_event(task_id, starting)
        return task

    async def cancel(self, task_id: str) -> bool:
        task = self._tasks.get(task_id)
        if not task or task.done():
            return False
        from app.services.dubbing_service import dubbing_service
        dubbing_was_active = dubbing_service.request_cancel(task_id)
        run = self._runs.get(task_id)
        if run and not run.started:
            # A task cancelled before its first turn never enters run()'s
            # CancelledError handler, so publish and revoke it here.
            with task_run_scope(run), run.lock:
                data = {"status": "cancelled", "pipeline_status": "cancelled",
                        "message": "流水线已取消", "cancelled_stage": None}
                history_manager.update_task(task_id, data)
                emit_event(task_id, data)
                run.active = False
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        if dubbing_was_active:
            stopped = await asyncio.to_thread(dubbing_service.wait_for_stop, task_id, 20)
            if not stopped:
                logger.error("Dubbing thread did not stop within cancellation timeout for %s", task_id)
        return True

    async def shutdown(self) -> None:
        await asyncio.gather(*(self.cancel(task_id) for task_id in list(self._tasks)), return_exceptions=True)


pipeline_service = PipelineService()
