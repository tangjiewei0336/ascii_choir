"""使用虚拟时钟和宿主输出文件测试等待逻辑，无需安装插件。"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from src.voice import synthv_vst as vst
from src.voice.lyrics_synth import VoiceTrack


@pytest.fixture
def host(monkeypatch):
    child = MagicMock()
    child.__enter__.return_value = child
    child.returncode = None
    child.poll.side_effect = lambda: child.returncode
    clock = SimpleNamespace(now=0, child=child, updates={})

    def start(cmd, *, cwd, **kwargs):
        clock.folder = cwd
        clock.frames = list(map(int, cmd[2:]))
        (cwd / "blank.state").write_bytes(b'{"projectContent":"{}"}')
        return child

    def advance(seconds):
        clock.now = round(clock.now + seconds, 3)
        assert clock.now < 240, "宿主应在无进展时停止"
        if clock.now in clock.updates:
            clock.updates[clock.now](clock.folder)

    monkeypatch.setattr(vst.subprocess, "Popen", start)
    monkeypatch.setattr(vst, "time", SimpleNamespace(monotonic=lambda: clock.now, sleep=advance))
    return clock


def test_startup_does_not_wait_for_song_timeout(host, tmp_path):
    updates = []
    with pytest.raises(vst.SynthVError, match="启动超时"):
        vst._run("host", "plugin", tmp_path, [{}, {}], [771750] * 2, None, updates.append)
    assert host.now == 30
    assert len(updates) == 30
    assert "正在加载" in updates[0] and "29 秒" in updates[-1]
    host.child.kill.assert_called_once()
    host.child.wait.assert_called_once()


def test_missing_state_does_not_count_as_a_finished_track(host, tmp_path):
    (tmp_path / "ready").touch()
    (tmp_path / "0.raw").write_bytes(bytes(16))
    with pytest.raises(vst.SynthVError, match="载入工程超时"):
        vst._run("host", "plugin", tmp_path, [{}], [4], None)
    assert host.now == 24
    host.child.kill.assert_called_once()


def test_progress_extends_wait_but_stalled_track_times_out(host, tmp_path):
    (tmp_path / "ready").touch()
    host.updates = {
        20: lambda d: (d / "0.loaded").write_bytes(b"first"),
        40: lambda d: (d / "0.raw").write_bytes(bytes(8)),
        60: lambda d: (d / "0.raw").write_bytes(bytes(12)),
    }
    updates = []
    with pytest.raises(vst.SynthVError, match="合成歌声超时"):
        vst._run("host", "plugin", tmp_path, [{}], [4], None, updates.append)
    assert host.now == 84
    assert "载入工程" in updates[0]
    assert "合成歌声" in updates[-1]
    host.child.kill.assert_called_once()


@pytest.mark.parametrize("silent", [False, True])
def test_stuck_teardown_still_validates_finished_audio(host, silent):
    def complete(folder):
        (folder / "0.loaded").write_bytes((folder / "0.state").read_bytes())
        signal = np.zeros(host.frames[0], dtype="<f4")
        if not silent:
            signal[:] = np.random.default_rng(42).normal(0, 0.1, len(signal))
        signal.tofile(folder / "0.raw")

    host.updates = {1: lambda d: (d / "ready").touch(), 2: complete}
    tracks = [VoiceTrack(0, "sv:teto", [(0, 0.5, 60, "そ", 80)])]
    updates = []
    if silent:
        with pytest.raises(vst.SynthVError, match="静音"):
            vst.render("host", "plugin", tracks, None, on_progress=updates.append)
    else:
        stem, = vst.render("host", "plugin", tracks, None, on_progress=updates.append)
        assert len(stem) == vst._RATE
    assert host.now == 6
    assert "正在关闭" in updates[-1]
    host.child.kill.assert_called_once()
    host.child.wait.assert_called_once()


@pytest.mark.parametrize("bad_track", [0, 1, None])
def test_isolated_hosts_stop_on_first_invalid_stem(host, bad_track):
    tracks = [VoiceTrack(0, "sv:teto", [(0, 0.5, 60, "そ", 80)]),
              VoiceTrack(1, "sv:gumi", [(0, 0.5, 64, "ら", 80)])]
    folders = []
    updates = []

    def complete(folder):
        assert host.frames == [vst._RATE * 2]
        (folder / "0.loaded").write_bytes((folder / "0.state").read_bytes())
        signal = np.zeros(host.frames[0], dtype="<f4")
        if len(folders) != bad_track:
            signal[:] = np.random.default_rng(42).normal(0, 0.1, len(signal))
        signal.tofile(folder / "0.raw")
        folders.append(folder)

    ready = lambda d: (d / "ready").touch()
    host.updates = {1: ready, 2: complete, 7: ready, 8: complete}
    if bad_track is not None:
        with pytest.raises(vst.SynthVError, match="静音") as error:
            vst.render("host", "plugin", tracks, None, updates.append)
        assert error.value.voice == tracks[bad_track].voice
        assert len(folders) == bad_track + 1
    else:
        assert len(vst.render("host", "plugin", tracks, None, updates.append)) == 2
        assert len(folders) == 2
    assert len(set(folders)) == len(folders)
    assert all(not folder.exists() for folder in folders)
    assert "Kasane Teto（1/2）" in updates[0]
    assert any("GUMI AI（2/2）" in msg for msg in updates) == (bad_track != 0)


def test_cancel_during_render_does_not_wait_for_timeout(host, tmp_path):
    (tmp_path / "ready").touch()
    with pytest.raises(InterruptedError):
        vst._run("host", "plugin", tmp_path, [{}], [4], lambda: host.now >= 0.15)
    assert host.now == 0.15
    host.child.kill.assert_called_once()
    host.child.wait.assert_called_once()


def test_host_failure_propagates_immediately(host, tmp_path):
    host.updates = {1: lambda _: setattr(host.child, "returncode", 9)}
    with pytest.raises(vst.SynthVError, match="宿主退出（9）"):
        vst._run("host", "plugin", tmp_path, [{}], [4], None)
    assert host.now == 1
    host.child.kill.assert_not_called()
