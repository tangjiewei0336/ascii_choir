"""Render an ensemble on one music clock. Speech is inserted after track DSP.

Work in bounded windows with history and look-ahead. A measure preview and the
corresponding passage of a multi-minute export share the same attack seeds,
vocal timing and processing. The device callback never synthesizes anything.
"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os

import numpy as np
from scipy import ndimage

from src.audio import dsp, guitar
from src.audio.performance import Attack, choke_times, instrument_bus
from src.core.mix import track_roles
from src.core.parser import SYNTHV_VOICES
from src.voice import synthv
from src.voice.expression import Expression, phrasing
from src.voice.lyrics_synth import VocalPlan, _apply_gain_envelope, render_vocals


@dataclass
class Take:
    part: int
    start: int
    audio: np.ndarray
    expression: Expression


def _points(curve, start, stop, rate):
    ts, values = zip(*curve)
    return np.interp(np.arange(start, stop), np.asarray(ts) * rate, values).astype('f')


def _voice(audio, take, start, rate):
    """Local expression works on imported audio too, without moving consonants."""
    curve = take.expression
    a = max(0, take.start - start)
    b = min(len(audio), take.start + len(take.audio) - start)
    if b <= a:
        return
    i = start + a - take.start
    v = take.audio[i:i + b-a]
    if curve.gain:
        level = _points(curve.gain, i, i+len(v), rate)
        colour = _points(curve.tension, i, i+len(v), rate)
        v = (v + (dsp.bell(v, rate, 3500, .75, 4.) - v) * (colour * 1.6)) * dsp.gain(level)
    audio[a:b] += v


def _live_gains(track, settings):
    """External live playback only accepts note gain. Never bake it into dry WAVs."""
    curve = phrasing(track.notes, settings)
    times, levels = zip(*curve.gain) if curve.gain else ([0], [0])
    notes = []
    for t, dur, key, text, volume in track.notes:
        db = settings.gain + np.interp(t + min(.09, .4*dur), times, levels)
        notes.append((t, dur, key, text, round(volume * dsp.gain(float(db)))))
    return track._replace(notes=notes)


def _clip(track, start, end, rate):
    notes = []
    for t, duration, midi, word, volume in track.notes:
        left = max(start, round(t * rate))
        right = min(end, round((t + duration) * rate))
        if right > left:
            notes.append(((left - start) / rate, (right - left) / rate, midi, word, volume))
    if any(note[2] is not None for note in notes):
        return track._replace(notes=notes, legato=False)
    return None


class Ensemble:
    """A single cancellable render. No audio, random state or controls shared across jobs."""

    def __init__(self, player, score, segments, *, part=None, plan=None, progress=None):
        self.player = player
        self.rate = player.sample_rate
        self.segments = segments
        self.plan = plan or VocalPlan(score, segments, self.rate)
        self.frames = self.plan.offsets[-1]
        self.mix = score.mix
        self.part = part
        self.classic = self.mix.preset == "classic"
        self.progress = progress or (lambda fraction, message: None)
        self.attacks = defaultdict(list)
        self.takes = defaultdict(list)
        self.roles = track_roles(score)
        self.active = set().union(*self.roles.values())
        self.settings = {}
        self.guitar_banks = {}
        self.sv = self.plan.synthv_tracks()
        self.live = []
        self.gain = player.live_accompaniment_gain if self.sv else 1.
        reverb = (score.section_settings or [score.settings])[-1].reverb
        self.wet = .72 + min(1.3, reverb * .0233)
        self.boundaries = {0, self.frames}
        for i, (seg, group) in enumerate(zip(segments, self.plan.groups)):
            if seg.tts_before:
                self.boundaries.add(self.plan.offsets[i])
            singing = {tr.part for tr in group}
            notes = [n for n in seg.notes if n.part_index not in singing and self.enabled(n.part_index)]
            if not notes:
                continue
            settings = score.section_settings[seg.section_index] if score.section_settings else score.settings
            for note in player._merge_continuation_notes(notes):
                if not note.midis:
                    continue
                at = self.plan.offsets[i] + round(note.start_time * self.rate)
                length = min(self.plan.offsets[i+1] - at, round(note.duration * self.rate))
                if length > 0:
                    beat = round(note.start_time * settings.bpm / 60, 5) % settings.beat_numerator
                    self.attacks[note.part_index, note.instrument].append(
                        Attack(at, length, note, beat, {} if note.instrument == "drums" else None))
        for (part, inst), events in self.attacks.items():
            events.sort(key=lambda hit: hit.frame)
            if inst == "drums":
                choke_times(events)
            elif inst in guitar.BANKS and self.config(part, inst).guitar == "shiny":
                guitar.plan_picks(events, self.rate)
        self.boundaries = sorted(self.boundaries)
        self.arrangement = self._arrangement()

    def enabled(self, part):
        return self.mix.audible(part, only=self.part, active=self.active)

    def config(self, part, inst):
        key = part, inst
        if key not in self.settings:
            available = True
            if inst in guitar.BANKS and self.mix.guitar_source(part) == "shiny":
                self.guitar_banks[key] = guitar.bank_for(inst)
                available = self.guitar_banks[key] is not None
            self.settings[key] = self.mix.resolve(part, inst, self.roles.get(inst, []),
                                                  guitar_available=available)
        return self.settings[key]

    def check(self):
        if self.player._stop_requested:
            raise InterruptedError

    def _arrangement(self):
        """Estimate band intensity from the kit and simultaneous sustained guitars."""
        if self.part is not None or len(self.attacks) < 3:
            return None
        activity = np.zeros(2 + round(self.frames * 100 / self.rate), 'f')
        for (_, inst), notes in self.attacks.items():
            for hit in notes:
                start = round(hit.frame * 100 / self.rate)
                duration = round(hit.frames * 100 / self.rate)
                if inst == "drums":
                    keys = hit.note.midis
                    if any(m in (49, 57, 52) for m in keys):
                        activity[start:start+80] += .85
                    if any(m in (38, 40, 46) for m in keys):
                        activity[start:start+43] += .65
                elif inst == "guitar_electric" and len(hit.note.midis) >= 3 and duration >= 80:
                    activity[start:start+duration] += .28
        singing = np.zeros_like(activity)
        register = np.zeros_like(activity)
        lead = next((p for p in self.roles.get("vocal", []) if self.enabled(p)), None)
        for offset, group in zip(self.plan.offsets, self.plan.groups):
            for track in group:
                if not self.enabled(track.part):
                    continue
                for t, length, key, _word, volume in track.notes:
                    if key is not None and volume:
                        a = round(100 * (t + offset / self.rate))
                        end = a + max(1, round(length * 100))
                        singing[a:end] = 1.
                        if track.part == lead:
                            register[a:end] = key
        dense = ndimage.gaussian_filter1d(np.minimum(1., activity), 24, mode="nearest")
        sung = ndimage.gaussian_filter1d(ndimage.maximum_filter1d(singing, 85), 32)
        # A low, intimate line can still have busy drums. Use the singer's own
        # range and a phrase-length average so the image doesn't jump per note.
        focus = np.zeros_like(activity)
        if register.any():
            low, high = np.percentile(register[register > 0], [20, 80])
            if high - low >= 5:
                amount = np.where(register > 0, np.clip((high-register)/(high-low), 0., 1.), 0.)
                focus = ndimage.uniform_filter1d(amount, 325)
        width = dense * (.18 + .25 * sung - .30 * focus)
        presence = dense ** 1.3 * (.37 + .63 * sung - .22 * focus)
        return width, presence

    def _add_take(self, track, offset, audio, notes=None):
        cfg = self.config(track.part, "vocal")
        curve = phrasing(notes if notes is not None else track.notes, cfg)
        self.takes[track.part].append(Take(track.part, offset, audio, curve))

    def prepare_voices(self, *, live=False, window=None, narration=None):
        self.check()
        start, end = window or (0, self.frames)
        sv = [tr for tr in self.sv if self.enabled(tr.part)]
        if sv:
            self.progress(0, "准备 Synthesizer V 人声分轨…")
            imported = synthv._stem_file(self.sv).is_file()
            if imported:
                # Identity includes the entire arrangement, even for a solo/soloed bar.
                for track, offset, audio in synthv.read_tracks(
                    self.sv, self.enabled, self.rate, window=window, should_stop=self.check,
                ):
                    local_notes = [(s-offset/self.rate, d, k, w, v) for s, d, k, w, v in track.notes]
                    self._add_take(track, offset, audio, local_notes)
            else:
                if narration:
                    sv = [tr for tr in self.plan.synthv_tracks(narration) if self.enabled(tr.part)]
                if window:
                    sv = [clip for tr in sv if (clip := _clip(tr, start, end, self.rate))]
                if live:
                    self.live = [_live_gains(tr, self.config(tr.part, "vocal")) for tr in sv]
                elif sv:
                    stems = synthv.synthesize_tracks(sv, self.rate, should_stop=lambda: self.player._stop_requested,
                                                     on_progress=lambda msg: self.progress(0, msg))
                    if len(stems) != len(sv):
                        raise synthv.SynthVError("Synthesizer V 返回的音轨数量与请求不一致。")
                    for track, audio in zip(sv, stems):
                        self._add_take(track, start, _apply_gain_envelope(
                            audio, self.rate, track.notes, include_tails=True))
        for i, tracks in enumerate(self.plan.groups):
            self.check()
            offset = self.plan.offsets[i]
            if offset >= end or self.plan.offsets[i+1] <= start:
                continue
            for track in tracks:
                if track.voice in SYNTHV_VOICES or not self.enabled(track.part):
                    continue
                self.progress(.15 * i / max(1, len(self.segments)), f"合成人声 P{track.part}…")
                result = render_vocals([track], self.rate, should_stop=lambda: self.player._stop_requested)
                if result:
                    self._add_take(track, offset, result[0][:self.plan.offsets[i+1]-offset])
        self.check()

    def _block(self, start, end, boundary):
        rate = self.rate
        total = end-start
        mix = np.zeros((total, 2), 'f')
        space = np.zeros(total, 'f')
        small = np.zeros(total, 'f')

        def route(x, opt, inst):
            vocal = inst == "vocal"
            if vocal:
                if not self.classic:
                    x = dsp.filt(x, rate, 91)
                x = dsp.compress(x, rate, opt.comp, -24 if not opt.pan else -28, 2.15, .046, .112)
            x = dsp.bell(x, rate, 150, .85, opt.low)
            x = dsp.bell(x, rate, 1070, .89, opt.mid)
            x = dsp.bell(x, rate, 6250, .7, opt.high)
            x = dsp.stereo(x, opt.pan, opt.width)
            x *= np.float32(dsp.gain(opt.gain) * (1. if vocal else self.gain))
            mix[:] += x
            if opt.send:
                send = small if inst in ("guitar_electric", "guitar") else space
                send += (x[:, 0] + x[:, 1]) * (.005 * opt.send)

        for part, group in self.takes.items():
            self.check()
            mono = np.zeros(total, 'f')
            for take in group:
                _voice(mono, take, start, rate)
            if mono.any():
                route(np.repeat(mono[:, None], 2, axis=1), self.config(part, "vocal"), "vocal")
        for (part, inst), notes in self.attacks.items():
            self.check()
            opt = self.config(part, inst)
            tail = round(rate * opt.release * (.0025 if inst == "drums" else .001))
            hits = [hit for hit in notes if boundary <= hit.frame < end and hit.frame + hit.frames + tail > start]
            if hits:
                bank = self.guitar_banks.get((part, inst))
                route(instrument_bus(self.player, hits, opt, start, end, self.classic, bank=bank), opt, inst)
        self.check()
        if space.any():
            mix += dsp.room(space, rate) * self.wet
        if small.any():
            mix += dsp.room(small, rate, guitar=True) * self.wet
        if self.classic:
            return dsp.limit_peaks(mix, rate)
        wide = presence = None
        if self.arrangement is not None:
            times = np.arange(start, end) * (100/rate)
            wide, presence = (np.interp(times, np.arange(len(c)), c).astype('f') for c in self.arrangement)
        return dsp.master(mix, rate, wide, presence)

    def render(self, window=None):
        """Use enough context to settle the room impulse and compressor before each block."""
        left, right = window or (0, self.frames)
        output = np.zeros((right-left, 2), 'f')
        blocks = []
        for a, b in zip(self.boundaries, self.boundaries[1:]):
            l, r = max(a, left), min(b, right)
            if l >= r:
                continue
            size = 10 * self.rate
            for x in range(l, r, size):
                y = min(r, x + size)
                start = max(a, x - self.rate)
                end = min(b, y + round(.18 * self.rate))
                blocks.append((a, start, end, x, y))

        def process(bounds):
            self.check()
            a, start, end, x, y = bounds
            block = self._block(start, end, a)
            output[x-left:y-left] = block[x-start:y-start]
            return y

        def advance(ends):
            for y in ends:
                self.progress(.16 + .84 * (y-left) / max(1, right-left),
                              f"立体声混音 · {(y-left)/self.rate:.1f} / {(right-left)/self.rate:.1f} 秒")

        # NumPy/SciPy release the GIL in filters and convolutions. Bound scratch
        # memory to three blocks and publish progress only from the owner thread.
        workers = min(3, max(1, (os.cpu_count() or 1) // 3), len(blocks))
        if workers <= 1:
            advance(map(process, blocks))
        else:
            with ThreadPoolExecutor(workers, thread_name_prefix="choir-dsp") as pool:
                advance(pool.map(process, blocks))
        self.check()
        return output
