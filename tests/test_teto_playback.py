"""用各音节对应的固定振幅校验混音时间轴，无需声库、网络或音频设备。"""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.audio.player import Player
from src.voice import lyrics_synth


RATE = 8000


def _sing(notes, sample_rate):
    levels = {"あ": 0.1, "い": 0.2, "う": 0.3, "え": 0.4}
    length = max((start + dur for start, dur, *_ in notes), default=0)
    audio = np.zeros(round(length * sample_rate), dtype=np.float32)
    for start, dur, midi, lyric, volume in notes:
        if midi is not None and lyric:
            audio[round(start * sample_rate):round((start + dur) * sample_rate)] = levels[lyric] * volume / 100
    return audio


class TetoPlaybackTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = stack.enter_context(TemporaryDirectory())
        stack.enter_context(patch("src.audio.audio_cache._cache_dir", return_value=Path(folder)))
        stack.enter_context(patch("src.voice.voicevox_client._request", side_effect=AssertionError))
        self.version = stack.enter_context(patch("src.voice.teto_bank.bank_version", return_value="v1"))
        self.synth = stack.enter_context(patch("src.voice.teto_synth.synthesize", side_effect=_sing))
        self.player = Player(folder)
        self.player.sample_rate = RATE

    def test_ties_carry_over_and_rests_across_tempo_change(self):
        score = r"""// @mixer classic
\bpm{120}
\lyrics{あ/い/う}{0}{teto}{0}{100}
& |1 ~1 2 0|
& |5 0 0 0|

\bpm{60}
\lyrics{え}{1}{teto}{0}{100}
& |0 3 0 0|
& |0 6 0 0|
& |7---|

& |0---|"""
        # 伴奏使用固定振幅，乘默认音量 0.6 后为 0.03。
        instrument = np.full(4 * RATE, 0.05, dtype=np.float32)
        with patch.object(self.player, "_load_wav", return_value=instrument):
            audio, duration = self.player.render_audio(score)
        self.assertAlmostEqual(duration, 10.0)
        expected = np.zeros(10 * RATE, dtype=np.float32)
        expected[:RATE] = 0.1                         # あ，连音只消耗一个音节
        expected[RATE:3 * RATE // 2] = 0.2            # い
        expected[3 * RATE:4 * RATE] = 0.3 + 0.4       # 跨段的う与新声部的え
        expected[:RATE // 2] += 0.03
        expected[2 * RATE:6 * RATE] += 0.03
        np.testing.assert_allclose(audio, expected, atol=1e-6)

    def test_acappella_override_does_not_reuse_mixed_singer_audio(self):
        score = r"""\lyrics{え}{0}{teto}{0}{100}
\lyrics{あ}{1}{5}{0}{100}
& |1---|
& |3---|"""
        numeric = np.full(2 * RATE, 0.05, dtype=np.float32)
        with (
            patch.object(lyrics_synth, "resolve_singing_style_id", return_value=5) as resolve,
            patch.object(lyrics_synth, "sing_frame_audio_query", return_value={}),
            patch.object(lyrics_synth, "frame_synthesis", return_value=b"wav"),
            patch.object(lyrics_synth.sf, "read", return_value=(numeric, RATE)),
        ):
            mixed, _ = lyrics_synth.synthesize_acappella(score, RATE)
            teto, _ = lyrics_synth.synthesize_acappella(score, RATE, voice_id_override="teto")
        resolve.assert_called_once()
        self.assertEqual(resolve.call_args.args[0], 5)
        np.testing.assert_allclose(mixed, 0.45, atol=1e-6)
        np.testing.assert_allclose(teto, 0.5, atol=1e-6)

    def test_vowel_continues_across_sections(self):
        score = r"""// @mixer classic
\lyrics{あ/-/い}{0}{teto}{0}{100}
& |1---|

& |1- 2-|"""
        audio, _ = self.player.render_audio(score)
        np.testing.assert_allclose(audio[:3 * RATE], 0.1)
        np.testing.assert_allclose(audio[3 * RATE:], 0.2)

    def test_different_singers_on_one_part(self):
        from src.core.parser import parse
        from src.core.scheduler import schedule_segments

        score = parse(r"""\lyrics{あ}{0}{teto}
\lyrics{い}{0}{5}{1}
& |1- 2/4-|""")
        tracks = next(lyrics_synth.iter_voice_tracks(score, schedule_segments(score)))
        self.assertEqual([track.voice for track in tracks], ["teto", 5])
        self.assertEqual(tracks[0].notes[0], (0, 1, 60, "あ", 60))
        self.assertEqual(tracks[1].notes[-1], (1, 1, 65, "い", 60))

    def test_play_reuses_render_until_bank_changes(self):
        score = r"""\lyrics{あ}{0}{teto}{0}{100}
& |1---|"""
        audio, duration = self.player.render_audio(score)
        device = Mock()
        with patch("src.audio.player.play_samples", device.play):
            self.assertEqual(self.player.play_score(score), duration)
        self.synth.assert_called_once()
        np.testing.assert_array_equal(device.play.call_args.args[0], audio)
        self.version.return_value = "v2"
        self.player.render_audio(score)
        self.assertEqual(self.synth.call_count, 2)
