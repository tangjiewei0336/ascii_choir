"""
音频播放器：加载 WAV 并按时序混音播放，支持 TTS
"""

from copy import copy

import numpy as np

from src.audio.audio_cache import (
    cache_key_play,
    get_cached_audio_with_timing,
    save_audio_to_cache,
)
import soundfile as sf
from pathlib import Path
from typing import Callable, Optional

from src.audio.output import play_samples
from src.audio.sound_loader import load_sound_library, get_default_sound_path
from src.instruments.instrument_registry import get_instrument_path_for_note
from src.core.parser import SYNTHV_VOICES
from src.core.scheduler import ScheduledNote, schedule_segments
from src.core.validator import parse
from src.voice.lyrics_synth import VocalPlan, VoiceTrack, prepare_vocal_sections, render_vocals, voice_cache_version
from src.voice.tts_helper import generate_tts_audio


def _apply_reverb(audio: np.ndarray, amount: int, sample_rate: int) -> np.ndarray:
    """
    全局混响：梳状滤波器反馈 + 多延迟叠加，产生可闻的空间感。
    amount: 0-100，混响强度（wet 比例）
    """
    if amount <= 0 or len(audio) == 0:
        return audio
    # 低档位也较明显
    wet = min(1.0, (amount / 100.0) ** 0.85)
    dry = 1.0 - wet
    n = len(audio)
    # 梳状滤波器：带反馈的延迟线，产生衰减尾音
    comb_delays = [max(1, int(delay * sample_rate)) for delay in (0.03, 0.037, 0.041, 0.047)]
    comb_decay = 0.55
    comb_sum = np.zeros(n, dtype=np.float32)
    for d in comb_delays:
        # 一个延迟周期内的采样互不依赖，整块计算反馈。曲长以外的尾音不参与混音。
        out = np.zeros(n, dtype=np.float32)
        for start in range(d, n, d):
            end = min(start + d, n)
            out[start:end] = audio[start:end] + comb_decay * out[start - d:end - d]
        comb_sum += out
    comb_sum /= len(comb_delays)
    # 取混响尾
    reverb_tail = comb_sum
    # 归一化混响电平，避免过载，保留足够响度
    rms = np.sqrt(np.mean(reverb_tail ** 2) + 1e-12)
    if rms > 0.8:
        reverb_tail = reverb_tail * (0.8 / rms)
    result = dry * audio + wet * reverb_tail
    peak = np.abs(result).max()
    if peak > 1.0:
        result = result / peak * 0.95
    return result.astype(np.float32)


