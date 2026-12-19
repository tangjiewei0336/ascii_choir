"""Flag likely gaps and stable pitch discrepancies in a dry, monophonic take.

Use several small windows inside a sung note. Reject noisy consonants and note
transitions rather than trying to pitch-correct them or infer emotion from F0.
"""
from dataclasses import dataclass

import numpy as np
from scipy import fft

from src.core.scheduler import bar_intervals, schedule_segments
from src.voice import synthv
from src.voice.lyrics_synth import VocalPlan


@dataclass(frozen=True)
class Check:
    start: float
    word: str
    cents: float | None  # None denotes a silent note.


@dataclass(frozen=True)
class VoiceStats:
    total: int
    voiced: int
    median_abs_cents: float | None
    flagged: tuple[Check, ...]


def _pitch(frames, rate):
    """First prominent local maximum of overlap-normalized autocorrelation."""
    x = frames - frames.mean(axis=1, keepdims=True)
    n = x.shape[1]
    first = max(2, int(rate / 1150))
    last = min(n//2, round(rate / 60))
    size = fft.next_fast_len(n + last + 2)
    corr = fft.irfft(abs(fft.rfft(x, size))**2, size)[:, :last+2]
    energy = np.pad(np.cumsum(x*x, axis=1, dtype="d"), ((0, 0), (1, 0)))
    product = energy[:, n:n-last-2:-1] * (energy[:, -1:] - energy[:, :last+2])
    corr /= np.sqrt(np.maximum(product, 1.e-20))
    peaks = (corr[:, 1:-1] > corr[:, :-2]) & (corr[:, 1:-1] >= corr[:, 2:])
    peaks[:, :first-1] = False
    # Compare interpolated heights: a multiple of the true period can land
    # closer to an integer sample and otherwise beat the fundamental.
    a, b, c = corr[:, :-2], corr[:, 1:-1], corr[:, 2:]
    delta = np.clip(.5*(c-a) / np.maximum(1.e-8, 2*b-a-c), -.5, .5)
    values = np.where(peaks, b + (c-a) * delta * .25, 0)
    threshold = np.maximum(.66, .991 * values.max(axis=1, keepdims=True))
    keep = values >= threshold
    index = np.argmax(keep, axis=1)+1
    rows = np.arange(len(index))
    fraction = delta[rows, index-1]
    return np.where(keep.any(axis=1), rate / (index+fraction), np.nan)


def check_take(audio, rate, notes, cancelled=None):
    """Measure note centres, never mutate audio or report unvoiced frames as off-key."""
    notes = [n for n in notes if n[2] is not None and n[4] > 0 and n[1] > 0]
    if not notes:
        return VoiceStats(0, 0, None, ())
    audio = np.asarray(audio, dtype='f')
    if rate < 4000 or audio.ndim != 1 or not np.isfinite(audio).all():
        raise ValueError("分轨检查需要有效的单声道人声。")
    size = round(rate * .028)
    positions = np.arange(-size, size)
    levels, pitches = [], []
    for i in range(0, len(notes), 40):
        if cancelled and cancelled():
            raise InterruptedError
        batch = notes[i:i+40]
        onset, duration = np.array([(n[0], n[1]) for n in batch]).T
        times = onset[:, None] + duration[:, None] * np.array([.30, .42, .54, .66, .78])
        indices = np.rint(times.ravel()*rate).astype(np.intp)[:, None] + positions
        frames = np.zeros(indices.shape, dtype='f')
        valid = (indices >= 0) & (indices < len(audio))
        frames[valid] = audio[indices[valid]]
        levels.extend(np.mean(frames**2, axis=1).reshape(-1, 5).max(axis=1))
        pitches.extend(_pitch(frames, rate).reshape(-1, 5))
    floor = max(1.e-10, float(np.median(levels)) * 10**(-46/10))
    reliable, flags = [], []
    for (start, dur, midi, word, _gain), level, freq in zip(notes, levels, pitches):
        if dur < .11 or word.strip() in ("っ", "ッ", "cl", "br", "sil") or not 36 <= midi <= 95:
            continue
        if level < floor:
            flags.append(Check(start, word, None))
            continue
        freq = freq[np.isfinite(freq)]
        if len(freq) < 3:
            continue
        cents = 1200 * np.log2(freq/440) - 100 * (midi - 69)
        center = float(np.median(cents))
        if np.median(np.abs(cents-center)) > 48:
            continue
        reliable.append(abs(center))
        if abs(center) >= 120:
            flags.append(Check(start, word, center))
    return VoiceStats(len(notes), len(reliable), float(np.median(reliable)) if reliable else None, tuple(flags))


def check_part(score, part, cancelled=None):
    """Return (track, stats, flagged written bar numbers) on the music-only clock."""
    rate = 44100
    segments = schedule_segments(score)
    plan = VocalPlan(score, segments, rate)
    tracks = plan.synthv_tracks()
    if not any(t.part == part for t in tracks) or not synthv._stem_file(tracks).is_file():
        raise ValueError("请先为本曲导入对应的 Synthesizer V 分轨 WAV。")
    written = {}
    for si, group in enumerate(score.sections):
        for j in range(max(len(p.bars) for p in group)):
            written[si, j] = len(written) + 1
    spans = [(plan.offsets[i]/rate + start, written[seg.section_index, j])
             for i, seg in enumerate(segments) for j, (start, _) in enumerate(bar_intervals(score, seg))]
    starts = [s for s, _ in spans]
    result = []
    with np.load(synthv._stem_file(tracks), allow_pickle=False) as saved:
        for i, track in enumerate(tracks):
            if track.part != part:
                continue
            stats = check_take(saved[f"arr_{i}"], rate, track.notes, cancelled)
            bars = [spans[max(0, np.searchsorted(starts, flag.start + .5/rate, side="right") - 1)][1]
                    for flag in stats.flagged]
            result.append((track, stats, bars))
    return result
