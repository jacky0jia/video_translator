import unittest
import json
from unittest.mock import AsyncMock, patch

import httpx

from app.core.schemas import TranscriptionResult, TranscriptionSegment
from app.services.translation_service import TranslationService


class TranslationAlignmentTests(unittest.IsolatedAsyncioTestCase):
    def test_standalone_subtitle_prompt_also_requires_row_alignment(self):
        service = TranslationService()
        row = TranscriptionSegment(start=0, end=2, text="Sentence fragment...", confidence=1)
        prompt = service._build_prompt([row], [], [], "Chinese")
        self.assertIn("never pull their events", prompt)

    async def test_alignment_audit_sends_indexed_pairs_and_reads_valid_indices(self):
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={
                "choices": [{"message": {"content": '{"misaligned_indices": [1]}'}}],
            })

        transport = httpx.MockTransport(respond)
        service = TranslationService(
            http_client_factory=lambda **kwargs: httpx.AsyncClient(transport=transport, **kwargs)
        )
        segments = [
            TranscriptionSegment(start=225, end=228, text="Orbital insertion...", confidence=1),
            TranscriptionSegment(start=228, end=230, text="One more burn.", confidence=1),
        ]
        with patch("app.services.translation_service.settings.LLM_API_BASE_URL", "http://localhost:1234"), \
             patch("app.services.translation_service.settings.LLM_PROVIDER", "openai_compatible"):
            indices = await service._audit_batch_alignment(segments, ["轨道插入...", "再点火一次。"])
        self.assertEqual(indices, [1])
        self.assertIn("Orbital insertion", requests[0]["messages"][1]["content"])
        self.assertIn("1. SOURCE", requests[0]["messages"][1]["content"])
        self.assertEqual(requests[0]["temperature"], 0)

    async def test_misaligned_batch_rows_are_retranslated_before_dubbing(self):
        service = TranslationService()
        source = TranscriptionResult(video_source="video.mp4", language="English", segments=[
            TranscriptionSegment(start=225, end=228,
                                 text="with the Gullhaw grouping orbital insertion...", confidence=1),
            TranscriptionSegment(start=228, end=230,
                                 text="They had one more burn planned.", confidence=1),
            TranscriptionSegment(start=230, end=233,
                                 text="Importantly, they would only do that additional burn...", confidence=1),
        ])
        shifted = ["他们计划了最后一次点火。", "重要的是，只有在某些情况下...", "如果..."]
        corrected = ["通过轨道插入...", "他们还计划了一次点火。", "重要的是，他们只有在特定情况下才点火..."]
        with patch.object(service, "translate_batch", new_callable=AsyncMock,
                          side_effect=[shifted, *([item] for item in corrected)]) as translate, \
             patch.object(service, "_audit_batch_alignment", new_callable=AsyncMock,
                          side_effect=[[0, 1, 2], []]) as audit:
            result = await service.translate_full_result(source, "Chinese", batch_size=3,
                                                         fit_to_duration=True)
        self.assertEqual([segment.text for segment in result.segments], corrected)
        self.assertEqual(translate.await_count, 4)
        self.assertEqual(audit.await_count, 2)
        self.assertEqual(result.segments[0].start, source.segments[0].start)

    async def test_unresolved_alignment_is_preserved_for_review_and_does_not_stop(self):
        service = TranslationService()
        source = TranscriptionResult(video_source="video.mp4", language="English", segments=[
            TranscriptionSegment(start=0, end=2, text="One more burn was planned.", confidence=1),
        ])
        with patch.object(service, "translate_batch", new_callable=AsyncMock,
                          side_effect=[["下一句的内容"], ["仍然错位"]]), \
             patch.object(service, "_audit_batch_alignment", new_callable=AsyncMock,
                          side_effect=[[0], [0]]):
            result = await service.translate_full_result(source, "Chinese", batch_size=1,
                                                         fit_to_duration=True)
        self.assertEqual(result.segments[0].text, "仍然错位")
        self.assertEqual(result.alignment_review_rows, [1])

    async def test_alignment_audit_outage_keeps_valid_translation(self):
        service = TranslationService()
        source = TranscriptionResult(video_source="video.mp4", language="English", segments=[
            TranscriptionSegment(start=0, end=2, text="One more burn was planned.", confidence=1),
        ])
        with patch.object(service, "translate_batch", new_callable=AsyncMock,
                          return_value=["还计划了一次点火。"]), \
             patch.object(service, "_audit_batch_alignment", new_callable=AsyncMock,
                          side_effect=TimeoutError("audit timeout")):
            result = await service.translate_full_result(source, "Chinese", batch_size=1,
                                                         fit_to_duration=True)
        self.assertEqual(result.segments[0].text, "还计划了一次点火。")
        self.assertTrue(result.alignment_check_incomplete)

    async def test_subtitle_only_translation_is_audited_too(self):
        service = TranslationService()
        source = TranscriptionResult(video_source="video.mp4", language="English", segments=[
            TranscriptionSegment(start=0, end=2, text="One more burn was planned.", confidence=1),
        ])
        with patch.object(service, "translate_batch", new_callable=AsyncMock,
                          return_value=["还计划了一次点火。"]), \
             patch.object(service, "_audit_batch_alignment", new_callable=AsyncMock,
                          return_value=[]) as audit:
            result = await service.translate_full_result(source, "Chinese", batch_size=1)
        self.assertEqual(result.segments[0].text, "还计划了一次点火。")
        audit.assert_awaited_once()
