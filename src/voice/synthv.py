"""Synthesizer V Studio 1 的桌面分轨和 Windows VST3 歌声后端。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import TYPE_CHECKING

import numpy as np
import soundfile as sf

from src.audio.audio_cache import _config_dir
from src.voice.synthv_project import VOICE_DATABASES

if TYPE_CHECKING:
    from src.voice.lyrics_synth import VoiceTrack


class SynthVError(RuntimeError):
    """可在编辑器内直接显示的插件或分轨错误。"""


class SynthVSetupRequired(SynthVError):
    """当前分轨尚未导入，且对应歌手还未在本机成功试唱。"""


_RATE = 44100
_FOLDERS = {"sv:teto": "Kasane_Teto", "sv:gumi": "GUMI_AI"}


def plugin_path() -> Path | None:
    if sys.platform != "win32":
        return None
    root = Path(os.environ.get("CommonProgramW6432") or os.environ.get("CommonProgramFiles", r"C:\Program Files\Common Files"))
    plugin = root / "VST3" / "synthv-studio-plugin-x64.vst3"
    if plugin.is_dir():
        plugin = plugin / "Contents" / "x86_64-win" / plugin.name
    return plugin if plugin.is_file() else None


def database_path(voice: str) -> Path | None:
    """仅检查文件是否存在。授权和实际加载由插件处理。"""
    if voice not in _FOLDERS:
        return None
    for documents in (Path.home() / "Documents", Path.home() / "OneDrive" / "Documents"):
        folder = documents / "Dreamtonics" / "Synthesizer V Studio" / "databases" / _FOLDERS[voice]
        redirect = folder / "redirection.txt"
        try:
            if redirect.is_file():
                target = redirect.read_text(encoding="utf-8-sig").strip().rstrip("\0")
                if not target:
                    continue
                folder = folder / target
            path = folder / "voice.nofs"
            if path.is_file():
                return path
        except (OSError, ValueError):
            continue
    return None


def _host_path() -> Path:
    if getattr(sys, "frozen", False):
        root = Path(sys._MEIPASS)
    else:
        root = Path(__file__).resolve().parents[2] / "build"
    return root / "synthv" / "synthv_host.exe"


def _stem_dir() -> Path:
    return _config_dir() / "synthv-stems"


def _stem_file(tracks: list[VoiceTrack]) -> Path:
    # A volume edit is applied by the mixer and does not invalidate the raw take.
    score = [(tr.part, tr.voice, [
        (round(st * _RATE), round((st + dur) * _RATE), key, lyric)
        for st, dur, key, lyric, _ in tr.notes if key is not None
    ]) for tr in tracks]
    digest = hashlib.sha256(json.dumps(score).encode()).hexdigest()
    return _stem_dir() / (digest + ".npz")


def _fingerprint(files) -> str:
    version = ["sv1-2"]
    for path in files:
        if path:
            try:
                st = path.stat()
            except OSError:
                continue
            version.append((str(path), st.st_size, st.st_mtime_ns))
    return hashlib.sha256(repr(version).encode()).hexdigest()


def cache_version(voices) -> str:
    """两层播放缓存均随插件、所用声库、分轨导入和解除而失效。"""
    files = [plugin_path(), _host_path(), *(database_path(v) for v in sorted(set(voices)))]
    files.extend(sorted(_stem_dir().glob("*.npz")))
    return _fingerprint(files)


def _verified_file(voice: str) -> Path:
    return _config_dir() / "synthv" / (_FOLDERS[voice] + ".verified")


def _plugin_version(voice: str) -> str:
    return _fingerprint([plugin_path(), _host_path(), database_path(voice)])


def verified(voice: str) -> bool:
    """只信任同一插件、宿主和声库的实际试唱结果。"""
    try:
        return _verified_file(voice).read_text(encoding="ascii") == _plugin_version(voice)
    except (OSError, UnicodeError):
        return False


def _render_plugin(tracks, should_stop, on_progress):
    from src.voice.synthv_vst import render
    plugin = plugin_path()
    if not plugin:
        raise SynthVSetupRequired("未找到 Windows x64 的 Synthesizer V Studio 1 VST3 乐器，请导入分轨 WAV。")
    host = _host_path()
    if not host.is_file():
        raise SynthVSetupRequired("缺少 Synthesizer V 宿主。源码运行请先执行 python scripts/build_synthv_host.py，"
                                  "或在「音色 → Synthesizer V」导入分轨 WAV。")
    try:
        return render(host, plugin, tracks, should_stop, on_progress=on_progress)
    except SynthVError as exc:
        # Failed plug-ins must not be retried implicitly on every press of Play.
        failed = getattr(exc, "voice", None)
        for tr in tracks:
            if failed is None or failed == tr.voice:
                _verified_file(tr.voice).unlink(missing_ok=True)
        raise


def audition(track: VoiceTrack, should_stop=None, on_progress=None) -> np.ndarray:
    """直接试唱短句，绕过旧缓存和用户导入的录音。只有插件成功返回歌声才启用。"""
    if should_stop and should_stop():
        raise InterruptedError
    audio, = _render_plugin([track], should_stop, on_progress)
    if should_stop and should_stop():
        raise InterruptedError
    marker = _verified_file(track.voice)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(_plugin_version(track.voice), encoding="ascii")
    return audio


def _resample(audio: np.ndarray, source: int, target: int) -> np.ndarray:
    if source == target:
        return audio
    length = round(len(audio) * target / source)
    return np.interp(np.arange(length) * (source / target), np.arange(len(audio)), audio).astype(np.float32)


def _check_audio(audio: np.ndarray, track: VoiceTrack) -> None:
    end = max((st + dur for st, dur, key, *_ in track.notes if key is not None), default=0)
    name = VOICE_DATABASES[track.voice][0]
    if not audio.size or not np.isfinite(audio).all() or np.max(np.abs(audio)) < 1e-6:
        raise SynthVError(f"{name} 的音轨为空、静音或包含异常采样。")
    if len(audio) < round((end - 0.1) * _RATE):
        raise SynthVError(f"{name} 的音轨过短，请从曲首渲染并保留前面的休止。")


def import_stems(tracks: list[VoiceTrack], paths, *, before_commit=None) -> None:
    """所有声部都有效才原子替换。导入后无需访问原始录音。"""
    if not tracks or len(paths) != len(tracks):
        raise SynthVError("请按轨名为每个 Synthesizer V 声部选择一份分轨 WAV。")
    target = _stem_file(tracks)
    stems = []
    for tr, path in zip(tracks, paths):
        try:
            with sf.SoundFile(path) as f:
                if f.format not in {"WAV", "WAVEX", "RF64"} or f.channels not in (1, 2):
                    raise SynthVError("请选择单声道或双声道的分轨 WAV。")
                mono = f.read(dtype="float32", always_2d=True).mean(axis=1)
                audio = _resample(mono, f.samplerate, _RATE) if len(mono) else mono
        except (sf.LibsndfileError, OSError) as exc:
            raise SynthVError(f"无法读取分轨 {Path(path).name}。") from exc
        _check_audio(audio, tr)
        stems.append(audio)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temp = Path(stream.name)
    try:
        with temp.open("wb") as f:
            np.savez(f, *stems)
        if before_commit is not None:
            before_commit()
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def clear_stems(tracks: list[VoiceTrack]) -> None:
    _stem_file(tracks).unlink(missing_ok=True)


def read_tracks(tracks, enabled, sample_rate, *, window=None, should_stop=None):
    """Yield individual imported voices, retaining their musical frame offsets."""
    from src.voice.lyrics_synth import _apply_gain_envelope

    try:
        with np.load(_stem_file(tracks), allow_pickle=False) as saved:
            for i, track in enumerate(tracks):
                if should_stop:
                    should_stop()
                if not enabled(track.part):
                    continue
                raw = _resample(saved[f"arr_{i}"], _RATE, sample_rate)
                start, end = 0, len(raw)
                if window:
                    start = max(0, window[0] - sample_rate)
                    end = min(len(raw), window[1] + sample_rate)
                if start < end:
                    audio = _apply_gain_envelope(raw[start:end], sample_rate, track.notes,
                                                 include_tails=True, offset_samples=start)
                    yield track, start, audio
                del raw
    except InterruptedError:
        raise
    except (OSError, KeyError, ValueError) as exc:
        raise SynthVError("分轨副本损坏，请重新导入分轨 WAV。") from exc


def stem_excerpt(tracks: list[VoiceTrack], part: int | None, start: int, end: int) -> np.ndarray | None:
    """Read one part (or the ensemble) on the 44.1 kHz music clock. No TTS offsets."""
    from src.voice.lyrics_synth import _apply_gain_envelope

    archive = _stem_file(tracks)
    if not archive.is_file():
        return None
    mix = np.zeros(end - start, dtype=np.float32)
    try:
        with np.load(archive, allow_pickle=False) as saved:
            for i, track in enumerate(tracks):
                if part is not None and track.part != part:
                    continue
                audio = saved[f"arr_{i}"][start:end]
                mix[:len(audio)] += _apply_gain_envelope(
                    audio, _RATE, track.notes, include_tails=True, offset_samples=start,
                )
                del audio  # release this stem before decompressing the next one
    except (OSError, KeyError, ValueError) as exc:
        raise SynthVError("分轨副本损坏，请重新导入分轨 WAV。") from exc
    return mix


def _plugin_stems(tracks, should_stop, on_progress):
    """Keep dry takes independent of faders, solo selection and instrument edits."""
    from src.audio.audio_cache import cache_key_vocals, get_cached_audio, save_audio_to_cache

    keys = [cache_key_vocals([_stem_file([t]).stem], _RATE, _plugin_version(t.voice), "sv1-dry")
            for t in tracks]
    result = []
    missing = []
    for i, key in enumerate(keys):
        if should_stop and should_stop():
            raise InterruptedError
        cached = get_cached_audio(key)
        if cached is not None and cached[0].ndim == 1:
            result.append(cached[0])
        else:
            missing.append(i)
            result.append(None)
    if missing:
        fresh = _render_plugin([tracks[i] for i in missing], should_stop, on_progress)
        if len(fresh) != len(missing):
            raise SynthVError("Synthesizer V 返回的音轨数量与请求不一致。")
        for i, take in zip(missing, fresh):
            if should_stop and should_stop():
                raise InterruptedError
            result[i] = take
            save_audio_to_cache(keys[i], take, len(take)/_RATE)
    return result


def synthesize_tracks(tracks: list[VoiceTrack], sample_rate: int, should_stop=None, on_progress=None) -> list[np.ndarray]:
    """优先采用用户明确导入的整组分轨，否则启动独立的 VST3 宿主。"""
    if not tracks:
        return []
    if should_stop and should_stop():
        raise InterruptedError
    archive = _stem_file(tracks)
    if archive.is_file():
        try:
            with np.load(archive, allow_pickle=False) as saved:
                stems = [saved[f"arr_{i}"] for i in range(len(tracks))]
        except (OSError, KeyError, ValueError) as exc:
            raise SynthVError("分轨副本损坏，请重新导入分轨 WAV。") from exc
    else:
        missing = [VOICE_DATABASES[voice][0] for voice in dict.fromkeys(t.voice for t in tracks)
                   if not verified(voice)]
        if missing:
            raise SynthVSetupRequired(f"未找到匹配的分轨。请导入 WAV，或先在「音色 → Synthesizer V」"
                                      f"试唱并启用 {'、'.join(missing)}。")
        stems = _plugin_stems(tracks, should_stop, on_progress)
    return [_resample(stem, _RATE, sample_rate) for stem in stems]
