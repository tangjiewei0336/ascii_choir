"""用一次性 Windows 宿主加载本机 Synthesizer V VST3，隔离原生插件及其线程。"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import time

import numpy as np

from src.voice.synthv import _check_audio, _RATE, SynthVError
from src.voice.synthv_project import make_project, VOICE_DATABASES

_LEAD_SECONDS = 1
_STARTUP_TIMEOUT = 30
_STALL_TIMEOUT = 24
_EXIT_GRACE = 4
_HINT = ("请检查 Synthesizer V Studio Pro 1 和对应声库是否已在 VST3 中激活。"
         "也可在「音色 → Synthesizer V」导出 .svp 并导入分轨 WAV。")


def _state(blob: bytes) -> tuple[dict, bytes]:
    # Studio 1 stores the project as an embedded SVP string. Leave all other
    # session options and the binary part of the VST3 component state intact.
    heading, separator, tail = blob.partition(b"\0")
    data = json.loads(heading)
    if not isinstance(data.get("projectContent"), str) or data.get("projectPath"):
        raise SynthVError("插件未提供内嵌 Synthesizer V 工程。")
    return data, separator + tail


def _write_inputs(folder: Path, projects: list[dict]) -> None:
    data, tail = _state((folder / "blank.state").read_bytes())
    for i, project in enumerate(projects):
        data["projectContent"] = json.dumps(project, ensure_ascii=False, separators=(",", ":"))
        content = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        (folder / f"{i}.state").write_bytes(content + tail)
    (folder / "run").touch()


def _signature(project: dict) -> list:
    return [
        (tr["mainRef"]["database"]["name"],
         [(n["pitch"], n["onset"], n["duration"], n["lyrics"]) for n in tr["mainGroup"]["notes"]])
        for tr in project["tracks"]
    ]


def _guide_tone(audio: np.ndarray) -> bool:
    """Studio 1 可能只播放正弦导音。检测连续窄带纯音，避免当作歌声缓存。"""
    width = 2048
    count = len(audio) // width
    if not count:
        return False
    blocks = audio[:count * width].reshape(count, width)
    # Only examine the loudest frames. A short attack or a gap is not a voice.
    levels = np.einsum("ij,ij->i", blocks, blocks)
    loud = np.flatnonzero(levels > levels.max() * 0.05)
    if not loud.size:
        return False
    rows = blocks[loud[::max(1, len(loud) // 128)]]
    power = np.abs(np.fft.rfft(rows * np.hanning(width))) ** 2
    strongest = np.argmax(power, axis=1)
    band = np.abs(np.arange(power.shape[1]) - strongest[:, None]) <= 2
    fraction = (power * band).sum(axis=1) / power.sum(axis=1)
    return bool(np.median(fraction) > 0.995)


def _read_result(folder: Path, index: int, project: dict, frames: int, track) -> np.ndarray:
    data, _ = _state((folder / f"{index}.loaded").read_bytes())
    if _signature(json.loads(data["projectContent"])) != _signature(project):
        raise SynthVError(f"Synthesizer V 未载入所请求的歌手或音符。{_HINT}")
    samples = np.fromfile(folder / f"{index}.raw", dtype="<f4")
    if len(samples) != frames:
        raise SynthVError(f"Synthesizer V 未完成分轨渲染。{_HINT}")
    audio = samples[_LEAD_SECONDS * _RATE:]
    try:
        _check_audio(audio, track)
    except SynthVError as exc:
        raise SynthVError(f"{exc}{_HINT}") from exc
    if _guide_tone(audio):
        raise SynthVError(f"Synthesizer V 只返回了提示音，未生成歌声。{_HINT}")
    return audio


def _render_progress(folder: Path, frames: list[int], index: int) -> tuple[int, int]:
    """宿主按顺序写分轨。返回首个未完成的分轨及已写字节数，-1 表示尚未载入工程。"""
    while index < len(frames):
        state = folder / f"{index}.loaded"
        if not state.is_file() or not state.stat().st_size:
            return index, -1
        try:
            # On Windows the directory entry can lag behind a file still open for writing.
            with (folder / f"{index}.raw").open("rb") as stream:
                written = stream.seek(0, 2)
        except (FileNotFoundError, PermissionError):
            return index, 0
        expected = frames[index] * np.dtype("<f4").itemsize
        if written < expected:
            return index, written
        if written > expected:
            raise SynthVError(f"Synthesizer V 第 {index + 1} 轨音频长度异常。{_HINT}")
        index += 1
    return index, 0


def _run(host, plugin, folder, projects, frames, should_stop, on_progress=None):
    cmd = [str(host), str(plugin), *map(str, frames)]
    start = last_progress = time.monotonic()
    index, written = high_water = (-1, -1)
    reported = None
    with (folder / "host.log").open("wb") as log, subprocess.Popen(
        cmd, cwd=folder, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as proc:
        try:
            while proc.poll() is None:
                if should_stop and should_stop():
                    raise InterruptedError
                if index < 0 and (folder / "ready").exists():
                    _write_inputs(folder, projects)
                    index = 0
                if index >= 0:
                    index, written = _render_progress(folder, frames, index)
                now = time.monotonic()
                if (index, written) > high_water:
                    high_water = index, written
                    last_progress = now
                idle = now - last_progress
                if index < 0:
                    status = "正在加载 Synthesizer V"
                    if idle >= _STARTUP_TIMEOUT:
                        raise SynthVError(f"Synthesizer V 启动超时（{_STARTUP_TIMEOUT} 秒）。{_HINT}")
                elif index == len(frames):
                    status = "正在关闭 Synthesizer V 宿主"
                    if idle >= _EXIT_GRACE:
                        # All files are present. Stop our stuck worker in finally, then
                        # let render() validate each project, length and waveform as usual.
                        return
                else:
                    action = "载入工程" if written < 0 else "合成歌声"
                    status = f"正在{action}"
                    if idle >= _STALL_TIMEOUT:
                        raise SynthVError(f"Synthesizer V {action}超时（{_STALL_TIMEOUT} 秒无进展）。{_HINT}")
                elapsed = int(now - start)
                if on_progress and reported != (index, written >= 0, elapsed):
                    on_progress(f"{status}… {elapsed} 秒")
                    reported = index, written >= 0, elapsed
                time.sleep(0.05)
            if proc.returncode != 0 or index < 0:
                raise SynthVError(f"Synthesizer V 宿主退出（{proc.returncode}）。{_HINT}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _render_track(host, plugin, track, should_stop, on_progress) -> np.ndarray:
    try:
        project = make_project([track], lead_seconds=_LEAD_SECONDS)
        end = max(
            start + dur for start, dur, key, *_ in track.notes if key is not None
        )
        frames = round(_RATE * (_LEAD_SECONDS + 0.5 + end))
        with tempfile.TemporaryDirectory(prefix="ascii-choir-sv-") as tmp:
            folder = Path(tmp)
            _run(host, plugin, folder, [project], [frames], should_stop, on_progress)
            if should_stop and should_stop():
                raise InterruptedError
            return _read_result(folder, 0, project, frames, track)
    except InterruptedError:
        raise
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        raise SynthVError(f"无法读取 Synthesizer V 的工程或音频（{exc}）。{_HINT}") from exc


def render(host: Path, plugin: Path, tracks, should_stop, on_progress=None) -> list[np.ndarray]:
    """Studio 1 切换工程时可能卡住，每轨独享宿主，校验成功后再启动下一轨。"""
    stems = []
    for index, track in enumerate(tracks, 1):
        if should_stop and should_stop():
            raise InterruptedError
        singer = VOICE_DATABASES[track.voice][0]
        label = f"{singer}（{index}/{len(tracks)}）"

        def report(status, prefix=label):
            on_progress(f"{prefix} {status}")

        try:
            stems.append(_render_track(host, plugin, track, should_stop, report if on_progress else None))
        except SynthVError as exc:
            exc.voice = track.voice
            raise
    return stems
