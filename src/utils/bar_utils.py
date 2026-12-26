"""小节高亮与预览。时间取自播放器，字符位置取自用户编辑的谱面。"""
from bisect import bisect_right
from functools import lru_cache
import re
from typing import NamedTuple

from src.core.parser import (
    _extract_and_expand_defines_with_mapping, _extract_lyrics, _parse_global, _split_sections,
    _strip_comments, parse, ParsedScore,
)
from src.core.scheduler import bar_intervals, schedule_segments
from src.core.validator import _build_stripped_to_raw_mapping


def drum_octave_offset(prefix: str) -> int:
    """Semitones in effect at the caret, even in a partially typed bar.

    Drum IDs ignore key signatures but do follow octave markings. Plain
    markers persist within the part and scoped ones end at their matching ).
    """
    source = re.split(r"\n[ \t]*\n|&", _strip_comments(prefix))[-1]
    shifts = {"8va": 12, "8vb": -12, "15va": 24, "15vb": -24}
    offset, stack = 0, []
    for match in re.finditer(r"\[(8va|8vb|15va|15vb)\](\s*\()?|[()]", source, re.I):
        if match[1]:
            if match[2]:
                stack.append(offset)
            offset += shifts[match[1].lower()]
        elif match[0] == "(":
            stack.append(offset)
        elif stack:
            offset = stack.pop()
    return offset


def _pipe_positions_at_depth_zero(line: str) -> list[int]:
    """作用域圆括号内的 | 仍为小节线，方括号内的 | 不计。"""
    positions = []
    depth = 0
    for i, c in enumerate(line):
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
        elif c == "|" and depth == 0:
            positions.append(i)
    return positions


class _VoiceLine(NamedTuple):
    start: int
    end: int
    pipes: tuple[int, ...]  # 原文中的绝对位置，含行尾小节线或虚拟终点

    def span(self, start: int) -> tuple[int, int]:
        i = bisect_right(self.pipes, start)
        end = self.pipes[i] if i < len(self.pipes) else self.end
        return start, end


def _boundaries(line: str) -> list[int]:
    pipes = _pipe_positions_at_depth_zero(line)
    # A leading or trailing bar line is optional. Ignore tag-only prefixes,
    # outer octave scopes and the whitespace between adjacent bar lines.
    prefix = re.match(r"\s*&?\s*(?:\[[^\]]+\]\s*\(?\s*)*", line).end()
    if not pipes or prefix < pipes[0]:
        pipes.insert(0, min(prefix, len(line)))
    tail = pipes[-1] + int(line.startswith("|", pipes[-1]))
    if line[tail:].strip(" \t\r\n)"):
        pipes.append(len(line))
    result = []
    for pos in pipes:
        if result and line[result[-1]] == "|" and not line[result[-1] + 1:pos].strip(" \t\r\n()"):
            result.pop()
        result.append(pos)
    return result


@lru_cache(maxsize=3)
def _source_sections(content: str) -> tuple[tuple[_VoiceLine, ...], ...]:
    """Use parser order, mapping comments, macros and repeated text back to the actual editor."""
    stripped = _strip_comments(content)
    offsets = _build_stripped_to_raw_mapping(content) if stripped != content else range(len(content))
    expanded = stripped
    if r"\define{" in stripped.lower():
        expanded, mapping = _extract_and_expand_defines_with_mapping(stripped)
        offsets = [offsets[i] for i in mapping]
    _, rest = _parse_global(expanded)
    cursor = expanded.find(rest)
    sections = []
    for block, lines in _split_sections(rest):
        parts = []
        if not lines or (len(lines) == 1 and lines[0] == block and not block.startswith("&")):
            notes, _ = _extract_lyrics(_parse_global(block)[1])
            lines = [notes.strip()] if notes.strip() and not notes.lstrip().startswith("\\") else []
        for line in lines:
            start = expanded.find(line, cursor)
            if start < 0 or not line:
                continue
            cursor = start + len(line)
            end = offsets[cursor - 1] + 1
            if content[end - 1:end] == "[":
                close = content.find("]", end)
                if close >= 0:
                    end = close + 1
            pipes = [offsets[start + pos] if pos < len(line) else end for pos in _boundaries(line)]
            parts.append(_VoiceLine(offsets[start], end, tuple(pipes)))
        if parts:
            sections.append(tuple(parts))
    return tuple(sections)


