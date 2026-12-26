"""Song-level mixer metadata shared by the text editor, GUI and audio engine.

Values are sparse overrides. Changing a preset only changes inherited values.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import math
import re

PRESETS = ("c", "b", "classic")
STYLES = ("auto", "gentle", "bright", "intense", "plain")
GUITAR_SOURCES = ("shiny", "original")
GUITARS = ("guitar", "guitar_electric")
# User-facing units: dB, percent or milliseconds. The GUI uses these same limits.
LIMITS = {
    "gain": (-48, 12), "pan": (-100, 100), "width": (0, 150),
    "low": (-12, 12), "mid": (-12, 12), "high": (-12, 12),
    "send": (0, 50), "comp": (0, 100),
    "attack": (0, 150), "release": (0, 1500), "humanize": (0, 100),
    "strum": (0, 12), "drive": (0, 100), "tone": (-6, 6), "palm": (0, 100),
    "kick": (-18, 18), "snare": (-18, 18), "cymbal": (-18, 18), "tom": (-18, 18),
    "perc": (-18, 18), "body": (0, 100), "expression": (0, 100), "sustain": (0, 100),
}
_KEYS = (*LIMITS, "style", "guitar", "mute", "solo")
Value = float | str | bool
DIRECTIVE = re.compile(
    r"(?:^|(?<=\A\ufeff))[ \t]*//[ \t]*@(?:mixer|mix)(?=[ \t\r\n]|\Z)[^\r\n]*(?:\r?\n|\Z)",
    re.MULTILINE,
)


@dataclass(frozen=True)
class TrackMix:
    gain: float = 0
    pan: float = 0
    width: float = 100
    low: float = 0
    mid: float = 0
    high: float = 0
    send: float = 0
    comp: float = 0
    attack: float = 0
    release: float = 0
    humanize: float = 0
    strum: float = 0
    drive: float = 0
    tone: float = 0
    kick: float = 0
    snare: float = 0
    cymbal: float = 0
    tom: float = 0
    body: float = 0
    sustain: float = 0
    expression: float = 0
    style: str = "auto"
    mute: bool = False
    solo: bool = False
    guitar: str = "original"
    palm: float = 0
    perc: float = 0


@dataclass(frozen=True)
class MixSettings:
    preset: str = "c"
    tracks: dict[int, dict[str, Value]] = field(default_factory=dict)

    @property
    def legacy(self):
        return self.preset == "classic" and not self.tracks

    def audible(self, part: int, *, only: int | None = None, active=None) -> bool:
        if only is not None:
            return part == only
        opts = self.tracks.get(part, {})
        return not opts.get("mute") and (
            bool(opts.get("solo")) or not any(
                t.get("solo") and not t.get("mute") and (active is None or p in active)
                for p, t in self.tracks.items()
            )
        )

    def guitar_source(self, part: int) -> str:
        return self.tracks.get(part, {}).get("guitar", "shiny" if self.preset == "c" else "original")

    def resolve(self, part: int, instrument: str, peers: list[int], *, guitar_available=True) -> TrackMix:
        """Place tracks relative to peers of the same type, not fixed track numbers."""
        rank = peers.index(part) if part in peers else 0
        paired = len(peers) > 1
        base = TrackMix()
        if self.preset == "classic":
            base = TrackMix(width=0)
        elif instrument == "vocal":
            base = TrackMix(
                gain=(-.45, -.8, -.35)[min(rank, 2)],
                pan=(0, -14, 48, -51)[min(rank, 3)],
                send=15 if rank == 0 else 22, comp=60,
                mid=-2.1 if rank == 0 else -1.2, high=2.35 if rank == 0 else 1.8,
                expression=65 if self.preset == "c" else 0,
            )
        elif instrument == "guitar_electric":
            lead = rank % 2 == 0
            base = TrackMix(gain=-.7 if lead else -.3, width=75, send=16,
                            pan=(-85 if lead else 85) if paired else 0)
            if self.preset == "c":
                base = replace(base, attack=.45, release=52 if lead else 41, humanize=65,
                               strum=2.6, drive=80, tone=-4.2 if lead else -2.7, comp=35)
        elif instrument == "bass_electric":
            base = TrackMix(gain=3, width=0, comp=60, release=33, body=65, attack=.55)
        elif instrument == "drums":
            base = TrackMix(kick=-3.8, snare=8.4, cymbal=1, tom=-.8,
                            width=100, send=16, humanize=40, release=650)
        elif instrument == "grand_piano":
            base = TrackMix(gain=(-3.6 if rank % 2 == 0 else -3) if paired else -1,
                            pan=(7 if rank % 2 == 0 else -7) if paired else 0,
                            width=86, send=14, attack=.55, release=70)
        else:
            base = TrackMix(send=13, release=46, humanize=18,
                            strum=2.2 if instrument == "guitar" and self.preset == "c" else 0)
        overrides = self.tracks.get(part, {})
        if instrument in GUITARS and not guitar_available:
            overrides = dict(overrides, guitar="original")
        elif instrument in GUITARS and self.guitar_source(part) == "shiny":
            if instrument == "guitar":
                base = replace(base, guitar="shiny", strum=6., release=245, attack=1.1,
                               comp=28, humanize=52, send=17, tone=-1.2)
            elif instrument == "guitar_electric":
                base = replace(base, guitar="shiny", strum=4.5, release=112, attack=1.25, humanize=65,
                               send=19, comp=45, drive=63, tone=-2.6)
        return replace(base, **overrides)


def track_roles(score) -> dict[str, list[int]]:
    roles = {}
    for si, group in enumerate(score.section_part_instruments):
        lyrics = score.section_lyrics[si] if si < len(score.section_lyrics) else []
        singing = {part for part, _, voice, _, _ in lyrics if voice is not None}
        for part, inst in group.items():
            if part not in singing:
                roles.setdefault(inst, set()).add(part)
    for lyrics in score.section_lyrics:
        for part, _, singer, _, _ in lyrics:
            if singer is not None:
                roles.setdefault("vocal", set()).add(part)
    return {inst: sorted(parts) for inst, parts in roles.items()}


class MixError(ValueError):
    def __init__(self, message, match):
        self.start, self.end = match.span()
        super().__init__(message)


def _value(key: str, raw: str) -> Value:
    if key in ("mute", "solo") and raw in ("0", "1", "false", "true"):
        return raw in ("true", "1")
    if key == "style" and raw in STYLES:
        return raw
    if key == "guitar":
        if raw not in GUITAR_SOURCES:
            raise ValueError("guitar 可选 shiny 或 original")
        return raw
    if key in LIMITS:
        lo, hi = LIMITS[key]
        value = float(raw)
        if math.isfinite(value) and lo <= value <= hi:
            return value
        raise ValueError(f"{key} 应在 {lo} 到 {hi} 之间")
    raise ValueError(f"无效混音参数 {key}={raw}")


def parse_mix(source: str) -> MixSettings:
    preset = "c"
    overrides = {}
    if "@mix" not in source:
        return MixSettings()
    for match in DIRECTIVE.finditer(source):
        tokens = match[0].split("@", 1)[1].lower().split()
        if tokens[0] == "mixer":
            if len(tokens) != 2 or tokens[1] not in PRESETS:
                raise MixError("@mixer 预设可选 c、b 或 classic", match)
            preset = tokens[1]
            continue
        if len(tokens) < 3 or not re.fullmatch(r"p?[0-9]{1,6}", tokens[1]):
            raise MixError("轨道混音示例 // @mix 0 gain=-2 pan=15", match)
        part = int(tokens[1].removeprefix("p"))
        values = overrides.setdefault(part, {})
        for item in tokens[2:]:
            key, _, raw = item.partition("=")
            try:
                values[key] = _value(key, raw)
            except ValueError as exc:
                raise MixError(f"@mix {part}  {item}  {exc}", match) from exc
    return MixSettings(preset, overrides)


def mix_lines(settings: MixSettings) -> list[str]:
    lines = [f"// @mixer {settings.preset}"]
    for part, values in sorted(settings.tracks.items()):
        fields = []
        for key in _KEYS:
            if key in values:
                val = values[key]
                fields.append(f"{key}={val if isinstance(val, str) else format(val, 'g')}")
        if fields:
            lines.append(f"// @mix {part} " + " ".join(fields))
    return lines


def mix_edits(source: str, settings: MixSettings) -> list[tuple[int, int, str]]:
    """Descending edits preserve the caret, undo history, comments and other metadata."""
    if parse_mix(source) == settings:
        return []
    newline = "\r\n" if "\r\n" in source else "\n"
    lines = newline.join(mix_lines(settings)) + newline
    old = list(DIRECTIVE.finditer(source))
    if old:
        return [(m.start(), m.end(), "") for m in reversed(old[1:])] + [
            (old[0].start(), old[0].end(), lines)
        ]
    pos = int(source.startswith("\ufeff"))
    return [(pos, pos, lines)]


def apply_mix(source: str, settings: MixSettings) -> str:
    for start, end, value in mix_edits(source, settings):
        source = source[:start] + value + source[end:]
    return source
