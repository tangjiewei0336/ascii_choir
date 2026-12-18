"""
事件调度器：将解析结果转为时间轴上的音符事件，支持多声部同步
"""
from dataclasses import dataclass, field
from src.core.parser import ParsedScore, NoteEvent, ChordEvent, RestEvent, BarContent, Part, TTSEvent, GlissEvent, TrillEvent


@dataclass
class ScheduledSegment:
    """调度后的篇章：该篇章前的 TTS + 音符列表（notes 的 start_time 相对于本篇章开始）"""
    tts_before: list[TTSEvent]
    notes: list["ScheduledNote"]
    section_index: int = 0  # 对应 score.section_lyrics 的索引
    duration: float = 0.0  # 包括段尾休止，不含篇章前的 TTS


@dataclass
class ScheduledNote:
    """调度后的音符：开始时间(秒)、时长(秒)、MIDI 列表、音量"""
    start_time: float
    duration: float
    midis: list[int]
    volume: float = 0.6
    part_index: int = 0  # 声部索引，用于歌词合成时筛选旋律
    is_continuation: bool = False  # 连音延续，不重新触发，需与前一音合并
    instrument: str = "grand_piano"  # 音色，由 [cello][guitar] 等标记指定
    distortion: float = 0.0  # 0-1，电吉他失真度，仅 guitar_electric 生效


def _merge_tied_events(
    events_with_start: list[tuple[float, "NoteEvent | ChordEvent | RestEvent | GlissEvent | TrillEvent"]],
) -> list[tuple[float, float, list[int], float, bool, float]]:
    """逐音延续相邻事件共有的音高。新加的和弦音独立起音，也能继续连到下一拍。"""
    result = []
    # 同时起音的琴弦可有不同的终止拍。最后再按终点分组，保留普通和弦的选弦和扫弦。
    groups: list[tuple[float, float, float, dict[int, float]]] = []
    previous: dict[int, dict[int, float]] = {}
    for start_beat, ev in events_with_start:
        if isinstance(ev, (NoteEvent, ChordEvent)):
            pitches = [ev.midi] if isinstance(ev, NoteEvent) else ev.midis
            tied = getattr(ev, "tied_from_prev_midis", []) or pitches
            end = start_beat + ev.duration_beats
            current = {}
            fresh = {}
            for midi in pitches:
                active = previous.get(midi)
                if (ev.tied_from_prev and midi in tied and active is not None
                        and abs(active[midi] - start_beat) < 1e-7):
                    active[midi] = end
                    current[midi] = active
                else:
                    fresh[midi] = end
                    current[midi] = fresh
            if ev.arpeggio and len(fresh) > 1:
                delay = min(0.05, ev.duration_beats / len(fresh))
                for index, midi in enumerate(sorted(fresh)):
                    current[midi] = {midi: end}
                    groups.append((start_beat + index * delay, ev.volume, ev.distortion, current[midi]))
            elif fresh:
                groups.append((start_beat, ev.volume, ev.distortion, fresh))
            previous = current
            continue
        previous = {}
        if isinstance(ev, GlissEvent):
            # 滑音：生成半音序列，快速连续播放模拟滑音效果。每音持续 +50% 改善听感（音符重叠更顺滑）
            lo, hi = min(ev.start_midi, ev.end_midi), max(ev.start_midi, ev.end_midi)
            chromatic = list(range(lo, hi + 1)) if ev.start_midi <= ev.end_midi else list(range(ev.start_midi, ev.end_midi - 1, -1))
            n = len(chromatic)
            if n == 0:
                n = 1
                chromatic = [ev.start_midi]
            step_beats = ev.duration_beats / n
            note_dur = step_beats * 1.5  # 每音持续 +50%，音符重叠更顺滑
            dist = getattr(ev, "distortion", 0.0)
            for idx, m in enumerate(chromatic):
                note_start = start_beat + idx * step_beats
                result.append((note_start, min(note_dur, start_beat + ev.duration_beats - note_start), [m], ev.volume, False, dist))
            continue
        if isinstance(ev, TrillEvent):
            # 颤音：主音与上/下方音快速交替。lower_midi 非空时为下颤音
            n_osc = max(8, int(ev.duration_beats * 8))  # 约每秒 8 次交替 @ 1 beat
            step_beats = ev.duration_beats / n_osc
            alt_midi = ev.lower_midi if ev.lower_midi is not None else ev.upper_midi
            dist = getattr(ev, "distortion", 0.0)
            for idx in range(n_osc):
                m = alt_midi if idx % 2 else ev.main_midi
                note_start = start_beat + idx * step_beats
                result.append((note_start, step_beats, [m], ev.volume, False, dist))
    for start, volume, dist, ends in groups:
        chords: dict[float, list[int]] = {}
        for midi, end in ends.items():
            chords.setdefault(end, []).append(midi)
        for end, pitches in chords.items():
            result.append((start, end - start, pitches, volume, False, dist))
    return sorted(result, key=lambda item: item[0])


