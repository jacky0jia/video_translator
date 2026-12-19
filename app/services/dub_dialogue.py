"""Semantic boundaries and bounded, measured timing for spoken documents only."""
from dataclasses import dataclass
import wave
import json
import subprocess
from pathlib import Path
import re


def boundary_gap(text):
    value = text.rstrip().rstrip('"”’）)]】')
    if value.endswith(('。', '！', '？', '.', '!', '?', '…')):
        return .32
    if value.endswith(('，', '；', '：', ',', ';', ':', '、')):
        return .22
    return .05


def reflow(row, source):
    """Split only on natural breaks. Keep the complete source link for each part."""
    text = row['text'].strip()
    limit = 38 if re.search(r'[\u3040-\u9fff]', text) else 100
    parts = []
    while len(text) > limit:
        cuts = [m.end() for m in re.finditer(r'[。！？!?；;，：]|[.,:](?=\s)', text)
                if limit // 4 <= m.end() <= len(text) - limit // 5]
        if not cuts:
            break
        cut = min(cuts, key=lambda i: abs(i - min(limit, len(text) / 2))
                  - (limit / 3 if boundary_gap(text[:i]) == .32 else 0))
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    parts.append(text)
    references = [source['text']] * len(parts)
    if source['text'].strip() == row['text'].strip():
        references = parts
    elif len(parts) > 1:
        sentences = re.split(r'(?<=[。！？])\s*|(?<=[.!?])\s+', source['text'].strip())
        if len(sentences) == len(parts) and all(sentences) and all(boundary_gap(x) == .32 for x in parts[:-1]):
            references = sentences
    weights = [len(part) for part in parts]
    duration = row['end'] - row['start']
    start = row['start']
    result = []
    for i, part in enumerate(parts):
        end = (row['end'] if i == len(parts)-1 else
               row['start'] + duration * sum(weights[:i+1]) / sum(weights))
        result.append(dict(row, text=part, start=start, end=end,
                           source_indices=source['source_indices'], source_text=references[i]))
        start = end
    return result


@dataclass
class Plan:
    positions: list
    rates: list
    base: float


RECOVERY_LAG_LIMIT = 2.5
RECOVERY_GROUPS = 3


def plan_dialogue(rows, durations, total, cap, delta=.1, *, recover=False):
    """Find the lowest common pace that needs only a minority of local boosts."""
    n = len(rows)
    if not n or cap < 1 or any(d <= 0 for d in durations):
        return None
    if n < 5:
        delta = 0.
    # A cut inside overlapping ASR rows cannot serve as a hard speech boundary.
    anchored = [True] + [(getattr(rows[i], 'anchor', False) and rows[i-1].end <= rows[i].start)
                         or rows[i].start - rows[i-1].end >= 1.5 for i in range(1, n)]
    gaps = [boundary_gap(getattr(r, "text", ".")) for r in rows]
    # Only after ordinary pacing fails, allow a short queue in continuous
    # dialogue. Keep phrase boundaries distinct from shortened sentence gaps.
    phrase = [gap < .32 for gap in gaps]
    if recover:
        gaps = [min(.20, gap) for gap in gaps]
    # Reserve genuine breaks, including the end of a chapter. Do not fill music
    # or a demonstration with narration merely because there is time available.
    ends = [total] * n
    for i in range(n-1):
        if anchored[i+1]:
            ends[i] = min(total, rows[i].end + .35, rows[i+1].start - gaps[i])
    if total - rows[-1].end >= 1.5:
        ends[-1] = min(total, rows[-1].end + .35)

    def attempt(base):
        peak = min(cap, base + delta)
        latest = [0.] * n
        for i in reversed(range(n)):
            deadline = ends[i] if i == n-1 else min(ends[i], latest[i+1] - gaps[i])
            lag = RECOVERY_LAG_LIMIT if recover and not anchored[i] else 1.5
            latest[i] = min(rows[i].start + lag, deadline - durations[i] / peak)
            earliest = max(0., rows[i].start - (0 if anchored[i] else 1.5))
            if latest[i] < earliest - 1e-7:
                return None
        positions, rates = [], []
        for i, row in enumerate(rows):
            cursor = positions[-1][1] + gaps[i-1] if i else 0.
            target = min(row.start, latest[i])
            if i and not anchored[i] and phrase[i-1]:
                # Put unavoidable slack before the phrase rather than inside it.
                allowance = 2. if gaps[i-1] == .05 else 1.5
                target = min(target, max(row.start - allowance, cursor))
                extra = target - cursor
                if extra > 0 and not anchored[i-1] and gaps[i-2] >= gaps[i-1]:
                    a, b = positions[-1]
                    shift = max(0., min(extra, rows[i-1].start + 1.5 - a))
                    positions[-1] = (a + shift, b + shift)
            start = max(cursor, target)
            deadline = ends[i] if i == n-1 else min(ends[i], latest[i+1] - gaps[i])
            if deadline <= start:
                return None
            rate = max(base, durations[i] / (deadline - start))
            if rate > peak + 1e-6:
                return None
            rates.append(min(peak, rate))
            positions.append((start, start + durations[i] / rates[-1]))
        if recover:
            # A delayed start must be paid back within this short run. A
            # chapter boundary or trailing silence cannot absorb the debt.
            queued = 0
            for i, (start, end) in enumerate(positions):
                if start > rows[i].start + 1.5 + 1e-6:
                    queued += 1
                    if queued > RECOVERY_GROUPS or anchored[i] or getattr(rows[i], 'anchor', False):
                        return None
                else:
                    queued = 0
                if queued and (i == n - 1 or anchored[i+1]):
                    if end > rows[i].end + 1e-6:
                        return None
                    queued = 0
        return Plan(positions, rates, base)

    # The effective window excludes reserved silences. Backward deadlines
    # account for local density even when the track as a whole would fit.
    window = total - rows[0].start - sum(gaps[:-1]) - (total - ends[-1])
    window -= sum(max(0., rows[i+1].start - ends[i] - gaps[i]) for i in range(n-1))
    if window <= 0:
        return None
    low = max(1., sum(durations) / window - delta)
    high = cap
    best = attempt(high)
    if best is None:
        return None
    for _ in range(18):
        mid = (low + high) / 2
        plan = attempt(mid)
        if plan and sum(rate > mid + .001 for rate in plan.rates) <= n // 5:
            high, best = mid, plan
        else:
            low = mid
    return (attempt(1.) or best) if high < 1.00001 else best


def media_anchors(video, ffmpeg, *, chapters_only=False):
    """Best-effort chapter and strong visual cuts, bounded even for long videos."""
    cuts = set()
    if not ffmpeg or not Path(ffmpeg).is_file() or not video or not Path(video).is_file():
        return cuts
    probe = Path(ffmpeg).with_name('ffprobe' + Path(ffmpeg).suffix)
    options = dict(capture_output=True, text=True, errors='replace', timeout=12,
                   check=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        result = subprocess.run([str(probe), '-v', 'error', '-show_entries',
                                 'chapter=start_time', '-of', 'json', str(video)], **options)
        cuts.update(float(c['start_time']) for c in json.loads(result.stdout).get('chapters', []))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    if chapters_only:
        return cuts
    try:
        # Compare small keyframes only; isolated animation changes are weak signals.
        result = subprocess.run([str(ffmpeg), '-nostdin', '-v', 'error', '-skip_frame', 'nokey',
                                 '-i', str(video), '-an', '-sn', '-dn', '-vf',
                                 "scale=128:72,select='gt(scene,0.50)',metadata=print:file=-",
                                 '-f', 'null', '-'], **options)
        cuts.update(float(t) for t in re.findall(r'pts_time:([\d.]+)', result.stdout))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return cuts


def redistribute_wait(audio, available):
    """Move bounded slack to existing breath pauses in a temporary fitted WAV."""
    if available < .45:
        return 0.
    import numpy as np

    with wave.open(str(audio), 'rb') as stream:
        if stream.getnchannels() != 1 or stream.getsampwidth() != 2:
            return 0.
        params = stream.getparams()
        samples = np.frombuffer(stream.readframes(stream.getnframes()), dtype='<i2')
    rate = params.framerate
    step = max(1, rate // 100)
    chunks = samples[:len(samples)//step*step].reshape(-1, step)
    # Look for sustained quiet, never a consonant or just the head/tail padding.
    quiet = np.mean(chunks.astype(float)**2, axis=1) < 275**2
    points = []
    for left, right in np.flatnonzero(np.diff(np.r_[False, quiet, False])).reshape(-1, 2):
        if left < 30 or right > len(quiet)-30 or right-left < 20:
            continue
        capacity = min(.40, .78 - (right-left)*step/rate)
        if capacity <= 0:
            continue
        center = (left+right)*step//2
        point = center-step + int(np.argmin(np.abs(samples[center-step:center+step].astype(int))))
        if abs(int(samples[point])) <= 32:
            points.append((point, capacity))
    if not points:
        return 0.
    scale = min(1., min(1.5, available) / sum(size for _, size in points))
    previous = added = 0
    with wave.open(str(audio), 'wb') as stream:
        stream.setparams(params)
        for point, capacity in points:
            frames = min(round(rate * capacity * scale), int(rate * min(1.5, available)) - added)
            stream.writeframesraw(samples[previous:point].tobytes())
            stream.writeframesraw(bytes(2*frames))
            previous = point
            added += frames
        stream.writeframesraw(samples[previous:].tobytes())
    return added / rate
