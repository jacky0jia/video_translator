import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException

from app.api.tasks import SegmentEdit, edit_segment
from app.api.translation import translate_transcription
from app.core.schemas import TranscriptionResult, TranscriptionSegment


class TranslationReviewVisibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_timing_edit_updates_source_and_all_translations_and_stales_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = [root / name for name in ("source.json", "chinese.json", "japanese.json")]
            for path in files:
                path.write_text(json.dumps({"segments": [
                    {"start": 119, "end": 121, "text": path.stem + " first"},
                    {"start": 120, "end": 123, "text": path.stem + " second"},
                ]}), encoding="utf-8")
            task = {
                "task_id": "task", "transcription_path": str(files[0]),
                "translation_path": str(files[1]),
                "translations": {"Chinese": str(files[1]), "Japanese": str(files[2])},
                "status": "completed", "pipeline_status": "completed",
                "dubbing_status": "completed", "burn_status": "completed",
                "dubbing_audio_path": "old.wav", "burn_path": "old.mp4",
                "subtitle_outputs": {"srt": "old.srt"},
            }
            with patch("app.api.tasks.settings.OUTPUT_DIR", root), patch("app.api.tasks.history_manager.compare_and_update_task", side_effect=lambda _id, rev, changes: task.update(changes, state_revision=rev+1) or copy.deepcopy(task)), patch("app.api.tasks._is_safe_path", return_value=True), \
                 patch("app.api.tasks.history_manager.get_task", return_value=task), \
                 patch("app.api.tasks.history_manager.update_task", side_effect=lambda _id, changes: task.update(changes)):
                response = await edit_segment("task", 0, SegmentEdit(start=119, end=120))
            self.assertEqual(response["updated"], ["timing"])
            for path in files:
                segments = json.loads(path.read_text(encoding="utf-8"))["segments"]
                self.assertEqual((segments[0]["start"], segments[0]["end"]), (119, 120))
                self.assertEqual(segments[0]["text"], path.stem + " first")
                self.assertEqual((segments[1]["start"], segments[1]["end"]), (120, 123))
            self.assertTrue(task["outputs_stale"])
            self.assertEqual(task["dubbing_status"], "stale")
            self.assertEqual(task["burn_status"], "stale")
            self.assertEqual(task["subtitle_outputs"], {})

    async def test_invalid_timing_cannot_change_saved_subtitles(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.json"
            original = json.dumps({"segments": [{"start": 0, "end": 2, "text": "one"}]})
            path.write_text(original, encoding="utf-8")
            with patch("app.api.tasks.history_manager.get_task", return_value={"transcription_path": str(path)}):
                for edit in (SegmentEdit(start=2, end=2), SegmentEdit(start=0), SegmentEdit(start=-1, end=1)):
                    with self.assertRaises(HTTPException):
                        await edit_segment("task", 0, edit)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    async def test_review_warning_translation_is_saved_and_pipeline_can_continue(self):
        source = TranscriptionResult(video_source="video.mp4", language="English", segments=[
            TranscriptionSegment(start=0, end=2, text="One more burn.", confidence=1),
        ])
        translated = TranscriptionResult(
            video_source="video.mp4", language="Chinese",
            segments=[TranscriptionSegment(start=0, end=2, text="下一句的内容", confidence=1)],
            alignment_review_rows=[1],
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_path = root / "source.json"
            source_path.write_text(source.model_dump_json(), encoding="utf-8")
            task = {"task_id": "task", "transcription_path": str(source_path),
                    "translations": {}, "translation_profiles": {}}
            def compare_review(_id, revision, updates):
                task.update(updates, state_revision=revision + 1)
                return dict(task)
            with patch("app.api.translation.settings.OUTPUT_DIR", root), \
                 patch("app.api.translation.history_manager.get_task", side_effect=lambda _id: dict(task)), \
                 patch("app.api.translation.history_manager.update_task",
                       side_effect=lambda _id, data: task.update(data)), \
                 patch("app.api.translation.history_manager.compare_and_update_task", side_effect=compare_review), \
                 patch("app.api.translation.translation_service.translate_full_result",
                       new_callable=AsyncMock, return_value=translated), \
                 patch("app.api.translation.emit_event"):
                response = await translate_transcription(str(source_path), "Chinese", "task", True)
            self.assertEqual(response["status"], "success")
            self.assertEqual(task["status"], "awaiting_review")
            self.assertEqual(task["translation_alignment_review"]["Chinese"]["rows"], [1])
            saved = json.loads(Path(task["translation_path"]).read_text(encoding="utf-8"))
            self.assertEqual(saved["segments"][0]["text"], "下一句的内容")
            self.assertEqual(saved["alignment_review_rows"], [1])

    async def test_editing_reviewed_row_clears_warning_and_invalidates_old_dub(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "translated.json"
            path.write_text(json.dumps({
                "segments": [{"start": 0, "end": 2, "text": "旧译文", "confidence": 1}],
                "alignment_review_rows": [1],
            }, ensure_ascii=False), encoding="utf-8")
            task = {
                "task_id": "task", "target_lang": "Chinese", "status": "completed",
                "pipeline_status": "completed", "dubbing_status": "completed",
                "translation_path": str(path), "subtitle_outputs": {"srt": "old.srt"},
                "dubbing_audio_path": "old.wav", "dubbing_video_path": "old.mp4",
                "translation_alignment_review": {
                    "Chinese": {"rows": [1], "check_incomplete": False},
                },
            }
            with patch("app.api.tasks.settings.OUTPUT_DIR", path.parent), patch("app.api.tasks.history_manager.compare_and_update_task", side_effect=lambda _id, rev, changes: task.update(changes, state_revision=rev+1) or copy.deepcopy(task)), patch("app.api.tasks.history_manager.get_task", side_effect=lambda _id: copy.deepcopy(task)), \
                 patch("app.api.tasks.history_manager.update_task",
                       side_effect=lambda _id, data: task.update(data)):
                response = await edit_segment("task", 0, SegmentEdit(target_text="新译文"))
            self.assertEqual(response["updated"], ["target"])
            self.assertEqual(task["translation_alignment_review"]["Chinese"]["rows"], [])
            self.assertEqual(task["dubbing_status"], "stale")
            self.assertTrue(task["outputs_stale"])
            self.assertEqual(task["subtitle_outputs"], {})
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["segments"][0]["text"], "新译文")
            self.assertEqual(saved["alignment_review_rows"], [])
