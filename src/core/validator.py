"""
简谱验证：负责解析入口，调用 parser 并收集错误与警告。
错误由 parser 抛出 ParseError，validator 负责捕获并格式化为 Diagnostic。
"""
import re
from dataclasses import dataclass
from src.core.mix import MixError, parse_mix

from src.core.parser import (
    parse as _parse,
    ParseError,
    ParsedScore,
    _strip_comments,
    _extract_and_expand_defines_with_mapping,
    _parse_global,
    _tonality_to_semitones,
    VALID_INSTRUMENT_TAGS,
    VOLUME_MAP,
    NoteEvent,
    ChordEvent,
)
from src.utils.chord_symbols import parse_chord_symbol
from src.utils.track_visibility import SCORE_COMMENT


def _build_stripped_to_raw_mapping(raw_text: str) -> list[int]:
    """构建 stripped 位置到 raw 位置的映射。stripped 与 parser 去注释后一致。"""
    mapping: list[int] = []
    i = 0
    for comment in SCORE_COMMENT.finditer(raw_text):
        mapping.extend(range(i, comment.start()))
        i = comment.end()
    mapping.extend(range(i, len(raw_text)))
    return mapping


@dataclass
class Diagnostic:
    """诊断信息"""
    line: int
    column: int
    message: str
    level: str  # "error" | "warning"
    start_pos: int | None = None
    end_pos: int | None = None


def _pos_to_line_col(text: str, pos: int) -> tuple[int, int]:
    """将字符位置转换为 (行号, 列号)，从 1 开始"""
    pos = max(0, min(pos, len(text)))
    return text.count("\n", 0, pos) + 1, pos - text.rfind("\n", 0, pos)


