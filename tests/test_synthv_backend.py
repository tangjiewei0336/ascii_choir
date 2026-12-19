"""Exercise editor round trips and VST3 error handling without loading a plug-in."""
import json
import os
from unittest.mock import MagicMock

import numpy as np
import pytest
import soundfile as sf

from src.audio import audio_cache
from src.audio.player import Player
from src.voice import synthv, synthv_project, synthv_vst
from src.voice.lyrics_synth import synthesize_acappella


SCORE = r"""// @mixer classic
\bpm{120}
\lyrics{そ}{0}{sv:teto}{0}{50}
\lyrics{ら}{1}{sv:gumi}{0}{25}
& |1- 0-|
& |0- 3-|"""


@pytest.fixture
def duet(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_cache, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(synthv, "_config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(synthv, "_stem_dir", lambda: tmp_path / "stems")
    monkeypatch.setattr(synthv, "plugin_path", lambda: None)
    monkeypatch.setattr(synthv, "database_path", lambda _: None)
    monkeypatch.setattr(synthv, "_host_path", lambda: tmp_path / "absent")
    tracks = synthv_project.score_tracks(SCORE, None)
    paths = [tmp_path / "t.wav", tmp_path / "g.wav"]
    sf.write(paths[0], np.full(44100, 0.125), 44100)
    stereo = np.zeros((96000, 2))
    stereo[48000:] = (0.125, 0.375)
    sf.write(paths[1], stereo, 48000)
    return tracks, paths


def test_automatic_render_only_after_successful_audition(duet, tmp_path, monkeypatch):
    tracks, paths = duet
    monkeypatch.setattr(synthv, "plugin_path", lambda: paths[0])
    monkeypatch.setattr(synthv, "_host_path", lambda: paths[1])
    fake = MagicMock(return_value=[np.ones(44100, dtype=np.float32)])
    monkeypatch.setattr(synthv_vst, "render", fake)
    for _ in range(2):
        with pytest.raises(synthv.SynthVSetupRequired):
            synthv.synthesize_tracks(tracks, 44100)
    fake.assert_not_called()
    # A previously imported stem must never count as proof the plug-in works.
    synthv.import_stems(tracks[:1], paths[:1])
    synthv.audition(tracks[0])
    fake.assert_called_once()
    assert synthv.verified("sv:teto") and not synthv.verified("sv:gumi")
    with pytest.raises(synthv.SynthVSetupRequired):
        synthv.synthesize_tracks(tracks, 44100)
    synthv.audition(tracks[1])
    assert synthv.verified("sv:gumi")
    timeout = synthv.SynthVError("超时")
    timeout.voice = "sv:gumi"
    fake.side_effect = timeout
    with pytest.raises(synthv.SynthVError, match="超时"):
        synthv.synthesize_tracks(tracks, 44100)
    assert synthv.verified("sv:teto") and not synthv.verified("sv:gumi")
    with pytest.raises(synthv.SynthVSetupRequired):
        synthv.synthesize_tracks(tracks, 44100)
    assert fake.call_count == 3
    paths[1].write_bytes(b"new version")
    assert not synthv.verified("sv:teto")


def test_cancelled_audition_cannot_enable_automatic_render(duet, monkeypatch):
    tracks, paths = duet
    monkeypatch.setattr(synthv, "plugin_path", lambda: paths[0])
    monkeypatch.setattr(synthv, "_host_path", lambda: paths[1])
    monkeypatch.setattr(synthv_vst, "render", MagicMock(side_effect=InterruptedError))
    with pytest.raises(InterruptedError):
        synthv.audition(tracks[0])
    assert not synthv.verified("sv:teto")


def test_import_render_and_clear(duet, tmp_path):
    tracks, paths = duet
    engine = Player(str(tmp_path))
    with pytest.raises(synthv.SynthVError, match="未找到"):
        engine.render_audio(SCORE)
    synthv.import_stems(tracks, paths)
    audio, duration = engine.render_audio(SCORE)
    assert duration == 2 and len(audio) == 88200
    np.testing.assert_allclose(audio, 0.0625)
    np.testing.assert_array_equal(synthesize_acappella(SCORE)[0], audio)
    louder = engine.render_audio(SCORE.replace("{50}", "{100}"))[0]
    assert louder[0] == 0.125 and louder[-1] == 0.0625
    for edited in (SCORE.replace("そ", "よ"), SCORE.replace("1-", "5-"), SCORE.replace("120", "90")):
        with pytest.raises(synthv.SynthVError, match="未找到"):
            engine.render_audio(edited)
    sf.write(paths[0], np.full(44100, 0.25), 44100)
    synthv.import_stems(tracks, paths)
    assert engine.render_audio(SCORE)[0][0] == 0.125
    synthv.clear_stems(tracks)
    assert all(path.is_file() for path in paths)
    with pytest.raises(synthv.SynthVError, match="未找到"):
        engine.render_audio(SCORE)


def test_atomic_import_of_complete_stems_only(duet):
    tracks, paths = duet
    synthv.import_stems(tracks, paths)
    original = synthv.synthesize_tracks(tracks, 44100)
    for bad in (np.zeros(88200), np.ones(4410), np.array([])):
        sf.write(paths[1], bad, 44100)
        with pytest.raises(synthv.SynthVError):
            synthv.import_stems(tracks, paths)
        np.testing.assert_equal(synthv.synthesize_tracks(tracks, 44100)[1], original[1])


def test_watch_requires_complete_unique_new_matches(tmp_path, duet):
    tracks, _ = duet
    svp = tmp_path / "合唱.svp"
    synthv_project.export_score(SCORE, None, svp)
    found = lambda: synthv_project.find_renders(svp, tracks)
    stamp = svp.stat().st_mtime + 5
    def create(name):
        path = tmp_path / name
        path.touch()
        os.utime(path, (stamp, stamp))
        return path
    create("其他-GUMI AI · 1.wav")
    create("合唱_GUMI AI · 11.wav")
    gumi = create("合唱-02-GUMI AI · 1.wav")
    assert found() == []
    teto = create("合唱_Kasane_Teto_0.WAV")
    assert found() == [teto, gumi]
    create("合唱-01-Kasane Teto · 0.wav")
    assert found() == []
    os.utime(teto, (stamp - 10, stamp - 10))
    os.utime(gumi, (stamp - 10, stamp - 10))
    assert found() == []


def test_component_roundtrip_and_reject_bad_audio(tmp_path, duet):
    tracks, _ = duet
    tr = tracks[0]
    project = synthv_project.make_project([tr], lead_seconds=1)
    tail = b"\0\xff\0opaque"
    (tmp_path / "blank.state").write_bytes(b'{"projectPath":"","other":123,"projectContent":"{}"}' + tail)
    synthv_vst._write_inputs(tmp_path, [project])
    data = (tmp_path / "0.state").read_bytes()
    assert data.endswith(tail)
    header, _ = synthv_vst._state(data)
    assert header["other"] == 123
    assert json.loads(header["projectContent"]) == project
    loaded = tmp_path / "0.loaded"
    loaded.write_bytes(data)
    frames = 44100 * 2
    raw = tmp_path / "0.raw"
    def read():
        return synthv_vst._read_result(tmp_path, 0, project, frames, tr)
    sine = np.sin(np.arange(frames) * 2 * np.pi * 330 / 44100).astype("<f4")
    for bad in (sine, sine[:5], np.zeros_like(sine), np.full_like(sine, np.nan)):
        bad.tofile(raw)
        with pytest.raises(synthv.SynthVError):
            read()
    harmonics = sine + 0.2 * np.sin(np.arange(frames) * 2 * np.pi * 990 / 44100)
    harmonics.astype("<f4").tofile(raw)
    np.testing.assert_allclose(read(), harmonics[44100:], atol=1e-6)
    loaded.write_bytes(data.replace(b"Kasane Teto", b"GUMI AI"))
    with pytest.raises(synthv.SynthVError, match="歌手"):
        read()


def test_cancel_kills_only_own_host(tmp_path, monkeypatch):
    child = MagicMock()
    child.poll.return_value = None
    child.__enter__.return_value = child
    monkeypatch.setattr(synthv_vst.subprocess, "Popen", lambda *args, **kwargs: child)
    with pytest.raises(InterruptedError):
        synthv_vst._run("host", "plugin", tmp_path, [], [], lambda: True)
    child.kill.assert_called_once()
    child.wait.assert_called_once()
