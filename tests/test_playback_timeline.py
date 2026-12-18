"""用播放器报告的秒数驱动光标，不启动 Tk 窗口或音频设备。"""
from unittest.mock import Mock

from src.utils.bar_utils import (
    build_playback_timeline,
    get_bar_ranges_at_cursor,
    get_position_for_progress,
)


NARRATED_SCORE = r"""\tts{intro}{en}

& |1---|2---|

\tts{mid}{en}

& |3---|4---|

\tts{end}{en}"""


def test_actual_intro_middle_and_outro_do_not_highlight_music():
    score = NARRATED_SCORE
    timeline = build_playback_timeline(score, [(3.125, 4.0), (.25, 4.0), (2.0, 0.0)])
    assert [s.start for s in timeline] == [0, 7.125, 11.375]

    def position(seconds):
        return get_position_for_progress(score, seconds / 13.375, timeline)

    assert position(3.124) == -1
    assert position(3.125) == score.index("|1")
    assert position(5.125) == score.index("|2")
    assert position(7.125) == -1
    assert position(7.375) == score.index("|3")
    assert position(11.374) == score.index("|4")
    assert position(11.375) == position(13.375) == -1
    assert get_bar_ranges_at_cursor(score, -1) == ([], [])


def test_dc_reuses_written_bars_with_independent_narration_and_fine():
    score = r"""\tts{intro}

& |1---|[fine]2---|[dc]3---|

\tts{outro}"""
    timeline = build_playback_timeline(score, [(1, 6), (3, 4), (2, 0)])
    assert timeline[1].positions == timeline[0].positions[:2]
    assert timeline[1].bar_starts == (0, 2)
    assert get_position_for_progress(score, 9 / 16, timeline) == -1
    assert get_position_for_progress(score, 10 / 16, timeline) == score.index("|1")
    assert get_position_for_progress(score, 12 / 16, timeline) == score.index("|[fine]")
    assert get_position_for_progress(score, 14 / 16, timeline) == -1


def test_missing_final_pipe_repeated_sections_and_comments_use_raw_offsets():
    block = "& |1---|2---\n& |1---|2--- // 备注"
    score = "// 前言\n" + block + "\n\n" + block
    timeline = build_playback_timeline(score, [(0, 4), (0, 4)])
    assert timeline[0].positions[1] == score.index("|2--- //")
    last = score.rindex("|2---")
    assert timeline[1].positions[1] == last
    current, together = get_bar_ranges_at_cursor(score, last)
    first_voice = score.index("|2---", score.rindex(block))
    assert current == [(last, last + 5)]
    assert together == [(first_voice, first_voice + 5), *current]


def test_repeat_barline_expands_playback_but_not_editor_ranges():
    score = "& |1---|2--- :|3---|"
    timeline = build_playback_timeline(score)
    a, b, c = (score.index(f"|{n}") for n in (1, 2, 3))
    assert timeline[0].positions == (a, b, a, b, c)
    assert get_bar_ranges_at_cursor(score, b)[0] == [(b, c)]


def test_variable_bar_lengths_use_parser_tempo_and_original_source():
    source = "& |1|0---|"
    expanded = "\\bpm{60}\n\n" + source
    timeline = build_playback_timeline(expanded, [(0, 5)], source=source)
    assert timeline[0].bar_starts == (0, 1)
    assert get_position_for_progress(source, .2, timeline) == source.index("|0")


def test_all_rest_section_keeps_duration_and_silent_tts_adds_no_delay():
    score = r"""& |1---|

\tts{silent}

& |0---|

\tts{next}

& |2---|"""
    timeline = build_playback_timeline(score, [(0, 2), (0, 2), (1, 2)])
    assert get_position_for_progress(score, 2 / 7, timeline) == score.index("|0")
    assert get_position_for_progress(score, 4 / 7, timeline) == -1
    assert get_position_for_progress(score, 5 / 7, timeline) == score.index("|2")


def test_progress_poll_moves_preview_only_and_keeps_text_and_selection_stationary():
    from src.ui.gui import App

    app = App.__new__(App)
    app.root, app.text, app.progress_var, app._progress_status_var = Mock(), Mock(), Mock(), Mock()
    app._highlight_bars = Mock()
    app._preview = Mock()
    app._playback_document = app._preview.document.source = "// preamble\n" + NARRATED_SCORE
    app.is_playing = True
    app._playback_content = NARRATED_SCORE
    app._playback_timeline = build_playback_timeline(NARRATED_SCORE, [(0, 4), (1, 4), (1, 0)])
    app._playback_offset = 12
    app._playback_progress_poll_id = app._playback_bar_pos = None
    app._playback_total = 10
    app._start_playback_progress_poll()
    poll = app.root.after.call_args.args[1]
    app._playback_elapsed = 3.9
    poll()
    second = NARRATED_SCORE.index("|2") + 12
    active = app._preview.track.call_args.args[0]
    assert active.position == second and active.bar == 1
    assert abs(active.fraction - .95) < 1e-8
    assert app._preview.track.call_args.kwargs["excerpt"]
    app._playback_elapsed = 4
    poll()
    assert app._playback_bar_pos == -1
    assert app._preview.track.call_args.args[0] is None
    app._playback_elapsed = 5
    poll()
    assert app._playback_bar_pos == NARRATED_SCORE.index("|3") + 12
    app._highlight_bars.assert_not_called()
    assert not app.text.mock_calls
