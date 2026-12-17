"""Conservative ASR cleanup shared by transcription and legacy Dub input."""
import logging
import math
import re
import wave


def _tokens(text):
    # Preserve numbers, negation and punctuation inside the sentence.
    return text.casefold().strip().rstrip(".!?。！？").split()


def fragmented_echoes(rows):
    """Return redundant fragment indices, keeping the intact sentence."""
    skip = set()
    for i, whole in enumerate(rows):
        if i in skip or whole.get("source_text_edited"):
            continue
        tokens = _tokens(whole["text"])
        if len(tokens) < 6:
            continue
        start, end = whole["start"], whole["end"]
        if not (math.isfinite(start) and math.isfinite(end) and end - start >= 1):
            continue
        # Either the sentence or its first fragment can start first.
        for first in (i, i - 1):
            if first < 0:
                continue
            parts = []
            for j in range(first, min(first + 5, len(rows))):
                if j == i:
                    continue
                row = rows[j]
                if (j in skip or row.get("source_text_edited") or not row["text"].strip()
                        or not start - .35 <= row["start"] < row["end"] <= end + .35):
                    break
                if parts and not -.1 <= row["start"] - rows[parts[-1]]["end"] <= .4:
                    break
                parts.append(j)
                if len(parts) < 2:
                    continue
                overlap = min(end, row["end"]) - max(start, rows[parts[0]]["start"])
                if overlap >= .8 * (end - start) and _tokens(
                    " ".join(rows[k]["text"] for k in parts)
                ) == tokens:
                    skip.update(parts)
                    break
    return skip


def _silent_rows(rows, audio):
    """Only suppress spans surrounded by digital silence in extracted PCM."""
    try:
        with wave.open(str(audio), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 16000):
                return
            for i, row in enumerate(rows):
                if row.source_text_edited or row.end - row.start < 1:
                    continue
                begin = int((row.start - .5) * 16000)
                stop = math.ceil((row.end + .5) * 16000)
                if begin < 0 or stop > wav.getnframes():
                    continue
                wav.setpos(begin)
                while begin < stop:
                    size = min(16000, stop - begin)
                    if wav.readframes(size) != bytes(size * 2):
                        break
                    begin += size
                else:
                    yield i
    except (OSError, EOFError, wave.Error):
        return


def clean_asr_rows(rows, audio):
    echoes = fragmented_echoes([row.model_dump() for row in rows])
    silent = set(_silent_rows(rows, audio))
    if echoes or silent:
        logging.info("ASR cleanup: %d duplicate fragments, %d silent rows", len(echoes), len(silent))
    return [row for i, row in enumerate(rows) if i not in echoes and i not in silent]
