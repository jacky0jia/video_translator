import io
import asyncio
import wave
from unittest.mock import AsyncMock

import pytest
from app.workers.llama_tts_worker import LlamaTTSWorkerClient, LlamaTTSGenerationLimit
from app.services.tts.speech_cache import SpeechCache


def wav(seconds):
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(24000)
        output.writeframes(b'\x01\x00' * round(seconds * 24000))
    return stream.getvalue()


def test_generation_limit_audio_is_rejected(tmp_path):
    path = tmp_path / 'speech.wav'
    path.write_bytes(wav(20.48))
    with pytest.raises(LlamaTTSGenerationLimit):
        LlamaTTSWorkerClient._read_valid_wav(path, '正常中文')


def test_qwen_cache_rejects_existing_limit_audio(tmp_path):
    cache = SpeechCache(tmp_path, {'sample_rate': 24000, 'provider': 'qwen'}, speed=1, language='zh')
    cache.put('text', 'voice', wav(20.48))
    assert cache.get('text', 'voice') is None


def test_limit_retries_two_shorter_parts_once():
    worker = LlamaTTSWorkerClient()
    worker._attempt = AsyncMock(side_effect=[LlamaTTSGenerationLimit('limit'), wav(1), wav(2)])
    audio = asyncio.run(worker._attempt_with_recovery('可以开启。此外还有补丁。', 'zh', object(), None, None))
    with wave.open(io.BytesIO(audio)) as result:
        assert result.getnframes() / result.getframerate() == 3
    assert worker._attempt.await_count == 3


def test_recovery_is_bounded():
    worker = LlamaTTSWorkerClient()
    worker._attempt = AsyncMock(side_effect=LlamaTTSGenerationLimit('limit'))
    with pytest.raises(LlamaTTSGenerationLimit):
        asyncio.run(worker._attempt_with_recovery('可以开启。此外还有补丁。', 'zh', object(), None, None))
    assert worker._attempt.await_count == 2


def test_long_limit_retries_only_failed_half_without_splitting_decimal():
    worker = LlamaTTSWorkerClient()
    left = '前半句已经完成了。'
    middle = '实验结果是8.5公里，'
    end = '这里是最后一段。'
    limit = LlamaTTSGenerationLimit('limit')
    worker._attempt = AsyncMock(side_effect=[limit, wav(1), limit, wav(2), wav(3)])
    audio = asyncio.run(worker._attempt_with_recovery(left + middle + end, 'zh', object(), None, None))
    assert [call.args[0] for call in worker._attempt.await_args_list] == [
        left + middle + end, left, middle + end, middle, end]
    with wave.open(io.BytesIO(audio)) as result:
        assert result.getnframes() == 6 * 24000


def test_long_limit_stops_after_two_splits():
    worker = LlamaTTSWorkerClient()
    worker._attempt = AsyncMock(side_effect=LlamaTTSGenerationLimit('limit'))
    with pytest.raises(LlamaTTSGenerationLimit):
        asyncio.run(worker._attempt_with_recovery('连续的长句' * 24, 'zh', object(), None, None))
    assert worker._attempt.await_count == 3


def test_long_chinese_is_split_before_synthesis_at_sentence_not_decimal():
    worker = LlamaTTSWorkerClient()
    left = '从 80% 上升到 95.5%。漂移从未朝反方向走，因为它衡量的是每一个 token 而非几百个最终答案。'
    right = '但即使是 Unslot 的 8 位文件，在此时也只有 95.5% 的概率选择相同的下一个 token。'
    worker._attempt = AsyncMock(side_effect=[wav(9), wav(11)])
    voice = object()
    audio = asyncio.run(worker._attempt_with_recovery(left + right, 'zh', voice, None, None))
    assert [call.args[:3] for call in worker._attempt.await_args_list] == [(left, 'zh', voice), (right, 'zh', voice)]
    with wave.open(io.BytesIO(audio)) as result:
        assert result.getnframes() == 20 * 24000


@pytest.mark.parametrize('text, language', [
    ('短句。后面还有一小句。', 'zh'),
    ('无标点' * 35, 'zh'),
    ('测试' * 24 + '95.5%' + '测试' * 24, 'zh'),
    ('This is an English sentence. ' * 5, 'en'),
])
def test_no_pre_split_without_suitable_chinese_boundary(text, language):
    worker = LlamaTTSWorkerClient()
    worker._attempt = AsyncMock(return_value=wav(1))
    asyncio.run(worker._attempt_with_recovery(text, language, object(), None, None))
    assert worker._attempt.await_count == 1


