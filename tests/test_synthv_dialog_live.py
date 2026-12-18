"""SynthV 面板的清唱路径。仅测试后台工作函数，不创建窗口或访问音频设备。"""
import sys
import threading
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest

pytest.importorskip("tkinter")

from src.audio import audio_cache
from src.voice import lyrics_synth, synthv, synthv_dialog, synthv_live, synthv_project


DUET = r"""\bpm{120}
\lyrics{そ}{0}{sv:teto}{0}{100}
\lyrics{ら}{1}{sv:gumi}{0}{100}
\lyrics{し}{2}{5}
& |1---|
& |0 3--|
& |5---|
& |1---|"""


@pytest.fixture
def preview(monkeypatch, tmp_path):
    device = MagicMock()
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    monkeypatch.setattr(audio_cache, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(synthv, "_stem_dir", lambda: tmp_path / "imports")
    monkeypatch.setattr(synthv, "_render_plugin", Mock(side_effect=AssertionError))
    monkeypatch.setattr(synthv, "cache_version", Mock(return_value="test"))
    monkeypatch.setattr(synthv_live, "connected", Mock(return_value=True))
    monkeypatch.setattr(synthv_live, "play", Mock())
    monkeypatch.setattr(lyrics_synth, "synthesize_acappella", Mock(side_effect=AssertionError))
    return device


def test_connected_preview_is_sv_only(preview, tmp_path):
    (tmp_path / "song.choir").write_text(DUET, encoding="utf-8")
    session = synthv_live.play.return_value
    session.position.side_effect = [0, 2]
    status = Mock()
    synthv_dialog._preview(r"\import{song.choir}", tmp_path, threading.Event(), on_status=status)
    tracks, = synthv_live.play.call_args.args
    assert [(t.voice, t.part) for t in tracks] == [("sv:teto", 0), ("sv:gumi", 1)]
    assert tracks[1].notes[-1] == (0.5, 1.5, 64, "ら", 100)
    assert synthv_live.play.call_args.kwargs["duration_seconds"] == 2
    assert synthv_live.play.call_args.kwargs["on_status"] is status
    session.stop.assert_called_once()
    preview.OutputStream.assert_not_called()
    lyrics_synth.synthesize_acappella.assert_not_called()
    synthv.cache_version.assert_not_called()


@pytest.mark.parametrize("end", ["stop", "disconnect", "editor"])
def test_live_preview_always_releases_session(preview, tmp_path, end):
    stop = threading.Event()
    session = synthv_live.play.return_value
    if end == "disconnect":
        session.position.side_effect = synthv.SynthVError("失联")
        with pytest.raises(synthv.SynthVError, match="失联"):
            synthv_dialog._preview(DUET, tmp_path, stop)
    else:
        session.position.return_value = -1
        if end == "stop":
            session.position.side_effect = lambda: stop.set() or 0.5
        synthv_dialog._preview(DUET, tmp_path, stop)
    session.position.assert_called_once()
    session.stop.assert_called_once()
    preview.OutputStream.assert_not_called()


def test_imported_stems_have_priority_even_when_connected(preview, tmp_path):
    tracks = synthv_project.score_tracks(DUET, str(tmp_path))
    archive = synthv._stem_file(tracks)
    archive.parent.mkdir()
    np.savez(archive, np.full(88200, 0.2, np.float32), np.full(88200, 0.1, np.float32))
    synthv_dialog._preview(DUET, tmp_path, threading.Event())
    synthv_live.play.assert_not_called()
    samples = preview.OutputStream.return_value.__enter__.return_value.write.call_args.args[0]
    np.testing.assert_allclose(samples, 0.3)


@pytest.mark.parametrize("mode", ["disconnected", "classic", "audition", "other"])
def test_local_previews_stay_local(preview, tmp_path, monkeypatch, mode):
    audio = np.ones(441, dtype=np.float32)
    synthv_live.connected.return_value = mode != "disconnected"
    monkeypatch.setattr(synthv, "audition", Mock(return_value=audio))
    monkeypatch.setattr(lyrics_synth, "synthesize_acappella", Mock(return_value=(audio, 0.01)))
    score = "\\lyrics{そ}{0}{sv:teto}\n& |1---|"
    if mode == "other":
        score = score.replace("sv:teto", "teto")
    synthv_dialog._preview(score, tmp_path, threading.Event(),
                           classic=mode == "classic", audition=mode == "audition")
    if mode == "audition":
        synthv.audition.assert_called_once()
        lyrics_synth.synthesize_acappella.assert_not_called()
    else:
        options = lyrics_synth.synthesize_acappella.call_args.kwargs
        assert options["voice_id_override"] == ("teto" if mode == "classic" else None)
    synthv_live.play.assert_not_called()
    preview.OutputStream.assert_called_once()