def _part_events_to_scheduled(
    part_bars: list[BarContent],
    bar_starts: list[float],
    beats_per_second: float,
    part_index: int = 0,
    instrument: str = "grand_piano",
) -> list[ScheduledNote]:
    """将一声部的所有小节事件转为 ScheduledNote，跨小节连音已合并"""
    events_with_start: list[tuple[float, NoteEvent | ChordEvent | RestEvent]] = []
    for bar_idx, bar in enumerate(part_bars):
        bar_start = bar_starts[bar_idx] if bar_idx < len(bar_starts) else 0.0
        cursor = 0.0
        for ev in bar.events:
            if isinstance(ev, (NoteEvent, ChordEvent, RestEvent, GlissEvent, TrillEvent)):
                events_with_start.append((bar_start + cursor, ev))
            if isinstance(ev, NoteEvent):
                cursor += ev.duration_beats
            elif isinstance(ev, ChordEvent):
                cursor += ev.duration_beats
            elif isinstance(ev, RestEvent):
                cursor += ev.duration_beats
            elif isinstance(ev, GlissEvent):
                cursor += ev.duration_beats
            elif isinstance(ev, TrillEvent):
                cursor += ev.duration_beats
    merged = _merge_tied_events(events_with_start)
    return [
        ScheduledNote(
            start_time=start / beats_per_second,
            duration=dur / beats_per_second,
            midis=midis,
            volume=vol,
            part_index=part_index,
            is_continuation=is_cont,
            instrument=instrument,
            distortion=dist,
        )
        for start, dur, midis, vol, is_cont, dist in merged
    ]


def _bar_events_to_scheduled(
    bar: BarContent,
    start_beat: float,
    beats_per_second: float,
) -> list[ScheduledNote]:
    """单小节事件转 ScheduledNote（用于兼容，跨小节连音需用 _part_events_to_scheduled）"""
    return _part_events_to_scheduled([bar], [start_beat], beats_per_second)


def _align_parts(parts: list[Part]) -> list[list[BarContent]]:
    """
    多声部对齐：按小节对齐，不足的声部用空小节填充。
    返回 aligned[bars][part_index]，即每个小节位置各声部的内容。
    """
    max_bars = max(len(p.bars) for p in parts) if parts else 0
    aligned: list[list[BarContent]] = []
    
    for bar_idx in range(max_bars):
        row = []
        for part in parts:
            if bar_idx < len(part.bars):
                row.append(part.bars[bar_idx])
            else:
                row.append(BarContent(events=[]))
        aligned.append(row)
    
    return aligned


def _get_bar_duration(bar: BarContent, default_beats: float) -> float:
    """计算小节总拍数"""
    total = 0.0
    for ev in bar.events:
        if isinstance(ev, NoteEvent):
            total += ev.duration_beats
        elif isinstance(ev, ChordEvent):
            total += ev.duration_beats
        elif isinstance(ev, RestEvent):
            total += ev.duration_beats
        elif isinstance(ev, GlissEvent):
            total += ev.duration_beats
        elif isinstance(ev, TrillEvent):
            total += ev.duration_beats
    return total if total > 0 else default_beats


