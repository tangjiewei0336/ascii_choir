"""Shared syllable consumption for the singer, notation and bar editor."""
from collections import deque
from itertools import islice
import re
from typing import NamedTuple
import unicodedata

from src.core.parser import ChordEvent, NoteEvent, ParsedScore, SingingVoice


class Syllable(NamedTuple):
    lyric: str
    volume: int
    voice: SingingVoice | None
    melody: int
    # Source of an explicit syllable. Inline lyrics have no \lyrics index.
    origin: tuple[int, int, int] | None = None


class LyricSlot(NamedTuple):
    event: int
    syllable: Syllable | None
    continuation: bool
    inline: bool
    midi: int

    @property
    def text(self) -> str:
        return self.syllable.lyric if self.syllable else ""


def is_hold_lyric(lyric: str) -> bool:
    return not lyric or lyric.strip() in ("-", "ー", "−", "―")


# Include voiced kana, contracted sounds (しょう), small ォ and kana written を.
_O_END = "おぉこごそぞとどのほぼぽもよょろをオォコゴソゾトドノホボポモヨョロヲヺ"
_O_LONG = re.compile(rf"(?<=[{_O_END}])[うウ]")


def japanese_pronunciation(text: str, previous: str = "") -> tuple[str, bool]:
    """Sing a following う on the preceding o vowel, preserving written slots."""
    text = unicodedata.normalize("NFKC", text)
    if text in ("う", "ウ") and previous:
        previous = unicodedata.normalize("NFKC", previous)
        if previous[-1] in _O_END:
            return ("オ" if text == "ウ" else "お"), True
    return _O_LONG.sub("", text), False


def take_syllable(
    queue: deque[Syllable], current: Syllable, inline: str | None, continuation: bool,
) -> Syllable | None:
    """A tie optionally consumes a written dash. Inline words never consume the queue."""
    if continuation:
        if queue and is_hold_lyric(queue[0].lyric):
            return queue.popleft()
        return None
    if inline:
        return (queue[0] if queue else current)._replace(lyric=inline, origin=None)
    return queue.popleft() if queue else None


class LyricReader:
    """Consume one written chord position, independently of other pitches in the part."""

    def __init__(self, melody: int, queue: deque[Syllable], default: Syllable | None = None):
        self.melody = melody
        self.queue = queue
        self.current = queue[0] if queue else default or Syllable("", 60, None, melody)
        self.previous = None

    def read(self, event, index: int) -> LyricSlot | None:
        pitches = ((event.midi,) if isinstance(event, NoteEvent)
                   else event.midis if isinstance(event, ChordEvent) else ())
        if self.melody >= len(pitches):
            # There is no second text box under a single note. The harmony waits.
            self.previous = None
            return None
        midi = pitches[self.melody]
        tied = event.tied_from_prev and self.previous == midi
        self.previous = midi
        inline = event.lyric if not self.melody else None
        word = take_syllable(self.queue, self.current, inline, tied)
        if not tied and word is not None:
            self.current = word
        return LyricSlot(index, word, tied, bool(inline), midi)


def load_lyrics(score: ParsedScore, si: int, pending, override=None):
    """Repeated lines on the same pitch concatenate. Other pitches run in parallel."""
    settings = {}
    entries = score.section_lyrics[si] if si < len(score.section_lyrics) else ()
    for ei, (part, words, singer, melody, volume) in enumerate(entries):
        key = part, melody
        if key not in settings:
            pending[key] = deque()
        voice = override if override is not None else singer
        settings[key] = Syllable("", volume, voice, melody)
        pending[key].extend(Syllable(word, volume, voice, melody, (si, ei, wi))
                            for wi, word in enumerate(words))
    return settings


class _Lanes(dict):
    """One immutable score snapshot. Cache only the words a part can actually inspect."""
    def __init__(self):
        super().__init__()
        self.parts = {}


def lyric_lanes(score: ParsedScore, *, previous=None) -> dict[tuple[int, int, int], list[list[LyricSlot]]]:
    """Map (section, part, bar) to pitch rows. Slot.event keeps columns in time order."""
    result = _Lanes()
    old = previous.parts if isinstance(previous, _Lanes) else {}
    pending: dict[tuple[int, int], deque[Syllable]] = {}
    for si, section in enumerate(score.sections):
        defaults = load_lyrics(score, si, pending)
        for pi, part in enumerate(section):
            # A lyrics command may continue across sections. Comparing just
            # the local text would reuse stale syllables after adding a note.
            keys = [k for k in pending if k[0] == pi and (pending[k] or k in defaults)]
            limit = sum(len(bar.events) for bar in part.bars) + 1
            words = tuple((k, defaults.get(k), tuple(islice(pending[k], limit))) for k in keys)
            cached = old.get((si, pi))
            if cached and cached[0] is part and cached[1] == words:
                for k, count in cached[2]:
                    for _ in range(count):
                        pending[k].popleft()
                for bi in range(len(part.bars)):
                    result[si, pi, bi] = previous[si, pi, bi]
                result.parts[si, pi] = cached
                continue
            before = {k: len(pending[k]) for k in keys}
            readers = []
            for bi, bar in enumerate(part.bars):
                width = max((len(e.midis) for e in bar.events if isinstance(e, ChordEvent)), default=1)
                while len(readers) < width:
                    key = pi, len(readers)
                    readers.append(LyricReader(key[1], pending.get(key, deque()), defaults.get(key)))
                rows = result[si, pi, bi] = [[] for _ in range(width)]
                for mi, reader in enumerate(readers):
                    if mi >= width:
                        reader.previous = None
                        continue
                    for index, event in enumerate(bar.events):
                        slot = reader.read(event, index)
                        if slot is not None:
                            rows[mi].append(slot)
            used = [(k, n - len(pending[k])) for k, n in before.items()]
            result.parts[si, pi] = part, words, used
    return result
