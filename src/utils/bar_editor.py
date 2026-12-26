"""小节编辑器的数据模型。每次只替换原文的指定区间，保留其余格式、注释和指令。"""
import re
from copy import copy
from dataclasses import dataclass

from src.core.lyrics import is_hold_lyric, lyric_lanes
from src.core.parser import (
    LYRICS_PATTERN, SYNTHV_VOICES, VALID_INSTRUMENT_TAGS, NoteEvent, ParsedScore,
    _strip_comments, parse,
)
from src.instruments.instrument_registry import midi_to_note_name
from src.utils.bar_utils import _source_sections, drum_octave_offset, score_ranges
from src.utils.i18n import _
from src.utils.track_visibility import hidden_tracks, visibility_mapping


# Track names are editor metadata. Older readers also accept the resulting .choir file.
_TRACK = re.compile(r"^[ \t]*//[ \t]*@track[ \t]+(\d+)[ \t]+([^\r\n]*)", re.MULTILINE)


def track_names(source: str) -> dict[int, str]:
    return {int(match[1]): match[2].strip() for match in _TRACK.finditer(source)}


@dataclass(frozen=True)
class Cell:
    melody: str
    pitches: tuple[str, ...]
    words: tuple[str, ...]
    beats: float
    meter: int
    voice: str
    events: tuple[tuple[int, ...], ...]

    @property
    def tones(self):
        return len(self.events)


@dataclass(frozen=True)
class LyricPhrase:
    """The editable portion of a single lyrics command in one bar."""
    part: int
    melody: int
    voice: str
    volume: int
    events: tuple[int, ...]
    words: tuple[str, ...]
    ref: tuple[int, int] | None


def _word(slot):
    return "" if slot.text == "_" else slot.text


def _singer(voice):
    return "" if voice is None else str(voice)


def _apply(text, changes):
    """Offsets always refer to the unmodified input."""
    end = len(text)
    # Insertions at the same offset must keep their written order (M0, M1, M2...).
    for a, b, value in sorted(reversed(changes), key=lambda change: change[:2], reverse=True):
        if not 0 <= a <= b <= end:
            raise ValueError(_("编辑范围有冲突，请切回文本检查。"))
        text = text[:a] + value + text[b:]
        end = a
    return text


def _rest(settings):
    return "0" + "-" * (3 if settings.no_bar_check else max(0, settings.beat_numerator - 1))


def _lyric_line(words, part, voice, melody=0, volume=60):
    return rf"\lyrics{{{'/'.join(words)}}}{{{part}}}{{{voice}}}{{{melody}}}{{{volume}}}"


def _track_line(count, rest, instrument):
    tag = f"[{instrument}]" if instrument else ""
    return "& " + tag + "| " + (rest + " | ") * (count - 1) + rest + " |"