def _check_bar_duration(text: str, score) -> list[Diagnostic]:
    """检查小节时值是否与拍号一致。支持篇章间不同拍号。按声部行匹配小节位置，避免多声部时错位。"""
    diags: list[Diagnostic] = []
    tol = 0.001

    def bar_duration(bar) -> float:
        total = 0.0
        for ev in bar.events:
            if hasattr(ev, "duration_beats"):
                total += ev.duration_beats
        return total

    # 构建 (bar, 该小节应有的拍数) 列表，按篇章、声部顺序
    bars_with_expected: list[tuple] = []
    sections = getattr(score, "sections", None) or ([score.parts] if score.parts else [])
    section_settings = getattr(score, "section_settings", None) or []
    default_beats = float(score.settings.beat_numerator)
    if score.settings.no_bar_check:
        return diags

    for sec_idx, section in enumerate(sections):
        if sec_idx < len(section_settings):
            s = section_settings[sec_idx]
            if s.no_bar_check:
                expected = None
            else:
                expected = float(s.beat_numerator)
        else:
            expected = default_beats
        for part in section:
            for bar in part.bars:
                bars_with_expected.append((bar, expected))

    # 按 parser 相同的结构遍历：sections -> parts -> bars，与 bars_with_expected 顺序一致
    from src.core.parser import _parse_global, _split_sections

    _, rest = _parse_global(text)
    rest_start = text.find(rest) if rest in text else 0
    sections_raw = _split_sections(rest)

    bar_idx = 0
    block_offset = 0
    sec_idx = 0
    for block, part_lines in sections_raw:
        if not part_lines:
            block_in_rest = rest.find(block, block_offset)
            block_offset = (block_in_rest + len(block) + 2) if block_in_rest >= 0 else block_offset
            continue
        if sec_idx >= len(sections):
            break
        block_in_rest = rest.find(block, block_offset)
        if block_in_rest < 0:
            block_in_rest = block_offset
        block_abs_start = rest_start + block_in_rest
        block_offset = block_in_rest + len(block) + 2

        part_line_search = 0
        for part_idx, part_line in enumerate(part_lines):
            if part_idx >= len(sections[sec_idx]):
                break
            part_line_offset = block.find(part_line, part_line_search)
            if part_line_offset < 0:
                part_line_offset = part_line_search
            part_line_abs_start = block_abs_start + part_line_offset

            pipe_positions: list[int] = []
            for j, ch in enumerate(part_line):
                if ch == "|":
                    pipe_positions.append(part_line_abs_start + j)

            part_bars = sections[sec_idx][part_idx].bars
            for bar_idx_in_part in range(len(part_bars)):
                if bar_idx >= len(bars_with_expected):
                    break
                bar, beats_per_bar = bars_with_expected[bar_idx]
                if beats_per_bar is not None:
                    dur = bar_duration(bar)
                    tie_adj = getattr(bar, "tie_adjustment", 0.0)
                    effective_dur = dur + tie_adj
                    if abs(effective_dur - beats_per_bar) > tol:
                        # 小节范围：第 i 个小节从第 i 个 | 到第 i+1 个 |（或行尾）
                        i = bar_idx_in_part
                        bar_start = pipe_positions[i] if i < len(pipe_positions) else part_line_abs_start
                        bar_end = (
                            pipe_positions[i + 1]
                            if i + 1 < len(pipe_positions)
                            else part_line_abs_start + len(part_line)
                        )
                        if bar_start < len(text) and text[bar_start] != "|":
                            for off in range(1, 6):
                                if bar_start >= off and text[bar_start - off] == "|":
                                    bar_start -= off
                                    break
                        line, col = _pos_to_line_col(text, bar_start)
                        diags.append(Diagnostic(
                            line, col,
                            f"小节时值不一致：当前 {effective_dur:.2f} 拍，应为 {beats_per_bar:.1f} 拍",
                            "warning",
                            start_pos=bar_start,
                            end_pos=bar_end,
                        ))
                bar_idx += 1

            part_line_search = part_line_offset + len(part_line) + 1

        sec_idx += 1

    # 最后一小节（无结束 | 时）
    if bar_idx < len(bars_with_expected):
        bar, beats_per_bar = bars_with_expected[bar_idx]
        if beats_per_bar is not None:
            dur = bar_duration(bar)
            tie_adj = getattr(bar, "tie_adjustment", 0.0)
            effective_dur = dur + tie_adj
            if abs(effective_dur - beats_per_bar) > tol:
                diags.append(Diagnostic(
                    1, 1,
                    f"小节时值不一致：当前 {effective_dur:.2f} 拍，应为 {beats_per_bar:.1f} 拍",
                    "warning",
                    start_pos=0,
                    end_pos=min(1, len(text)),
                ))
    return diags


def _check_unrecognized(text: str) -> list[Diagnostic]:
    """检查无法识别的音符或记号"""
    diags: list[Diagnostic] = []
    offset = 0
    for line_no, line in enumerate(text.split("\n"), 1):
        line_start_pos = offset
        offset += len(line) + 1
        # Only a digit above 8 can trigger these diagnostics.
        if "9" not in line and line.isascii():
            continue
        if "//" in line:
            line = line[: line.index("//")].rstrip()
        stripped = line.strip()
        if stripped.startswith("\\"):
            continue
        content = stripped[1:].lstrip() if stripped.startswith("&") else line
        col_offset = line.index(content) + 1
        depth = 0
        i = 0
        while i < len(content):
            c = content[i]
            if c in "[(":
                depth += 1
                i += 1
                continue
            if c in "])":
                depth -= 1
                i += 1
                continue
            if depth > 0:
                i += 1
                continue
            if content[i] in " \t\n|":
                i += 1
                continue
            j = i
            while j < len(content) and content[j] not in " \t\n|[]()":
                j += 1
            tok = content[i:j]
            if tok:
                start_p = line_start_pos + (col_offset - 1) + i
                end_p = start_p + len(tok)
                if re.match(r"^[#b^.]*9([.-_~/]|$)", tok):
                    diags.append(Diagnostic(line_no, col_offset + i, f"无法识别的音符「{tok}」：简谱仅支持 1-7", "warning", start_p, end_p))
                elif re.match(r"^[#b^.]*\d", tok):
                    num = re.search(r"\d", tok)
                    if num:
                        d = int(tok[num.start()])
                        if d > 8:
                            diags.append(Diagnostic(line_no, col_offset + i + num.start(), f"无法识别的音符「{tok}」：简谱仅支持 0-7，8 表示重复上小节", "warning", start_p, end_p))
            i = j
    return diags


