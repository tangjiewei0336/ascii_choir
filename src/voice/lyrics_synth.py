"""按声部分配歌词，合成并混合 Synthesizer V、本地 Teto 和 VOICEVOX 歌声。"""
from collections import deque
from collections.abc import Callable, Iterable, Iterator
import io
import uuid
from typing import NamedTuple, Optional

import numpy as np
import soundfile as sf

from src.audio.audio_cache import cache_key_vocals, get_cached_audio, save_audio_to_cache
from src.core.parser import ParsedScore, SingingVoice, SYNTHV_VOICES
from src.core.lyrics import (
    LyricReader, Syllable as _Syllable, is_hold_lyric as _is_hold_lyric,
    japanese_pronunciation, load_lyrics,
)
from src.core.scheduler import _align_parts, _get_bar_duration, schedule_segments, ScheduledSegment
from src.voice import teto_bank
from src.voice.voicevox_client import (
    sing_frame_audio_query,
    frame_synthesis,
    SING_FRAME_RATE,
    resolve_singing_style_id,
    VOICEVOX_BASE,
)

# 单个音符包含起始秒、时长、MIDI（休止为 None）、音节、音量。
SingNote = tuple[float, float, Optional[int], str, int]


class VoiceTrack(NamedTuple):
    part: int
    voice: SingingVoice
    notes: list[SingNote]
    melody: int = 0
    # The first note carries a vowel across a section boundary.
    legato: bool = False


class VocalSection(NamedTuple):
    parts: set[int]  # 所有人声声部，混伴奏时排除
    tracks: list[VoiceTrack]  # 仍需逐段合成的经典 Teto / VOICEVOX
    synthv_audio: np.ndarray | None


def voice_cache_version(voices: Iterable[SingingVoice | None]) -> str:
    """全曲和分轨缓存都要随实际使用的声库变化，普通曲谱不加载 Synthesizer V。"""
    used = set(voices)
    version = teto_bank.bank_version() if "teto" in used else ""
    sv = [voice for voice in SYNTHV_VOICES if voice in used]
    if sv:
        from src.voice import synthv
        version += "|sv:" + synthv.cache_version(sv)
    return version


def get_lyrics_part_index(score: ParsedScore, section_index: int) -> Optional[int]:
    """获取指定篇章的歌词声部索引，无歌词则返回 None。多声部时返回第一个。"""
    indices = get_lyrics_part_indices(score, section_index)
    return indices[0] if indices else None


def get_lyrics_part_indices(score: ParsedScore, section_index: int) -> list[int]:
    """获取指定篇章所有带 voice_id 的歌词声部索引（人声轨）"""
    section_lyrics = score.section_lyrics or []
    if section_index >= len(section_lyrics):
        return []
    seen: set[int] = set()
    result: list[int] = []
    for part_idx, syllables, voice_id, _, _ in section_lyrics[section_index]:
        if voice_id is not None and syllables and part_idx not in seen:
            seen.add(part_idx)
            result.append(part_idx)
    return result


def has_lyrics_voice(score: ParsedScore, section_index: int) -> bool:
    """该篇章是否有带 voice_id 的 \\lyrics"""
    section_lyrics = score.section_lyrics or []
    if section_index >= len(section_lyrics):
        return False
    for _, syllables, voice_id, _, _ in section_lyrics[section_index]:
        if voice_id is not None and syllables:
            return True
    return False


def has_lyrics_syllables(score: ParsedScore, section_index: int) -> bool:
    """该篇章是否有 \\lyrics 音节（可配合 voice_id_override 使用）"""
    section_lyrics = score.section_lyrics or []
    if section_index >= len(section_lyrics):
        return False
    for _, syllables, _, _, _ in section_lyrics[section_index]:
        if syllables:
            return True
    return False


