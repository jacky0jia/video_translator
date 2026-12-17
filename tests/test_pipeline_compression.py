import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.api.pipeline import CompressionDecision, decide_compression
from app.core.schemas import TranscriptionResult, TranscriptionSegment
from app.services.dubbing_service import DubbingCompressionRequired
from app.services.pipeline_service import PipelineService


class PipelineCompressionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Compression/cache unit scenarios supply already-reviewed scripts;
        # persistent review boundaries have separate real-history integration tests.
        reviewer = patch.object(PipelineService, "_review_translation", return_value=False)
        reviewer.start()
        self.addCleanup(reviewer.stop)

    async def test_dubbing_reuses_edited_subtitle_translation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.json"
            translation = root / "translated.json"
            raw_video = root / "raw.mp4"
            for path in (source, raw_video):
                path.write_text("fixture", encoding="utf-8")
            translation.write_text(json.dumps({"segments": [{"text": "用户修改后的译文"}]}, ensure_ascii=False), encoding="utf-8")
            task = {
                "task_id": "task", "transcription_path": str(source),
                "translation_path": str(translation),
                "translations": {"Chinese": str(translation)},
                "translation_profiles": {"Chinese": "subtitles"},
            }
            async def export(*_args):
                task["subtitle_outputs"] = {"srt": str(root / "translated.srt")}

            async def dub(*_args):
                audio = root / "dubbed.wav"
                audio.write_bytes(b"fixture")
                task.update({"dubbing_status": "completed", "dubbing_raw_video_path": str(raw_video),
                             "dubbing_audio_path": str(audio)})

            translate = AsyncMock(side_effect=AssertionError("Edited translation must not be replaced"))
            service = PipelineService(translate_stage=translate, export_stage=export, dub_stage=dub)
            with patch("app.services.pipeline_service.history_manager.get_task", side_effect=lambda _id: dict(task)), \
                 patch("app.services.pipeline_service.history_manager.update_task", side_effect=lambda _id, changes: task.update(changes)), \
                 patch("app.services.pipeline_service.emit_event"):
                await service.run("task", "Chinese", "zh_male_1")
            translate.assert_not_awaited()
            self.assertEqual(task["status"], "completed")
            self.assertIn("用户修改后的译文", translation.read_text(encoding="utf-8"))

    async def test_measured_overflow_pauses_for_explicit_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transcript = root / "source.json"
            translation = root / "translated.json"
            subtitle = root / "translated.srt"
            for path in (transcript, translation, subtitle):
                path.write_text("fixture", encoding="utf-8")
            task = {
                "task_id": "task", "transcription_path": str(transcript),
                "translation_path": str(translation),
                "translations": {"Chinese": str(translation)},
                "translation_profiles": {"Chinese": "dubbing"},
                "subtitle_outputs": {"srt": str(subtitle)},
            }

            async def fail_dub(*_args):
                raise DubbingCompressionRequired("speech is too long", [2, 3])

            service = PipelineService(dub_stage=fail_dub)
            with patch("app.services.pipeline_service.history_manager.get_task", side_effect=lambda _id: dict(task)), \
                 patch("app.services.pipeline_service.history_manager.update_task", side_effect=lambda _id, updates: task.update(updates)), \
                 patch("app.services.pipeline_service.emit_event"):
                await service.run("task", "Chinese", "zh_male_1")
            self.assertEqual(task["pipeline_status"], "awaiting_compression")
            self.assertEqual(task["compression_request"]["segment_indices"], [2, 3])
            self.assertEqual(task["translations"]["Chinese"], str(translation))

    async def test_approval_resumes_and_decline_preserves_original(self):
        request = {
            "segment_indices": [2], "target_lang": "Chinese", "voice": "zh_male_1",
            "speed": 1.0, "burn_subtitles": True, "show_source": False,
            "show_target": True, "subtitle_style": {}, "subtitle_format": "srt",
        }
        task = {"task_id": "task", "pipeline_status": "awaiting_compression",
                "compression_request": request, "translation_path": "original.json"}
        with patch("app.api.pipeline.history_manager.get_task", return_value=task), \
             patch("app.api.pipeline.history_manager.update_task") as update, \
             patch("app.api.pipeline.emit_event"), \
             patch("app.api.pipeline.pipeline_service.start") as start:
            result = await decide_compression("task", CompressionDecision(approve=True))
        self.assertEqual(result["status"], "started")
        self.assertTrue(start.call_args.kwargs["compress_translation"])
        # Start owns persistence; the API must not overwrite its run identity.
        update.assert_not_called()
        self.assertEqual(task["translation_path"], "original.json")

        with patch("app.api.pipeline.history_manager.get_task", return_value=task), \
             patch("app.api.pipeline.history_manager.update_task") as update, \
             patch("app.api.pipeline.emit_event"):
            result = await decide_compression("task", CompressionDecision(approve=False))
        self.assertEqual(result["status"], "declined")
        self.assertEqual(update.call_args.args[1]["pipeline_status"], "failed")
        self.assertNotIn("translation_path", update.call_args.args[1])

    async def test_approval_requires_a_pending_request(self):
        with patch("app.api.pipeline.history_manager.get_task", return_value={"task_id": "task"}):
            with self.assertRaises(HTTPException) as raised:
                await decide_compression("task", CompressionDecision(approve=True))
        self.assertEqual(raised.exception.status_code, 409)

    async def test_compression_revisions_drive_new_subtitle_source(self):
        source = TranscriptionResult(video_source="video.mp4", language="English", segments=[
            TranscriptionSegment(start=0, end=3, text="A detailed statement", confidence=1),
        ])
        previous = TranscriptionResult(video_source="video.mp4", language="Chinese", segments=[
            TranscriptionSegment(start=0, end=3, text="这是一个内容比较详细的陈述", confidence=1),
        ])
        compressed = previous.model_copy(update={"segments": [
            previous.segments[0].model_copy(update={"text": "这是详细陈述"})
        ]})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_path = root / "source.json"
            previous_path = root / "translated.json"
            source_path.write_text(source.model_dump_json(), encoding="utf-8")
            previous_path.write_text(previous.model_dump_json(), encoding="utf-8")
            task = {
                "task_id": "task", "transcription_path": str(source_path),
                "translation_path": str(previous_path),
                "translations": {"Chinese": str(previous_path)},
                "subtitle_outputs": {"srt": "old.srt"},
                "compression_request": {"segment_indices": [0]},
            }
            with patch("app.services.pipeline_service.settings.OUTPUT_DIR", root), \
                 patch("app.services.pipeline_service.history_manager.get_task", side_effect=lambda _id: dict(task)), \
                 patch("app.services.pipeline_service.history_manager.update_task", side_effect=lambda _id, updates: task.update(updates)), \
                 patch("app.services.pipeline_service.history_manager.compare_and_update_task", side_effect=lambda _id, rev, changes: task.update(changes, state_revision=rev+1) or dict(task)), \
                 patch("app.services.translation_service.translation_service.compress_for_dubbing", new_callable=AsyncMock,
                       return_value=(compressed, [0])):
                await PipelineService()._compress_translation("task", "Chinese")
            self.assertEqual(task["subtitle_outputs"], {"srt": "old.srt"})
            self.assertEqual(task["translations"]["Chinese"], task["translation_path"])
            self.assertEqual(json.loads(previous_path.read_text(encoding="utf-8"))["segments"][0]["text"], previous.segments[0].text)
            saved = json.loads(Path(task["dubbing_documents"]["Chinese"]["path"]).read_text(encoding="utf-8"))
            self.assertEqual(saved["segments"][0]["text"], "这是详细陈述")
            self.assertEqual(saved["segments"][0]["start"], 0)
