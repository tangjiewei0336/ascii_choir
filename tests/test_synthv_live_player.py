"""桌面联动播放测试。仅使用模拟编辑器、声库和音频设备。"""
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from src import voice
from src.audio import audio_cache, player
from src.voice import lyrics_synth, synthv


RATE = 8000
SOLO = "// @mixer classic\n\\lyrics{あ}{0}{sv:teto}{0}{100}\n& |1---|"
ACCOMPANIED = SOLO + "\n& |5---|"


def output_block(device, size, latency=0.0):
    block = np.full((size, 2), np.nan, dtype=np.float32)
    timing = SimpleNamespace(currentTime=1.0, outputBufferDacTime=1.0 + latency)
    device.OutputStream.call_args.kwargs["callback"](block, size, timing, None)
    return block


def simulate_device(device, editor, positions, latency=0.0):
    """Advance the sound card independently of the editor's reported clock."""
    editor.play.return_value.position.side_effect = positions
    blocks = []
    device.sleep.side_effect = lambda ms: blocks.append(output_block(device, round(ms * RATE / 1000), latency))
    return blocks


@pytest.fixture
def rig(monkeypatch, tmp_path):
    device = Mock()
    device.OutputStream.return_value.start.side_effect = lambda: np.testing.assert_array_equal(
        output_block(device, 32), 0,
    )
    editor = Mock()
    editor.connected.return_value = True
    editor.play.return_value.position.side_effect = [0, 2]
    monkeypatch.setattr(voice, "synthv_live", editor, raising=False)
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    monkeypatch.setattr(player, "play_samples", device.play)
    monkeypatch.setattr(audio_cache, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(synthv, "_stem_dir", lambda: tmp_path / "imports")
    monkeypatch.setattr(synthv, "cache_version", Mock(return_value="test"))
    monkeypatch.setattr(synthv, "_render_plugin", Mock(side_effect=AssertionError))
    monkeypatch.setattr(synthv, "verified", lambda _: False)
    monkeypatch.setattr(lyrics_synth, "_synthesize_one_voice", Mock(side_effect=AssertionError))
    engine = player.Player(str(tmp_path))
    engine.sample_rate = RATE
    engine._load_wav = Mock(return_value=np.linspace(0.1, 0.3, RATE * 2, dtype=np.float32))
    return engine, editor, device


def test_editor_clock_and_local_mix(rig):
    engine, editor, device = rig
    engine.live_accompaniment_gain = 0.5
    score = r"""// @mixer classic
\bpm{120}
\lyrics{そ}{0}{sv:teto}{0}{85}
\lyrics{ら}{1}{sv:gumi}{0}{45}
\lyrics{し}{2}{5}{0}{100}
& |1---|
& |0 2--|
& |3---|
& |5---|"""
    session = editor.play.return_value
    positions = np.arange(0.0375, 2.03, 0.03)
    local = lyrics_synth._synthesize_one_voice
    local.side_effect = None
    local.return_value = np.full(RATE * 2, 0.25, dtype=np.float32)
    messages = []
    engine.set_progress_callback(lambda *args: messages.append(args))

    def start(tracks, duration_seconds, should_stop, on_status):
        assert not should_stop() and duration_seconds == 2
        # 本地伴奏准备完成后才启动编辑器。
        engine._load_wav.assert_called_once()
        assert engine._load_wav.call_args.args[0] == 67
        local.assert_called_once()
        assert local.call_args.args[1] == 5
        device.OutputStream.return_value.start.assert_called_once()
        device.play.assert_not_called()
        assert [(t.part, t.voice) for t in tracks] == [(0, "sv:teto"), (1, "sv:gumi")]
        assert tracks[0].notes[-1] == (0, 2, 60, "そ", 85)
        assert tracks[1].notes[-1] == (0.5, 1.5, 62, "ら", 45)
        on_status("等待编辑器")
        return session

    editor.play.side_effect = start
    blocks = simulate_device(device, editor, positions)
    assert engine.play_score(score) == 2
    assert any(m[-1] == "等待编辑器" for m in messages)
    assert [m[0] for m in messages if m[2] == "playing"] == list(positions[:-1])
    expected = 0.25 + 0.5 * 0.6 * engine._load_wav.return_value[300:]
    audio = np.concatenate(blocks)
    assert device.OutputStream.call_args.kwargs["samplerate"] == RATE
    np.testing.assert_allclose(audio[:len(expected)], np.column_stack([expected, expected]))
    np.testing.assert_array_equal(audio[len(expected):], 0)
    session.stop.assert_called_once()
    device.OutputStream.return_value.close.assert_called_once()
    synthv.cache_version.assert_not_called()


def test_narration_offsets_use_actual_samples_and_preserve_tempo(rig, monkeypatch):
    engine, editor, device = rig
    score = SOLO + r"""

\tts{読}{ja}

\bpm{60}
\lyrics{え}{0}{sv:teto}
& |0 3- 0|"""
    tts = np.full(RATE + 1, 0.1, np.float32)
    monkeypatch.setattr(player, "generate_tts_audio", Mock(return_value=(tts, 1.0)))
    duration = 6 + len(tts) / RATE
    blocks = simulate_device(device, editor, np.arange(0, duration + 0.03, 0.03))
    assert engine.play_score(score) == duration
    tracks, = editor.play.call_args.args
    assert tracks[0].notes[0][0] == 0
    assert tracks[0].notes[-1][0] == 3 + len(tts) / RATE
    assert editor.play.call_args.kwargs["duration_seconds"] == duration
    np.testing.assert_array_equal(
        np.concatenate(blocks)[:round(duration * RATE), 0], np.pad(tts, (RATE * 2, RATE * 4)),
    )


def test_editor_buffers_during_speech_without_early_accompaniment(rig, monkeypatch):
    engine, editor, device = rig
    score = "\\tts{読}{ja}\n\n" + ACCOMPANIED
    tts = np.linspace(0.1, 0.15, round(2.432 * RATE), dtype=np.float32)
    monkeypatch.setattr(player, "generate_tts_audio", Mock(return_value=(tts, 2.0)))
    positions = []
    for tick in range(149):
        # Reproduce three editor stalls just before the first sung note.
        positions.extend([tick * 0.03] * {42: 16, 58: 21, 75: 31}.get(tick, 1))
    latency = 0.084
    blocks = simulate_device(device, editor, positions, latency)
    assert engine.play_score(score) == pytest.approx(4.432)
    sound = np.concatenate(blocks)[:, 0]
    np.testing.assert_array_equal(sound[:len(tts)], tts)
    onset = len(tts) + np.flatnonzero(sound[len(tts):])[0]
    assert onset > len(tts) + 1.8 * RATE
    assert positions[onset // len(blocks[0])] + latency == pytest.approx(2.432, abs=0.04)
    np.testing.assert_allclose(sound[onset:onset + RATE * 2], 0.6 * engine._load_wav.return_value)


def test_stale_heartbeat_alone_does_not_break_music(rig):
    engine, editor, device = rig
    positions = [0.3 if 10 <= i < 24 else i * 0.03 for i in range(68)]
    blocks = simulate_device(device, editor, positions)
    engine.play_score(ACCOMPANIED)
    np.testing.assert_allclose(np.concatenate(blocks)[:RATE * 2, 0], 0.6 * engine._load_wav.return_value)


def test_short_interlude_does_not_leak_across_block_while_editor_buffers(rig):
    engine, editor, device = rig
    engine.playback_timing = [(0, 0.305), (0.012, 0.61)]
    audio = np.arange(1, round(0.927 * RATE) + 1, dtype=np.float32)
    positions = [i * 0.03 for i in range(9)] + [0.24] * 20 + [i * 0.03 for i in range(9, 32)]
    blocks = simulate_device(device, editor, positions)
    engine._play_live(audio, len(audio) / RATE, [])
    sound = np.concatenate(blocks)[:, 0]
    np.testing.assert_array_equal(sound[round(0.305 * RATE):29 * len(blocks[0])], 0)
    np.testing.assert_array_equal(sound[sound != 0], audio)


def test_music_waits_after_confirmed_stall_and_catches_up_after_jump(rig):
    engine, editor, device = rig
    positions = [0.03 * i for i in range(11)] + [0.3] * 8 + [0.03 * i for i in range(11, 32)]
    positions.extend(0.03 * i for i in range(45, 68))
    blocks = simulate_device(device, editor, positions)
    engine.play_score(ACCOMPANIED)
    sound = np.concatenate(blocks)[:, 0]
    wav = 0.6 * engine._load_wav.return_value
    # After the first updated heartbeat confirms a 240 ms stall, wait rather
    # than repeating or skipping local notes. Seek on a real forward jump.
    block = len(blocks[0])
    stall, delay = 19 * block, 8 * block
    jump, target = 40 * block, 45 * block
    np.testing.assert_array_equal(sound[stall:stall + delay], 0)
    np.testing.assert_allclose(sound[stall + delay:jump], wav[stall:jump - delay])
    np.testing.assert_allclose(sound[jump:jump + len(wav) - target], wav[target:])


def test_frozen_clock_cannot_run_local_mix_to_the_end(rig):
    engine, editor, device = rig
    blocks = simulate_device(device, editor, [0.0] * 50 + [-1])
    engine.play_score(ACCOMPANIED)
    sound = np.concatenate(blocks)[:, 0]
    assert np.any(sound[:RATE // 2])
    np.testing.assert_array_equal(sound[RATE // 2:], 0)
    editor.play.return_value.stop.assert_called_once()


def test_live_progress_stops_on_either_frozen_clock(rig):
    engine, editor, device = rig
    positions = [0, .03, .06, .09, .12, .12, .12, .15, 2]
    editor.play.return_value.position.side_effect = positions
    steps = iter((True, False, False, True, True, True, True, True))
    device.sleep.side_effect = lambda ms: output_block(device, round(ms * RATE / 1000)) if next(steps) else None
    progress = []
    engine.set_progress_callback(lambda pos, total, phase, *args: progress.append(pos) if phase == "playing" else None)
    engine.play_score(ACCOMPANIED)
    assert progress[:4] == pytest.approx([0, .03, .03, .03])
    assert progress[-2:] == pytest.approx([.12, .15])


def test_live_playback_neither_writes_nor_uses_offline_cache(rig, tmp_path, monkeypatch):
    engine, editor, device = rig
    assert engine.play_score(SOLO) == 2
    assert not list(tmp_path.glob("*.npz"))
    device.play.assert_not_called()  # 清唱只有编辑器发声，无需占用本机音频设备。
    device.OutputStream.assert_not_called()
    with pytest.raises(synthv.SynthVSetupRequired):
        engine.render_audio(SOLO)
    editor.connected.assert_called_once()
    monkeypatch.setattr(synthv, "synthesize_tracks", Mock(return_value=[np.full(2 * RATE, 0.25, np.float32)]))
    np.testing.assert_allclose(engine.render_audio(SOLO)[0], 0.25)
    editor.play.return_value.position.side_effect = [0, 2]
    engine.play_score(SOLO)
    assert editor.play.call_count == 2
    device.play.assert_not_called()
    editor.connected.return_value = False
    engine.play_score(SOLO)
    np.testing.assert_allclose(device.play.call_args.args[0], 0.25)
    assert editor.play.call_count == 2


def test_instruments_and_imported_stems_skip_editor(rig):
    engine, editor, device = rig
    engine.play_score("& |1---|")
    from src.voice.synthv_project import score_tracks
    target = synthv._stem_file(score_tracks(SOLO, None))
    target.parent.mkdir()
    np.savez(target, np.full(2 * 44100, 0.5, np.float32))
    engine.play_score(SOLO)
    np.testing.assert_allclose(device.play.call_args.args[0], 0.5)
    editor.connected.assert_not_called()
    editor.play.assert_not_called()


def test_cancel_before_and_during_preroll(rig):
    engine, editor, device = rig
    engine.prepare_playback()
    engine.stop()
    assert engine.play_score(ACCOMPANIED) == 0
    editor.connected.assert_not_called()

    def cancel(tracks, duration_seconds, should_stop, on_status):
        engine.stop()
        assert should_stop()
        raise InterruptedError

    editor.play.side_effect = cancel
    assert engine.play_score(ACCOMPANIED) == 0
    device.play.assert_not_called()
    device.OutputStream.return_value.close.assert_called_once()


@pytest.mark.parametrize("end", ["user", "editor", "disconnect", "device"])
def test_shutdown_stops_both_players(rig, end):
    engine, editor, device = rig
    session = editor.play.return_value
    if end == "user":
        device.sleep.side_effect = lambda _: engine.stop()
        engine.play_score(ACCOMPANIED)
        session.position.assert_called_once()
    elif end == "editor":
        session.position.side_effect = [0.03, -1]
        engine.play_score(ACCOMPANIED)
    elif end == "disconnect":
        session.position.side_effect = [0, synthv.SynthVError("失联")]
        with pytest.raises(synthv.SynthVError, match="失联"):
            engine.play_score(ACCOMPANIED)
    else:
        device.OutputStream.return_value.start.side_effect = RuntimeError("设备忙")
        with pytest.raises(RuntimeError, match="设备忙"):
            engine.play_score(ACCOMPANIED)
    if end == "device":
        editor.play.assert_not_called()
    else:
        session.stop.assert_called_once()
    device.OutputStream.return_value.abort.assert_called_once()
    device.OutputStream.return_value.close.assert_called_once()