def _part_tracks(
    score: ParsedScore, seg: ScheduledSegment, part: int, queue: deque[_Syllable],
    default_word: _Syllable | None = None,
) -> list[VoiceTrack]:
    """消费当前篇章的音节。每位歌手独立成轨，共用小节时间轴。"""
    i = seg.section_index
    settings = score.section_settings[i] if i < len(score.section_settings) else score.settings
    beat = 60.0 / settings.bpm
    default = 4.0 if settings.no_bar_check else settings.beat_numerator
    syllable = queue[0] if queue else default_word
    if syllable is None:
        return []
    reader = LyricReader(syllable.melody, queue, default_word)
    singers: dict[SingingVoice, list[SingNote]] = {}
    notes = singers.setdefault(syllable.voice, []) if syllable.voice is not None else []
    bar_start = 0.0
    for row in _align_parts(score.sections[i]):
        cursor = bar_start
        for index, ev in enumerate(row[part].events):
            start = cursor
            cursor += ev.duration_beats * beat
            if start >= seg.duration - 1e-8:
                break  # dc / fine 可能提前结束本段
            slot = reader.read(ev, index)
            if slot is None:
                continue
            dur = cursor - start
            if slot.continuation:
                # A tied silence is also a continuation. It never eats the next attack.
                if notes:
                    st, length, key, text, gain = notes[-1]
                    if key is not None and abs(start - st - length) < 1e-7:
                        notes[-1] = (st, length + dur, key, text, gain)
                continue
            word = slot.syllable
            if word is None or word.voice is None:
                notes = []
                continue
            notes = singers.setdefault(word.voice, [])
            if word.lyric == "_":
                continue
            previous_end = notes[-1][0] + notes[-1][1] if notes else 0
            if start > previous_end + 1e-7:
                notes.append((previous_end, start - previous_end, None, "", 60))
            if _is_hold_lyric(word.lyric):
                if notes:
                    st, length, key, text, gain = notes[-1]
                    notes[-1] = (st, length + dur, key, text, gain)
            else:
                notes.append((start, dur, slot.midi, word.lyric, word.volume))
        bar_start += max(_get_bar_duration(bar, default) for bar in row) * beat

    # 延音跨篇章时接续元音，避免重复辅音或丢失下一段的首音。
    if queue and _is_hold_lyric(queue[0].lyric) and notes:
        st, length, key, text, gain = notes[-1]
        if key is not None and abs(st + length - seg.duration) < 1e-7:
            if queue[0].voice == "teto":
                from src.voice.teto_synth import vowel
                text = vowel(japanese_pronunciation(text)[0])
            queue[0] = queue[0]._replace(lyric=text, volume=gain)
    return [VoiceTrack(part, voice, track, reader.melody) for voice, track in singers.items()]


def _pronounce(track: VoiceTrack, duration: float, previous: str) -> tuple[VoiceTrack, str]:
    """Change sound only, after slot assignment. Retain pitch changes and gain boundaries."""
    result = []
    legato = False
    end = 0.0
    for start, length, key, word, gain in track.notes:
        if key is None or abs(start - end) > 1e-7:
            previous = ""
        sung, carry = japanese_pronunciation(word, previous)
        if not result:
            legato = carry
        end = start + length
        if carry and result and result[-1][2] == key and result[-1][4] == gain:
            onset, _, _, first, _ = result[-1]
            result[-1] = (onset, end - onset, key, first, gain)
        else:
            # Different notes keep the written pitch curve. Only the vowel starts here.
            result.append((start, length, key, sung, gain))
        previous = word if key is not None else ""
    tail = previous if abs(end - duration) < 1e-7 else ""
    return track._replace(notes=result, legato=legato), tail


def iter_voice_tracks(
    score: ParsedScore, segments: list[ScheduledSegment], override: SingingVoice | None = None,
) -> Iterator[list[VoiceTrack]]:
    """旁白只插入音频，不消耗或截断歌词。新歌词替换该声部余词，反复时重新分配。"""
    pending: dict[tuple[int, int], deque[_Syllable]] = {}
    tails = {}
    previous = -1
    for seg in segments:
        i = seg.section_index
        if i <= previous:
            pending.clear()
        if i <= previous or seg.tts_before:
            tails.clear()
        previous = i
        tracks = []
        if seg.duration and i < len(score.sections):
            defaults = load_lyrics(score, i, pending, override)
            for key, queue in list(pending.items()):
                part, _melody = key
                if part < len(score.sections[i]):
                    tracks.extend(_part_tracks(score, seg, part, queue, defaults.get(key)))
                if not queue:
                    del pending[key]
        next_tails = {}
        for index, track in enumerate(tracks):
            key = track.part, track.melody, track.voice
            tracks[index], next_tails[key] = _pronounce(track, seg.duration, tails.get(key, ""))
        tails = next_tails
        yield tracks


