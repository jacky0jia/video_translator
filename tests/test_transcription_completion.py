import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.api.transcribe import run_transcription_task
from app.core.schemas import TranscriptionResult, TranscriptionSegment


class TranscriptionCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_progress_stays_below_100_until_result_is_saved(self):
        @asynccontextmanager
        async def stage(_task_id):
            yield

        result = TranscriptionResult(
            video_source="source.mp4", language="English",
            segments=[TranscriptionSegment(start=0, end=1, text="Hello", confidence=1)],
        )
        events = []
        with tempfile.TemporaryDirectory() as directory, \
             patch("app.api.transcribe.audio_service.extract_audio", new_callable=AsyncMock,
                   return_value=Path(directory) / "audio.wav"), \
             patch("app.api.transcribe.audio_service.cleanup_audio", new_callable=AsyncMock), \
             patch("app.api.transcribe.chunking_service.get_audio_duration", return_value=5), \
             patch("app.api.transcribe.asr_service.stage", side_effect=stage), \
             patch("app.api.transcribe.asr_service.transcribe", new_callable=AsyncMock,
                   return_value=result), \
             patch("app.api.transcribe.asr_service.save_to_json",
                   return_value=Path(directory) / "result.json"), \
             patch("app.api.transcribe.history_manager.update_task") as update, \
             patch("app.api.transcribe.emit_event", side_effect=lambda _id, data: events.append(data)):
            await run_transcription_task("task", "source.mp4", "source.mp4", None)

        self.assertEqual([event["progress_percent"] for event in events[-3:]], [98, 99, 100])
        self.assertEqual(events[-1]["status"], "transcribed")
        self.assertEqual(update.call_args.args[1]["progress_percent"], 100)
