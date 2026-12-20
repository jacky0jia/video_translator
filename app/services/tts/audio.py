"""Validation helpers for the normalized provider audio boundary."""

import audioop
import io
import wave

from app.services.tts.base import TTSSynthesisError, TTSSynthesisResult


def normalized_wav_result(audio: bytes, expected_sample_rate: int) -> TTSSynthesisResult:
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            channels = wav.getnchannels()
            sample_rate = wav.getframerate()
            sample_width = wav.getsampwidth()
            frames = wav.getnframes()
            frame_data = wav.readframes(frames)
    except (EOFError, wave.Error) as exc:
        raise TTSSynthesisError("TTS provider returned an invalid WAV file") from exc
    if channels != 1 or sample_width != 2:
        raise TTSSynthesisError("TTS provider must return mono PCM-16 WAV audio")
    if sample_rate != expected_sample_rate:
        try:
            frame_data, _ = audioop.ratecv(
                frame_data,
                sample_width,
                channels,
                sample_rate,
                expected_sample_rate,
                None,
            )
            output = io.BytesIO()
            with wave.open(output, "wb") as wav:
                wav.setnchannels(channels)
                wav.setsampwidth(sample_width)
                wav.setframerate(expected_sample_rate)
                wav.writeframes(frame_data)
            audio = output.getvalue()
            sample_rate = expected_sample_rate
            frames = len(frame_data) // (sample_width * channels)
        except (audioop.error, wave.Error) as exc:
            raise TTSSynthesisError(
                f"TTS provider audio could not be resampled to {expected_sample_rate} Hz"
            ) from exc
    return TTSSynthesisResult(
        audio=audio,
        sample_rate=sample_rate,
        channels=channels,
        duration_seconds=frames / sample_rate if sample_rate else None,
    )


def has_runaway_pause(pcm: bytes, rate: int) -> bool:
    """Reject unusually long low-level noise between two voiced spans of one Qwen call."""
    if rate < 50 or len(pcm) < 2 * rate * 4:
        return False
    import numpy as np

    step = rate // 50
    samples = np.frombuffer(pcm, dtype='<i2')
    frames = samples[:len(samples) // step * step].reshape(-1, step)
    rms = np.sqrt(np.mean(frames.astype(float) ** 2, axis=1))
    # A relative gate protects quiet voices. The absolute ceiling is about -40 dBFS.
    voice = float(np.percentile(rms, 90))
    threshold = min(328., voice * .12)
    quiet = rms < threshold
    spans = np.flatnonzero(np.diff(np.r_[False, quiet, False])).reshape(-1, 2)
    minimum = max(4 * rate / step, len(rms) * .30)
    return any(right - left >= minimum
               and np.count_nonzero(rms[:left] >= voice * .5) >= 10
               and np.count_nonzero(rms[right:] >= voice * .5) >= 10
               for left, right in spans)


def has_runaway_edge(pcm: bytes, rate: int, text: str) -> bool:
    """Reject a long noise bed before/after Qwen speech, never crop quiet words."""
    if rate < 50 or not text:
        return False
    duration = len(pcm) / (2 * rate)
    # Count letters and digits rather than punctuation. Duration alone is
    # unreliable for names, numbers, acronyms and deliberately slow speech.
    units = sum(ch.isalnum() for ch in text)
    if duration < max(7., units * .65):
        return False

    import numpy as np

    step = rate // 50
    samples = np.frombuffer(pcm, dtype='<i2')
    frames = samples[:len(samples) // step * step].reshape(-1, step)
    rms = np.sqrt(np.mean(frames.astype(float) ** 2, axis=1))
    reference = float(np.percentile(rms, 98))
    if reference <= 0 or np.count_nonzero(rms >= reference * .5) * step < rate * .3:
        return False

    # Require at least four seconds and half the clip at one edge, roughly
    # 18 dB below the speaker and below -34 dBFS. Allow isolated noise spikes.
    gate = min(654., reference * .12)
    window = max(round(4 * rate / step), len(rms) // 2)
    return any(np.count_nonzero(edge < gate) >= .97 * window
               for edge in (rms[:window], rms[-window:]))