def interrupted_speech(rate=24000, pause=10, noise=190):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as out:
        out.setparams((1, 2, rate, 0, 'NONE', 'NONE'))
        speech = (3200).to_bytes(2,'little') * (rate*3)
        out.writeframes(speech + noise.to_bytes(2,'little') * (rate*pause) + speech)
    return buf.getvalue()


def test_long_quiet_interior_rejected_before_pacing(tmp_path):
    path = tmp_path/'abnormal.wav'
    path.write_bytes(interrupted_speech())
    with pytest.raises(RuntimeError, match='internal pause'):
        LlamaTTSWorkerClient._read_valid_wav(path, 'First sentence. Next sentence.')
    for audio in (interrupted_speech(pause=1), interrupted_speech(noise=2700)):
        path.write_bytes(audio)
        assert LlamaTTSWorkerClient._read_valid_wav(path, 'Normal speech.') == audio


def test_resampled_cache_ignores_quiet_interior_only_for_qwen(tmp_path):
    for provider in ('qwen', 'edge'):
        cache = SpeechCache(tmp_path, {'provider':provider, 'sample_rate':22050}, speed=1., language='Chinese')
        audio = interrupted_speech(22050)
        cache.put('row', 'voice', audio)
        assert cache._valid_audio(audio) == (provider == 'edge')
        assert cache.get('row', 'voice') == (None if provider == 'qwen' else audio)


def test_internal_pause_retries_both_clauses_in_order(tmp_path):
    path = tmp_path / "bad.wav"
    path.write_bytes(interrupted_speech())
    worker = LlamaTTSWorkerClient()
    with pytest.raises(RuntimeError, match='internal pause') as problem:
        worker._read_valid_wav(path, "第一句话。而且还有")
    worker._attempt = AsyncMock(side_effect=[problem.value, wav(3), wav(2)])
    asyncio.run(worker._attempt_with_recovery("第一句话。而且还有", "zh", object(), None, None))
    assert [attempt.args[0] for attempt in worker._attempt.await_args_list[1:]] == ["第一句话。", "而且还有"]


def edge_audio(rate, *, trailing=False, noise=160, voice=4200):
    signal = voice.to_bytes(2, 'little') * (rate * 3)
    bed = noise.to_bytes(2, 'little') * (rate * 14)
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as out:
        out.setparams((1, 2, rate, 0, 'NONE', 'NONE'))
        out.writeframes(signal + bed if trailing else bed + signal)
    return buf.getvalue()


@pytest.mark.parametrize('trailing', [False, True])
def test_qwen_revalidates_existing_noisy_edges_without_evicting_other_rows(tmp_path, trailing):
    from unittest.mock import patch
    cache = SpeechCache(tmp_path, {'sample_rate': 22050, 'provider': 'qwen'}, speed=1., language='zh')
    text = '测试城位于大陆的西海岸。'
    bad = edge_audio(22050, trailing=trailing)
    good = edge_audio(22050, voice=220, noise=140)
    with patch('app.services.tts.speech_cache.has_runaway_edge', return_value=False):
        cache.put(text, 'v', bad)
        assert cache.get(text, 'v') == bad
    cache.put('other', 'v', good)
    assert cache.get(text, 'v') is None
    assert cache.get('other', 'v') == good
    cache.put(text, 'v', good)
    cache.put(text, 'v', bad)
    assert cache.get(text, 'v') == good
    assert cache._valid_audio(bad, '长篇内容' * 10)
    assert SpeechCache(tmp_path, {'sample_rate': 22050, 'provider': 'edge'},
                       speed=1., language='zh')._valid_audio(bad, text)


def test_noise_retry_honors_cancellation():
    from app.services.tts.base import TTSCancelled
    from app.workers.llama_tts_worker import LlamaTTSEdgeNoise
    worker = LlamaTTSWorkerClient()
    worker._attempt = AsyncMock(side_effect=LlamaTTSEdgeNoise('noise'))
    with pytest.raises(TTSCancelled):
        asyncio.run(worker._attempt_with_recovery('短句', 'zh', object(), lambda: True, None))
    assert worker._attempt.await_count == 1
