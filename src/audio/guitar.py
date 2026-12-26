"""Recorded Shinyguitar articulations, shared by preview and offline rendering."""
from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import NamedTuple
from zipfile import BadZipFile, ZipFile

import numpy as np
from scipy import signal
import soundfile as sf

from src.instruments.instrument_registry import (
    GUITAR_BANKS as BANKS, RECORDED_RANGE, SOUND_LIBRARY, recorded_strings,
)


ROOTS = (37, 40, *range(42, 85, 3))


class Bank(NamedTuple):
    path: Path
    size: int
    modified: int


def _stamp(filename: str) -> Bank | None:
    path = SOUND_LIBRARY / "shinyguitar" / filename
    try:
        st = path.stat()
    except OSError:
        return None
    return Bank(path, st.st_size, st.st_mtime_ns)


def bank_for(instrument: str) -> Bank | None:
    bank = _stamp(BANKS[instrument])
    return bank if bank and _archive(bank) is not None else None


def cache_version(score) -> str:
    """An old portable installation may acquire the banks after its first play."""
    use = {inst for group in score.section_part_instruments for part, inst in group.items()
           if inst in BANKS and score.mix.guitar_source(part) == "shiny"}
    if not use:
        return ""
    stamps = [str(_stamp(BANKS[inst])) for inst in sorted(use)]
    if "guitar_electric" in use:
        stamps.append(str(_stamp("4x12_slant.wav")))
    return "|shiny-v1:" + ",".join(stamps)


@lru_cache(maxsize=2)
def _archive(bank: Bank):
    # Read-only in memory so parallel blocks can share the index without
    # keeping user-replaceable library files locked on Windows.
    try:
        return ZipFile(BytesIO(bank.path.read_bytes()))
    except (OSError, BadZipFile):
        return None


def sample(bank: Bank, midi: int, layer: int, take: int, rate: int):
    """Layer zero is the sound of the hand stopping the string."""
    # Do not stretch the end notes of a real guitar across the entire piano.
    if not RECORDED_RANGE[0] <= midi <= RECORDED_RANGE[1]:
        return None
    root = min(ROOTS, key=lambda note: abs(note - midi))
    return _decode(bank, f"{root}_{layer}_{take}.flac", rate, midi - root)


@lru_cache(maxsize=96)
def _decode(bank, filename, rate, semitones=0):
    archive = _archive(bank)
    if archive is None:
        return None
    try:
        clip = archive.read(filename)
        wave, sr = sf.read(BytesIO(clip), dtype="float32")
    except (BadZipFile, KeyError, OSError, sf.LibsndfileError):
        return None
    if wave.ndim != 1 or not len(wave):
        return None
    # One band-limited conversion for both tuning and output sample rate.
    ratio = Fraction(rate / sr * 2 ** (-semitones / 12)).limit_denominator(256)
    audio = signal.resample_poly(wave, ratio.numerator, ratio.denominator)
    audio.setflags(write=False)
    return audio


class Pick(NamedTuple):
    take: int
    ring: int | None
    lift: bool
    approach: int  # interval from the fretted pitch back to the previous note
    string: int | None  # numbered low to high in the source recordings


def plan_picks(hits, rate):
    """Choose takes on the complete timeline, never by render block or thread."""
    counts, ringing = {}, {}
    for i, hit in enumerate(hits):
        following = hits[i+1] if i+1 < len(hits) else None
        gap = following.frame - hit.frame - hit.frames if following else rate
        previous = hits[i-1] if i else None
        approach = 0
        if (previous and len(previous.note.midis) == len(hit.note.midis) == 1
                and abs(previous.frame + previous.frames - hit.frame) <= rate * .012):
            delta = previous.note.midis[0] - hit.note.midis[0]
            if abs(delta) <= 3:
                approach = delta
        picks = {}
        assignment = recorded_strings(hit.note.midis)
        for midi in dict.fromkeys(hit.note.midis):
            # Only constrain release. Keep written durations and any extra
            # notes in legacy electric guitar chords wider than six strings.
            string = assignment.get(midi)
            if string is not None:
                if string in ringing:
                    index, key = ringing[string]
                    last = hits[index]
                    ring = max(0, hit.frame - last.frame - last.frames)
                    last.picks[key] = last.picks[key]._replace(ring=ring)
                ringing[string] = (i, midi)
            ordinal = counts.get(midi, 0)
            counts[midi] = ordinal + 1
            take = (ordinal + midi + hit.note.part_index) % 4
            picks[midi] = Pick(take, None, gap >= rate * .060, approach, string)
        hits[i] = replace(hit, picks=picks)


