"""Convert scheduled pitches to sustained, reproducible stereo instrument tracks."""
from __future__ import annotations

from dataclasses import dataclass
import math
from random import Random

import numpy as np
from scipy import signal

from src.audio import dsp
from src.core.mix import TrackMix
from src.core.scheduler import ScheduledNote


@dataclass(frozen=True)
class Attack:
    frame: int
    frames: int
    note: ScheduledNote
    beat: int
    # Next hit in a mutually exclusive percussion family, relative to this onset.
    next_hit: dict[str, int] | None = None


def _family(midi):
    if midi in (35, 36):
        return "kick"
    if midi in (37, 38, 39, 40):
        return "snare"
    if midi in (42, 44, 46):
        return "hat"
    if midi in (49, 51, 52, 53, 55, 57, 59):
        return "crash"
    return "tom"


def choke_times(attacks):
    """Open hats yield to the next hat, but a kick must never choke a cymbal."""
    upcoming = {}
    for hit in reversed(attacks):
        if hit.next_hit is None:
            continue
        for key in {_family(m) for m in hit.note.midis}:
            if key in upcoming:
                hit.next_hit[key] = upcoming[key] - hit.frame
            upcoming[key] = hit.frame


def _percussion(key, midi, next_hit, settings, offbeat):
    if key == "kick":
        return .131, .127, 0, 0, settings.kick
    if key == "snare":
        return .24, .10, 0, 50, settings.snare
    if key == "hat":
        if midi == 46:
            return min(.38, next_hit), .038 if next_hit < .23 else .17, 27, 52, settings.cymbal + 1.1
        return .125, .075, 27, 52, settings.cymbal + (2.3 if offbeat else 3.8)
    if key == "crash":
        return (min(.65, next_hit + .015), min(.67, max(.16, .75 * next_hit)),
                -48 if midi == 49 else 50, 75, settings.cymbal - .5)
    pos = {41: 45, 43: 35, 45: 20, 47: 0, 48: -12, 50: -36}.get(midi, 0)
    return .22, .19, pos, 38, settings.tom


def _bass_layer(midi, t, level):
    f = 440 * 2 ** ((midi - 69) / 12)
    phase = 2 * math.pi * f * (t + .00024 * (1. - np.exp(-t / .025))) + .78
    fund = np.sin(phase)
    if f < 51:
        fund = .55 * fund + .7 * np.sin(2 * phase - .35)
    elif f > 96:
        fund *= max(.0, 1 - (f - 96) / 38.)
    return level * fund * (.78 + .22 * np.exp(-t / .40)) * (1 - np.exp(-t / .005))


def _read_pitch(samples, begin, end, cents):
    if not cents:
        return samples[begin:end]
    # Interpolate only the audible span. Positions are relative to the note's
    # original attack, so a solo preview starts with exactly the same phase.
    pos = np.arange(begin, end) * 2 ** (cents / 1200)
    pos = pos[pos < len(samples) - 1]
    idx = pos.astype(np.intp)
    weight = (pos - idx).astype('f')[:, None]
    return samples[idx] * (1 - weight) + samples[idx + 1] * weight


def _sustain(samples, begin, end, cents, rate, midi, amount):
    """Loop a stable portion of a long held string. Never repeat the pick attack."""
    pitch = 440 * 2 ** ((midi - 69) / 12)
    period = rate / pitch
    # Match both channels within a few pitch periods. Recorded strings are not
    # tuned to exact integer frequencies, so a fixed loop can cancel at the seam.
    at, blend = round(1.24 * rate), max(1, round(.18 * rate))
    span = min(round(.13*rate), max(round(.05*rate), round(3*period)))
    target = round(1.05 * rate) - span
    head = samples[at:at+blend]
    tail = samples[at+target:at+target+blend+2*span]
    cross = signal.correlate(tail, head, mode="valid", method="fft")[:, 0]
    energy = np.r_[0., np.cumsum(np.sum(tail*tail, axis=1), dtype='d')]
    power = energy[blend:] - energy[:-blend]
    cycle = target + int(np.argmax(cross / np.sqrt(np.maximum(1.e-12, power))))
    pos = np.arange(begin, end) * 2 ** (cents / 1200)
    loop = np.where(pos < at, pos, at + (pos - at) % cycle)

    def sample(indices):
        i = indices.astype(np.intp)
        frac = (indices - i).astype('f')[:, None]
        return samples[i] * (1 - frac) + samples[i + 1] * frac

    wav = sample(loop)
    join = (pos >= at + cycle) & (loop < at + blend)
    ratio = (.5 - .5*np.cos(math.pi*(loop[join] - at)/blend)).astype('f')[:, None]
    wav[join] = wav[join] * ratio + sample(loop[join] + cycle) * (1 - ratio)
    # The knob sets how much decay is allowed after the first cycle.
    seconds = np.maximum(0., (pos - at - cycle) / rate).astype('f')
    wav *= np.exp(-(.11 + (1. - amount / 100) * 2.4) * seconds)[:, None]
    return wav


def _ramp(audio, begin, hold, release, attack):
    """Apply a note-relative envelope even across a render block boundary."""
    if attack > begin:
        n = min(len(audio), attack - begin)
        audio[:n] *= (np.arange(begin, begin + n, dtype='f') / attack)[:, None]
    if release > 0 and begin + len(audio) > hold:
        pos = max(hold - begin, 0)
        phase = np.arange(begin + pos - hold, begin + len(audio) - hold, dtype='f') / release
        audio[pos:] *= (.5 + .5 * np.cos(math.pi * phase))[:, None]


