import wave

import pytest

from app.core.schemas import TranscriptionSegment
from app.services.asr_cleanup import clean_asr_rows, fragmented_echoes
from app.services.dubbing_manuscript import source_utterances


def example():
    return [
        dict(start=895.7, end=897.02, text="And the reviews were great."),
        dict(start=897., end=900.02, text="It didn't seem like there were any notable accidents or incidents."),
        dict(start=897.22, end=899.42, text="It didn't seem like there were any notable accidents"),
        dict(start=899.42, end=899.90, text="or incidents."),
        dict(start=902., end=905., text="Next sentence."),
    ]


def test_echo_in_new_and_legacy_input(tmp_path):
    rows = example()
    segments = [TranscriptionSegment(**row, confidence=-.2) for row in rows]
    assert clean_asr_rows(segments, tmp_path / "missing.wav") == segments[:2] + segments[4:]
    groups = source_utterances({"segments": rows}, passages=True)
    assert [group["source_indices"] for group in groups] == [[0, 1], [4]]
    assert rows == example()
    rows[1], rows[2] = rows[2], rows[1]
    assert fragmented_echoes(rows) == {1, 3}


@pytest.mark.parametrize("index,change", [
    (1, {"source_text_edited": True}), (3, {"source_text_edited": True}),
    (2, {"text": "It did seem like there were any notable accidents"}),
    (3, {"text": "or 2 incidents."}), (3, {"end": 902.}),
    (1, {"start": 893., "end": 896.}),
])
def test_keeps_edits_differences_and_real_repeats(index, change):
    rows = example()
    rows[index].update(change)
    assert not fragmented_echoes(rows)


def test_silence_requires_complete_pcm_and_guard_band(tmp_path):
    audio = tmp_path / "input.wav"
    def row(start, end, **options):
        return TranscriptionSegment(start=start, end=end, text="Hello", confidence=-.9, **options)
    rows = [row(1, 2), row(3, 4), row(5, 6), row(7, 7.2),
            row(8, 9, source_text_edited=True), row(10, 11)]
    with wave.open(str(audio), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        data = bytearray(32000 * 11)
        data[32000 * 3] = 1
        data[int(32000 * 6.3)] = 1
        out.writeframes(data)
    assert clean_asr_rows(rows, audio) == rows[1:]
