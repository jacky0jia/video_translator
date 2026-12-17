import unittest
from unittest.mock import AsyncMock, patch

from app.core.schemas import TranscriptionResult, TranscriptionSegment
from app.services.translation_service import TranslationService


class BatchRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_audit_retry_does_not_expose_neighbor_source_as_translation_input(self):
        source = TranscriptionResult(video_source='', language='en', segments=[
            TranscriptionSegment(start=i, end=i+1, text=text, confidence=1)
            for i, text in enumerate(['Use memory as cache.', 'Read less from disk.'])])
        service = TranslationService()
        with patch.object(service, 'translate_batch', new_callable=AsyncMock,
                          side_effect=[['wrong', 'disk'], ['cache']]) as translate, \
             patch.object(service, '_audit_batch_alignment', new_callable=AsyncMock,
                          side_effect=[[0], []]):
            result = await service.translate_full_result(source, batch_size=2)
        self.assertEqual([s.text for s in result.segments], ['cache', 'disk'])
        self.assertEqual(translate.await_args_list[1].args[1:3], ([], []))

    async def test_empty_tail_invalidates_entire_shifted_batch(self):
        source = TranscriptionResult(video_source='', language='en', segments=[
            TranscriptionSegment(start=i, end=i+1, text=text, confidence=1)
            for i, text in enumerate([
                "developer's test machine. Since then, the patch learned to read those pieces ahead of time on",
                'several threads, and then to treat your graphics memory and your system memory as one big cache',
                "so that far less has to come off the drive, and that's what turned a loss into the 1.9.",
            ])])
        service = TranslationService()
        expected = ['开发者的测试机。此后补丁学会提前读取这些片段',
                    '多个线程，然后把显存和系统内存作为一个大缓存',
                    '减少硬盘读取，将劣势变成1.9倍优势']
        with patch.object(service, 'translate_batch', new_callable=AsyncMock,
                          side_effect=[['大缓存', '减少硬盘读取', ''], *[[s] for s in expected]]) as translate, \
             patch.object(service, '_audit_batch_alignment', new_callable=AsyncMock, return_value=[]):
            result = await service.translate_full_result(source, batch_size=3)
        self.assertEqual([s.text for s in result.segments], expected)
        for call in translate.await_args_list[1:]:
            self.assertEqual(len(call.args[0]), 1)
            self.assertEqual(call.args[1:3], ([], []))
