"""只在临时目录混音，模拟旁白和 Synthesizer V，不打开音频设备。"""
import sys
from unittest.mock import Mock

import numpy as np
import pytest

from src import voice
from src.audio import audio_cache, player
from src.voice import synthv


RATE = 8000


@pytest.mark.parametrize("size", [40, 240, 4403])
def test_block_reverb_preserves_sample_feedback(size):
    source = np.random.default_rng(7).uniform(-.1, .1, size).astype(np.float32)
    reference = np.zeros_like(source)
    for delay in (.03, .037, .041, .047):
        d = int(delay * RATE)
        output = np.zeros_like(source)
        for index in range(d, size):
            output[index] = source[index] + .55 * output[index - d]
        reference += output / 4
    np.testing.assert_allclose(player._apply_reverb(source, 100, RATE), reference, atol=1e-7)


def test_progress_freezes_without_output_callbacks_and_waits_for_drain(engine, monkeypatch):
    from types import SimpleNamespace
    device = Mock()
    device.CallbackStop = type("CallbackStop", (Exception,), {})
    stream = device.OutputStream.return_value
    stream.active = True
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    progress, captured = [], []
    steps = iter([2000, 2000, None, None, None, 2000, 2000, 8001, None, "drain"])

    def tick(_ms):
        n = next(steps)
        if n is None:
            captured.append(progress[-1])
        elif n == "drain":
            assert progress[-1] < 2
            stream.active = False
        else:
            out = np.full((n, 2), np.nan, np.float32)
            # Wall time jumps during a device underrun. The sample count does not.
            time = 8 if captured else .1
            timing = SimpleNamespace(currentTime=time, outputBufferDacTime=time + .08)
            try:
                device.OutputStream.call_args.kwargs["callback"](out, n, timing, None)
            except device.CallbackStop:
                assert n == 8001 and out[-1, 0] == 0
            assert np.isfinite(out).all()
    device.sleep.side_effect = tick
    engine.set_progress_callback(lambda pos, total, phase, *args: progress.append(pos) if phase == "playing" else None)
    assert engine.play_score("& |0---|") == 2
    assert progress == pytest.approx([0, .17, .42, .67, .92, 2])
    assert captured == pytest.approx([.17, .17, .17, .92])
    stream.close.assert_called_once()


def test_progress_can_stop_during_frozen_output(engine, monkeypatch):
    device = Mock()
    device.OutputStream.return_value.active = True
    device.sleep.side_effect = lambda ms: engine.stop()
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    progress = []
    engine.set_progress_callback(lambda p, total, phase, *args: progress.append(p) if phase == "playing" else None)
    engine.play_score("& |0---|")
    assert progress == [0]
    device.OutputStream.return_value.abort.assert_called_once()
    device.OutputStream.return_value.close.assert_called_once()


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_cache, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(audio_cache, "_settings_path", lambda: tmp_path / "settings.json")
    monkeypatch.setattr(player, "generate_tts_audio", Mock(side_effect=AssertionError))
    engine = player.Player(str(tmp_path))
    engine.sample_rate = RATE
    return engine


def _speech(samples):
    # 模拟服务上报的时长和重采样后音频不一致。
    return np.full(samples, 0.25, np.float32), 1.0


def test_repeated_narration_and_trailing_speech_on_cache_hit(engine, tmp_path):
    score = r"""\tts{A}{ja}

\tts{B}{ja}

\bpm{117}
& |0---|

\tts{C}{ja}

\bpm{60}
& |0---[dc]|

\tts{End}{ja}"""
    first = round(240 / 117 * RATE)
    expected = [(18 / RATE, first / RATE), (13 / RATE, 4.0)] * 2 + [(19 / RATE, 0.0)]
    length = 2 * (18 + first + 13 + 4 * RATE) + 19
    # 旧缓存即使总长吻合，也不能推断每次旁白插入了多少采样。
    key = audio_cache.cache_key_play(score, str(tmp_path), RATE)
    audio_cache.save_audio_to_cache(key, np.zeros(length, np.float32), length / RATE)
    player.generate_tts_audio.side_effect = [_speech(n) for n in [7, 11, 13, 7, 11, 13, 19]]
    audio, duration = engine.render_audio(score)
    assert len(audio) == length
    assert duration == length / RATE
    assert engine.playback_timing == expected
    assert player.generate_tts_audio.call_count == 7
    np.testing.assert_equal(audio[-19:], 0.25)

    engine.prepare_playback()
    assert engine.playback_timing is None
    player.generate_tts_audio.side_effect = AssertionError
    cached_audio, cached_duration, _ = engine._prepare_mix(score, playback=True)
    np.testing.assert_array_equal(cached_audio, audio)
    assert cached_duration == duration
    assert engine.playback_timing == expected


def test_music_only_cache_keeps_old_format_and_sample_boundaries(engine, tmp_path, monkeypatch):
    score = "\\bpm{117}\n& |0---|\n\n& |0---|"
    count = round(240 / 117 * RATE)
    engine.render_audio(score)
    with np.load(next(tmp_path.glob("*.npz")), allow_pickle=False) as data:
        assert set(data.files) == {"audio", "duration"}
    monkeypatch.setattr(player, "prepare_vocal_sections", Mock(side_effect=AssertionError))
    engine._prepare_mix(score, playback=True)
    assert engine.playback_timing == [(0.0, count / RATE)] * 2


@pytest.mark.parametrize("failure", [None, _speech(0)])
def test_incomplete_speech_is_not_cached_with_the_song(engine, tmp_path, failure):
    score = "\\tts{A}{ja}\n\n\\tts{B}{ja}\n\n& |0---|"
    player.generate_tts_audio.side_effect = [_speech(7), failure, _speech(7), _speech(11)]
    engine._prepare_mix(score, playback=True)
    assert engine.playback_timing == [(7 / RATE, 2.0)]
    assert not list(tmp_path.glob("*.npz"))
    engine._prepare_mix(score, playback=True)
    assert engine.playback_timing == [(18 / RATE, 2.0)]


def test_live_singer_starts_on_the_same_samples_as_the_cursor(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "synthv_live", Mock(connected=lambda: True), raising=False)
    monkeypatch.setattr(synthv, "_stem_file", lambda _: tmp_path / "missing.npz")
    score = r"""\tts{A}{ja}

\lyrics{て}{0}{sv:teto}
& |1---|

\tts{B}{ja}

\lyrics{と}{0}{sv:teto}
& |2---|"""
    player.generate_tts_audio.side_effect = [_speech(101), _speech(203)]
    audio, duration, tracks = engine._prepare_mix(score, playback=True)
    assert engine.playback_timing == [(101 / RATE, 2.0), (203 / RATE, 2.0)]
    assert [note[0] for note in tracks[0].notes] == [101 / RATE, (304 + 2 * RATE) / RATE]
    assert duration == len(audio) / RATE == (304 + 4 * RATE) / RATE
    assert not list(tmp_path.glob("*.npz"))