class BarBook:
    """A snapshot used for a single edit. Numbering matches the expanded preview (one-based)."""

    def __init__(self, source: str, score: ParsedScore | None = None, *, ranges=None, lanes=None):
        if r"\import{" in _strip_comments(source):
            raise ValueError(_("请在被导入的源文件中编辑小节。"))
        self.source = source
        self.names = track_names(source)
        self.hidden = hidden_tracks(source)
        self.score = score or parse(source)
        self.lines = _source_sections(source)
        self.ranges = score_ranges(self.score, source) if ranges is None else ranges
        self.lanes = lyric_lanes(self.score) if lanes is None else lanes
        self.bars = [(s, b) for s, parts in enumerate(self.score.sections)
                     for b in range(max(len(part.bars) for part in parts))]
        if len(self.lines) != len(self.score.sections) or any(
            len(lines) != len(parts) for lines, parts in zip(self.lines, self.score.sections)
        ):
            raise ValueError(_("无法定位声部，请先检查文本中的小节线。"))
        self.addresses = {key: n for n, key in enumerate(self.bars, 1)}
        self._index_lyrics()

    def _index_lyrics(self):
        # Comments may contain examples of the grammar. Mask, don't remove, so offsets remain exact.
        visible = re.sub(r"//[^\n]*", lambda m: " " * len(m[0]), self.source)
        matches = [m for m in LYRICS_PATTERN.finditer(visible) if m[1].strip(" /") or m[3]]
        keys = [(si, ei) for si, entries in enumerate(self.score.section_lyrics) for ei in range(len(entries))]
        self.commands = dict(zip(keys, matches)) if len(keys) == len(matches) else {}

    def _rebuild(self, source: str):
        score = parse(source, previous=self.score)
        return BarBook(source, score, lanes=lyric_lanes(score, previous=self.lanes))

    def with_visibility(self, source: str):
        """Refresh only text addresses when the musician toggles a preview row."""
        translate = visibility_mapping(self.source, source)
        if translate is None:
            return BarBook(source)
        result = copy(self)
        result.source = source
        result.hidden = hidden_tracks(source)
        result.lines = tuple(tuple(
            line._replace(start=translate(line.start), end=translate(line.end),
                          pipes=tuple(map(translate, line.pipes))) for line in section
        ) for section in self.lines)
        result.ranges = {k: (translate(a), translate(b - 1) + 1) for k, (a, b) in self.ranges.items()}
        result._index_lyrics()
        return result

    def at(self, offset):
        # Opening alignment with the caret in a lyrics command should jump to its music.
        for ref, match in self.commands.items():
            if match.start() <= offset < match.end():
                pi, _, _, tone, _ = self._entry(ref)
                for number, (si, bi) in enumerate(self.bars, 1):
                    if si >= ref[0] and any(
                        s.syllable and s.syllable.origin and s.syllable.origin[:2] == ref
                        for s in self._slots((si, pi, bi), tone)
                    ):
                        return number, pi
                return self.addresses[ref[0], 0], pi
        for (si, pi, bi), (a, b) in self.ranges.items():
            if a <= offset < b:
                return self.addresses[si, bi], pi
        return 1, 0

    def _bounds(self, key):
        if key not in self.ranges:
            raise ValueError(_("此音轨没有这个小节，请先在文本中补齐。"))
        a, b = self.ranges[key]
        if self.source.startswith("|", a):
            a += 2 if self.source.startswith("|:", a) else 1
        if self.source[b-1:b] == ":":
            b -= 1
        body = self.source[a:b]
        return a + len(body) - len(body.lstrip()), b - len(body) + len(body.rstrip())

    def _entries(self, si, pi, tone=0):
        return [(si, ei) for ei, entry in enumerate(self.score.section_lyrics[si])
                if entry[0] == pi and entry[3] == tone]

    def _entry(self, ref):
        return self.score.section_lyrics[ref[0]][ref[1]]

    def _slots(self, key, tone=0):
        lanes = self.lanes.get(key, ())
        return lanes[tone] if tone < len(lanes) else ()

    def _owners(self, key, tone=0):
        si, pi, bi = key
        refs = [slot.syllable.origin[:2] for slot in self._slots(key, tone)
                if slot.syllable and slot.syllable.origin]
        if refs:
            return list(dict.fromkeys(refs))
        entries = self._entries(si, pi, tone)
        if len(entries) > 1:
            # A rest before a mid-section singer change belongs to the next phrase.
            for b in range(bi + 1, len(self.score.sections[si][pi].bars)):
                for slot in self._slots((si, pi, b), tone):
                    if slot.syllable and slot.syllable.origin:
                        return [slot.syllable.origin[:2]]
        owners = entries[-1:]
        if not owners and bi:
            # An overflowing phrase may end halfway through this section. Extending it
            # must not add a new command that resets the already occupied earlier bars.
            for b in reversed(range(bi)):
                for slot in reversed(self._slots((si, pi, b), tone)):
                    if slot.syllable and slot.syllable.origin:
                        return [slot.syllable.origin[:2]]
        return owners

    def voice(self, key, tone=0):
        entries = self._owners(key, tone)
        singer = self._entry(entries[0])[2] if entries else None
        return _singer(singer)

    def _cell(self, key, melody, bar, lanes):
        settings = self.score.section_settings[key[0]]
        pitches, words = [], []
        for slot in lanes[0]:
            if slot.continuation or slot.inline:
                continue
            ev = bar.events[slot.event]
            notes = [ev.midi] if isinstance(ev, NoteEvent) else ev.midis
            pitches.append("/".join(midi_to_note_name(n) for n in notes))
            words.append(_word(slot))
        events = tuple(tuple(s.event for s in row if not s.continuation and not s.inline) for row in lanes)
        return Cell(melody, tuple(pitches), tuple(words), sum(e.duration_beats for e in bar.events),
                    0 if settings.no_bar_check else settings.beat_numerator, self.voice(key), events)

    def drum_offset(self, number, part, typed):
        """Keep octave tags from outside the editable portion of the bar."""
        si, bi = self.bars[number - 1]
        start, _end = self._bounds((si, part, bi))
        return drum_octave_offset(self.source[self.lines[si][part].start:start] + typed)

    def cell(self, number, part, melody=None):
        si, bi = self.bars[number - 1]
        key = si, part, bi
        a, b = self._bounds(key)
        written = self.source[a:b]
        if melody is None or melody == written:
            return self._cell(key, written, self.score.sections[si][part].bars[bi], self.lanes[key])
        if not melody.strip() or any(c in melody for c in "|｜&\\\n") or "//" in melody:
            raise ValueError(_("只需输入本小节的音符，休止用 0。"))
        # Parse a single voice for live feedback, retaining octave scopes, ties and chord tags.
        line = self.lines[si][part]
        settings = self.score.section_settings[si]
        # The edited section may inherit [drums] from a preceding section.
        drum = self.score.section_part_instruments[si].get(part) == "drums"
        key_name = "0" if drum else settings.tonality
        header = rf"\tonality{{{key_name}}}\beat{{{settings.beat_numerator}/{settings.beat_denominator}}}"
        fragment = self.source[line.start:a] + melody + self.source[b:line.end]
        if r"\define{" in self.source or (si and re.search(r"\b8\b", fragment)):
            trial = parse(self.source[:a] + melody + self.source[b:], previous=self.score)
            target = key
        else:
            trial = parse(header + "\n" + fragment)
            target = 0, 0, bi
        try:
            bars = trial.sections[target[0]][target[1]].bars
            if len(bars) != len(self.score.sections[si][part].bars):
                raise IndexError
            return self._cell(key, melody, bars[bi], lyric_lanes(trial)[target])
        except (IndexError, KeyError):
            raise ValueError(_("小节结构有变化，请检查音符和括号。")) from None

    def phrases(self, number, part):
        """Group editable cells by pitch and original command so a mid-bar duet survives edits."""
        si, bi = self.bars[number - 1]
        key = si, part, bi
        self._bounds(key)
        result = []
        for tone, slots in enumerate(self.lanes[key]):
            refs = self._owners(key, tone)
            groups = {}
            for slot in slots:
                if slot.continuation or slot.inline:
                    continue
                origin = slot.syllable.origin if slot.syllable else None
                ref = origin[:2] if origin else refs[-1] if refs else None
                groups.setdefault(ref, []).append(slot)
            if not groups:
                groups[refs[0] if refs else None] = []
            for ref, group in groups.items():
                voice, volume = "", 60
                if ref:
                    _, _, singer, _, volume = self._entry(ref)
                    voice = _singer(singer)
                result.append(LyricPhrase(part, tone, voice, volume, tuple(s.event for s in group),
                                          tuple(_word(s) for s in group), ref))
        return tuple(result)

    def write_lyrics(self, number, part, phrases):
        """Commit all parallel rows together. The source of every field must still match."""
        si, bi = self.bars[number - 1]
        key = si, part, bi
        original = self.phrases(number, part)
        phrases = tuple(phrases)
        if original == phrases:
            return self
        if len(original) != len(phrases):
            raise ValueError(_("请按新旋律重新对齐歌词。"))
        changed = set()
        for old, new in zip(original, phrases):
            if ((old.part, old.melody, old.ref, old.events) != (new.part, new.melody, new.ref, new.events)
                    or len(new.words) != len(old.words)):
                raise ValueError(_("请按新旋律重新对齐歌词。"))
            if new != old:
                changed.add(new.melody)
        edits = []
        for tone in sorted(changed):
            rows = [row for row in phrases if row.melody == tone]
            options = {row.ref: (row.voice, row.volume) for row in rows}
            words = [w for row in rows for w in row.words]
            edits.extend(self._word_edits(key, words, tone=tone, options=options))
        updated = self._rebuild(_apply(self.source, edits))
        if updated.bars != self.bars:
            raise ValueError(_("小节结构有变化，请检查音符和括号。"))
        def signature(rows):
            return [(r.melody, r.events, r.words, r.voice, r.volume) for r in rows]
        if signature(updated.phrases(number, part)) != signature(phrases):
            raise ValueError(_("歌词未能对齐，已保留原文本。"))
        return updated

    def _word_edits(self, key, words, voice=None, *, tone=0, options=None):
        """Splice words into their own pitch stream. Never concatenate different chord tones."""
        si, pi, bi = key
        slots = self._slots(key, tone)
        owners = self._owners(key, tone)
        old = [slot for slot in slots if not slot.continuation and not slot.inline]
        settings = dict(options or {})
        if voice is not None:
            ref = owners[0] if owners else None
            settings[ref] = voice, self._entry(ref)[4] if ref else 60
        for singer, volume in settings.values():
            if singer not in ("", "teto", *SYNTHV_VOICES) and not re.fullmatch(r"[0-9]{1,10}", singer):
                raise ValueError(_("请选择歌手，或输入 VOICEVOX 的数字 ID。"))
            if not isinstance(volume, int) or not 0 <= volume <= 150:
                raise ValueError(_("音量应为 0 到 150 的整数。"))
        if any(any(c in word for c in "/{}\\\n\r") for word in words):
            raise ValueError(_("每格填写一个音节，不能含斜杠或大括号。"))
        filled = [w.strip() or "_" for w in words]
        preceding = [slot for b in range(bi) for slot in self._slots((si, pi, b), tone)]
        if not owners:
            singer, volume = settings.get(None, ("", 60))
            if not any(words) and not singer and volume == 60:
                return []
            used = sum(not slot.inline and not slot.continuation for slot in preceding)
            line = _lyric_line(["_"] * used + filled, pi, singer, tone, volume)
            start = self.lines[si][0].start
            return [(start, start, line + "\n")]

        replacements = {}
        for ref in owners:
            if ref not in self.commands:
                raise ValueError(_("请在文本中修改宏定义里的歌词。"))
            replacements[ref] = list(self._entry(ref)[1])
        if len(old) == len(words):
            # Preserve explicit dashes on tied notes and all transitions between singers.
            missing = 0
            for slot in reversed(preceding):
                if slot.syllable and slot.syllable.origin:
                    break
                if not slot.inline and not slot.continuation:
                    missing += 1
            # Changing only a control must not extend the written phrase with gaps.
            end = len(old)
            while end and not old[end - 1].syllable and filled[end - 1] == "_":
                end -= 1
            for slot, word in zip(old[:end], filled):
                if slot.syllable and slot.syllable.origin:
                    s, e, n = slot.syllable.origin
                    replacements[s, e][n] = word
                else:
                    replacements[owners[-1]].extend(["_"] * missing + [word])
                missing = 0
        else:
            if len(owners) != 1:
                raise ValueError(_("本小节跨越多条歌词指令，请在文本中调整音符数量。"))
            ref = owners[0]
            indices = [slot.syllable.origin[2] for slot in slots if slot.syllable and slot.syllable.origin]
            group = replacements[ref]
            if indices:
                group[min(indices):max(indices)+1] = filled
            else:
                before = [s.syllable.origin[2] for s in preceding
                          if s.syllable and s.syllable.origin and s.syllable.origin[:2] == ref]
                start = max(before) + 1 if before else 0
                missing = 0
                for slot in reversed(preceding):
                    if slot.syllable and slot.syllable.origin:
                        break
                    if not slot.inline and not slot.continuation:
                        missing += 1
                group[start:start] = ["_"] * missing + filled

        edits = []
        for ref, new in replacements.items():
            match = self.commands[ref]
            part, original, singer, melody, volume = self._entry(ref)
            params = _singer(singer), volume
            new_voice, new_volume = settings.get(ref, params)
            if params != (new_voice, new_volume):
                # A gain change should preserve a named singer macro and hand-spaced syllables.
                written = [match[1]] if new == original else new
                label = match[3] if new_voice == params[0] and match[3] else new_voice
                edits.append((*match.span(), _lyric_line(written, part, label, melody, new_volume)))
            elif original != new:
                edits.append((*match.span(1), "/".join(new)))
        return edits

    def write(self, number, part, melody, words, voice):
        return self.write_many(number, {part: (melody, words, voice)})

    def _harmony_edits(self, key, old, new):
        """A new chord tone needs a gap in its own stream, including before its first word."""
        edits = []
        for tone in range(1, max(old.tones, new.tones)):
            before = old.events[tone] if tone < old.tones else ()
            after = new.events[tone] if tone < new.tones else ()
            if len(before) == len(after) or not self._owners(key, tone):
                continue
            assigned = {s.event: _word(s) for s in self._slots(key, tone)
                        if not s.inline and not s.continuation}
            if any(word and event not in after for event, word in assigned.items()):
                raise ValueError(_("将移除已配词的和弦音。请先在「配词对齐」中清空对应音节。"))
            edits.extend(self._word_edits(key, [assigned.get(event, "") for event in after], tone=tone))
        return edits

    def _protect_boundary(self, result, number, parts, *, inserted=False):
        """If the following tie breaks, its new attack must not take a later syllable."""
        if number >= len(self.bars):
            return result
        si, bi = self.bars[number]
        if not bi:
            return result
        changes = {}
        for part in parts:
            key = si, part, bi
            target = si, part, bi + int(inserted)
            for tone, old in enumerate(self.lanes.get(key, ())):
                new = result._slots(target, tone)
                if not (old and new and old[0].event == new[0].event == 0):
                    continue
                prev, now = old[0], new[0]
                if prev.continuation == now.continuation:
                    continue
                if now.continuation:
                    if prev.text and prev.text != "_" and not is_hold_lyric(prev.text):
                        raise ValueError(_("下一小节的首音已有歌词，无法把它改成延音。"))
                    if prev.text != "_":
                        continue
                    # Replace the old gap by an explicit tie dash. It would otherwise
                    # occupy the next syllable position after the new continuation.
                    following = (s for b in range(target[2], len(result.score.sections[si][part].bars))
                                 for s in result._slots((si, part, b), tone) if s.syllable and s.syllable.origin)
                    first = next(following, None)
                    if not first or first.text != "_":
                        continue
                    origin = first.syllable.origin
                elif now.inline or not now.syllable or not now.syllable.origin:
                    continue
                else:
                    origin = now.syllable.origin
                ref, n = origin[:2], origin[2]
                if ref not in result.commands:
                    raise ValueError(_("请在文本中修改宏定义里的歌词。"))
                words = changes.setdefault(ref, list(result._entry(ref)[1]))
                if now.continuation:
                    words[n] = "-"
                elif is_hold_lyric(words[n]):
                    words[n] = "_"
                else:
                    words.insert(n, "_")
        if changes:
            edits = [(*result.commands[ref].span(1), "/".join(words)) for ref, words in changes.items()]
            result = result._rebuild(_apply(result.source, edits))
        return result

    def write_many(self, number, updates, names=None):
        """Validate all parts before publishing a single undoable text change."""
        si, bi = self.bars[number - 1]
        edits = []
        changed_parts = set()
        for part, (melody, words, voice) in updates.items():
            key = si, part, bi
            a, b = self._bounds(key)
            old = self.cell(number, part)
            new = self.cell(number, part, melody)
            if len(new.pitches) != len(words):
                raise ValueError(_("请按新旋律重新对齐歌词。"))
            if melody != old.melody:
                if "//" in old.melody or "\n" in old.melody:
                    raise ValueError(_("请在文本中修改含注释或换行的小节。"))
                edits.append((a, b, melody))
                edits.extend(self._harmony_edits(key, old, new))
                changed_parts.add(part)
            if tuple(words) != old.words or voice != old.voice:
                edits += self._word_edits(key, words, voice)
        source = _apply(self.source, edits)
        if names:
            source = self._rename(source, names)
        if source == self.source:
            return self
        result = self._rebuild(source)
        if result.bars != self.bars:
            raise ValueError(_("小节结构有变化，请检查音符和括号。"))
        result = self._protect_boundary(result, number, changed_parts)
        for part, (_, words, _) in updates.items():
            if result.cell(number, part).words != tuple(words):
                raise ValueError(_("歌词未能对齐，已保留原文本。"))
        return result

    @staticmethod
    def _rename(source, names):
        changes = []
        tags = {int(m[1]): m for m in _TRACK.finditer(source)}
        additions = []
        for pi, raw in sorted(names.items()):
            name = raw.strip()
            if "\n" in name or "\r" in name:
                raise ValueError(_("声部名只能写一行。"))
            if pi in tags:
                match = tags[pi]
                if name:
                    changes.append((*match.span(2), name))
                else:
                    end = match.end()
                    if source.startswith("\n", end):
                        end += 1
                    changes.append((match.start(), end, ""))
            elif name:
                additions.append(f"// @track {pi} {name}\n")
        return "".join(additions) + _apply(source, changes)

    def insert_bar(self, number):
        """Insert after the chosen measure, leaving meter/tempo commands in place."""
        si, bi = self.bars[number - 1]
        edits = []
        rest = _rest(self.score.section_settings[si])
        for pi, line in enumerate(self.lines[si]):
            count = len(self.score.sections[si][pi].bars)
            _, end = self.ranges[si, pi, min(bi, count - 1)]
            extra = max(1, bi + 2 - count)
            insert = ("| " + rest + " ") * extra
            if end == line.end:
                insert += "|"
            edits.append((end, end, insert))
        result = BarBook(_apply(self.source, edits))
        if len(result.bars) != len(self.bars) + 1:
            raise ValueError(_("请在文本中调整反复记号内的小节数量。"))
        return self._protect_boundary(result, number, range(len(self.lines[si])), inserted=True)

    def add_track(self, kind):
        """Append the same part number to every section, padding shorter sections with rests."""
        vocal = kind in (*SYNTHV_VOICES, "teto") or kind.isdecimal()
        if not vocal and kind not in VALID_INSTRUMENT_TAGS:
            raise ValueError(_("未知音色"))
        track = max(map(len, self.lines), default=0)
        if not self.bars:
            rest = _rest(self.score.settings)
            line = _track_line(1, rest, "" if vocal else kind)
            if vocal:
                line = _lyric_line([], 0, kind) + "\n" + line
            return BarBook(self.source.rstrip() + ("\n\n" if self.source.strip() else "") + line + "\n")
        edits = []
        for si, lines in enumerate(self.lines):
            width = max(len(p.bars) for p in self.score.sections[si])
            rest = _rest(self.score.section_settings[si])
            header = _lyric_line([], track, kind) + "\n" if vocal else ""
            start = lines[0].start
            if not self.source.startswith("&", start):
                header += "& "
            if header:
                edits.append((start, start, header))
            end = self.source.find("\n", lines[-1].end)
            if end < 0:
                end = len(self.source)
            padding = [_track_line(width, rest, "") for _ in range(track - len(lines))]
            new = _track_line(width, rest, "" if vocal else kind)
            edits.append((end, end, "\n" + "\n".join(padding + [new])))
        result = BarBook(_apply(self.source, edits))
        if len(result.bars) != len(self.bars) or any(len(parts) != track + 1 for parts in result.lines):
            raise ValueError(_("新增音轨无法对齐，已保留原文本。"))
        return result