VOICEVOX_UNREACHABLE_MSG = "VOICEVOX 引擎未连接：请确认 voicevox_engine 已启动（默认端口 50021）"
_VOICEVOX_LYRICS = re.compile(r"\\lyrics\{[^{}]*\}\{\d+\}\{\s*([+-]?\d+)\s*\}", re.I)


def _has_voicevox_usage(text: str) -> bool:
    """只有使用数字音色 ID 的歌唱和朗读需要连接 VOICEVOX。"""
    if _VOICEVOX_LYRICS.search(text):
        return True
    # \tts{text}{lang}{voice_id} 需 {lang}{voice_id}
    if re.search(r"\\tts\{[^{}]*\}\{[^{}]+\}\{\s*[+-]?\d+\s*\}", text, re.I):
        return True
    return False


def _check_voicevox_connection(text: str) -> tuple[list[Diagnostic], bool]:
    """检查 VOICEVOX 连接。返回 (diags, connected)。当内容无 voicevox 用法时 connected=True。"""
    diags: list[Diagnostic] = []
    if not _has_voicevox_usage(text):
        return diags, True
    try:
        from src.voice.voicevox_client import fetch_singers, VOICEVOX_BASE
    except ImportError:
        return diags, True
    try:
        fetch_singers(VOICEVOX_BASE)
        return diags, True
    except Exception:
        try:
            from src.voice.voicevox_client import get_voicevox_connection_hint
            msg = get_voicevox_connection_hint()
        except Exception:
            msg = VOICEVOX_UNREACHABLE_MSG
        diags.append(Diagnostic(1, 1, msg, "warning", None, None))
        return diags, False


def _check_lyrics_singing_support(text: str, score: ParsedScore) -> list[Diagnostic]:
    """检查 \\lyrics 中的 voice_id 是否支持歌唱。连接不上引擎时静默跳过。"""
    diags: list[Diagnostic] = []
    voice_ids = [
        voice_id for section in score.section_lyrics
        for _, _, voice_id, _, _ in section if isinstance(voice_id, int)
    ]
    if not voice_ids:
        return diags
    try:
        from src.voice.voicevox_client import fetch_singers, VOICEVOX_BASE
    except ImportError:
        return diags
    try:
        singers = fetch_singers(VOICEVOX_BASE)
    except Exception:
        return diags  # 连接失败时静默跳过（连接警告由 _check_voicevox_connection 处理）
    singing_ids = {st.get("id") for s in singers for st in s.get("styles", []) if st.get("id") is not None}
    if not singing_ids:
        return diags
    unsupported = next((v for v in voice_ids if v not in singing_ids), None)
    if unsupported is None:
        return diags
    m = next((m for m in _VOICEVOX_LYRICS.finditer(text) if m.group(1) == str(unsupported)), None)
    if m:
        line, col = _pos_to_line_col(text, m.start())
        diags.append(Diagnostic(
            line, col,
            f"所选音色（style_id: {unsupported}）不支持歌唱，将使用默认歌唱角色。请查阅VOICEVOX面板。",
            "warning",
            m.start(),
            m.end(),
        ))
    else:
        diags.append(Diagnostic(1, 1, "所选音色可能不支持歌唱，将使用默认歌唱角色。请查阅VOICEVOX面板。", "warning", 0, 0))
    return diags


