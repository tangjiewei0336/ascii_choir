"""在临时目录模拟 Studio 的脚本握手、分轨写入和离线混音。"""
import json
import os
from threading import Event
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf

from src.voice import lyrics_synth, synthv, synthv_live as live
from src.voice.lyrics_synth import VoiceTrack
from src.voice.synthv import SynthVError


RATE = 44100
TRACKS = [
    VoiceTrack(1, "sv:gumi", [(0, .5, None, "", 60), (.5, .5, 67, "み", 25)]),
    VoiceTrack(4, "sv:teto", [(0, .5, 60, "て", 50), (.5, .5, 62, "と", 0)]),
    VoiceTrack(2, "sv:teto", [(0, 1, 64, "あ", 150)]),
]


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "_config_dir", lambda: tmp_path)
    monkeypatch.setattr(live, "_script_dir", lambda: tmp_path)
    monkeypatch.setattr(synthv, "_stem_dir", lambda: tmp_path / "stems")
    monkeypatch.setattr(synthv, "_render_plugin", Mock(side_effect=AssertionError))
    monkeypatch.setattr(synthv, "cache_version", lambda _: "test")
    monkeypatch.setattr(lyrics_synth, "get_cached_audio", lambda _: None)
    monkeypatch.setattr(lyrics_synth, "save_audio_to_cache", Mock())
    folder = live.install().parent
    (folder / "status.txt").write_text("AC2 - IDLE 0 OK")
    return folder


def test_dedicated_wav_project_preserves_edits(studio):
    path = studio / "ASCII Choir WAV.svp"
    doc = json.loads(path.read_bytes().rstrip(b"\0"))
    config = doc["renderConfig"]
    assert config["destination"] == str(studio / "wav")
    assert config["filename"] == "Choir"
    assert config["exportMixDown"] is False
    assert all(track["renderEnabled"] and not track["mainGroup"]["notes"] for track in doc["tracks"])
    path.write_bytes(b"user changes")
    live.install()
    assert path.read_bytes() == b"user changes"


def test_wav_requires_idle_or_ready_ac2_editor(studio):
    status = studio / "status.txt"
    for phase in ("IDLE", "STOPPED", "READY"):
        status.write_text(f"AC2 - {phase} 0 OK")
        assert live.wav_connected()
    os.utime(status, (100, 100))
    assert not live.wav_connected()
    for phase in ("PLAYING", "PREPARING", "OFFLINE", "ERROR"):
        status.write_text(f"AC2 - {phase} 0 OK")
        assert not live.wav_connected()
    status.write_text("AC1 - IDLE 0 OK")
    assert live.connected() and not live.wav_connected()
    with pytest.raises(SynthVError):
        live.receive_wav(TRACKS, Event(), Mock())
    assert not (studio / "request.txt").exists()


def _ready(studio):
    request = (studio / "request.txt").read_text(encoding="utf-8")
    token = request.split()[1]
    (studio / "status.txt").write_text(f"AC2 {token} READY 0 OK")
    return token


def test_large_score_allows_script_time_but_keeps_timeout_bounded():
    assert live._load_timeout("WAV\nnote\nEND\n") == live._REPLY_TIMEOUT
    assert live._load_timeout("WAV\n" + "note\n" * 1038 + "END\n") > 60
    assert live._load_timeout("WAV\n" + "note\n" * 10000 + "END\n") == 180


def test_header_only_files_are_not_reported_as_complete(studio, monkeypatch):
    stop, messages = Event(), []
    now = 0
    monkeypatch.setattr(live.time, "monotonic", lambda: now)

    def tick(_):
        nonlocal now
        now += 16
        assert now <= 48
        if len(messages) == 2:
            stop.set()
            return
        _ready(studio)
        for slot in range(1, 4):
            live._wav_path(slot).write_bytes(b"\0" * 44)

    monkeypatch.setattr(stop, "wait", tick)
    live.receive_wav(TRACKS, stop, messages.append)
    assert "0/3" in messages[-1] and "导出为文件" not in messages[-1]
    assert not synthv._stem_file(TRACKS).exists()


