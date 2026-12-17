"""Conservative word-to-row timing for dubbed subtitles."""
import hashlib
import logging
import math
from pathlib import Path
import unicodedata

logger = logging.getLogger(__name__)


def _normalize(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def align_group(rows, words):
    expected = [_normalize(row) for row in rows]
    if not all(expected):
        return None
    result = []
    row = 0
    prefix = ""
    previous = 0.0
    for text, start, end in words:
        token = _normalize(text)
        if not token:
            continue
        if row >= len(expected) or not (math.isfinite(start) and math.isfinite(end)
                                       and previous <= start < end):
            return None
        if not prefix:
            row_start = start
        prefix += token
        if not expected[row].startswith(prefix):
            return None
        if prefix == expected[row]:
            # The local aligner returns NumPy scalars. Normalize at this
            # internal boundary before strict document validation/JSON output.
            result.append((float(row_start), float(end)))
            row += 1
            prefix = ""
        previous = end
    return result if row == len(expected) else None


def fingerprint(result):
    return hashlib.sha256(result.model_dump_json().encode("utf-8")).hexdigest()


def measure_groups(result, audio_groups, model_path, language, check_cancelled):
    if not audio_groups or not model_path or not (Path(model_path) / "model.bin").is_file():
        return []
    try:
        from faster_whisper import WhisperModel
        model = WhisperModel(str(model_path), device="cpu", compute_type="int8", local_files_only=True)
    except Exception:
        logger.warning("Cannot initialize dubbed subtitle alignment", exc_info=True)
        return []
    corrections = []
    for indices, audio, offset in audio_groups:
        check_cancelled()
        try:
            segments, _ = model.transcribe(str(audio), language=language, word_timestamps=True,
                                          beam_size=1, condition_on_previous_text=False)
            words = [(word.word, word.start, word.end)
                     for segment in segments for word in (segment.words or [])]
            times = align_group([result.segments[i].text for i in indices], words)
        except Exception:
            logger.debug("Could not align dubbed subtitle group %s", indices, exc_info=True)
            continue
        if times:
            corrections.append([[i, offset + start, offset + end]
                                for i, (start, end) in zip(indices, times)])
    return corrections


def corrected_result(result, correction, artifact):
    if not isinstance(correction, dict) or not artifact or correction.get("artifact") != artifact:
        return result
    if correction.get("translation") != fingerprint(result):
        return result
    rows = list(result.segments)
    aligned_indices = set()
    for group in correction.get("groups", []):
        first, last = group[0][0], group[-1][0]
        if not 0 <= first <= last < len(rows):
            continue
        if [item[0] for item in group] != list(range(first, last + 1)):
            continue
        lower = rows[first - 1].end if first else 0.0
        upper = rows[last + 1].start if last + 1 < len(rows) else math.inf
        valid = True
        for _, start, end in group:
            if not (math.isfinite(start) and math.isfinite(end) and lower <= start < end <= upper):
                valid = False
                break
            lower = end
        if valid:
            for index, start, end in group:
                rows[index] = rows[index].model_copy(update={"start": start, "end": end})
                aligned_indices.add(index)
    for index in aligned_indices:
        row = rows[index]
        limit = rows[index + 1].start if index + 1 < len(rows) else math.inf
        end = min(row.start + 1.0, limit)
        if end > row.end:
            rows[index] = row.model_copy(update={"end": end})
    return result.model_copy(update={"segments": rows})
