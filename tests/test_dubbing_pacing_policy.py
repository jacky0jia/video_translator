import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.core.schemas import TranscriptionResult, TranscriptionSegment
from app.services.dubbing_service import (
    DubbingService,
    NATURAL_MAX_ADJUSTABLE_TEMPO,
    NATURAL_MAX_UNIFORM_TEMPO,
    NATURAL_MIN_SENTENCE_GAP_SECONDS,
    NATURAL_MAX_UTTERANCE_LEAD_SECONDS,
    NATURAL_MAX_SYNC_LAG_SECONDS,
    NATURAL_MAX_KOKORO_TEMPO,
    NATURAL_MAX_EDGE_TEMPO,
    DubbingCompressionRequired,
)
from app.services.translation_service import TranslationService


class DubbingPacingPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_dubbing_translation_keeps_valid_full_text_before_measured_tts(self):
        service = TranslationService()
        original = TranscriptionResult(
            video_source="source.mp4", language="English",
            segments=[TranscriptionSegment(start=0, end=1, text="A detailed statement", confidence=1)],
        )
        full_translation = "这是一句包含完整信息而且明显超过估算字符预算的译文"
        with patch.object(service, "translate_batch", new_callable=AsyncMock, return_value=[full_translation]), \
             patch.object(service, "_audit_batch_alignment", new_callable=AsyncMock, return_value=[]):
            translated = await service.translate_full_result(
                original, target_lang="Chinese", batch_size=1, fit_to_duration=True
            )
        self.assertEqual(translated.segments[0].text, full_translation)

    def test_measured_audio_tempo_limits_allow_moderate_extra_speed(self):
        self.assertEqual(NATURAL_MAX_UNIFORM_TEMPO, 1.60)
        self.assertEqual(NATURAL_MAX_ADJUSTABLE_TEMPO, 1.25)
        self.assertEqual(NATURAL_MAX_KOKORO_TEMPO, 1.40)
        self.assertEqual(NATURAL_MAX_EDGE_TEMPO, 1.40)
        self.assertAlmostEqual(DubbingService._post_tts_tempo_cap("qwen", 1.0), 1.60)
        self.assertAlmostEqual(DubbingService._post_tts_tempo_cap("kokoro", 1.2), 1.40 / 1.2)
        self.assertAlmostEqual(DubbingService._post_tts_tempo_cap("edge", 1.0), 1.40)

    def test_initial_dubbing_prompt_requests_accurate_concise_clear_speech(self):
        service = TranslationService()
        segment = TranscriptionSegment(start=0, end=4, text="The launch was delayed", confidence=1)
        prompt = service._build_prompt([segment], [], [], "Chinese", fit_to_duration=True)
        self.assertIn("First be accurate", prompt)
        self.assertIn("concise and clear", prompt)
        self.assertIn("negation", prompt)
        self.assertIn("merge and redivide sentences inside a passage", prompt)
        self.assertNotIn("own source row", prompt)

    async def test_approved_compression_preserves_unselected_lines_and_numbers(self):
        service = TranslationService()
        source = TranscriptionResult(video_source="v.mp4", language="English", segments=[
            TranscriptionSegment(start=0, end=2, text="It cost 42 dollars and was not late", confidence=1),
            TranscriptionSegment(start=2, end=4, text="The next event began", confidence=1),
        ])
        translated = TranscriptionResult(video_source="v.mp4", language="Chinese", segments=[
            TranscriptionSegment(start=0, end=2, text="这件事花了42美元，而且没有迟到", confidence=1),
            TranscriptionSegment(start=2, end=4, text="下一场活动开始了", confidence=1),
        ])
        with patch.object(service, "translate_batch", new_callable=AsyncMock,
                          return_value=["花了42美元，没迟到"]) as batch:
            compressed, changed = await service.compress_for_dubbing(
                source, translated, [0], "Chinese", "task"
            )
        self.assertEqual(changed, [0])
        self.assertEqual(compressed.segments[0].text, "花了42美元，没迟到")
        self.assertEqual(compressed.segments[1].text, translated.segments[1].text)
        self.assertEqual(compressed.segments[0].start, translated.segments[0].start)
        self.assertEqual(batch.call_args.kwargs["existing_translations"], [translated.segments[0].text])
        self.assertFalse(service._safe_shorter_translation("共42人未到", "人没到"))
        self.assertFalse(service._safe_shorter_translation("如果下雨，就取消活动", "下雨就取消"))
        self.assertTrue(service._safe_shorter_translation("如果天气真的下雨，就取消活动", "若下雨，就取消活动"))

    def test_final_fit_does_not_hide_large_mid_video_subtitle_lag(self):
        groups = [SimpleNamespace(start=index * 4.0, end=index * 4.0 + 4.0)
                  for index in range(12)]
        durations = [6.0] * len(groups)
        # The old policy accepted 1.0x because the entire track fits in 100s.
        self.assertLess(
            DubbingService._natural_timeline_end(groups, durations, 1.0), 100.0
        )
        _, old_start_lag, _ = DubbingService._natural_timeline_plan(
            groups, durations, 1.0
        )
        self.assertGreater(old_start_lag, 20.0)
        self.assertFalse(DubbingService._natural_timeline_fits(
            groups, durations, 1.0, 0.32, 100.0, 0.0
        ))
        positions, start_lag, end_lag = DubbingService._natural_timeline_plan(
            groups, durations, NATURAL_MAX_UNIFORM_TEMPO, 0.32, 0.6
        )
        self.assertLessEqual(start_lag, NATURAL_MAX_SYNC_LAG_SECONDS)
        self.assertLessEqual(end_lag, NATURAL_MAX_SYNC_LAG_SECONDS)
        self.assertLess(positions[-1][1], 100.0)

    def test_last_utterance_cannot_be_pulled_far_ahead_of_its_subtitle(self):
        groups = [SimpleNamespace(start=0.0, end=4.0),
                  SimpleNamespace(start=10.0, end=12.0)]
        positions, _, _ = DubbingService._natural_timeline_plan(
            groups, [2.0, 4.0], 1.0, 0.32, 0.6
        )
        self.assertGreaterEqual(positions[-1][0], 9.4)

    def test_timeline_build_increases_speed_when_only_middle_drifts(self):
        service = DubbingService.__new__(DubbingService)
        service.ffmpeg_path = "ffmpeg"
        groups = [SimpleNamespace(start=index * 4.0, end=index * 4.0 + 4.0)
                  for index in range(12)]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw_paths = [root / f"raw_{index}.wav" for index in range(12)]
            for path in raw_paths:
                path.write_bytes(b"test")
            with patch.object(service, "_trim_outer_silence", side_effect=RuntimeError("skip")), \
                 patch.object(service, "_probe_duration", return_value=6.0), \
                 patch.object(service, "_normalize_natural_audio") as normalize, \
                 patch.object(service, "_write_silence"), \
                 patch.object(service, "_run_ffmpeg"), \
                 patch("app.services.dubbing_service.history_manager.update_task") as update:
                service._build_timeline(
                    groups, raw_paths, 100.0, root, provider="qwen", task_id="sync-test"
                )
        timing = update.call_args_list[-1].args[1]["dubbing_timing"]
        self.assertEqual(len({call.args[2] for call in normalize.call_args_list}), 1)
        self.assertGreater(timing["applied_tempo"], 1.0)
        self.assertLessEqual(timing["max_start_lag_seconds"], NATURAL_MAX_SYNC_LAG_SECONDS)
        self.assertLessEqual(timing["max_end_lag_seconds"], NATURAL_MAX_SYNC_LAG_SECONDS)

    def test_dense_qwen_utterances_need_more_than_old_tempo_cap(self):
        groups = [SimpleNamespace(start=index * 5.0, end=index * 5.0 + 5.0)
                  for index in range(96)]
        durations = [6.4] * len(groups)
        old_end = DubbingService._natural_timeline_end(
            groups, durations, 1.18, NATURAL_MIN_SENTENCE_GAP_SECONDS,
            481.141, NATURAL_MAX_UTTERANCE_LEAD_SECONDS,
        )
        required = DubbingService._required_natural_tempo(
            groups, durations, 481.141,
            NATURAL_MIN_SENTENCE_GAP_SECONDS, NATURAL_MAX_UTTERANCE_LEAD_SECONDS,
        )
        new_end = DubbingService._natural_timeline_end(
            groups, durations, NATURAL_MAX_UNIFORM_TEMPO,
            NATURAL_MIN_SENTENCE_GAP_SECONDS, 481.141,
            NATURAL_MAX_UTTERANCE_LEAD_SECONDS,
        )
        self.assertGreater(old_end, 481.141)
        self.assertGreater(required, 1.18)
        self.assertLess(required, NATURAL_MAX_UNIFORM_TEMPO)
        self.assertLessEqual(new_end, 481.141)

    def test_overflow_records_measured_speech_and_required_tempo(self):
        service = DubbingService.__new__(DubbingService)
        groups = [SimpleNamespace(start=index * 4.0, end=index * 4.0 + 4.0,
                                  segment_indices=(index,))
                  for index in range(3)]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw_paths = [root / f"raw_{index}.wav" for index in range(3)]
            for path in raw_paths:
                path.write_bytes(b"test")
            with patch.object(service, "_trim_outer_silence", side_effect=RuntimeError("skip")), \
                 patch.object(service, "_probe_duration", return_value=8.0), \
                 patch("app.services.dubbing_service.history_manager.update_task") as update:
                with self.assertRaisesRegex(DubbingCompressionRequired, "语音原长 24.0 秒") as raised:
                    service._build_timeline(groups, raw_paths, 12.0, root,
                                            provider="qwen", task_id="test-task")
        self.assertTrue(raised.exception.segment_indices)
        timing = update.call_args_list[0].args[1]["dubbing_timing"]
        self.assertEqual(timing["utterance_count"], 3)
        self.assertEqual(timing["raw_speech_seconds"], 24.0)
        self.assertEqual(timing["video_seconds"], 12.0)
        self.assertGreater(timing["required_tempo"], NATURAL_MAX_UNIFORM_TEMPO)