def instrument_bus(player, hits: list[Attack], settings: TrackMix, start, stop, classic=False):
    """One track and instrument within [start, stop), in music frames."""
    rate = player.sample_rate
    inst = hits[0].note.instrument
    guitar = inst == "guitar_electric"
    bass = inst == "bass_electric"
    drums = inst == "drums"
    bus = np.zeros((stop-start, 2), dtype='f')
    step = max(1, round(rate / 400))
    fast = np.zeros(1 + len(bus)//step, 'f') if guitar and settings.tone else None
    reinforcement = np.zeros(len(bus), 'f') if bass and settings.body else None
    for hit in hits:
        if player._stop_requested:
            raise InterruptedError
        note = hit.note
        amount = settings.humanize / 65
        rng = Random((hit.frame << 16) + note.part_index * 137 + note.midis[0])
        offbeat = round(hit.beat * 2) % 2 == 1
        keys = sorted(note.midis, reverse=offbeat) if settings.strum else note.midis
        accent = (.65 if hit.beat == 0 else -.85 if offbeat else .12) + rng.uniform(-.4, .4)
        gap = min(settings.strum * rate / 1000 * (1 + amount * rng.uniform(-.25, .25)),
                  hit.frames * .30 / max(1, len(keys) - 1))
        for j, midi in enumerate(keys):
            samples = player._load_wav(midi, inst, note.midis if len(keys) > 1 else None, stereo=True)
            if samples is None:
                raise RuntimeError(f"音色 {inst} 没有 MIDI {midi} 的采样。")
            if samples.ndim == 1:
                samples = np.repeat(samples[:, None], 2, axis=1)
            offset = round(gap * j)
            at = hit.frame + offset
            hold = max(1, hit.frames - offset)
            release = round(settings.release * rate / 1000)
            attack = round(settings.attack * rate / 1000)
            level = note.volume
            cents = 0
            if drums:
                family = _family(midi)
                following = (hit.next_hit or {}).get(family, rate * 3) / rate
                body, decay, pan, width, db = _percussion(family, midi, following, settings, offbeat)
                if not classic and release:
                    hold = round(rate * min(body, settings.release / 1000))
                    release = round(rate * decay * min(1.5, settings.release / 650))
                if classic:
                    db = getattr(settings, "cymbal" if family in ("hat", "crash") else family)
                level *= dsp.gain(db + amount * rng.uniform(-.72, .72))
            else:
                level *= dsp.gain(amount * (accent - .12 * j + rng.uniform(-.16, .16)))
                if guitar:
                    if amount:
                        delay = round(rate * amount * (.002 * (note.part_index % 2) + rng.uniform(0, .0016)))
                        delay = min(delay, hold // 6)
                        at += delay
                        hold -= delay
                        cents = amount * (rng.randint(-2, 1) + (2 if note.part_index % 2 == 0 else -1))
                    if hit.frames <= .18 * rate:
                        release = round(release * .59)
                if bass and settings.body:
                    samples = samples[round(rate * (.007 if midi <= 44 else .003)):]
            begin = max(start - at, 0)
            loop = settings.sustain and (guitar or bass) and len(samples) >= 3 * rate and hold > 2.38 * rate
            end = min(hold + release, stop - at)
            if not loop:
                end = min(len(samples), end)
            if end <= begin or level == 0:
                continue
            if loop:
                wav = _sustain(samples, begin, end, cents, rate, midi, settings.sustain) * np.float32(level)
            else:
                wav = _read_pitch(samples, begin, end, cents) * np.float32(level)
            if not len(wav):
                continue
            d = note.distortion
            if d and (guitar or bass):
                wav = np.tanh(wav * np.float32((1 + 3 * d) * (1 + 14 * d)))
            if drums:
                wav = dsp.stereo(wav, pan, width)
                if not classic:
                    if family == "snare":
                        wav = dsp.bell(dsp.bell(dsp.filt(wav, rate, 85), rate, 202, .91, 2.6),
                                       rate, 4750, 1., 1.9)
                    elif family == "kick":
                        wav = dsp.bell(dsp.filt(wav, rate, 33), rate, 108, 1., 1.5)
                    else:
                        wav = dsp.filt(wav, rate, 45 if family == "tom" else 310)
            _ramp(wav, begin, hold, release, attack)
            a = at + begin - start
            b = a + len(wav)
            bus[a:b] += wav
            if reinforcement is not None and midi < 135:
                t = np.arange(begin, begin + len(wav), dtype='f') / rate
                layer = _bass_layer(midi, t, level * settings.body * .00146)
                layer *= np.exp(-np.maximum(0., t - 1.25) * (.9 - .75 * settings.sustain / 100))
                _ramp(layer[:, None], begin, hold, release, attack)
                reinforcement[a:b] += layer
            if fast is not None:
                region = fast[a//step:b//step+1]
                np.maximum(region, min(1., (.50 - hit.frames / rate) / .26), out=region)

    if guitar:
        bus = dsp.guitar_bus(bus, rate, settings, fast)
    else:
        if reinforcement is not None:
            bus = dsp.filt(bus, rate, 104)
            bus = dsp.bell(dsp.bell(bus, rate, 145, 1.85, 2.95), rate, 233, 1.08, -2.)
        elif not classic and inst == "grand_piano":
            bus = dsp.filt(bus, rate, 61)
        bus = dsp.compress(bus, rate, settings.comp, -27 if bass else -23)
        if reinforcement is not None:
            bus += reinforcement[:, None]
    return bus