def _check_instrument_range(score: ParsedScore, text: str) -> list[Diagnostic]:
    """检查各声部音符是否在指定乐器音域内。超出则报错。"""
    diags: list[Diagnostic] = []
    try:
        from src.instruments.instrument_registry import (
            can_play_note, can_play_chord, guitar_bank_available, midi_to_note_name,
        )
    except ImportError:
        return diags

    sections = getattr(score, "sections", None) or ([score.parts] if score.parts else [])
    section_part_instruments = getattr(score, "section_part_instruments", None) or []

    # 计算各篇章在原文中的起始位置（按 \n\n 分块）
    section_starts: list[int] = []
    pos = 0
    blocks = []
    depth = 0
    for i, c in enumerate(text + "\n\n"):
        if c == "\n" and i + 1 < len(text) + 2 and text[i : i + 2] == "\n\n" and depth == 0:
            chunk = text[pos:i].strip()
            if chunk:
                blocks.append((pos, chunk))
            pos = i + 2
            while pos < len(text) and text[pos] in "\n\t ":
                pos += 1
        elif c in "[(":
            depth += 1
        elif c in "])":
            depth -= 1
    if pos < len(text) and text[pos:].strip():
        blocks.append((pos, text[pos:].strip()))

    has_recordings = None
    for sec_idx, section in enumerate(sections):
        part_instruments = (
            section_part_instruments[sec_idx]
            if sec_idx < len(section_part_instruments)
            else {}
        )
        section_pos = blocks[sec_idx][0] if sec_idx < len(blocks) else 0

        for part_idx, part in enumerate(section):
            instrument = part_instruments.get(part_idx, "grand_piano")
            recorded = instrument == "guitar" and score.mix.guitar_source(part_idx) == "shiny"
            if recorded and has_recordings is None:
                has_recordings = guitar_bank_available("guitar")

            for bar_index, bar in enumerate(part.bars):
                for ev in bar.events:
                    if instrument == "drums" and isinstance(ev, (NoteEvent, ChordEvent)):
                        midis = [ev.midi] if isinstance(ev, NoteEvent) else ev.midis
                        missing = [m for m in midis if not can_play_note(instrument, m)]
                        if missing:
                            # Resolve the exact drum bar only for a diagnostic.
                            from src.utils.bar_utils import score_ranges
                            start, end = score_ranges(score, text).get(
                                (sec_idx, part_idx, bar_index), (section_pos, section_pos + 1))
                            line, col = _pos_to_line_col(text, start)
                            keys = ", ".join(map(str, missing))
                            return [Diagnostic(line, col, f"[drums] 缺少鼓件 MIDI {keys} 的采样，请检查鼓谱图例或音色库。",
                                               "error", start, end)]
                        continue
                    if isinstance(ev, NoteEvent):
                        if not can_play_note(instrument, ev.midi, recorded=recorded and has_recordings):
                            note_name = midi_to_note_name(ev.midi)
                            line, col = _pos_to_line_col(text, section_pos)
                            diags.append(Diagnostic(
                                line, col,
                                f"音符 {note_name}（MIDI {ev.midi}）超出 [{instrument}] 音域，无法弹奏",
                                "error",
                                section_pos,
                                section_pos + 1,
                            ))
                            return diags  # 先报第一个错误，避免刷屏
                    elif isinstance(ev, ChordEvent):
                        if not can_play_chord(instrument, ev.midis, recorded=recorded and has_recordings):
                            note_names = " ".join(midi_to_note_name(m) for m in ev.midis)
                            line, col = _pos_to_line_col(text, section_pos)
                            diags.append(Diagnostic(
                                line, col,
                                f"和弦 {note_names} 超出 [{instrument}] 音域，无法弹奏",
                                "error",
                                section_pos,
                                section_pos + 1,
                            ))
                            return diags

    return diags