def _played_bar_positions(source: str, line: _VoiceLine, count: int) -> tuple[int, ...]:
    """对齐解析器展开的 :| 反复，不改变用于编辑和预览的原文小节范围。"""
    written = line.pipes[:-1]
    if len(written) >= count:
        return written[:count]
    played = []
    repeat_start = 0
    for start, end in zip(written, line.pipes[1:]):
        if source[start:start + 2] == "|:":
            repeat_start = len(played)
        played.append(start)
        if source[end - 1:end + 1] == ":|":
            played.extend(played[repeat_start:])
            if len(played) > count:
                break
    return tuple(played) if len(played) == count else written


def score_ranges(score: ParsedScore, source: str) -> dict[tuple[int, int, int], tuple[int, int]]:
    """Map (section, part, played bar) to an editable range, including written repeats."""
    result = {}
    for si, (parts, lines) in enumerate(zip(score.sections, _source_sections(source))):
        for pi, (part, line) in enumerate(zip(parts, lines)):
            for bi, start in enumerate(_played_bar_positions(source, line, len(part.bars))):
                result[si, pi, bi] = line.span(start)
    return result


class PlaybackSegment(NamedTuple):
    start: float
    tts_duration: float
    music_duration: float
    bar_starts: tuple[float, ...]  # 相对于音乐起点，单位秒
    positions: tuple[int, ...]
    section_index: int = 0


class PlayingBar(NamedTuple):
    section: int
    bar: int
    position: int
    fraction: float


def build_playback_timeline(
    content: str,
    playback_timing: list[tuple[float, float]] | None = None,
    *,
    source: str | None = None,
    parsed: ParsedScore | None = None, segments=None,
) -> list[PlaybackSegment] | None:
    """按实际播放顺序绑定每段旁白和音乐的时长。source 是展开导入之前的文本。"""
    if source is None:
        source = content
    try:
        if parsed is None:
            parsed = parse(content)
        if segments is None:
            segments = schedule_segments(parsed)
        sections = _source_sections(source)
    except Exception:
        return None
    if not segments:
        return None
    if playback_timing is None or len(playback_timing) != len(segments):
        # 旧调用方没有音频信息时只按乐谱推进，不按文本字数猜测合成时间。
        playback_timing = [(0.0, seg.duration) for seg in segments]

    timeline = []
    start = 0.0
    for seg, (tts_duration, music_duration) in zip(segments, playback_timing):
        index = seg.section_index
        bar_starts, positions = [], []
        if music_duration > 0 and index < len(parsed.sections):
            lines = sections[index] if index < len(sections) else ()
            voices = [_played_bar_positions(source, line, len(part.bars))
                      for line, part in zip(lines, parsed.sections[index])]
            for bar, (seconds, _) in enumerate(bar_intervals(parsed, seg)):
                bar_starts.append(seconds)
                # 某一声部可能提前结束，选仍有该小节的最后一行。
                position = next((voice[bar] for voice in reversed(voices) if bar < len(voice)), -1)
                positions.append(position)
        timeline.append(PlaybackSegment(start, tts_duration, music_duration, tuple(bar_starts), tuple(positions), index))
        start += tts_duration + music_duration
    return timeline


def get_position_for_progress(
    content: str,
    progress: float,
    timeline: list[PlaybackSegment] | None = None,
    actual_total: float | None = None,
) -> int:
    """返回当前播放的小节起点。旁白期间没有播放中的小节，返回 -1。"""
    if not timeline:
        timeline = build_playback_timeline(content)
    if not timeline:
        return -1
    playing = playing_bar(timeline, progress, actual_total)
    return playing.position if playing else -1


def playing_bar(
    timeline: list[PlaybackSegment], progress: float, actual_total: float | None = None,
) -> PlayingBar | None:
    """Locate a played occurrence and its beat fraction, including repeats and real TTS lengths."""
    if not timeline:
        return None
    last = timeline[-1]
    total = actual_total or (last.start + last.tts_duration + last.music_duration)
    elapsed = min(max(progress, 0.0), 1.0) * total + 1e-9
    for seg in reversed(timeline):
        if elapsed < seg.start:
            continue
        music_elapsed = elapsed - seg.start - seg.tts_duration
        if music_elapsed < 0 or not seg.positions:
            return None
        bar = bisect_right(seg.bar_starts, music_elapsed) - 1
        start = seg.bar_starts[bar]
        end = seg.bar_starts[bar + 1] if bar + 1 < len(seg.positions) else seg.music_duration
        fraction = min(1.0, max(0.0, (music_elapsed - start) / max(end - start, 1e-9)))
        return PlayingBar(seg.section_index, bar, seg.positions[bar], fraction)
    return None


