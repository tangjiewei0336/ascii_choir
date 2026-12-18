import unittest
from unittest.mock import patch

from src.core.validator import parse, validate


class TetoParserTests(unittest.TestCase):
    @patch("src.voice.voicevox_client.fetch_singers")
    def test_teto_is_local_and_keeps_melody_and_volume(self, fetch):
        text = r"""\lyrics{き/み/の/こ}{0}{ TeTo }{1}{125}
& | 1/2 2/3 3/4 4/5 |"""
        score, diagnostics = validate(text)
        fetch.assert_not_called()
        self.assertEqual(diagnostics, [])
        self.assertEqual(score.section_lyrics, [[(0, ["き", "み", "の", "こ"], "teto", 1, 125)]])

    @patch("src.voice.voicevox_client.fetch_singers")
    def test_defined_teto_and_commented_numeric_voice_are_offline(self, fetch):
        text = r"""\define{singer}{TETO}
// \lyrics{a}{0}{5}
\lyrics{あ}{0}{[singer]}
& | 1--- |"""
        score, diagnostics = validate(text)
        fetch.assert_not_called()
        self.assertEqual(diagnostics, [])
        self.assertEqual(score.section_lyrics, [[(0, ["あ"], "teto", 0, 60)]])

    @patch("src.voice.voicevox_client.fetch_singers")
    def test_mixed_singers_only_validate_numeric_style(self, fetch):
        text = r"""\lyrics{あ}{0}{teto}
\lyrics{い}{1}{5}
& | 1--- |
& | 3--- |"""
        fetch.return_value = [{"styles": [{"id": 5}]}]
        score, diagnostics = validate(text)
        self.assertEqual(diagnostics, [])
        self.assertEqual([entry[2] for entry in score.section_lyrics[0]], ["teto", 5])

        fetch.return_value = [{"styles": [{"id": 6}]}]
        _, diagnostics = validate(text)
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0].line, 2)
        self.assertIn("style_id: 5", diagnostics[0].message)

    def test_tts_remains_numeric_only(self):
        score = parse(r"""\tts{こんにちは}{ja}{5}
\tts{こんにちは}{ja}{teto}

\lyrics{あ}
& | 1--- |""")
        self.assertEqual([tts.voice_id for tts in score.section_tts[0]], [5, None])
        self.assertIsNone(score.section_lyrics[0][0][2])
