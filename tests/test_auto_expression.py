import json
from dataclasses import replace

import pytest

from src.core.lyrics import japanese_pronunciation
from src.core.mix import TrackMix
from src.voice.expression import Expression, phrasing, project_parameters
from src.voice.synthv_project import export_score, score_tracks


@pytest.mark.parametrize("base", list("おこごそぞとどのほぼぽもよろを") + ["きょ", "しょ", "ちょ", "りょ", "ふぉ"])
def test_all_o_moras_can_be_extended_in_one_or_two_slots(base):
    upper = "".join(chr(ord(c)+96) for c in base)
    assert japanese_pronunciation(base + "う") == (base, False)
    assert japanese_pronunciation("う", base) == ("お", True)
    assert japanese_pronunciation(upper + "ウ") == (upper, False)
    assert japanese_pronunciation("ウ", upper) == ("オ", True)


def test_keep_distinct_non_o_sounds_and_normalize_halfwidth():
    for previous in ("", "き", "え", "ゆ", "ず", "音", "こ、"):
        assert japanese_pronunciation("う", previous) == ("う", False)
    assert japanese_pronunciation("ｷｮｳ") == ("キョ", False)
    assert japanese_pronunciation("ｳ", "ｿﾞ") == ("オ", True)


def test_same_pitch_merges_different_pitch_extends_and_gaps_restart():
    source = "\\lyrics{こ/う/ぞ/う/しょ/う}{0}{sv:teto}{0}{82}\n& |1 1 2 3|4 0 4 0|"
    notes = [n for n in score_tracks(source, None)[0].notes if n[2] is not None]
    assert [n[3] for n in notes] == ["こ", "ぞ", "お", "しょ", "う"]
    assert notes[0] == (0., 1., 60, "こ", 82)
    assert notes[2][2] == 64 and notes[2][0] == 1.5
    line = "\\lyrics{の/う}{0}{sv:gumi}\n& |1---|\n\n"
    assert score_tracks(line + "& |1---|", None)[0].notes[0][:2] == (0., 4.)
    after_tts = score_tracks(line + "\\tts{next}{ja}\n\n& |1---|", None)[0].notes
    assert [n[3] for n in after_tts] == ["の", "う"]


def test_energy_may_differ_at_equal_melody_and_style_controls_are_bounded():
    def music(word):
        return [(i*.3, .3, 65+i, c, 85) for i, c in enumerate(word)]
    options = TrackMix(expression=80)
    mild = phrasing(music("やさしい"), options)
    strong = phrasing(music("とどけよ"), options)
    assert mild.tension[0][1] < strong.tension[0][1]
    assert mild.breath[0][1] > strong.breath[0][1]
    assert phrasing(music("トドケヨ"), options) == strong
    assert phrasing(music("やさしい"), replace(options, style="intense")) == strong
    assert phrasing(music("やさしい"), TrackMix()) == Expression()
    assert phrasing(music("とどけよ"), replace(options, style="plain")) == Expression()
    assert phrasing([(0, .25, 70, "あ", 0)], options) == Expression()
    assert max(abs(v) for _, v in strong.pitch) <= 16
    assert max(abs(v) for _, v in strong.gain) < 5
    assert project_parameters(Expression(), 1000) == {}


def test_svp_expression_is_per_track_preserves_music_and_does_not_double_gain(tmp_path):
    path = tmp_path / "voice.svp"
    source = ("// @mix 0 style=intense expression=80 gain=-9\n// @mix 1 style=plain\n"
              "\\lyrics{そ/う/だ}{0}{sv:teto}\n\\lyrics{ひ/か/り}{1}{sv:gumi}\n"
              "& |1 2 3-|\n& |3 4 5-|")
    tracks = export_score(source, None, path)
    groups = [t["mainGroup"] for t in json.loads(path.read_bytes().rstrip(b"\0"))["tracks"]]
    for key in ("pitchDelta", "tension", "breathiness"):
        points = groups[0]["parameters"][key]["points"]
        assert points and points[::2] == sorted(set(points[::2]))
        assert groups[1]["parameters"][key]["points"] == []
    assert not groups[0]["parameters"]["loudness"]["points"]
    assert tracks == export_score(source, None, path, expressive=False)
    dry = [t["mainGroup"] for t in json.loads(path.read_bytes().rstrip(b"\0"))["tracks"]]
    assert [group["notes"] for group in dry] == [group["notes"] for group in groups]
    assert not dry[0]["parameters"]["pitchDelta"]["points"]