def _normalize_lyric_for_voicevox(lyric: str) -> str:
    """将歌词规范化为 voicevox 歌唱 API 接受的「零或一个 mora 假名」格式。
    voicevox_core Note 要求 lyric 为 katakana mora，平假名「を」等会报错，需转换。"""
    s = japanese_pronunciation((lyric or "").strip())[0]
    if not s:
        return ""
    # 平假名 -> 片假名（U+3041-3096 偏移 0x60）
    result: list[str] = []
    for c in s:
        if "\u3041" <= c <= "\u3096":
            result.append(chr(ord(c) + 0x60))
        else:
            result.append(c)
    out = "".join(result)
    # voicevox 歌唱不接受 ヲ，按发音转为 オ
    out = out.replace("ヲ", "オ")
    return out


def _apply_gain_envelope(
    audio: np.ndarray, sample_rate: int,
    notes: list[tuple[float, float, Optional[int], str, int]],
    *, include_tails: bool = False, offset_samples: int = 0,
) -> np.ndarray:
    """根据每音符的 volume 对音频施加增益包络。notes 为 (st, dur, midi, lyric, volume)。"""
    if len(notes) == 0:
        return audio
    out = audio.copy()
    n = len(out)
    if include_tails:
        # Synthesizer V 的辅音和尾音可延伸到休止区间，按最近的演唱音符调节，
        # 避免静音声部仍有气声或辅音漏出。
        sung = [(st, st + dur, vol) for st, dur, midi, _, vol in notes if midi is not None]
        begin = 0
        for i, (_, end, vol) in enumerate(sung):
            stop = n
            if i + 1 < len(sung):
                boundary = (end + sung[i + 1][0]) / 2
                stop = max(0, min(n, round(boundary * sample_rate) - offset_samples))
            out[begin:stop] *= vol / 100.0
            begin = stop
            if begin == n:
                break
        return out
    for st, dur, _, _, vol in notes:
        gain = vol / 100.0
        start_samp = int(st * sample_rate)
        end_samp = min(int((st + dur) * sample_rate), n)
        if start_samp < end_samp:
            out[start_samp:end_samp] *= gain
    return out


def _notes_to_voicevox_format(
    notes: list[tuple[float, float, Optional[int], str]],
) -> list[dict]:
    """将 (start_time, duration, midi, lyric) 转为 VOICEVOX /sing_frame_audio_query 的 notes 格式。hold 已合并到前音，休止符 midi=None。首个必须是空 note。"""
    out: list[dict] = [
        {"id": str(uuid.uuid4()), "key": None, "frame_length": 2, "lyric": ""},
    ]
    for start_time, duration, midi, lyric in notes:
        if _is_hold_lyric(lyric) and midi is not None:
            continue  # 理论上已合并，防御性跳过；休止符 midi=None 不跳过
        frame_length = int(round(duration * SING_FRAME_RATE))
        if frame_length < 1:
            frame_length = 1
        raw = lyric.strip() if lyric else ""
        out.append({
            "id": str(uuid.uuid4()),
            "key": midi,  # 休止符为 None
            "frame_length": frame_length,
            "lyric": _normalize_lyric_for_voicevox(raw),  # 休止符 lyric 为空
        })
    return out


def _synthesize_one_voice(
    notes: list[SingNote],
    voice_id: SingingVoice,
    sample_rate: int,
    base_url: str,
) -> Optional[np.ndarray]:
    """合成单个人声轨，返回 float32 数组或 None。"""
    if voice_id == "teto":
        from src.voice.teto_synth import synthesize
        return synthesize(notes, sample_rate)
    vv_notes = _notes_to_voicevox_format([(st, dur, midi, lyric) for st, dur, midi, lyric, _ in notes])
    if not vv_notes:
        return None
    sing_id = resolve_singing_style_id(voice_id, base_url)
    if sing_id is None:
        raise RuntimeError(
            "未找到歌唱用角色。请安装支持歌唱的音声库（如波音リツ），或确认 voicevox_engine 已加载歌唱模型。"
        )
    try:
        frame_query = sing_frame_audio_query(vv_notes, base_url)
        wav_bytes = frame_synthesis(frame_query, sing_id, base_url)
    except Exception as e:
        raise RuntimeError(f"VOICEVOX 歌唱合成失败: {e}") from e

    data, sr = sf.read(io.BytesIO(wav_bytes), dtype="float32")
    if len(data.shape) > 1:
        data = data.mean(axis=1)
    if sr != sample_rate:
        ratio = sample_rate / sr
        new_len = int(len(data) * ratio)
        indices = np.linspace(0, len(data) - 1, new_len)
        data = np.interp(indices, np.arange(len(data)), data).astype(np.float32)
    return _apply_gain_envelope(data, sample_rate, notes)


