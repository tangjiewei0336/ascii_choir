"""Synthesizer V 的声部路由和缓存，不启动插件、音频设备或网络。"""
from unittest.mock import Mock

import numpy as np
import pytest

from src.audio import audio_cache, player
from src.core.parser import parse
from src.core.scheduler import schedule_segments
from src.voice import lyrics_synth, synthv


RATE = 8000


def _stems(tracks, sample_rate, should_stop=None, on_progress=None):
    """只按音高事件填充振幅，谱面音量留给混音层。"""
    values = {"sv:teto": 0.1, "sv:gumi": 0.2}
    result = []
    for track in tracks:
        end = max(t + d for t, d, *_ in track.notes)
        audio = np.zeros(round(end * sample_rate), dtype=np.float32)
        for start, dur, midi, _, _ in track.notes:
            if midi is not None:
                audio[round(start * sample_rate):round((start + dur) * sample_rate)] = values[track.voice]
        result.append(audio)
    return result


@pytest.fixture
def backend(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_cache, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(synthv, "cache_version", Mock(return_value="v1"))
    monkeypatch.setattr(synthv, "synthesize_tracks", Mock(side_effect=_stems))
    monkeypatch.setattr(lyrics_synth, "_synthesize_one_voice", Mock(side_effect=AssertionError))
    engine = player.Player(str(tmp_path))
    engine.sample_rate = RATE
    return engine


def test_song_batches_singers_and_preserves_timing_and_gain(backend, monkeypatch):
    text = r"""// @mixer classic
\bpm{120}
\lyrics{あ/い}{0}{sv:teto}{0}{50}
\lyrics{ら}{1}{sv:gumi}{0}{100}
& |1 ~1 0 0|
& |0 3 0 0|
& |5---|

\bpm{60}
\lyrics{ふ}{1}{sv:gumi}{0}{25}
& |0 2- 0|
& |3- 0 0|"""
    wav = Mock(return_value=np.full(2 * RATE, 0.1, dtype=np.float32))
    monkeypatch.setattr(backend, "_load_wav", wav)
    audio, duration = backend.render_audio(text)
    assert duration == 6
    wav.assert_called_once()
    assert wav.call_args.args[0] == 67
    tracks, rate = synthv.synthesize_tracks.call_args.args
    assert rate == RATE
    assert [(tr.part, tr.voice) for tr in tracks] == [(0, "sv:teto"), (1, "sv:gumi")]
    assert tracks[0].notes[-1] == (3.0, 2.0, 62, "い", 50)
    expected = np.zeros(6 * RATE, dtype=np.float32)
    expected[:RATE] = 0.05
    expected[RATE // 2:RATE] += 0.2
    expected[2 * RATE:4 * RATE] = 0.05
    expected[3 * RATE:5 * RATE] += 0.05
    np.testing.assert_allclose(audio[:2 * RATE], expected[:2 * RATE] + 0.06, atol=1e-6)
    np.testing.assert_allclose(audio[2 * RATE:], expected[2 * RATE:], atol=1e-6)
    # 清唱复用整首人声，重新导出命中全曲缓存。切换音源版本后两层缓存均须失效。
    vocals, _ = lyrics_synth.synthesize_acappella(text, RATE)
    np.testing.assert_allclose(vocals, expected, atol=1e-6)
    backend.render_audio(text)
    synthv.synthesize_tracks.assert_called_once()
    assert set(synthv.cache_version.call_args.args[0]) == {"sv:teto", "sv:gumi"}
    synthv.cache_version.return_value = "v2"
    backend.render_audio(text)
    assert synthv.synthesize_tracks.call_count == 2


def test_singers_can_alternate_on_one_part(backend, monkeypatch):
    text = r"""// @mixer classic
\lyrics{あ}{0}{teto}
\lyrics{い}{0}{sv:gumi}{0}{100}
\lyrics{う}{0}{5}
\lyrics{え}{0}{sv:teto}{0}{100}
& |1 2 3 4|"""
    monkeypatch.setattr(lyrics_synth.teto_bank, "bank_version", lambda: "classic")
    legacy = lyrics_synth._synthesize_one_voice
    legacy.side_effect = lambda *_: np.zeros(2 * RATE, dtype=np.float32)
    audio, _ = backend.render_audio(text)
    assert [call.args[1] for call in legacy.call_args_list] == ["teto", 5]
    assert [tr.voice for tr in synthv.synthesize_tracks.call_args.args[0]] == ["sv:gumi", "sv:teto"]
    synthv.synthesize_tracks.assert_called_once()
    np.testing.assert_allclose(audio, np.repeat([0, 0.2, 0, 0.1], RATE // 2))


def test_narration_preserves_unfinished_lyrics_and_local_backing_balance(backend, monkeypatch):
    score = r"""// @mixer classic
\lyrics{て/と}{0}{sv:teto}{0}{100}
& |1---|
& |3---|

\tts{A}{ja}

& |2---|
& |4---|"""
    from src.voice.synthv_project import score_tracks
    assert score_tracks(score, None) == score_tracks(score.replace("\\tts{A}{ja}\n\n", ""), None)
    monkeypatch.setattr(player, "generate_tts_audio", Mock(return_value=(np.full(17, .3), 5.0)))
    backend._render_notes = Mock(return_value=(np.full(2 * RATE, .2), 2))
    for gain in [1, .5, 0, .5]:
        backend.live_accompaniment_gain = gain
        audio, duration = backend.render_audio(score)
        assert duration == (4 * RATE + 17) / RATE
        np.testing.assert_allclose(audio[:2 * RATE], .1 + gain * .2)
        np.testing.assert_allclose(audio[2 * RATE:2 * RATE + 17], .3)
        np.testing.assert_allclose(audio[2 * RATE + 17:], .1 + gain * .2)
    synthv.synthesize_tracks.assert_called_once()
    assert [n[3] for n in synthv.synthesize_tracks.call_args.args[0][0].notes] == ["て", "と"]


def test_narration_does_not_shift_second_synthv_section_twice(backend, monkeypatch):
    score = r"""// @mixer classic
\lyrics{て}{0}{sv:teto}{0}{100}
& |1---|

\tts{こんにちは}{ja}

\lyrics{と}{0}{sv:teto}{0}{100}
& |2---|"""
    parsed = parse(score)
    exported = lyrics_synth.collect_synthv_tracks(parsed, schedule_segments(parsed))
    synthv.cache_version.assert_not_called()
    synthv.synthesize_tracks.assert_not_called()
    assert exported[0].notes[-1] == (2, 2, 62, "と", 100)
    monkeypatch.setattr(player, "generate_tts_audio", Mock(return_value=(np.full(RATE, 0.3), 1.0)))
    audio, duration = backend.render_audio(score)
    assert duration == 5
    np.testing.assert_allclose(audio, np.repeat([0.1, 0.1, 0.3, 0.1, 0.1], RATE))
    synthv.synthesize_tracks.assert_called_once()
    assert synthv.synthesize_tracks.call_args.args[0] == exported


def test_single_section_voice_override_and_duration_limit(backend):
    score = parse("\\lyrics{あ}{0}{5}{0}{50}\n& |1---|")
    audio, duration = lyrics_synth.synthesize_lyrics(
        score, 0, RATE, voice_id_override="sv:gumi", max_duration_seconds=0.5,
    )
    assert duration == 0.5
    np.testing.assert_allclose(audio, 0.1)
    assert synthv.cache_version.call_args.args[0] == ["sv:gumi"]


def test_muted_singer_does_not_leak_lead_or_release(backend):
    text = "\\lyrics{し}{0}{sv:teto}{0}{0}\n& |0 1- 0|"
    synthv.synthesize_tracks.side_effect = None
    synthv.synthesize_tracks.return_value = [np.ones(2 * RATE, dtype=np.float32)]
    audio, _ = backend.render_audio(text)
    assert not audio.any()


def test_missing_stem_is_an_error_without_fallback_or_cache(backend):
    text = "\\lyrics{あ}{0}{sv:gumi}\n& |1---|"
    synthv.synthesize_tracks.side_effect = None
    synthv.synthesize_tracks.return_value = []
    with pytest.raises(synthv.SynthVError):
        backend.render_audio(text)
    lyrics_synth._synthesize_one_voice.assert_not_called()
    assert not list(audio_cache._cache_dir().glob("*.npz"))


def test_stop_does_not_cache_or_play_partial_render(backend):
    text = "\\lyrics{あ}{0}{sv:teto}\n& |1---|"

    def cancel(tracks, sample_rate, should_stop, on_progress):
        assert not should_stop()
        backend.stop()
        assert should_stop()
        raise InterruptedError

    synthv.synthesize_tracks.side_effect = cancel
    assert backend.render_audio(text) is None
    synthv.synthesize_tracks.side_effect = _stems
    assert backend.render_audio(text) is not None
    assert synthv.synthesize_tracks.call_count == 2


def test_acappella_cancel_propagates_to_synthv(backend):
    score = "\\lyrics{あ}{0}{5}\n& |1---|"
    stop = Mock(return_value=False)
    synthv.synthesize_tracks.side_effect = InterruptedError
    assert lyrics_synth.synthesize_acappella(
        score, RATE, voice_id_override="sv:gumi", should_stop=stop,
    ) is None
    assert synthv.synthesize_tracks.call_args.kwargs["should_stop"] is stop
    assert not list(audio_cache._cache_dir().glob("*.npz"))


def test_stop_before_worker_begins_and_next_playback_progress(backend):
    score = "\\lyrics{あ}{0}{sv:teto}\n& |1---|"
    backend.prepare_playback()
    backend.stop()
    assert backend.render_audio(score) is None
    synthv.synthesize_tracks.assert_not_called()
    statuses = []
    backend.set_progress_callback(lambda current, total, phase, status: statuses.append(status))

    def render(tracks, sample_rate, should_stop, on_progress):
        assert not should_stop()
        on_progress("Kasane Teto (1/1) 2s")
        return _stems(tracks, sample_rate)

    synthv.synthesize_tracks.side_effect = render
    backend.prepare_playback()
    assert backend.render_audio(score) is not None
    assert "Kasane Teto (1/1) 2s" in statuses
