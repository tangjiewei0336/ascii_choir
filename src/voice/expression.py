"""Deterministic, score-timed phrasing. Independent of the synthesizer and mixer.

A few lyric cues modulate an accent inferred primarily from the written melody.
No external service, singer training, lyric replacement or onset shifts.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from statistics import median
import unicodedata

from src.core.mix import TrackMix

# Arousal and colour are independent. A quiet sad phrase need not be flat.
_CUES = {
    "gentle": ("そっと", "やさし", "しずか", "なみだ", "さびし", "かなしい", "せつな", "おもいで",
               "涙", "温柔", "轻轻", "思念", "悲し", "寂し", "quiet", "lonely"),
    "bright": ("うれし", "だいすき", "たのし", "えがお", "きらきら", "あした", "ひかり", "ありがとう",
               "大好き", "嬉し", "笑顔", "希望", "喜欢", "happy", "shine"),
    "intense": ("とどけ", "とどこ", "さけ", "はしれ", "ゆうき", "いこう", "すすめ", "せいいっぱい",
                "負け", "届け", "勇気", "冲吧", "!", "forever"),
}
_COLOUR = {"auto": (0., 0.), "gentle": (-.76, -.65), "bright": (.45, .85), "intense": (.92, .35)}


@dataclass(frozen=True)
class Expression:
    # Time in seconds and native units (dB, cents, normalised timbre).
    gain: tuple = ()
    pitch: tuple = ()
    tension: tuple = ()
    breath: tuple = ()


def _cue(words):
    text = unicodedata.normalize("NFKC", words).casefold()
    text = "".join(chr(ord(c) - 96) if "ァ" <= c <= "ヶ" else c for c in text)
    scores = {key: sum(word in text for word in words) for key, words in _CUES.items()}
    return max(scores, key=scores.get) if any(scores.values()) else "auto"


def _phrases(notes):
    phrase = []
    for note in notes:
        if phrase:
            start, dur, _, word, _ = phrase[-1]
            gap = note[0] - start - dur
            # Split on audible gaps, punctuation, or a long line's sustained note.
            if (gap >= .12 or word.endswith(("。", "！", "？", "!", "?", "、", ","))
                    or (note[0] - phrase[0][0] > 4 and (dur >= .45 or len(phrase) >= 20))):
                yield phrase
                phrase = []
        phrase.append(note)
    if phrase:
        yield phrase


def phrasing(notes, mix: TrackMix) -> Expression:
    """Generate smooth automation in absolute musical time. Preserve rests and mute."""
    strength = mix.expression / 100
    if not strength or mix.style == "plain":
        return Expression()
    sung = sorted((n for n in notes if n[2] is not None and n[1] > 0 and n[4] > 0), key=lambda n: n[0])
    if not sung:
        return Expression()
    center = median(n[2] for n in sung)
    gains, pitches, tensions, breaths = {}, {}, {}, {}
    for phrase in _phrases(sung):
        mood = mix.style
        if mood == "auto":
            mood = _cue("".join(n[3] for n in phrase))
        energy, colour = _COLOUR[mood]
        span = phrase[-1][0] + phrase[-1][1] - phrase[0][0]
        pace = max(-1., min(1., (len(phrase) / max(.5, span) - 2.8) / 3))
        for i, (at, dur, midi, _, _) in enumerate(phrase):
            position = (at + dur * .45 - phrase[0][0]) / span
            arch = math.sin(math.pi * position)
            high = max(-1., min(1., (midi - center) / 6))
            leap = midi - phrase[i-1][2] if i else 0
            end = at + dur
            last = i + 1 == len(phrase)
            accent = min(1., abs(leap) / 6)
            # Subtle dB offsets, atop the author's explicit dynamics.
            db = strength * (1.05 * energy + .3 * pace + 1.65 * (arch - .57) + .55 * high + .5 * accent)
            gains[at] = db - strength * (.75 if not i else .18)
            gains[at + min(dur * .4, .09)] = db + strength * (.3 + .25 * accent)
            gains[end - min(.005, dur * .05)] = db - strength * (2.5 if last else .3)
            onset = -10 if not i else max(-16, min(16, -leap * 2.4))
            pitches[at] = strength * onset
            pitches[at + min(.085, dur * .4)] = 0.
            if last and dur >= .22:
                pitches[end - min(.13, dur * .39)] = 0.
                pitches[end - .008] = -8 * strength
            else:
                pitches[at + .86 * dur] = 0.
            tensions[at] = strength * (.14 * energy + .045 * colour + .045 * pace + .04 * high)
            breaths[at] = strength * (-.085 * energy - .035 * colour)
            if last:
                tensions[end - .08 * dur] = tensions[at] - .075 * strength
                breaths[end - .08 * dur] = breaths[at] + .115 * strength
    return Expression(*(tuple(sorted(d.items())) for d in (gains, pitches, tensions, breaths)))


def project_parameters(curve: Expression, ticks: int) -> dict:
    """SVP native timbre/pitch only. Loudness stays editable in the local mixer."""
    out = {}
    for key, points in (("pitchDelta", curve.pitch), ("tension", curve.tension),
                        ("breathiness", curve.breath)):
        if points:
            rounded = {round(at * ticks): round(v, 5) for at, v in points}
            out[key] = {"mode": "linear", "points": [x for p in rounded.items() for x in p]}
    return out