def render_vocals(
    tracks: list[VoiceTrack], sample_rate: int, base_url: str = VOICEVOX_BASE,
    cache_key: str = "", on_progress=None,
    should_stop: Callable[[], bool] | None = None,
    on_status: Callable[[str], None] | None = None,
) -> Optional[tuple[np.ndarray, float]]:
    """清唱、播放和导出共用的分轨合成与混音。"""
    tracks = [tr for tr in tracks if any(note[2] is not None for note in tr.notes)]
    if not tracks:
        return None
    version = voice_cache_version(track.voice for track in tracks)
    key = cache_key_vocals(tracks, sample_rate, version, base_url, cache_key)
    cached = get_cached_audio(key)
    if cached is not None:
        return cached

    sv_tracks = [tr for tr in tracks if tr.voice in SYNTHV_VOICES]
    if sv_tracks:
        from src.voice import synthv
        if should_stop and should_stop():
            raise InterruptedError
        stems = synthv.synthesize_tracks(
            sv_tracks, sample_rate, should_stop=should_stop, on_progress=on_status,
        )
        if should_stop and should_stop():
            raise InterruptedError
        if len(stems) != len(sv_tracks):
            raise synthv.SynthVError("Synthesizer V 返回的音轨数量与请求不一致。")
        streams = iter(stems)

    mixed = np.zeros(0, dtype=np.float32)
    for index, track in enumerate(tracks, 1):
        voice_id, notes = track.voice, track.notes
        if voice_id in SYNTHV_VOICES:
            audio = _apply_gain_envelope(next(streams), sample_rate, notes, include_tails=True)
        else:
            audio = _synthesize_one_voice(notes, voice_id, sample_rate, base_url)
        if audio is not None:
            if len(mixed) < len(audio):
                mixed = np.pad(mixed, (0, len(audio) - len(mixed)))
            mixed[:len(audio)] += audio
        if on_progress:
            on_progress(index, len(tracks))

    if not len(mixed):
        return None
    peak = np.abs(mixed).max()
    if peak > 1:
        mixed *= 0.95 / peak
    duration = len(mixed) / sample_rate
    save_audio_to_cache(key, mixed, duration)
    return mixed, duration


class VocalPlan:
    """共用的逐段声部和纯音乐时间轴。旁白的实际长度只影响桌面联动的起唱时间。"""

    def __init__(
        self, score: ParsedScore, segments: list[ScheduledSegment], sample_rate: int,
        override: SingingVoice | None = None,
    ):
        self.groups = list(iter_voice_tracks(score, segments, override))
        self.sample_rate = sample_rate
        self.offsets = [0]
        for seg in segments:
            self.offsets.append(self.offsets[-1] + round(seg.duration * sample_rate))

    def synthv_tracks(self, narration_offsets: list[int] | None = None) -> list[VoiceTrack]:
        """按歌手、声部合并；偏移量为截至每段起点的旁白总采样数。"""
        merged: dict[tuple[int, SingingVoice, int], VoiceTrack] = {}
        rate = self.sample_rate
        for i, tracks in enumerate(self.groups):
            offset = self.offsets[i] + (narration_offsets[i] if narration_offsets else 0)
            for tr in tracks:
                if tr.voice not in SYNTHV_VOICES:
                    continue
                key = tr.part, tr.voice, tr.melody
                dest = merged.setdefault(key, tr._replace(notes=[], legato=False))
                # 段界与播放器按同一采样点取整，避免变速后相邻音在插件中重叠。
                for index, (st, dur, midi, lyric, vol) in enumerate(tr.notes):
                    begin = offset + round(st * rate)
                    end = offset + round((st + dur) * rate)
                    if end <= begin:
                        continue
                    if not index and tr.legato and dest.notes:
                        t, length, pitch, first, gain = dest.notes[-1]
                        if midi == pitch and vol == gain and round((t + length) * rate) == begin:
                            dest.notes[-1] = (t, (end - round(t * rate)) / rate, pitch, first, gain)
                            continue
                    dest.notes.append((begin / rate, (end - begin) / rate, midi, lyric, vol))
        return [tr for tr in merged.values() if any(note[2] is not None for note in tr.notes)]

    def sections(self, synthv_audio: np.ndarray | None = None) -> list[VocalSection]:
        """联动时只剔除 SV 旋律的乐器，不向本地混音加入 SV 歌声。"""
        return [
            VocalSection(
                {tr.part for tr in tracks},
                [tr for tr in tracks if tr.voice not in SYNTHV_VOICES and tr.notes],
                synthv_audio[self.offsets[i]:self.offsets[i + 1]] if synthv_audio is not None else None,
            )
            for i, tracks in enumerate(self.groups)
        ]