class Player:
    def __init__(self, sound_library_path: Optional[str] = None):
        path = sound_library_path or get_default_sound_path()
        self._sound_library_path = path
        self.sound_map = load_sound_library(path)
        self.sample_rate = 44100  # 统一采样率
        self._cache: dict[tuple[str, int], np.ndarray] = {}
        self._stereo_cache: dict[tuple[str, int], np.ndarray] = {}
        self._libraries = {path: self.sound_map}
        self._stop_requested = False
        self._prepared = False
        # 按实际播放顺序，每项为本段的（旁白秒数、音乐秒数）。
        self.playback_timing: list[tuple[float, float]] | None = None
        self.live_accompaniment_gain = 1.0
        self._on_progress: Optional[Callable[..., None]] = None

    def set_progress_callback(self, callback: Callable[..., None]):
        """设置进度回调 (current, total, phase, status=None)。phase 为 'generating' 或 'playing'，status 为可选自定义状态文本"""
        self._on_progress = callback

    def for_audition(self):
        """Share loaded instrument samples, never share stop state, timing or callbacks."""
        preview = copy(self)
        preview.prepare_playback()
        preview._on_progress = None
        return preview
    
    def _load_wav(
        self,
        midi: int,
        instrument: str = "grand_piano",
        chord_midis: list[int] | None = None,
        *, stereo: bool = False,
    ) -> Optional[np.ndarray]:
        """Preserve source channels for the mixer. Classic samples keep their old waveform."""
        lib_path = get_instrument_path_for_note(instrument, midi, chord_midis)
        if not lib_path:
            if instrument == "drums" or instrument.startswith("guitar_string_"):
                return None
            lib_path = get_default_sound_path()
        cache_key = (lib_path, midi)
        cache = self._stereo_cache if stereo else self._cache
        if cache_key in cache:
            return cache[cache_key]
        if lib_path not in self._libraries:
            self._libraries[lib_path] = load_sound_library(lib_path)
        sound_map = self._libraries[lib_path]
        path = sound_map.get(midi)
        if not path or not Path(path).exists():
            return None
        try:
            data, sr = sf.read(path, dtype="float32")
            if stereo:
                if data.ndim == 1:
                    data = np.repeat(data[:, None], 2, axis=1)
                else:
                    data = np.ascontiguousarray(data[:, :2])
                if sr != self.sample_rate:
                    from scipy.signal import resample_poly
                    data = resample_poly(data, self.sample_rate, sr, axis=0)
                cache[cache_key] = data
                return data
            if len(data.shape) > 1:
                data = data.mean(axis=1)
            if sr != self.sample_rate:
                # 简单线性重采样（生产环境可用 scipy.signal.resample）
                ratio = self.sample_rate / sr
                new_len = int(len(data) * ratio)
                indices = np.linspace(0, len(data) - 1, new_len)
                data = np.interp(indices, np.arange(len(data)), data)
            cache[cache_key] = data
            return data
        except Exception:
            return None
    
    def _merge_continuation_notes(self, notes: list[ScheduledNote]) -> list[ScheduledNote]:
        """
        合并 is_continuation 事件：将连音延续与前一同音高音符合并，避免重复触发。
        和弦内被 tie 的音会拆出单独延长，以保持和弦其他音相同时值。
        """
        result: list[ScheduledNote] = []
        for n in notes:
            if not getattr(n, "is_continuation", False) or len(n.midis) != 1:
                result.append(n)
                continue
            midi = n.midis[0]
            # 查找前一音符：结束时间等于本音符开始，且包含该 midi
            merged = False
            for i in range(len(result) - 1, -1, -1):
                prev = result[i]
                prev_end = prev.start_time + prev.duration
                if abs(prev_end - n.start_time) > 1e-6:
                    continue
                if midi not in prev.midis or prev.part_index != n.part_index:
                    continue
                # 找到：合并延续
                merged = True
                inst = getattr(prev, "instrument", "grand_piano")
                dist = getattr(prev, "distortion", 0.0)
                if len(prev.midis) == 1:
                    # 单音：直接延长
                    result[i] = ScheduledNote(
                        prev.start_time, prev.duration + n.duration,
                        prev.midis, prev.volume, prev.part_index,
                        is_continuation=False,
                        instrument=inst,
                        distortion=dist,
                    )
                else:
                    # 和弦：拆出被 tie 的音单独延长，其余保持
                    others = [m for m in prev.midis if m != midi]
                    result.pop(i)
                    if others:
                        result.append(ScheduledNote(
                            prev.start_time, prev.duration, others,
                            prev.volume, prev.part_index, is_continuation=False,
                            instrument=inst,
                            distortion=dist,
                        ))
                    result.append(ScheduledNote(
                        prev.start_time, prev.duration + n.duration, [midi],
                        prev.volume, prev.part_index, is_continuation=False,
                        instrument=inst,
                        distortion=dist,
                    ))
                    # 和弦拆开后需按 start_time 排序
                    result.sort(key=lambda x: (x.start_time, -len(x.midis)))
                break
            if not merged:
                result.append(n)
        return result

    def _render_notes(self, notes: list[ScheduledNote]) -> tuple[np.ndarray, float]:
        """
        将 ScheduledNote 列表渲染为混合后的音频数组。
        返回 (audio_array, total_duration_seconds)
        """
        notes = self._merge_continuation_notes(notes)
        if not notes:
            return np.array([], dtype=np.float32), 0.0
        
        end_times = [
            n.start_time + n.duration
            for n in notes
        ]
        total_duration = max(end_times)
        total_samples = int(total_duration * self.sample_rate) + 1
        mix = np.zeros(total_samples, dtype=np.float32)
        
        for n in notes:
            inst = getattr(n, "instrument", "grand_piano")
            chord_midis = n.midis if len(n.midis) > 1 else None
            for midi in n.midis:
                wav = self._load_wav(midi, instrument=inst, chord_midis=chord_midis)
                if wav is None:
                    from src.instruments.instrument_registry import midi_to_note_name
                    note_name = midi_to_note_name(midi)
                    chord_str = f" 和弦 {', '.join(midi_to_note_name(m) for m in chord_midis)}" if chord_midis else ""
                    raise RuntimeError(
                        f"音符 {note_name}（MIDI {midi}）{chord_str} 超出 [{inst}] 音域，无法弹奏"
                    )
                start_sample = int(n.start_time * self.sample_rate)
                # 裁剪或填充以匹配 duration
                target_len = int(n.duration * self.sample_rate)
                if len(wav) > target_len:
                    wav = wav[:target_len]
                elif len(wav) < target_len:
                    wav = np.pad(wav, (0, target_len - len(wav)), mode="constant")
                
                gain = n.volume
                wav_slice = wav * gain
                # 电吉他失真：经典 tanh 软削波
                dist = getattr(n, "distortion", 0.0)
                if dist > 0 and inst in ("guitar_electric", "bass_electric"):
                    pre_gain = 1.0 + dist * 3.0   # 前置增益，让信号进入饱和区
                    drive = 1.0 + dist * 14.0    # 0->1, 100%->15
                    wav_slice = wav_slice * pre_gain
                    wav_slice = np.tanh(wav_slice * drive)
                end_sample = min(start_sample + len(wav), total_samples)
                actual_len = end_sample - start_sample
                mix[start_sample:end_sample] += wav_slice[:actual_len]
        
        # 归一化防止削波
        max_val = np.abs(mix).max()
        if max_val > 1.0:
            mix = mix / max_val * 0.95
        
        return mix, total_duration

    def prepare_playback(self) -> None:
        """在启动工作线程前重置标志，保留用户在工作线程启动期间发出的停止请求。"""
        self.playback_timing = None
        self._stop_requested = False
        self._prepared = True

    def render_audio(self, score_text: str, *, parsed=None, cache=True) -> tuple[np.ndarray, float] | None:
        """导出必须生成完整音频，不通过外部编辑器实时播放。"""
        result = self._prepare_mix(score_text, playback=False, parsed=parsed, cache=cache)
        return result[:2] if result else None

    def _prepare_mix(
        self, score_text: str, *, playback: bool, parsed=None, on_timing=None, cache=True,
    ) -> tuple[np.ndarray, float, list[VoiceTrack]] | None:
        """返回本地混音、总时长以及仅在播放时交给桌面编辑器的声部。"""
        if not self._prepared:
            self.prepare_playback()
        self._prepared = False
        if self._stop_requested:
            return None
        if parsed is None:
            parsed = parse(score_text)
        voices = {v for section in parsed.section_lyrics for _, _, v, _, _ in section}
        segments = schedule_segments(parsed)
        music_samples = [round(seg.duration * self.sample_rate) for seg in segments]
        has_tts = any(seg.tts_before for seg in segments)
        live_plan = None
        live_tracks = []
        has_sv = bool(voices.intersection(SYNTHV_VOICES))
        accompaniment_gain = self.live_accompaniment_gain if has_sv else 1.0
        if playback and has_sv:
            from src.voice import synthv, synthv_live
            plan = VocalPlan(parsed, segments, self.sample_rate)
            tracks = plan.synthv_tracks()
            if tracks and not synthv._stem_file(tracks).is_file() and synthv_live.connected():
                live_plan, live_tracks = plan, tracks

        # 联动混音不含编辑器演唱的声部，不能复用或写入整曲音频缓存。
        if cache and not live_plan:
            version = voice_cache_version(voices)
            if any(inst == "drums" or inst.startswith("guitar_string_")
                   for group in parsed.section_part_instruments for inst in group.values()):
                version += "|kit-v2"
            if not parsed.mix.legacy:
                from src.audio.guitar import cache_version
                version += cache_version(parsed)
            if accompaniment_gain != 1.0:
                version += f"|backing={accompaniment_gain}"
            ck = cache_key_play(score_text, self._sound_library_path, self.sample_rate, version)
            cached = get_cached_audio_with_timing(ck, require_timing=has_tts)
            if cached is not None:
                audio, duration, timing = cached
                # 无旁白可直接从乐谱还原各段时长。
                if not has_tts:
                    timing = [(0.0, count / self.sample_rate) for count in music_samples]
                if (
                    timing is not None and len(timing) == len(segments)
                    and round(sum(t + m for t, m in timing) * self.sample_rate) == len(audio)
                ):
                    self.playback_timing = timing
                    if on_timing:
                        on_timing(parsed, segments, timing)
                    return audio, duration, []

        total = len(segments)
        timing, narration_offsets, speech = [], [], []
        narration_samples = 0
        tts_complete = True

        def progress(current: float, status: str):
            if self._on_progress:
                self._on_progress(current, total, "generating", status)

        for i, seg in enumerate(segments):
            speech_start = narration_samples
            parts = []
            for tts in seg.tts_before:
                if self._stop_requested:
                    return None
                progress(0, f"TTS 生成中 {i + 1}/{total}")
                result = generate_tts_audio(tts.text, tts.lang, self.sample_rate, voice_id=tts.voice_id)
                if result and len(result[0]):
                    parts.append(result[0])
                    narration_samples += len(result[0])
                else:
                    tts_complete = False
            speech.append(parts)
            narration_offsets.append(narration_samples)
            timing.append(((narration_samples - speech_start) / self.sample_rate,
                           music_samples[i] / self.sample_rate))
        if self._stop_requested or not (sum(music_samples) + narration_samples):
            return None

        try:
            if parsed.mix.legacy:
                audio = self._classic_mix(parsed, segments, music_samples, speech, live_plan,
                                          accompaniment_gain, progress)
                if live_plan and narration_samples:
                    live_tracks = live_plan.synthv_tracks(narration_offsets)
            else:
                progress(0, "准备立体声混音…")
                from src.audio.mixer import Ensemble
                ensemble = Ensemble(self, parsed, segments, plan=live_plan,
                                    progress=lambda f, s: progress(total * f, s))
                ensemble.prepare_voices(live=bool(live_plan),
                                        narration=narration_offsets if live_plan and narration_samples else None)
                live_tracks = ensemble.live
                audio = ensemble.render()
                if narration_samples:
                    output = np.empty((len(audio) + narration_samples, 2), dtype=np.float32)
                    cursor = 0
                    for i, parts in enumerate(speech):
                        for voice in parts:
                            output[cursor:cursor+len(voice)] = voice[:, None] if voice.ndim == 1 else voice
                            cursor += len(voice)
                        a, b = ensemble.plan.offsets[i:i+2]
                        output[cursor:cursor+b-a] = audio[a:b]
                        cursor += b-a
                    audio = output
        except InterruptedError:
            return None
        if self._stop_requested:
            return None
        total_duration = len(audio) / self.sample_rate
        if cache and not live_plan and tts_complete:
            save_audio_to_cache(ck, audio, total_duration, timing=timing if has_tts else None)
        self.playback_timing = timing
        if on_timing:
            on_timing(parsed, segments, timing)
        return audio, total_duration, live_tracks

    def _classic_mix(self, parsed, segments, music_samples, speech, live_plan, accompaniment_gain, progress):
        """The original mono renderer, retained as an opt-in sound preset."""
        total = len(segments)
        progress(0, "准备经典混音…")
        sections = live_plan.sections() if live_plan else prepare_vocal_sections(
            parsed, segments, self.sample_rate, should_stop=lambda: self._stop_requested,
            on_status=lambda status: progress(0, status),
        )
        audio_parts = []
        for i, (seg, section) in enumerate(zip(segments, sections)):
            if self._stop_requested:
                raise InterruptedError
            audio_parts.extend(speech[i])
            if not seg.duration:
                continue
            mix = np.zeros(music_samples[i], dtype=np.float32)
            if section.synthv_audio is not None:
                mix[:len(section.synthv_audio)] += section.synthv_audio
            tracks = section.tracks
            if tracks:
                vocals = render_vocals(
                    tracks, self.sample_rate,
                    on_progress=lambda n, count: progress(i + n / (count + 1), f"歌声生成中 {n}/{count}"),
                )
                if vocals:
                    mix[:len(vocals[0])] += vocals[0][:len(mix)]
            if self._stop_requested:
                raise InterruptedError
            accompaniment = [note for note in seg.notes if note.part_index not in section.parts]
            if accompaniment:
                acc, _ = self._render_notes(accompaniment)
                mix[:len(acc)] += acc[:len(mix)] * accompaniment_gain
            audio_parts.append(mix)
            progress(i + 1, f"段 {i + 1}/{total} 完成")
        audio = np.concatenate(audio_parts)
        peak = np.abs(audio).max()
        if peak > 1.0:
            audio = audio / peak * .95
        reverb = (parsed.section_settings or [parsed.settings])[-1].reverb
        return _apply_reverb(audio, reverb, self.sample_rate) if reverb else audio

    def play_score(self, score_text: str, *, parsed=None, on_timing=None) -> float:
        """
        解析并播放简谱，返回总时长(秒)。
        支持篇章间 TTS（\\tts{text}{lang}）。
        阻塞直到播放完成或 stop 被调用。
        通过哈希缓存已生成的音频，重复播放同一曲目时直接加载缓存。
        """
        rendered = self._prepare_mix(score_text, playback=True, parsed=parsed, on_timing=on_timing)
        if rendered is None or self._stop_requested:
            return 0.0
        audio, total_duration, live_tracks = rendered
        if live_tracks:
            return self._play_live(audio, total_duration, live_tracks)
        play_samples(audio, self.sample_rate, lambda: self._stop_requested, self._on_progress)
        return total_duration

    def _play_live(self, audio: np.ndarray, duration: float, tracks: list[VoiceTrack]) -> float:
        """先备好伴奏，再以编辑器的实际播放位置为时钟。"""
        import sounddevice as sd
        from src.voice import synthv_live

        def status(message: str):
            if self._on_progress:
                self._on_progress(0, 1, "generating", message)

        rate = self.sample_rate
        narration = []
        offset = 0
        for speech, music in self.playback_timing or ():
            end = offset + round(speech * rate)
            if end > offset:
                narration.append((offset, end))
            offset = end + round(music * rate)

        # Only the polling thread reads the editor's status file. The device
        # callback owns the local sample cursor, including any waiting time.
        playhead = cursor = last_head = device_limit = None
        waiting = 0
        cues = iter(narration)
        cue = next(cues, None)
        tick = round(0.040 * rate)  # Lua status refresh interval
        tolerance = 3 * tick
        max_lead = round(0.5 * rate)

        def output(buffer, frames, timing, _status):
            nonlocal cursor, last_head, waiting, cue, device_limit
            buffer.fill(0)
            head = playhead
            if head is None or self._stop_requested:
                return
            delay = max(0, timing.outputBufferDacTime - timing.currentTime)
            target = head + round(delay * rate)
            if cursor is None:
                cursor = 0 if cue and cue[0] == 0 else target

            # Finish speech without chopping syllables while SV buffers. Hold
            # at its exact last sample until the editor reaches the music.
            while cue and cursor >= cue[1]:
                if target + tick < cue[1]:
                    return
                cue = next(cues, None)
            if cue and cursor >= cue[0]:
                limit = len(audio)
                waiting = 0
            else:
                # The UI heartbeat can stall even while the editor continues
                # singing. Correct drift on fresh reports, not on every block.
                if head != last_head:
                    if target - cursor > tolerance:
                        cursor = target
                    if cursor - target > tolerance or waiting:
                        waiting = max(0, cursor - target)
                limit = min(len(audio), target + max_lead)
            if cue and target + tick < cue[1]:
                # A device block can span either edge of a short cue.
                limit = min(limit, cue[0] if target + tick < cue[0] else cue[1])
            last_head = head
            silence = min(waiting, frames)
            waiting -= silence
            count = min(frames - silence, limit - cursor)
            if count > 0:
                block = audio[cursor:cursor + count]
                buffer[silence:silence + count] = block[:, None] if block.ndim == 1 else block
                cursor += count
                if not getattr(_status, "output_underflow", False):
                    device_limit = max(device_limit or 0, cursor - round(delay * rate))

        stream = session = None
        try:
            if audio.any():
                stream = sd.OutputStream(channels=2, samplerate=self.sample_rate,
                                         latency="low", dtype="float32", callback=output)
                stream.start()
            try:
                session = synthv_live.play(
                    tracks, duration_seconds=duration,
                    should_stop=lambda: self._stop_requested, on_status=status,
                )
            except InterruptedError:
                return 0.0
            if self._stop_requested:
                return 0.0
            position = session.position()
            if position < 0 or position >= duration:
                return 0.0
            while 0 <= position < duration and not self._stop_requested:
                playhead = round(position * rate)
                if self._on_progress:
                    # The editor may keep advancing while the local output is stalled.
                    if stream is not None and device_limit is None:
                        device_limit = playhead
                    confirmed = device_limit / rate if device_limit is not None and playhead > device_limit else position
                    self._on_progress(confirmed, duration, "playing")
                sd.sleep(30)
                if self._stop_requested:
                    break
                position = session.position()
            return duration
        finally:
            try:
                if stream is not None:
                    try:
                        stream.abort()
                    finally:
                        stream.close()
            finally:
                if session is not None:
                    session.stop()

    def stop(self):
        """请求停止播放"""
        self._stop_requested = True


def play_async(score_text: str, on_progress=None):
    """
    异步播放简谱（在后台线程）。
    on_progress: (current, total) -> None
    """
    import threading
    player = Player()
    if on_progress:
        player.set_progress_callback(on_progress)
    
    def run():
        player.play_score(score_text)
    
    player.prepare_playback()
    t = threading.Thread(target=run)
    t.start()
    return player, t