def velocity_layer(level: float) -> int:
    return 1 + (level >= .38) + (level >= .64) + (level >= .85)


def pluck(bank, midi, pick, rate, level, amount, offbeat, hold, attack, release):
    """Shape a connected note with a lighter take and less of the pick transient."""
    touch = (2.8 if offbeat else 1.35) if pick.approach else 0.
    velocity = level * 10 ** (-amount * touch / 20)
    wave = sample(bank, midi, velocity_layer(velocity), pick.take, rate)
    if wave is None:
        return None, attack, release
    if pick.ring is not None:
        release = min(release, pick.ring + round(.018 * rate))
    if touch:
        # On a hammer-on or pull-off the fretting hand changes the pitch
        # without a second full-strength pick. Leave the score clock alone.
        skip = min(hold // 8, round(.005 * rate * amount * touch))
        wave = wave[skip:]
        attack = max(attack, min(hold // 6, round(rate * amount * .004 * touch)))
    return wave, attack, release


def palm_mute(wave, bank, pick, rate, begin, level, amount):
    """Damp the pitched string and mix in a short, unpitched contact from that string."""
    strength = amount / 100.
    t = np.arange(begin, begin + len(wave), dtype="f") / rate
    wave *= np.exp(-22 * strength**2 * np.maximum(0., t - .012))[:, None]
    if pick.string is None or begin >= rate * .12:
        return
    mute = _decode(bank, f"mute_{pick.string}_{pick.take}.flac", rate)
    if mute is not None:
        n = min(len(wave), len(mute) - begin, round(.12 * rate) - begin)
        if n > 0:
            tail = np.maximum(0., 1 - t[:n] / .12) ** 2
            wave[:n] += (mute[begin:begin+n] * level * strength * tail)[:, None]


def lead(samples, begin, end, rate, hold, pick, amount):
    """Read a fretted solo from absolute note time, including mid-note seeks."""
    vibrato = hold > rate * .42
    if not amount or not (vibrato or pick.approach):
        return samples[begin:end]
    pos = np.arange(begin, end, dtype="d")
    t = pos / rate
    if pick.approach:
        # Brief glide in the direction of travel, settling early in the note.
        pos += amount * pick.approach * .00049 * rate * (1 - np.exp(-t / .032))
    if vibrato:
        speed = (5.1 + .23 * pick.take) * 2 * np.pi
        depth = .009 * amount * np.clip((t - .23) / .21, 0, 1)
        pos += rate * depth * np.sin((t - .23) * speed + .22 * np.sin(t * 7)) / speed
    pos = np.minimum(pos, len(samples) - 1)
    idx = pos.astype(np.intp)
    weight = (pos - idx).astype("f")[:, None]
    return samples[idx] * (1 - weight) + samples[np.minimum(idx+1, len(samples)-1)] * weight


def cabinet(rate):
    source = _stamp("4x12_slant.wav")
    return _load_cabinet(source, rate) if source else None


@lru_cache(maxsize=4)
def _load_cabinet(source, rate):
    try:
        wave, sr = sf.read(source.path, dtype="float32", always_2d=True)
    except (OSError, sf.LibsndfileError):
        return None
    if not len(wave) or not np.isfinite(wave).all():
        return None
    ir = wave.mean(axis=1)
    if rate != sr:
        ir = signal.resample_poly(ir, rate, sr) * (sr / rate)
    return ir * np.float32(10 ** (-13.5 / 20))


def add_lift(bus, bank, midi, take, rate, start, release, level):
    """One quiet release at the end of a phrase, bounded by the release knob."""
    if release < rate * .012 or start >= len(bus) or start + release <= 0:
        return
    wave = sample(bank, midi, 0, take, rate)
    if wave is None:
        return
    length = min(release, len(wave))
    a, b = max(0, -start), min(length, len(bus) - start)
    if b <= a:
        return
    ramp = .5 + .5 * np.cos(np.arange(a, b, dtype="f") * (np.pi / length))
    bus[start+a:start+b] += (wave[a:b] * ramp * (.085 * level))[:, None]