def collect_synthv_tracks(
    parsed: ParsedScore, segments: list[ScheduledSegment], sample_rate: int = 44100,
) -> list[VoiceTrack]:
    """供 .svp 导出使用。音符时间相对乐曲起点，不含旁白，无需加载插件或声库。"""
    return VocalPlan(parsed, segments, sample_rate).synthv_tracks()


def prepare_vocal_sections(
    score: ParsedScore, segments: list[ScheduledSegment], sample_rate: int,
    override: SingingVoice | None = None, should_stop: Callable[[], bool] | None = None,
    on_status: Callable[[str], None] | None = None,
) -> list[VocalSection]:
    """全曲只请求一次 Synthesizer V。按音乐采样点拼接、拆分，旁白由播放器另行插入。"""
    if should_stop and should_stop():
        raise InterruptedError
    plan = VocalPlan(score, segments, sample_rate, override)
    sv_tracks = plan.synthv_tracks()
    result = render_vocals(
        sv_tracks, sample_rate, should_stop=should_stop, on_status=on_status,
    ) if sv_tracks else None
    return plan.sections(result[0] if result else None)


def synthesize_lyrics(
    score: ParsedScore,
    section_index: int,
    sample_rate: int = 44100,
    max_duration_seconds: Optional[float] = None,
    voice_id_override: Optional[SingingVoice] = None,
    base_url: str = VOICEVOX_BASE,
    cache_key: Optional[str] = None,
    on_progress=None,
    should_stop: Callable[[], bool] | None = None,
) -> Optional[tuple[np.ndarray, float]]:
    """合成指定篇章，包括从之前篇章延续的歌词。"""
    segments = schedule_segments(score)
    for seg, tracks in zip(segments, iter_voice_tracks(score, segments, voice_id_override)):
        if seg.section_index == section_index:
            try:
                result = render_vocals(tracks, sample_rate, base_url, cache_key or "", on_progress, should_stop)
            except InterruptedError:
                return None
            if result is None:
                return None
            duration = seg.duration if max_duration_seconds is None else min(seg.duration, max_duration_seconds)
            size = max(0, round(duration * sample_rate))
            audio = result[0][:size]
            if len(audio) < size:
                audio = np.pad(audio, (0, size - len(audio)))
            return audio, len(audio) / sample_rate
    return None


def synthesize_acappella(
    score_text: str,
    sample_rate: int = 44100,
    voice_id_override: Optional[SingingVoice] = None,
    base_url: str = VOICEVOX_BASE,
    should_stop: Callable[[], bool] | None = None,
    on_status: Callable[[str], None] | None = None,
) -> Optional[tuple[np.ndarray, float]]:
    """全曲清唱合成。可在试听时临时覆盖所有歌词的歌手。"""
    from src.core.validator import parse
    from src.voice.tts_helper import generate_tts_audio

    try:
        parsed = parse(score_text)
    except Exception as e:
        raise ValueError(f"简谱解析失败: {e}") from e
    segments = schedule_segments(parsed)
    try:
        sections = prepare_vocal_sections(
            parsed, segments, sample_rate, voice_id_override, should_stop, on_status,
        )
    except InterruptedError:
        return None
    audio_parts: list[np.ndarray] = []
    has_voice = False
    for seg, section in zip(segments, sections):
        if should_stop and should_stop():
            return None
        for tts in seg.tts_before:
            result = generate_tts_audio(tts.text, tts.lang, sample_rate, voice_id=tts.voice_id)
            if result:
                audio_parts.append(result[0])
                has_voice = True
        if seg.duration:
            vocals = render_vocals(section.tracks, sample_rate, base_url)
            part = np.zeros(round(seg.duration * sample_rate), dtype=np.float32)
            if vocals:
                part[:len(vocals[0])] = vocals[0][:len(part)]
                has_voice = True
            if section.synthv_audio is not None:
                part[:len(section.synthv_audio)] += section.synthv_audio
                has_voice = True
            audio_parts.append(part)

    if not has_voice:
        return None
    audio = np.concatenate(audio_parts)
    peak = np.abs(audio).max()
    if peak > 1.0:
        audio *= 0.95 / peak
    return audio, len(audio) / sample_rate