def bar_intervals(score: ParsedScore, segment: ScheduledSegment):
    """Music-only [start, end) times, including empty bars and partial DC/Fine passes."""
    i = segment.section_index
    settings = score.section_settings[i] if i < len(score.section_settings) else score.settings
    default = 4.0 if settings.no_bar_check else float(settings.beat_numerator)
    beats = 0.0
    for row in _align_parts(score.sections[i]):
        start = beats * 60 / settings.bpm
        if start >= segment.duration - 1e-9:
            break
        beats += max(_get_bar_duration(item, default) for item in row)
        yield start, min(segment.duration, beats * 60 / settings.bpm)


def _collect_notes_from_aligned(
    aligned: list[list[BarContent]],
    start_beat: float,
    beats_per_second: float,
    default_beats_per_bar: float,
    stop_at_fine: bool = False,
    stop_at_dc: bool = False,
    section_part_instruments: dict[int, str] | None = None,
) -> tuple[list[ScheduledNote], float, bool, bool]:
    """
    从对齐的小节列表收集音符。按声部合并跨小节连音后调度。
    返回 (notes, next_beat, hit_fine, hit_dc)
    """
    # 先确定要处理到哪一小节（fine/dc 可能提前结束）
    bars_to_process: list[list[BarContent]] = []
    global_beat = start_beat
    hit_fine = False
    hit_dc = False
    for bar_row in aligned:
        any_fine = any(getattr(bar, "fine", False) for bar in bar_row)
        any_dc = any(getattr(bar, "dc", False) for bar in bar_row)
        max_bar_beats = max(
            _get_bar_duration(bar, default_beats_per_bar) for bar in bar_row
        )
        bars_to_process.append(bar_row)
        global_beat += max_bar_beats
        if any_fine:
            hit_fine = True
        if any_dc:
            hit_dc = True
        if stop_at_fine and hit_fine:
            break
        if stop_at_dc and hit_dc:
            break
    # 计算每小节的起始拍
    bar_starts: list[float] = [start_beat]
    for bar_row in bars_to_process:
        max_bar_beats = max(
            _get_bar_duration(bar, default_beats_per_bar) for bar in bar_row
        )
        bar_starts.append(bar_starts[-1] + max_bar_beats)
    # 按声部收集并合并连音
    num_parts = len(bars_to_process[0]) if bars_to_process else 0
    notes: list[ScheduledNote] = []
    for part_idx in range(num_parts):
        part_bars = [row[part_idx] for row in bars_to_process]
        inst = (section_part_instruments or {}).get(part_idx, "grand_piano")
        part_notes = _part_events_to_scheduled(
            part_bars, bar_starts[:-1], beats_per_second, part_index=part_idx, instrument=inst
        )
        notes.extend(part_notes)
    return notes, global_beat, hit_fine, hit_dc


def schedule(score: ParsedScore) -> list[ScheduledNote]:
    """兼容接口：返回扁平化的音符列表（不含 TTS，供无 TTS 的简单播放）"""
    segments = schedule_segments(score)
    all_notes: list[ScheduledNote] = []
    t_offset = 0.0
    for seg in segments:
        for n in seg.notes:
            all_notes.append(ScheduledNote(
                start_time=n.start_time + t_offset,
                duration=n.duration,
                midis=n.midis,
                volume=n.volume,
                part_index=n.part_index,
                is_continuation=getattr(n, "is_continuation", False),
                instrument=getattr(n, "instrument", "grand_piano"),
                distortion=getattr(n, "distortion", 0.0),
            ))
        t_offset += seg.duration
    all_notes.sort(key=lambda n: (n.start_time, -len(n.midis)))
    return all_notes


