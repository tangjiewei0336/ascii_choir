"""Synthesizer V 歌词解析和离线校验。"""
from unittest.mock import patch

import pytest

from src.core.parser import ParseError
from src.core.validator import parse, validate


@patch("src.voice.voicevox_client.fetch_singers")
def test_synthv_duet_is_offline_and_preserves_options(fetch):
    text = r"""\define{lead}{SV:TeTo}
// \lyrics{あ}{0}{5}
\lyrics{あ/り/が/と}{0}{[lead]}{1}{123}
\lyrics{啦/啦}{1}{ sv:GUMI }
& |1/3 2/4 3/5 4/6|
& |3- 5-|"""
    score, diagnostics = validate(text)
    assert diagnostics == []
    assert score.section_lyrics == [[
        (0, ["あ", "り", "が", "と"], "sv:teto", 1, 123),
        (1, ["啦", "啦"], "sv:gumi", 0, 60),
    ]]
    fetch.assert_not_called()


@patch("src.voice.voicevox_client.fetch_singers")
def test_only_numeric_singers_are_checked_against_voicevox(fetch):
    text = r"""\lyrics{あ}{0}{teto}
\lyrics{い}{1}{sv:teto}
\lyrics{う}{2}{sv:gumi}
\lyrics{え}{3}{42}
& |1---|
& |3---|
& |5---|
& |7---|"""
    fetch.return_value = [{"styles": [{"id": 5}]}]
    score, diagnostics = validate(text)
    assert [row[2] for row in score.section_lyrics[0]] == ["teto", "sv:teto", "sv:gumi", 42]
    assert len(diagnostics) == 1
    assert diagnostics[0].line == 4
    assert "style_id: 42" in diagnostics[0].message


@pytest.mark.parametrize("directive,invalid,expected", [
    (r"\lyrics{あ}{0}{sv:gum}", "sv:gum", "sv:gumi"),
    (r"\lyrics{あ}{SV:TETO}", "SV:TETO", "声部编号"),
    (r"\tts{こんにちは}{ja}{sv:teto}", "sv:teto", r"\lyrics"),
])
def test_invalid_synthv_directive_is_located_before_synthesis(directive, invalid, expected):
    text = "// 忽略 \\lyrics{あ}{0}{sv:unknown}\n\\bpm{120}\n" + directive + "\n& |1---|"
    with patch("src.voice.voicevox_client.fetch_singers") as fetch:
        score, diagnostics = validate(text)
        fetch.assert_not_called()
    assert score is None
    error, = diagnostics
    assert error.level == "error" and error.line == 3
    assert text[error.start_pos:error.end_pos] == invalid
    assert expected in error.message
    with pytest.raises(ParseError):
        parse(text)