def test_receive_complete_stems_in_score_order_and_apply_gain_once(studio, monkeypatch):
    request = studio / "request.txt"
    folder = studio / "wav"
    teto, gumi, harmony, unused = paths = [folder / name for name in (
        "Choir_AC1_Kasane_Teto.wav", "Choir_AC2_GUMI_AI.wav",
        "Choir_AC3_Kasane_Teto.wav", "Choir_AC4_GUMI_AI.wav",
    )]
    unrelated = folder / "original.wav"
    unrelated.write_bytes(b"keep")
    receive = Mock(wraps=synthv.import_stems)
    monkeypatch.setattr(synthv, "import_stems", receive)
    saved = {}

    def export():
        token = _ready(studio)
        # 文件渲染没有试听的 1 秒预滚。包括静音音符在内，渲染时均为 0 dB。
        assert request.read_text(encoding="utf-8").splitlines() == [
            f"WAV {token} 1000",
            "2\t705600000\t705600000\t67\t0\tみ",
            "1\t0\t705600000\t60\t0\tて",
            "1\t705600000\t705600000\t62\t0\tと",
            "3\t0\t1411200000\t64\t0\tあ",
            "END",
        ]
        sf.write(teto, np.full(RATE, .25), RATE)
        sf.write(gumi, np.repeat([0., .125], RATE // 2), RATE)
        yield
        yield  # 两条轨道都已稳定，但仍缺第三条。
        harmony.write_bytes(b"\0" * 44)
        yield
        yield  # 只有文件头。
        sf.write(harmony, np.full(RATE // 2, .0625), RATE)
        yield
        sf.write(harmony, np.full(RATE, .0625), RATE)
        sf.write(unused, np.zeros(RATE), RATE)
        saved.update({p: p.read_bytes() for p in paths})
        yield
        yield  # 全部稳定后才能导入。

    steps = export()
    stop, status = Event(), Mock()

    def tick(_):
        receive.assert_not_called()
        next(steps)

    monkeypatch.setattr(stop, "wait", tick)
    live.receive_wav(TRACKS, stop, status)
    status.assert_called_once()
    receive.assert_called_once()
    assert receive.call_args.args == (TRACKS, [gumi, teto, harmony])
    command, token = request.read_text().split()
    assert command == "STOP"
    assert unrelated.read_bytes() == b"keep"
    for path in paths:
        assert (folder / token / path.name).read_bytes() == saved[path]
        assert not path.exists()

    # 使用刚刚导入的临时副本，验证 25%、50%、0% 和 150% 在本地各生效一次。
    audio, duration = lyrics_synth.render_vocals(TRACKS, RATE)
    assert duration == 1
    np.testing.assert_array_equal(audio, np.repeat([.25 * .5, .125 * .25], RATE // 2) + .0625 * 1.5)


@pytest.mark.parametrize("new_owner", [False, True])
def test_cancel_ignores_old_wavs_and_never_stops_a_new_request(studio, monkeypatch, new_owner):
    request = studio / "request.txt"
    paths = [live._wav_path(slot) for slot in (1, 2, 3)]
    for path in paths:
        path.write_bytes(b"old" * 100)
    stop, receive = Event(), Mock()
    monkeypatch.setattr(synthv, "import_stems", receive)
    token = None
    ticks = 0

    def tick(_):
        nonlocal token, ticks
        ticks += 1
        if ticks == 1:
            token = _ready(studio)
            paths[0].write_bytes(b"changed" * 100)
        elif ticks == 4:
            if new_owner:
                request.write_text("WAV other 1000\n")
            stop.set()

    monkeypatch.setattr(stop, "wait", tick)
    live.receive_wav(TRACKS, stop, Mock())
    receive.assert_not_called()
    assert request.read_text() == ("WAV other 1000\n" if new_owner else f"STOP {token}\n")
    assert paths[0].read_bytes() == b"changed" * 100
    assert all(path.read_bytes() == b"old" * 100 for path in paths[1:])


def test_cancel_before_send_preserves_previous_request(studio):
    request = studio / "request.txt"
    request.write_text("PLAY other 2000\n")
    stop = Event()
    stop.set()
    live.receive_wav(TRACKS, stop, Mock())
    assert request.read_text() == "PLAY other 2000\n"


def test_lost_editor_after_ready_stops_without_importing(studio, monkeypatch):
    stop = Event()
    messages = []
    steps = iter(("ready", "lost"))

    def tick(_):
        if next(steps) == "lost":
            (studio / "status.txt").write_text("AC2 other READY 0 OK")
        else:
            _ready(studio)

    monkeypatch.setattr(stop, "wait", tick)
    with pytest.raises(SynthVError):
        live.receive_wav(TRACKS, stop, messages.append)
    assert len(messages) == 1
    assert (studio / "request.txt").read_text().startswith("STOP ")
    assert not synthv._stem_file(TRACKS).exists()


def test_unrelated_ready_heartbeat_cannot_acknowledge_a_new_export(studio, monkeypatch):
    (studio / "status.txt").write_text("AC2 other READY 0 OK")
    stop, status = Event(), Mock()
    now = 0

    def tick(_):
        nonlocal now
        assert now == 0
        now = live._REPLY_TIMEOUT + 1

    monkeypatch.setattr(stop, "wait", tick)
    monkeypatch.setattr(live.time, "monotonic", lambda: now)
    with pytest.raises(SynthVError):
        live.receive_wav(TRACKS, stop, status)
    status.assert_not_called()
    assert (studio / "request.txt").read_text().startswith("STOP ")


@pytest.mark.parametrize("failure", ["invalid", "cancel", "new_request"])
def test_failed_import_leaves_previous_take_and_new_sources_intact(studio, monkeypatch, failure):
    request = studio / "request.txt"
    archive = synthv._stem_file(TRACKS)
    archive.parent.mkdir()
    archive.write_bytes(b"previous")
    paths = [live._wav_path(slot) for slot in (1, 2, 3)]
    stop = Event()
    now = 0

    def tick(_):
        nonlocal now
        if not now:
            _ready(studio)
            for path in paths:
                sf.write(path, np.full(RATE, .25), RATE)
            if failure == "invalid":
                paths[-1].write_bytes(b"broken" * 100)
        now += 1
        assert now <= 60

    monkeypatch.setattr(stop, "wait", tick)
    monkeypatch.setattr(live.time, "monotonic", lambda: now)
    receive = Mock(wraps=synthv.import_stems)
    monkeypatch.setattr(synthv, "import_stems", receive)
    if failure != "invalid":
        check = synthv._check_audio

        def interrupt_during_read(audio, track):
            check(audio, track)
            if failure == "cancel":
                stop.set()
            else:
                request.write_text("WAV newer 1000\n")

        monkeypatch.setattr(synthv, "_check_audio", interrupt_during_read)
    if failure == "cancel":
        live.receive_wav(TRACKS, stop, Mock())
        assert stop.is_set()
    else:
        with pytest.raises(SynthVError):
            live.receive_wav(TRACKS, stop, Mock())
    if failure == "invalid":
        assert receive.call_count == 4  # 首次失败后最多重试三次。
        assert paths[-1].read_bytes() == b"broken" * 100
    assert archive.read_bytes() == b"previous"
    assert list(archive.parent.iterdir()) == [archive]
    assert all(path.exists() for path in paths)
    if failure == "new_request":
        assert request.read_text() == "WAV newer 1000\n"
    else:
        assert request.read_text().startswith("STOP ")


def test_incomplete_wav_recovers_when_studio_finishes_writing(studio, monkeypatch):
    tracks = TRACKS[:1]
    path = live._wav_path(2)
    stop = Event()
    receive = Mock(wraps=synthv.import_stems)
    monkeypatch.setattr(synthv, "import_stems", receive)
    ticks = 0

    def tick(_):
        nonlocal ticks
        ticks += 1
        assert ticks < 20
        if ticks == 1:
            _ready(studio)
            sf.write(path, np.full(RATE // 2, .25), RATE)
        elif receive.called and path.exists() and sf.info(path).frames < RATE:
            # 写入半途停顿超过两次快照的间隔，首次尝试读取时仍然过短。
            assert not synthv._stem_file(tracks).exists()
            sf.write(path, np.full(RATE, .25), RATE)

    monkeypatch.setattr(stop, "wait", tick)
    live.receive_wav(tracks, stop, Mock())
    assert receive.call_count == 2
    with np.load(synthv._stem_file(tracks), allow_pickle=False) as saved:
        np.testing.assert_array_equal(saved["arr_0"], np.full(RATE, .25))
