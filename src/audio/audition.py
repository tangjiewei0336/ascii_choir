"""Short, cancellable auditions of unsaved notation on the score's music clock."""
from dataclasses import dataclass, replace

import numpy as np

from src.audio.output import play_samples
from src.audio.player import Player
from src.core.parser import ParsedScore, SYNTHV_VOICES
from src.core.scheduler import bar_intervals, schedule_segments
from src.utils.i18n import _
from src.voice import synthv, synthv_live
from src.voice.lyrics_synth import VocalPlan, VoiceTrack, render_vocals


@dataclass
class Excerpt:
    audio: np.ndarray
    live: list[VoiceTrack]
    lead: float
    length: float
    start: float = 0.


@dataclass(frozen=True)
class MeasureAudition:
    score: ParsedScore
    address: tuple[int, int]
    part: int | None

    def play(self, player):
        play_measure(player, self.score, self.address, self.part, False, lambda _time: None)


def _window(score, segments, plan, address, neighbors):
    """Choose the first scheduled pass, including adjacent bars across tempo changes."""
    spans = []
    index = None
    for i, segment in enumerate(segments):
        for j, (a, b) in enumerate(bar_intervals(score, segment)):
            if index is None and address == (segment.section_index, j):
                index = len(spans)
            spans.append((plan.offsets[i] + round(a * plan.sample_rate),
                          plan.offsets[i] + round(b * plan.sample_rate)))
    if index is None:
        raise ValueError(_("当前小节不在播放范围内。"))
    a, b = spans[index]
    first = spans[index - 1][0] if neighbors and index else a
    last = spans[index + 1][1] if neighbors and index + 1 < len(spans) else b
    return first, last, a - first, b - a


def _clip(track, start, end, rate):
    """Rebase attacks, rests and sustained notes to an isolated audition."""
    notes = []
    for t, duration, key, word, gain in track.notes:
        left = max(start, round(t * rate))
        right = min(end, round((t + duration) * rate))
        if right > left:
            notes.append(((left - start) / rate, (right - left) / rate, key, word, gain))
    if any(note[2] is not None for note in notes):
        return track._replace(notes=notes, legato=False)
    return None


def render_measure(player: Player, score: ParsedScore, address: tuple[int, int],
                   part: int | None, neighbors=False) -> Excerpt:
    """Use the whole arrangement for the stem identity, synthesize only missing excerpts."""
    rate = player.sample_rate
    segments = schedule_segments(score)
    plan = VocalPlan(score, segments, rate)
    start, end, lead, length = _window(score, segments, plan, address, neighbors)
    if not score.mix.legacy:
        from src.audio.mixer import Ensemble
        ensemble = Ensemble(player, score, segments, part=part, plan=plan)
        window = (start, end)
        ensemble.prepare_voices(live=bool(ensemble.sv and synthv_live.connected()), window=window)
        mix = ensemble.render(window)
        return _finish_excerpt(mix, ensemble.live, lead, length, rate, start)
    mix = np.zeros(end - start, dtype=np.float32)
    tracks = plan.synthv_tracks()
    live = []

    def cancelled():
        return player._stop_requested

    def check():
        if cancelled():
            raise InterruptedError

    check()
    if any(part is None or tr.part == part for tr in tracks):
        # Stems omit narration and retain the pre-attack consonants and tied tails
        # from the original song. Gain-only changes do not invalidate a take.
        stem = synthv.stem_excerpt(tracks, part, start, end)
        if stem is not None:
            mix += stem
        else:
            selected = [excerpt for tr in tracks if part is None or tr.part == part
                        if (excerpt := _clip(tr, start, end, rate))]
            if selected and synthv_live.connected():
                live = selected
            elif selected:
                vocals = render_vocals(selected, rate, should_stop=cancelled)
                if vocals:
                    audio = vocals[0][:len(mix)]
                    mix[:len(audio)] += audio
    for i, segment in enumerate(segments):
        check()
        offset = plan.offsets[i]
        left, right = max(start, offset), min(end, plan.offsets[i + 1])
        if left >= right:
            continue
        out = mix[left - start:right - start]
        a, b = left - offset, right - offset
        group = plan.groups[i]
        voices = [clip for tr in group if tr.voice not in SYNTHV_VOICES
                  and (part is None or tr.part == part) if (clip := _clip(tr, a, b, rate))]
        if voices:
            result = render_vocals(voices, rate, should_stop=cancelled)
            if result:
                audio = result[0][:len(out)]
                out[:len(audio)] += audio
        check()
        singing = {tr.part for tr in group}
        notes = [n for n in segment.notes if n.part_index not in singing
                 and (part is None or n.part_index == part)
                 and n.start_time < b / rate and n.start_time + n.duration > a / rate]
        if notes:
            # Keep the actual attack of a long sustained instrument note.
            origin = min(a, int(min(n.start_time for n in notes) * rate))
            local = [replace(n, start_time=n.start_time - origin / rate,
                             duration=min(n.duration, b / rate - n.start_time)) for n in notes]
            audio = player._render_notes(local)[0][a - origin:b - origin]
            out[:len(audio)] += audio * (player.live_accompaniment_gain if tracks else 1.0)
    check()
    return _finish_excerpt(mix, live, lead, length, rate, start)


def _finish_excerpt(mix, live, lead, length, rate, start=0):
    if not live and not mix.any():
        raise ValueError(_("所选范围内没有可听的音符，请检查休止符、配词和音量。"))
    peak = np.max(np.abs(mix), initial=0.0)
    if peak > 1.0:
        mix *= 0.95 / peak
    n = min(round(rate * .004), len(mix) // 2)
    if n:
        ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
        if mix.ndim == 2:
            ramp = ramp[:, None]
        mix[:n] *= ramp
        mix[-n:] *= ramp[::-1]
    return Excerpt(mix, live, lead / rate, length / rate, start / rate)


def play_measure(player, score, address, part, neighbors, position):
    """Report time relative to the selected bar only, on the output clock."""
    clip = render_measure(player, score, address, part, neighbors)
    play_excerpt(player, clip, position)


def play_excerpt(player, clip, position=lambda _time: None):
    """Play exactly the samples used for metering, including live singers if needed."""
    if player._stop_requested:
        return

    def progress(current, total, phase, status=None):
        if phase == "playing":
            time = current - clip.lead
            position(time if 0 <= time < clip.length else None)

    if clip.live:
        player.set_progress_callback(progress)
        player._play_live(clip.audio, len(clip.audio) / player.sample_rate, clip.live)
    else:
        play_samples(clip.audio, player.sample_rate, lambda: player._stop_requested, progress)
