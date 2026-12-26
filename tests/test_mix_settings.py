"""The document is the single source of truth, including in the bar editor."""
from dataclasses import replace

import pytest

from src.audio.audio_cache import cache_key_play
from src.core.mix import MixSettings, apply_mix, mix_edits, parse_mix, track_roles
from src.core.parser import ParseError, parse
from src.core.preprocessor import expand_imports
from src.core.validator import validate
from src.utils.bar_editor import BarBook
from src.utils.track_visibility import hidden_tracks


def test_c_defaults_by_role_and_sparse_overrides():
    text = ("// @mix P2 pan=32 send=7.5\n"
            "\\lyrics{そ/ら}{0}{sv:gumi}\n"
            "& |1- 2-|\n& [guitar_electric]|1---|\n& [guitar_electric]|3---|")
    score = parse(text)
    roles = track_roles(score)
    assert roles == {"guitar_electric": [1, 2], "vocal": [0]}
    mix = score.mix
    assert mix.preset == "c" and not mix.legacy
    assert mix.resolve(0, "vocal", [0]).expression > 0
    left, right = [mix.resolve(p, "guitar_electric", roles["guitar_electric"]) for p in (1, 2)]
    assert left.pan < 0 < right.pan == 32 and right.send == 7.5
    assert left.strum and left.humanize and left.drive
    plain = replace(mix, preset="b").resolve(2, "guitar_electric", [1, 2])
    assert plain.pan == 32 and not (plain.strum or plain.drive or plain.humanize)
    assert MixSettings("classic").legacy
    assert not replace(mix, preset="classic").legacy
    assert MixSettings().resolve(9, "guitar_electric", [9]).pan == 0


def test_sparse_roundtrip_preserves_user_metadata_and_bar_positions():
    source = ("\ufeff// @track 0 主唱\r\n// @hide 1\r\n// @mixer b\r\n"
              "& |1---|2---| // @mix 20 example\r\n// @mix 1 gain=-2\r\n& |3---|4---|")
    before = parse(source)
    assert len(before.sections) == 1 and len(before.sections[0]) == 2
    mix = MixSettings("c", {0: {"style": "bright", "mute": True, "gain": -1.25},
                            1: {"strum": 1.2, "solo": True, "width": 60}})
    edited = apply_mix(source, mix)
    assert parse_mix(edited) == mix and not mix_edits(edited, mix)
    assert "\n" not in edited.replace("\r\n", "")
    assert edited.startswith("\ufeff// @track") and "// @mix 20 example" in edited
    assert hidden_tracks(edited) == {1}
    normalized = edited.replace("\r\n", "\n").lstrip("\ufeff")
    book = BarBook(normalized)
    assert book.names[0] == "主唱" and book.bars == [(0, 0), (0, 1)]
    assert book.at(normalized.index("4---")) == (2, 1)
    assert book.score.mix == mix and parse(normalized, previous=book.score).mix == mix
    assert apply_mix("\ufeff& |1---|", mix).startswith("\ufeff// @mixer c\n")


@pytest.mark.parametrize("line", [
    "@mixer drive", "@mix 0 unknown=1", "@mix 0 gain=nan", "@mix 0 send=inf",
    "@mix 2 pan=101", "@mix 1 attack=-1", "@mix -1 solo=1", "@mix 1 mute=10", "@mix 1 style=slow",
    "@mix 1 guitar=invalid", "@mix 1 palm=101",
])
def test_invalid_draft_reports_original_line(line):
    source = "// intro\n// " + line + "\n& |1---|"
    with pytest.raises(ParseError) as error:
        parse(source)
    assert error.value.line == 2
    score, issues = validate(source)
    assert score is None and issues[0].line == 2 and issues[0].start_pos == source.index("// @")
    assert issues[0].level == "error"


def test_exclusive_solo_does_not_silence_a_shorter_document():
    mix = parse_mix("// @mix 0 mute=1 solo=1\n// @mix 5 solo=true\n")
    assert not mix.audible(0) and not mix.audible(1)
    assert mix.audible(1, active={0, 1})
    assert mix.audible(0, only=0) and not mix.audible(5, only=0)


def test_imported_parts_cannot_change_main_mixer_or_cached_visibility(tmp_path):
    (tmp_path / "child").write_text("// @mixer classic\n// @mix 0 mute=1\n& |1---|", encoding="utf-8")
    source = expand_imports("// @mixer b\n\\import{child}", tmp_path)
    assert parse(source).mix == MixSettings("b")
    key = cache_key_play(source, "samples", 44100)
    assert key == cache_key_play("// @hide 0\n" + source, "samples", 44100)
    assert key != cache_key_play("// @mix 0 pan=44\n" + source, "samples", 44100)