def _check_duplicate_defines(text: str) -> list[Diagnostic]:
    """检查同一 define 名出现多种不同内容，视为错误；相同内容重复定义则警告。"""
    diags: list[Diagnostic] = []
    seen: dict[str, tuple[str, int, int]] = {}  # key -> (value, line, col)
    for m in re.finditer(r"\\define\{([^{}]+)\}\{([^{}]*)\}\s*", text, re.I):
        key = m.group(1).strip()
        val = m.group(2)
        if not key:
            continue
        line, col = _pos_to_line_col(text, m.start())
        if key in seen:
            prev_val, prev_line, prev_col = seen[key]
            if prev_val != val:
                diags.append(Diagnostic(
                    line, col,
                    f"重复定义 \\define{{{key}}}{{...}}：已存在不同内容，请使用 {key}_1、{key}_2 等区分",
                    "error",
                    m.start(),
                    m.end(),
                ))
            else:
                diags.append(Diagnostic(
                    line, col,
                    f"冗余定义 \\define{{{key}}}{{...}}：与第 {prev_line} 行重复，可删除",
                    "warning",
                    m.start(),
                    m.end(),
                ))
        else:
            seen[key] = (val, line, col)
    return diags


def _is_valid_bracket_content(inner: str, at_line_start: bool, tonality_offset: int = 0) -> bool:
    """判断方括号内容是否可解析：乐器、记号或和弦符号。"""
    s = inner.strip().lower()
    if not s:
        return False
    if at_line_start and s in VALID_INSTRUMENT_TAGS:
        return True
    if s in VOLUME_MAP:
        return True
    if s in ("crescendo", "c", "decrescendo", "d"):
        return True
    if re.match(r"^(distortion|drive):\d+$", s):
        return True
    if s in ("deviation explicit on", "deviation explicit off"):
        return True
    if s in ("8vb", "8va", "15va", "15vb"):
        return True
    if re.match(r"^[+-]?[35]$", s.replace(" ", "")):
        return True
    if s in ("dc", "fine", "a", "arpeggio", "r"):
        return True
    if s in ("tr", "tr+", "tr-", "gliss"):
        return True
    if parse_chord_symbol(inner.strip(), tonality_offset):
        return True
    return False


def _check_unparseable_brackets(
    text: str,
    expanded: str,
    expanded_to_stripped: list[int],
    stripped_to_raw: list[int],
    tonality_offset: int,
) -> list[Diagnostic]:
    """检查展开后文本中无法解析的方括号内容，视为错误。"""
    diags: list[Diagnostic] = []
    valid = {}

    def expanded_pos_to_raw(exp_pos: int) -> int:
        if exp_pos >= len(expanded_to_stripped):
            return stripped_to_raw[-1] if stripped_to_raw else 0
        st = expanded_to_stripped[exp_pos]
        if st >= len(stripped_to_raw):
            return stripped_to_raw[-1] if stripped_to_raw else 0
        return stripped_to_raw[st]

    for m in re.finditer(r"\[([^\[\]]+)\]", expanded):
        inner = m.group(1).strip()
        if not inner:
            continue
        exp_start, exp_end = m.start(), m.end()
        line_start = expanded.rfind("\n", 0, exp_start) + 1
        prefix = expanded[line_start:exp_start]
        at_line_start = not any(c in prefix for c in "|()0123456789")
        key = inner, at_line_start
        if key not in valid:
            valid[key] = _is_valid_bracket_content(inner, at_line_start, tonality_offset)
        if not valid[key]:
            raw_start = expanded_pos_to_raw(exp_start)
            raw_end = expanded_pos_to_raw(exp_end - 1) + 1
            line, col = _pos_to_line_col(text, raw_start)
            diags.append(Diagnostic(
                line, col,
                f"无法解析的方括号内容「[{inner}]」：既不是乐器/记号，也不是和弦符号或 define",
                "error",
                raw_start,
                raw_end,
            ))
    return diags


def _check_fullwidth(text: str) -> list[Diagnostic]:
    """只检查谱面，允许在注释和声部名中使用全角标点。"""
    diags: list[Diagnostic] = []
    line_start = 0
    for line_no, line in enumerate(text.split("\n"), 1):
        for match in re.finditer(r"[\uFF01-\uFF5E\u3000]", line.partition("//")[0]):
            col, c = match.start() + 1, match[0]
            pos = line_start + col - 1
            diags.append(Diagnostic(line_no, col, f"全角字符「{c}」", "warning", pos, pos + 1))
        line_start += len(line) + 1
    return diags