def get_bar_ranges_at_cursor(content: str, cursor_pos: int) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """返回当前位置的小节与同篇其他声部的同步小节范围。"""
    if cursor_pos < 0:
        return [], []
    offset = 0
    # Most edits only need the lines between adjacent blank lines. Macros and
    # scopes crossing a blank line still require the full source mapping.
    if len(content) > 4000 and r"\define{" not in content.lower():
        left = content.rfind("\n\n", 0, cursor_pos)
        left = left + 2 if left >= 0 else 0
        right = content.find("\n\n", cursor_pos)
        right = right if right >= 0 else len(content)
        prefix = _strip_comments(content[:left])
        block = _strip_comments(content[left:right])
        if all(s.count("(") == s.count(")") and s.count("[") == s.count("]") for s in (prefix, block)):
            offset, content = left, content[left:right]
            cursor_pos -= offset
    try:
        sections = _source_sections(content)
    except Exception:
        return [], []
    for parts in sections:
        for line in parts:
            if not line.start <= cursor_pos < line.end or len(line.pipes) < 2:
                continue
            bar = min(max(bisect_right(line.pipes, cursor_pos) - 1, 0), len(line.pipes) - 2)
            current = [(offset + line.pipes[bar], offset + line.pipes[bar + 1])]
            together = [(offset + part.pipes[bar], offset + part.pipes[bar + 1])
                        for part in parts if bar + 1 < len(part.pipes)]
            return current, together
    return [], []


def _extract_defines_for_preview(content: str) -> str:
    """从 content 中提取所有 \\define{key}{value}，返回可拼接到预览前的字符串。"""
    define_pattern = re.compile(r"\\define\{([^{}]+)\}\{([^{}]*)\}\s*", re.I)
    parts: list[str] = []
    for m in define_pattern.finditer(content):
        key, value = m.group(1).strip(), m.group(2)
        if key:
            parts.append(f"\\define{{{key}}}{{{value}}}\n")
    return "".join(parts)


def extract_single_bar_for_preview(content: str, bar_start: int, bar_end: int) -> str | None:
    """
    从 content 中提取单小节内容，构建可播放的最小简谱。
    包含：\\define、全局设定、该声部该小节的音色前缀（如 [8vb]([drums][ppp]|）及小节内容。
    """
    bar_text = content[bar_start:bar_end].strip()
    if not bar_text or bar_text == "|":
        return None
    bar_text = bar_text.strip("|").strip()
    if not bar_text:
        return None
    try:
        settings, _ = _parse_global(content)
        tonality = getattr(settings, "tonality", "0")
        beat_num = getattr(settings, "beat_numerator", 4)
        beat_den = getattr(settings, "beat_denominator", 4)
        bpm = getattr(settings, "bpm", 120)
    except Exception:
        tonality, beat_num, beat_den, bpm = "0", 4, 4, 120

    # 音色前缀：从行首到该行第一个小节线 |（含 [8vb]([drums][ppp]|），不含前面小节内容
    line_start = content.rfind("\n", 0, bar_start) + 1
    line_content = content[line_start:]
    if "\n" in line_content:
        line_content = line_content[: line_content.index("\n")]
    pipes = _pipe_positions_at_depth_zero(line_content)
    if pipes and line_content.strip().startswith("&"):
        # 前缀到第一个 |（含），即 & [8vb]([drums][ppp]| 或 & [ff]|
        prefix_len = pipes[0] + 1
        voice_prefix = content[line_start : line_start + prefix_len]
        # bar_content 含前导 |，需去掉以免重复；只取两 pipe 之间的内容
        bar_only = content[bar_start + 1 : bar_end].rstrip()
        # 仅当前缀含 ( 时才用 |) 闭合，否则用 |（如 & [ff]| bar | 无括号）
        close = "|)" if "(" in voice_prefix else "|"
        voice_line = voice_prefix + bar_only + close
    else:
        voice_line = f"| {bar_text} |"

    defines_block = _extract_defines_for_preview(content)
    return (
        f"{defines_block}\\tonality{{{tonality}}}\n\\beat{{{beat_num}/{beat_den}}}\n\\bpm{{{bpm}}}\n"
        f"{voice_line}"
    )