def schedule_segments(score: ParsedScore) -> list[ScheduledSegment]:
    """
    将 ParsedScore 转为篇章列表，每篇章含 TTS（前）和音符。
    支持 [dc] Da Capo 和 [fine] 结束记号。
    """
    segments: list[ScheduledSegment] = []
    section_tts = getattr(score, "section_tts", None) or []

    sections = getattr(score, "sections", None) or ([score.parts] if score.parts else [])
    section_settings = getattr(score, "section_settings", None) or []
    global_beat = 0.0

    for sec_idx, section in enumerate(sections):
        if not section:
            continue
        tts_before = section_tts[sec_idx] if sec_idx < len(section_tts) else []
        if sec_idx < len(section_settings):
            s = section_settings[sec_idx]
            bpm = s.bpm
            default_beats_per_bar = 4.0 if s.no_bar_check else float(s.beat_numerator)
        else:
            bpm = score.settings.bpm
            default_beats_per_bar = 4.0 if score.settings.no_bar_check else float(score.settings.beat_numerator)

        beats_per_second = bpm / 60.0
        aligned = _align_parts(section)
        section_part_instruments = (
            score.section_part_instruments[sec_idx]
            if hasattr(score, "section_part_instruments") and sec_idx < len(getattr(score, "section_part_instruments", []))
            else None
        )
        notes1, next_beat, hit_fine, hit_dc = _collect_notes_from_aligned(
            aligned, global_beat, beats_per_second, default_beats_per_bar,
            stop_at_fine=False, stop_at_dc=True,
            section_part_instruments=section_part_instruments,
        )
        # 音符的 start_time 转为相对于本篇章开始（0）
        seg_start = global_beat / beats_per_second
        rel_notes = [
            ScheduledNote(
                n.start_time - seg_start, n.duration, n.midis, n.volume, n.part_index,
                is_continuation=getattr(n, "is_continuation", False),
                instrument=getattr(n, "instrument", "grand_piano"),
                distortion=getattr(n, "distortion", 0.0),
            )
            for n in notes1
        ]
        segments.append(ScheduledSegment(tts_before, rel_notes, sec_idx, (next_beat - global_beat) / beats_per_second))
        global_beat = next_beat

        if hit_dc:
            dc_beat = 0.0
            dc_segments: list[ScheduledSegment] = []
            for s_idx in range(sec_idx + 1):
                sec = sections[s_idx]
                tts = section_tts[s_idx] if s_idx < len(section_tts) else []
                if s_idx < len(section_settings):
                    ss = section_settings[s_idx]
                    bps = ss.bpm / 60.0
                    def_beats = 4.0 if ss.no_bar_check else float(ss.beat_numerator)
                else:
                    bps = score.settings.bpm / 60.0
                    def_beats = 4.0 if score.settings.no_bar_check else float(score.settings.beat_numerator)
                aligned = _align_parts(sec)
                sec_inst = score.section_part_instruments[s_idx] if hasattr(score, "section_part_instruments") and s_idx < len(getattr(score, "section_part_instruments", [])) else None
                nd, next_b, hit_f, _ = _collect_notes_from_aligned(
                    aligned, dc_beat, bps, def_beats, stop_at_fine=True,
                    section_part_instruments=sec_inst,
                )
                seg_s = dc_beat / bps
                rel = [
                    ScheduledNote(n.start_time - seg_s, n.duration, n.midis, n.volume, n.part_index,
                        is_continuation=getattr(n, "is_continuation", False),
                        instrument=getattr(n, "instrument", "grand_piano"),
                        distortion=getattr(n, "distortion", 0.0),
                    )
                    for n in nd
                ]
                dc_segments.append(ScheduledSegment(tts, rel, s_idx, (next_b - dc_beat) / bps))
                dc_beat = next_b
                if hit_f:
                    break
            segments.extend(dc_segments)
            break
        if hit_fine:
            break

    # 末尾 TTS（最后一篇章之后）
    if len(section_tts) > len(sections):
        trailing = section_tts[len(sections)]
        if trailing:
            segments.append(ScheduledSegment(tts_before=trailing, notes=[]))

    return segments