def parse(text: str):
    """
    解析简谱，返回 ParsedScore。
    错误由 parser 抛出 ParseError。
    """
    return _parse(text)


def _map_expanded_pos_to_raw(
    expanded_pos: int,
    expanded_to_stripped: list[int],
    stripped_to_raw: list[int],
) -> int:
    """将展开后文本的位置映射回原始文本位置"""
    if not stripped_to_raw:
        return 0
    if expanded_pos < 0:
        return 0
    if expanded_pos >= len(expanded_to_stripped):
        return stripped_to_raw[-1]
    stripped_idx = expanded_to_stripped[expanded_pos]
    if stripped_idx >= len(stripped_to_raw):
        return stripped_to_raw[-1]
    return stripped_to_raw[stripped_idx]


def validate(text: str, *, previous: ParsedScore | None = None) -> tuple[ParsedScore | None, list[Diagnostic]]:
    """
    负责解析入口：调用 parser，捕获 ParseError，收集错误与警告。
    返回 (ParsedScore | None, list[Diagnostic])。
    若解析成功，返回 (score, diagnostics)；若解析失败，返回 (None, diagnostics)。
    错误位置会从 define 展开后的文本映射回原始文本，保证行号与跳转准确。
    """
    diags: list[Diagnostic] = []
    score = None
    stripped = _strip_comments(text)
    expanded, expanded_to_stripped = _extract_and_expand_defines_with_mapping(stripped)
    stripped_to_raw = _build_stripped_to_raw_mapping(text)

    diags.extend(_check_duplicate_defines(text))
    settings_for_tonality, _ = _parse_global(expanded)
    tonality_offset = _tonality_to_semitones(settings_for_tonality.tonality)
    diags.extend(_check_unparseable_brackets(text, expanded, expanded_to_stripped, stripped_to_raw, tonality_offset))

    try:
        score = _parse(expanded, expand_defines=False, previous=previous)
        score.mix = parse_mix(text)
    except MixError as exc:
        line, column = _pos_to_line_col(text, exc.start)
        diags.append(Diagnostic(line, column, str(exc), "error", exc.start, exc.end))
        return None, diags
    except ParseError as e:
        start_pos = e.start_pos
        end_pos = e.end_pos
        if start_pos is not None and end_pos is not None:
            start_pos = _map_expanded_pos_to_raw(start_pos, expanded_to_stripped, stripped_to_raw)
            end_pos = _map_expanded_pos_to_raw(end_pos - 1, expanded_to_stripped, stripped_to_raw) + 1
        line, column = _pos_to_line_col(text, start_pos) if start_pos is not None else (e.line, e.column)
        diags.append(Diagnostic(
            line, column, e.message, "error",
            start_pos, end_pos,
        ))
        return None, diags
    except Exception as e:
        pos = 0
        lines = text.split("\n")
        if lines:
            pos = sum(len(ln) + 1 for ln in lines[:-1])
        diags.append(Diagnostic(1, 1, f"解析错误：{e}", "error", pos, min(pos + 1, len(text))))
        return None, diags

    if score:
        music_diags = _check_bar_duration(expanded, score) + _check_instrument_range(score, expanded)
        for d in music_diags:
            if d.start_pos is not None and d.end_pos is not None:
                raw_start = _map_expanded_pos_to_raw(d.start_pos, expanded_to_stripped, stripped_to_raw)
                raw_end = _map_expanded_pos_to_raw(d.end_pos - 1, expanded_to_stripped, stripped_to_raw) + 1
                d.start_pos = raw_start
                d.end_pos = raw_end
                d.line, d.column = _pos_to_line_col(text, raw_start)
        diags.extend(music_diags)
        conn_diags, connected = _check_voicevox_connection(expanded)
        diags.extend(conn_diags)
        if connected:
            diags.extend(_check_lyrics_singing_support(text, score))
    diags.extend(_check_unrecognized(text))
    diags.extend(_check_fullwidth(text))
    diags.sort(key=lambda d: (d.line, d.column))
    return score, diags
