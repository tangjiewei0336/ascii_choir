"""Exercise the real Tk widgets without opening user files or audio devices."""
import sys
import threading
import time
import tkinter as tk

import pytest

from src.ui import gui
from src.ui.mixer_dialog import MixerDialog
from src.voice import synthv_live


@pytest.fixture(scope="module")
def window(tmp_path_factory):
    # A desktop session has one Tcl interpreter, including when switching scores.
    tmp_path = tmp_path_factory.mktemp("studio")
    gui.studio.enable_dpi_awareness()
    try:
        root = tk.Tk()
    except tk.TclError as error:
        if "display" not in str(error).lower():
            raise
        pytest.skip(f"Tk display unavailable: {error}")
    root.attributes("-alpha", 0)
    workspace = tmp_path / "scores"
    workspace.mkdir()
    (workspace / "A.choir").write_text("\\lyrics{そ/ら}{0}{sv:teto}\n& |1- 2-|\n", encoding="utf-8")
    (workspace / "B.choir").write_text("& |3---|\n", encoding="utf-8")
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(gui.tk, "Tk", lambda: root)
    monkeypatch.setattr(gui.LyricEditor, "deiconify",
                        lambda dialog: (dialog.attributes("-alpha", 0), tk.Toplevel.deiconify(dialog)))
    monkeypatch.setattr(MixerDialog, "deiconify",
                        lambda dialog: (dialog.attributes("-alpha", 0), tk.Toplevel.deiconify(dialog)))
    monkeypatch.setattr(gui, "_config_dir", lambda: tmp_path / "cfg")
    monkeypatch.setattr(gui, "_ensure_example_workspace", lambda: workspace)
    monkeypatch.setattr(gui, "_load_last_workspace", lambda: workspace)
    monkeypatch.setattr(synthv_live, "connected", lambda: True)
    errors = []
    root.report_callback_exception = lambda *exc: errors.append(exc)
    try:
        app = gui.App()
        root.update()
        yield app
        assert not errors
    finally:
        # Child widgets own their Tcl callbacks. Cancelling them through the
        # root would delete the command twice when Tk destroys the child.
        for handle in root.tk.call("after", "info"):
            root.tk.call("after", "cancel", handle)
        root.destroy()
        monkeypatch.undo()


@pytest.fixture
def editor(window):
    window._load_file(window.workspace_root / "A.choir")
    window.root.update()
    return window


def test_text_solo_and_measure_ensemble_use_the_full_draft(editor, monkeypatch):
    app, root = editor, editor.root
    app.current_file_path = None
    source = "\\lyrics{そ/ら}{0}{sv:gumi}\n& |1---|2---|\n& |3---|4---|"
    app._load_sample(source)
    app._update_preview()
    root.update()
    requests = []
    monkeypatch.setattr(app, "_preview_bar", requests.append)
    app.text.see("2.9")
    root.update()
    x, y, w, h = app.text.bbox("2.9")
    app.text.event_generate("<Button-1>", state=4, x=x+w//2, y=y+h//2)
    root.update()
    solo = requests[-1]
    assert solo.part == 0 and solo.address == (0, 1)
    assert solo.score.section_lyrics[0][0][2] == "sv:gumi"
    app.text.mark_set("insert", "2.9")
    app._toggle_measure_editor()
    panel = app._measure_editor
    panel.rows[1].melody.set("5---")
    panel.listen.invoke()
    assert requests[-1].part is None and requests[-1].address == (0, 1)
    assert requests[-1].score.sections[0][1].bars[1].events[0].midi == 67
    app._toggle_measure_editor()
    root.update()
    app._on_undo()
    assert app.text.get("1.0", "end-1c") == source
    app._toggle_measure_editor()
    assert app._measure_editor is panel
    panel.show(2, 1)
    assert panel.rows[1].melody.get() == "4---"
    app._toggle_measure_editor()
    app._load_file(app.workspace_root / "B.choir")
    app._toggle_measure_editor()
    assert app._measure_editor is panel and len(panel.rows) == 1
    assert panel.rows[0].melody.get() == "3---" and not panel.rows[0].changed
    app._toggle_measure_editor()


def test_idle_measure_rows_keep_cursor_and_reload_after_typing(editor):
    app = editor
    app.current_file_path = None
    source = "& [guitar]|1 2 3 4|\n& |2---|\n& |3---|\n& [drums]|..1---|"
    app._load_sample(source)
    app._update_preview()
    app.root.update()
    assert app._prepare_rows_timer
    app.root.after_cancel(app._prepare_rows_timer)
    app._prepare_rows_timer = None
    app.is_playing = True
    try:
        app._prepare_measure_rows()
        assert not app._prepare_rows_timer
    finally:
        app.is_playing = False
    panel = app._inactive_measure_editor or app._new_measure_editor()
    app._inactive_measure_editor = panel
    book = app._editor_book()
    before = app.text.index("insert")
    while panel.prepare_row(book, 1):
        app.root.update_idletasks()
    app.root.update()
    assert not panel.winfo_ismapped() and panel.book is None
    assert app.text.index("insert") == before and app.text.get("1.0", "end-1c") == source
    updated = source.replace("1 2 3 4", "4 3 2 1")
    app._load_sample(updated)
    app._toggle_measure_editor()
    try:
        app.root.update()
        assert panel is app._measure_editor and not app._prepare_rows_timer
        row = panel.rows[0]
        assert row.melody.get() == "4 3 2 1" and not row.changed
        assert not row.inputs
        row.singer.current(row.voices.index("sv:gumi"))
        row.singer.event_generate("<<ComboboxSelected>>")
        app.root.update()
        assert row.strip.winfo_ismapped() and len(row.inputs) == 4
        panel._discard()
    finally:
        app._toggle_measure_editor()
    assert app.text.get("1.0", "end-1c") == updated


def test_scrolling_pinned_labels_zoom_and_manual_follow(editor):
    from src.utils.bar_utils import PlayingBar
    app, root = editor, editor.root
    app.current_file_path = None
    source = "\n".join(["& |" + "1---|" * 47 for _ in range(12)])
    app._load_sample(source)
    app._preview.reset()
    app._update_preview()
    root.update()
    view = app._preview
    c, layout = view.canvas, view.document.layout
    c.event_generate("<MouseWheel>", delta=-120)
    root.update()
    assert c.canvasx(0) > 0
    x = c.canvasx(0)
    c.event_generate("<MouseWheel>", delta=-120, state=1)
    root.update()
    assert c.canvasy(0) > 0 and c.canvasx(0) == x
    app._follow_score.set(True)
    view.track(PlayingBar(0, 25, -1, .4))
    root.update()
    assert c.canvasx(0) > x
    assert c.coords(view.pins["corner", 0][0]) == [c.canvasx(0), c.canvasy(0)]
    c.event_generate("<MouseWheel>", delta=-120)
    root.update()
    assert not app._follow_score.get()
    paused = c.canvasx(0)
    view.track(PlayingBar(0, 29, -1, .2))
    root.update()
    assert c.canvasx(0) == paused
    app._follow_score.set(True)
    app._resume_follow()
    root.update()
    assert c.canvasx(0) > paused
    anchor = layout.at_x(c.canvasx(0) + layout.frozen_width)
    view.track(None)
    app._change_zoom(30)
    app._update_preview()
    root.update()
    layout = view.document.layout
    assert layout.at_x(c.canvasx(0) + layout.frozen_width).number == anchor.number
    # The fixed gutter never responds as if it were the measure underneath.
    cursor = app.text.index("insert")
    c.event_generate("<Button-1>", x=4, y=layout.frozen_height + 10)
    assert app.text.index("insert") == cursor
    c.event_generate("<Button-1>", x=layout.frozen_width + 5, y=3)
    root.update()
    assert view.selected is not None
    assert view.selected.number == layout.at_x(c.canvasx(layout.frozen_width + 5)).number
    app._change_zoom(0)


def test_syntax_repaints_only_visible_text_and_mouse_motion_does_not_validate(editor, monkeypatch):
    from types import SimpleNamespace
    app = editor
    app.current_file_path = None
    app._load_sample("\n\n".join(["& [8va](|1 2 3 4|) // comment"] * 151))
    app.text.yview_moveto(0)
    app.root.update()
    app._do_highlights()
    assert "bar_line" in app.text.tag_names("1.8")
    assert "bar_line" not in app.text.tag_names("301.8")
    app.text.yview_moveto(1)
    app.root.update()
    assert "bar_line" in app.text.tag_names("301.8")
    assert "bracket0" in app.text.tag_names("301.8")
    monkeypatch.setattr(app, "_schedule_highlights", lambda: pytest.fail("motion is not an edit"))
    monkeypatch.setattr(app, "_schedule_preview", lambda: pytest.fail("motion is not an edit"))
    app._on_text_motion(SimpleNamespace(x=10, y=10, state=0))
    app._on_key_release(SimpleNamespace(keysym="Left"))


def test_stalled_output_freezes_progress_and_playhead_until_resume(editor, tmp_path, monkeypatch):
    from src.audio import audio_cache, player
    from src.utils import bar_utils

    app = editor
    app.current_file_path = None
    app._load_sample("\\bpm{120}\n& |0---|0---|")
    app._update_preview()
    app.root.update()
    monkeypatch.setattr(audio_cache, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(player, "parse", lambda *_: pytest.fail("already parsed in the editor"))
    monkeypatch.setattr(bar_utils, "parse", lambda *_: pytest.fail("already parsed in the player"))
    original = gui.build_playback_timeline
    workers = []

    def timeline(*args, **kwargs):
        workers.append(threading.current_thread())
        assert kwargs["parsed"] is app._preview.document.score and kwargs["segments"]
        return original(*args, **kwargs)

    resume, finish = threading.Event(), threading.Event()

    def play(audio, rate, stop, progress):
        progress(1, 4, "playing")
        resume.wait(5)
        progress(2.5, 4, "playing")
        finish.wait(5)
        progress(4, 4, "playing")

    monkeypatch.setattr(gui, "build_playback_timeline", timeline)
    monkeypatch.setattr(player, "play_samples", play)

    def wait_for(check):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            app.root.update()
            if check():
                return
            time.sleep(.01)
        pytest.fail("player did not reach expected state")

    try:
        app._on_play()
        wait_for(lambda: app._preview.current is not None)
        assert workers and workers[0] is not threading.main_thread()
        needle = app._preview.canvas.coords("needle")
        assert app.progress_var.get() == 25 and app._preview.current.number == 1
        wait_for(lambda: gui._("等待音频…") in app._progress_status_var.get())
        assert app.progress_var.get() == 25 and app._preview.canvas.coords("needle") == needle
        resume.set()
        wait_for(lambda: app.progress_var.get() == 62.5)
        assert app._preview.current.number == 2
        assert gui._("等待音频…") not in app._progress_status_var.get()
        finish.set()
        wait_for(lambda: not app.is_playing)
        assert app.progress_var.get() == 100 and not app._preview.current
    finally:
        resume.set()
        finish.set()


def test_print_dialog_stale_settings_preview_and_export(editor, tmp_path, monkeypatch):
    pytest.importorskip("reportlab")
    from src.ui import print_dialog
    app = editor
    app.current_file_path = None
    source = "// @hide 1\n" + "\n".join(["& |" + "1 2 3 4|" * 175 for _ in range(3)])
    app._load_sample(source)
    app._update_preview()
    monkeypatch.setattr(gui.PrintDialog, "deiconify",
                        lambda dlg: (dlg.attributes("-alpha", 0), tk.Toplevel.deiconify(dlg)))
    saved = []
    target = tmp_path / "dialog.pdf"
    monkeypatch.setattr(print_dialog.filedialog, "asksaveasfilename", lambda **kw: str(target))
    monkeypatch.setattr(print_dialog.messagebox, "showinfo", lambda *a, **kw: saved.append(a))
    dlg = app._on_export_a4()

    def wait_for(check):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            app.root.update()
            if check():
                return
            time.sleep(.01)
        raise AssertionError(dlg.message["text"] if dlg.winfo_exists() else "window closed")

    try:
        wait_for(lambda: dlg.plan is not None)
        assert len(dlg.plan.pages) > 1 and dlg.plan.layout.bars[0].part_indices == (0, 1, 2)
        dlg.next.invoke()
        wait_for(lambda: dlg.page["text"].startswith("2 "))
        dlg.font_pt.set("0")
        wait_for(lambda: "7" in dlg.message["text"] and "16" in dlg.message["text"])
        assert dlg.save.instate(["disabled"])
        dlg.font_pt.set("11")
        dlg.extra.set("0.5")
        dlg.extra.set("1")
        dlg.controls[-1].invoke()
        wait_for(lambda: dlg._key == (11, 1, True))
        assert dlg.plan.layout.bars[0].part_indices == (0, 2)
        assert dlg._image.height() > 100 and dlg.save.instate(["!disabled"])
        dlg.save.invoke()
        wait_for(lambda: saved)
        assert target.read_bytes().startswith(b"%PDF-")
        assert app.text.get("1.0", "end-1c") == source
    finally:
        if dlg.winfo_exists():
            dlg.destroy()


def test_audition_reads_unsaved_lyrics_stops_on_navigation_and_preserves_beat_labels(editor, monkeypatch):
    app = editor
    app.current_file_path = None
    source = "\\lyrics{よ/ま/あっ/て/た/さ}{0}{sv:teto}\n& |4 3 2 1_ 1_|2---|"
    app._load_sample(source)
    app.text.mark_set("insert", "2.5")
    heard, done = [], threading.Event()

    def listen(player, score, address, part, neighbors, position):
        heard.append((player, score, address, part, neighbors))
        position(0.0)
        done.wait(3)

    from src.ui import lyric_editor
    monkeypatch.setattr(lyric_editor, "play_measure", listen)
    app._lyrics_button.invoke()
    app.root.update()
    dlg = app._lyric_editor
    try:
        assert [h["text"] for h in dlg._headers] == ["1", "2", "3", "4", "4.5"]
        dlg.words[0, 1].set("ら")
        dlg.neighbors.set(True)
        dlg.listen.invoke()
        limit = time.monotonic() + 2
        while dlg._playing is None and time.monotonic() < limit:
            app.root.update()
            time.sleep(.005)
        assert dlg._playing == 0
        player, score, address, part, neighbors = heard[0]
        assert player is not app.player and not player._stop_requested
        assert address == (0, 0) and part == 0 and neighbors
        assert score.section_lyrics[0][0][1][1] == "ら"
        assert app.text.get("1.0", "end-1c") == source
        dlg.next.invoke()
        assert player._stop_requested and dlg._playing is None and dlg._poll is None
        assert dlg.number == 2
        dlg.cancel.invoke()
        app.root.update()
        assert app.text.get("1.0", "end-1c") == source
    finally:
        done.set()
        if dlg.winfo_exists():
            dlg.destroy()


def test_zoom_layout_and_notation(editor):
    app = editor
    root = app.root
    px = app.theme.px
    root.geometry(f"{px(760)}x{px(510)}")
    root.update()
    app._do_highlights()
    app._update_preview()
    assert app._preview_photo and app._preview_canvas.winfo_height() > 1
    app._preview_count.set("1202 / 1538")
    root.update()
    assert app._tracks_button.winfo_ismapped() and app._zoom_button.winfo_ismapped()
    assert all(child.winfo_width() >= child.winfo_reqwidth()
               for child in app._tracks_button.master.winfo_children() if child.winfo_ismapped())
    assert app.text.winfo_height() > 1
    for group in app._toolbar_groups:
        assert group.winfo_x() + group.winfo_width() <= app._toolbar.winfo_width()
        assert group.winfo_y() + group.winfo_height() <= app._toolbar.winfo_height()
    assert app.text.tag_ranges("command") and app.text.tag_ranges("voice")
    assert app.text.tag_ranges("lyrics") and app.text.tag_ranges("bar_line")
    size = app._editor_font.metrics("linespace")
    width = app._preview_photo.width()
    app._change_zoom(40)
    app._update_preview()
    assert app._editor_font.metrics("linespace") > size
    assert app._preview_photo.width() > width
    app._change_zoom(0)
    assert app._editor_font.metrics("linespace") == size
    assert not app.text.edit_modified()
    if sys.platform == "win32":
        assert app.player.live_accompaniment_gain == 1.0
        app._mix_slider.set(0)
        assert app.player.live_accompaniment_gain == 0
        app._mix_slider.set(100)


def test_workspace_switch_preserves_pending_edit_and_newlines(editor):
    app = editor
    original = app.current_file_path
    initial = original.read_text(encoding="utf-8")
    app.text.insert("1.0", "// edit\n")
    app._schedule_auto_save()
    app._workspace_list.selection_set("B.choir")
    app._on_workspace_file_select()
    assert original.read_text(encoding="utf-8") == "// edit\n" + initial
    assert app.current_file_path.name == "B.choir"
    assert app._current_name.cget("text").strip() == "B.choir"
    assert app._workspace_list.selection() == ("B.choir",)
    app._on_save()
    assert app.current_file_path.read_text(encoding="utf-8") == "& |3---|\n"


def test_measure_editor_creates_text_takes_and_undo_in_a_single_step(editor):
    app = editor
    app.current_file_path = None
    app._load_sample(gui.DEFAULT_NEW_FILE)
    app._mode_button.invoke()
    app.root.update()
    panel = app._measure_editor
    assert not panel.book.bars
    panel._add("sv:teto")
    first = panel.rows[0]
    first.melody.set("1 2 3 4")
    first.check()
    assert len(first.fields) == 4
    for field, word in zip(first.inputs, ("こ", "ん", "に", "ち")):
        field.set(word)
    panel.apply.invoke()
    assert r"\lyrics{こ/ん/に/ち}{0}{sv:teto}" in app.text.get("1.0", "end")
    panel.next.invoke()
    panel._add("sv:gumi")
    second = panel.rows[1]
    assert panel.number == 2 and panel.part == 1 and second.melody.get() == "0---"
    before = app.text.get("1.0", "end-1c")
    second.melody.set("2- 3-")
    second.check()
    second.inputs[0].set("は")
    second.inputs[1].set("な")
    app._mode_button.invoke()
    assert app._measure_editor is None
    assert r"\lyrics{は/な}{1}{sv:gumi}" in app.text.get("1.0", "end")
    app._on_undo()
    assert app.text.get("1.0", "end-1c") == before
    app._on_redo()
    assert "2- 3-" in app.text.get("1.0", "end")


def test_simultaneous_rows_with_clickable_neighbors_rename_and_append(editor):
    app = editor
    app.current_file_path = None
    source = (
        "\\lyrics{あ/い/う}{0}{sv:teto}\n\\lyrics{さ/し/す}{1}{sv:gumi}\n"
        "& |1---|2---|3---|\n& |5---|6---|7---|\n& [guitar_electric]|1---|1---|1---|"
    )
    app._load_sample(source)
    app.text.mark_set("insert", "3.7")
    app._mode_button.invoke()
    app.root.update()
    panel = app._measure_editor
    assert panel.number == 2 and len(panel.rows) == 3
    row0, row1, row2 = panel.rows.values()
    assert all(row.entry.winfo_ismapped() for row in panel.rows.values())
    assert row0.neighbors[-1].winfo_children()[0].cget("text") == "1---"
    assert row1.neighbors[1].winfo_children()[0].cget("text") == "7---"
    row1.name_label.event_generate("<Button-1>")
    app.root.update()
    assert row1.name_entry.winfo_ismapped() and not row1.name_label.winfo_ismapped()
    row1.name_entry.delete(0, "end")
    row1.name_entry.insert(0, "和声 B")
    row1.finish_name()
    row0.inputs[0].set("き")
    row1.inputs[0].set("く")
    row2.melody.set("1/3- 2/4-")
    # The gray label is a navigation target, not another editable field.
    row1.neighbors[1].winfo_children()[0].event_generate("<Button-1>")
    app.root.update()
    generated = app.text.get("1.0","end-1c")
    assert generated.startswith("// @track 1 和声 B\n")
    assert "あ/き/う" in generated and "さ/く/す" in generated and "|1/3- 2/4-|" in generated
    assert panel.number == 3 and panel.part == 1
    assert panel.rows[1].name_label.cget("text") == "和声 B"
    panel.rows[2].neighbors[-1].event_generate("<Button-1>")
    app.root.update()
    assert panel.number == 2 and panel.part == 2
    panel.next.invoke()
    app.root.update()
    panel.rows[1].neighbors[1].event_generate("<Button-1>")
    app.root.update()
    assert panel.number == 4 and panel.part == 1
    assert [row.melody.get() for row in panel.rows.values()] == ["0---"] * 3
    app._mode_button.invoke()
    app._on_undo()
    assert app.text.get("1.0", "end-1c") == generated
    app._on_undo()
    assert app.text.get("1.0", "end-1c") == source


def test_alignment_dialog_parallel_inputs_navigation_and_one_undo(editor):
    app = editor
    app.current_file_path = None
    source = (
        "\\lyrics{あ/き/う/え/お}{0}{sv:teto}{0}{84}\n"
        "\\lyrics{ま/み/む/め}{0}{sv:gumi}{1}{61}\n"
        "& |1/3/5 2 3/5/7 4/6|1/3---|\n& |5---|6---|"
    )
    app._load_sample(source)
    app.text.mark_set("insert", "2.9")
    app._lyrics_button.invoke()
    app.root.update()
    dlg = app._lyric_editor
    try:
        assert dlg.tone == 1 and dlg.part == 0 and dlg.number == 1
        assert dlg.volume.get() == "61" and dlg.singer.get() == "GUMI AI"
        assert list(dlg.fields) == [(0, 0), (0, 1), (0, 2), (0, 3), (1, 0), (1, 2), (1, 3), (2, 0), (2, 2)]
        for jj in (0, 2):
            assert len({dlg.fields[i, jj].winfo_rootx() for i in range(3)}) == 1
            assert len({dlg.fields[i, jj].winfo_rooty() for i in range(3)}) == 3
        dlg.volume.set("125")
        dlg.paste_words((1, 0), "は/ひ/ふ\nた/ち")
        dlg._select_tone(2)
        dlg.singer.set("Teto AI")
        dlg.volume.set("40")
        dlg.next.invoke()
        app.root.update()
        assert dlg.number == 2 and dlg.tone == 1
        assert dlg.words[1, 0].get() == "め" and dlg.volume.get() == "125"
        dlg.target.current(1)
        dlg.target.event_generate("<<ComboboxSelected>>")
        app.root.update()
        assert dlg.part == 1
        dlg.singer.set("42")
        dlg.volume.set("0")
        dlg.words[0, 0].set("さ")
        assert app.text.get("1.0", "end-1c") == source
        dlg.apply.invoke()
        app.root.update()
        assert not dlg.winfo_exists()
        generated = app.text.get("1.0", "end-1c")
        assert r"\lyrics{は/ひ/ふ/め}{0}{sv:gumi}{1}{125}" in generated
        assert r"\lyrics{た/ち}{0}{sv:teto}{2}{40}" in generated
        assert r"\lyrics{_/さ}{1}{42}{0}{0}" in generated
        assert "あ/き/う/え/お" in generated
        app._on_undo()
        assert app.text.get("1.0", "end-1c") == source
    finally:
        if dlg.winfo_exists():
            dlg.destroy()


def test_measure_alignment_preserves_pending_notes_and_cancel(editor):
    app = editor
    app.current_file_path = None
    app._load_sample("& |1---|2---|\n& |5---|6---|")
    app.text.mark_set("insert", "1.2")
    app._mode_button.invoke()
    app.root.update()
    panel = app._measure_editor
    panel.rows[0].melody.set("1/3 2 3/5 4")
    panel.rows[1].melody.set("4- 5-")
    panel.rows[0].expand.invoke()
    app.root.update()
    dlg = app._lyric_editor
    try:
        assert dlg.part == 0 and len(dlg.fields) == 6
        dlg.paste_words((0, 0), "a/b/c/d")
        dlg._select_tone(1)
        dlg.copy.invoke()
        assert dlg.words[1, 0].get() == "a" and dlg.words[1, 2].get() == "c"
        dlg.paste_words((1, 0), "a/b/c")
        assert dlg.words[1, 2].get() == "c"
        dlg.volume.set("151")
        dlg.apply.invoke()
        assert dlg.winfo_exists() and dlg.number == 1
        dlg.volume.set("88")
        dlg.next.invoke()
        assert dlg.number == 2
        dlg.cancel.invoke()
        app.root.update()
        assert panel.book.source == "& |1/3 2 3/5 4|2---|\n& |4- 5-|6---|"
        panel.rows[0].expand.invoke()
        app.root.update()
        dlg = app._lyric_editor
        dlg.paste_words((0, 0), "し/て/あ/る")
        dlg.apply.invoke()
        app.root.update()
        assert panel.book.cell(1, 0).words == ("し", "て", "あ", "る")
        assert panel.rows[0].words == ["し", "て", "あ", "る"]
    finally:
        if dlg.winfo_exists():
            dlg.destroy()
        app._mode_button.invoke()


def test_preview_track_menu_and_playing_excerpt_keep_original_positions(editor, monkeypatch):
    from src.utils.bar_utils import PlayingBar
    app = editor
    app.current_file_path = None
    source = ("// @track 2 吉他\n\\lyrics{よ/う}{0}{sv:teto}\n"
              "& |1---|2---|\n& |3---|4---|\n& [guitar]|5---|6---|")
    app._load_sample(source)
    app._update_preview()
    app.text.mark_set("insert", "5.10")
    app.text.tag_add("sel", "4.2", "4.7")
    app._breakpoints = {3, 5}
    app.root.update()
    menu, view = app._tracks_menu, app._preview
    monkeypatch.setattr(menu, "tk_popup", lambda *args: None)
    app._tracks_button.invoke()
    assert all(flag.get() for flag in menu.flags.values()) and len(menu.flags) == 3
    assert "吉他" in menu.entrycget("end", "label")
    menu.invoke(1)  # vocals only
    app._update_preview()
    assert view.document.hidden == {1, 2}
    assert app.text.index("insert") == "6.10" and app.text.get("sel.first", "sel.last") == "|3---"
    assert app._breakpoints == {4, 6}
    app._on_undo()
    assert app.text.get("1.0", "end-1c") == source and app._breakpoints == {3, 5}
    app._on_redo()
    assert app._breakpoints == {4, 6}
    app._tracks_button.invoke()
    menu.invoke("end")
    app._toggle_preview_track(0)
    app._update_preview()
    assert view.document.hidden == {0, 1}
    view.track(PlayingBar(0, 0, source.index("|2"), .3), excerpt=True, source=source)
    assert view.current.number == 2 and view.current.part_indices == (2,)
    bar = view.current
    view.track(None)
    view.canvas.event_generate("<Button-1>", x=bar.left + 4, y=bar.staff_tops[0] + 3)
    app.root.update()
    assert view.focus_part == 2 and app.text.get("insert", "insert+2c") == "|6"
    app._toggle_preview_track(2)
    app._update_preview()
    app.root.update()
    assert app._restore_tracks.winfo_ismapped()
    assert not view.canvas.find_withtag("chosen")
    app._restore_tracks.invoke()
    app._update_preview()
    assert app.text.get("1.0", "end-1c") == source and app._breakpoints == {3, 5}
    assert not app._restore_tracks.winfo_manager()


def test_drum_gutter_opens_a_key_and_notes_still_jump_to_source(editor, monkeypatch):
    app, view = editor, editor._preview
    app.current_file_path = None
    source = ("// @track 0 鼓组\n& [drums]|..1/..#4---|..2/..#6---|\n"
              "& [drums]|.#1---|.6---|\n& |1---|2---|")
    monkeypatch.setattr(gui.DrumLegend, "deiconify",
                        lambda dialog: (dialog.attributes("-alpha", 0), tk.Toplevel.deiconify(dialog)))
    heard = []
    monkeypatch.setattr(app, "_preview_bar", heard.append)
    app._load_sample(source)
    view.reset()
    app._update_preview()
    app.root.update()
    layout = view.document.layout
    bar = layout.bars[1]
    y = bar.staff_tops[0] + 12
    insert = app.text.index("insert")
    view.canvas.event_generate("<Button-1>", x=8, y=y)
    app.root.update()
    legend = app._drum_legend
    assert set(legend.midis) == {36, 38, 42, 46}
    assert len(legend.images) == 4
    assert "..#4" in [legend.canvas.itemcget(i, "text") for i in legend.canvas.find_all()
                      if legend.canvas.type(i) == "text"]
    legend.canvas.event_generate("<Button-1>", x=28, y=15)
    drum, = heard
    assert drum.score.sections[0][0].bars[0].events[0].midi == 36
    assert drum.score.section_part_instruments[0][0] == "drums"
    app.is_playing = True
    try:
        legend.canvas.event_generate("<Button-1>", x=28, y=15)
        assert heard == [drum]
    finally:
        app.is_playing = False
    assert app.text.index("insert") == insert
    menu = app._tracks_menu
    monkeypatch.setattr(menu, "tk_popup", lambda *args: None)
    app._tracks_button.invoke()
    assert menu.type("end") == "command"
    menu.invoke("end")
    app.root.update()
    assert not legend.winfo_exists()
    assert set(app._drum_legend.midis) == {36, 38, 42, 46, 49, 57}
    app._drum_legend.destroy()
    view.canvas.event_generate("<Button-1>", x=bar.left + 4, y=y)
    app.root.update()
    assert view.focus_part == 0 and app.text.get("insert", "insert+4c") == "|..2"
    assert app.text.get("1.0", "end-1c") == source


def test_mixer_draft_cancel_preset_undo_and_preview_snapshot(editor):
    app = editor
    app.current_file_path = None
    source = "// @track 1 吉他\n// @hide 1\n& |1---|2---|\n& [guitar_electric]|5---|6---|"
    app._load_sample(source)
    app._update_preview()
    app.text.mark_set("insert", "4.24")
    panel = app._on_mixer()
    app.root.update()
    assert panel.part == 1 and "drive" in panel._controls
    panel._controls["pan"][0].set("200")
    panel.save()
    assert panel.winfo_exists()
    panel._controls["pan"][0].set("40")
    panel._controls["tone"][1].set(-3)
    panel._commit()
    assert panel.draft.tracks[1] == {"pan": 40., "tone": -3.}
    panel.destroy()
    assert app.text.get("1.0", "end-1c") == source
    panel = app._on_mixer()
    panel._controls["gain"][0].set("-8.5")
    panel.preset.current(1)
    panel._preset()
    panel._select(0)
    assert "drive" not in panel._controls
    panel.save()
    app._update_preview()
    assert app.text.get("1.0", "end-1c") == "// @mixer b\n// @mix 1 gain=-8.5\n" + source
    assert app._preview.document.score.mix.tracks == {1: {"gain": -8.5}}
    app._on_undo()
    assert app.text.get("1.0", "end-1c") == source


def test_mixer_guitar_source_switch_inherits_defaults_and_keeps_manual_edits(editor):
    app = editor
    app.current_file_path = None
    app._load_sample("& [guitar_electric]|1 2 3 4|\n& [guitar]|5---|\n& |1---|")
    app._update_preview()
    panel = app._on_mixer()
    panel._select(0)

    def change_source(index):
        combo = next(widget for row in panel.play_tab.winfo_children()
                     for widget in row.winfo_children() if widget.winfo_class() == "TCombobox")
        combo.current(index)
        combo.event_generate("<<ComboboxSelected>>")
        app.root.update()

    assert "palm" in panel._controls and panel._controls["drive"][0].get() == "63"
    panel._controls["pan"][0].set("-30")
    change_source(1)
    assert "palm" not in panel._controls and panel._controls["drive"][0].get() == "80"
    panel._update_control("drive", 12)
    panel._reset_one("drive")
    assert panel.draft.tracks == {0: {"guitar": "original", "pan": -30}}
    change_source(0)
    assert panel.draft.tracks == {0: {"pan": -30}}
    panel._controls["palm"][0].set("48")
    assert panel._commit()
    panel._select(1)
    assert "tone" in panel._controls and "drive" not in panel._controls
    change_source(1)
    assert "tone" not in panel._controls and "palm" not in panel._controls
    panel._select(2)
    assert "palm" not in panel._controls and "tone" not in panel._controls
    panel.save()
    app._update_preview()
    assert app._preview.document.score.mix.tracks == {
        0: {"pan": -30, "palm": 48}, 1: {"guitar": "original"}}


def test_instrument_dialog_receives_the_active_guitar_settings(editor, monkeypatch):
    from src.instruments import instrument_dialog

    app = editor
    app.current_file_path = None
    app._load_sample("// @mix 1 palm=58\n& |1---|\n& [guitar_electric]|1 2 3 4|")
    app._update_preview()
    app.text.mark_set("insert", "3.23")
    opened = []
    monkeypatch.setattr(instrument_dialog, "show_instrument_dialog",
                        lambda root, **options: opened.append(options))
    app._on_instrument_panel()
    assert opened[0]["part"] == 1 and opened[0]["mix"].tracks[1]["palm"] == 58


def test_drum_palette_auditions_every_key_and_compensates_for_the_active_octave(editor, monkeypatch):
    from tkinter import ttk
    from src.instruments.drum_kit import KIT
    from src.instruments.instrument_registry import midi_to_simplified_notation

    app, root = editor, editor.root
    app.current_file_path = None
    source = "\\tonality{D}\n& [drums][15vb]|0---|"
    app._load_sample(source)
    app._update_preview()
    app.text.mark_set("insert", "2.16")
    heard = []
    monkeypatch.setattr(app, "_preview_bar", heard.append)

    def children(parent, kind):
        for child in parent.winfo_children():
            if isinstance(child, kind):
                yield child
            yield from children(child, kind)

    def palette():
        existing = set(root.winfo_children())
        app._on_instrument_panel()
        dialog, = (w for w in root.winfo_children() if w not in existing and isinstance(w, tk.Toplevel))
        dialog.attributes("-alpha", 0)
        root.update()
        tree, = children(dialog, ttk.Treeview)
        tree.selection_set(next(i for i in tree.get_children() if "drums" in tree.item(i, "tags")))
        root.update()
        tabs, = children(dialog, ttk.Notebook)
        assert len(tabs.tabs()) == 2
        buttons = {}
        for tab in tabs.tabs():
            tabs.select(tab)
            root.update()
            for button in children(root.nametowidget(tab), ttk.Button):
                assert button.winfo_ismapped() and button.instate(["!disabled"])
                assert button.winfo_rooty() + button.winfo_height() <= dialog.winfo_rooty() + dialog.winfo_height()
                buttons[int(button.cget("text").split("·")[-1])] = button
        return dialog, buttons

    dialog, buttons = palette()
    try:
        assert buttons.keys() == KIT.keys()
        listen_only, = children(dialog, ttk.Checkbutton)
        listen_only.invoke()
        for midi, button in buttons.items():
            button.invoke()
            assert heard[-1].score.sections[0][0].bars[0].events[0].midi == midi
        assert app.text.get("1.0", "end-1c") == source
        listen_only.invoke()
        buttons[36].invoke()
        assert app.text.get("1.0", "end-1c") == source.replace("|0", "|1 0")
    finally:
        dialog.destroy()

    app._load_sample("& [8vb]([drums]|0---|)")
    app._update_preview()
    app._toggle_measure_editor()
    root.update()
    dialog, buttons = palette()
    try:
        entry = app._measure_editor.rows[0].entry
        entry.selection_range(0, "end")
        buttons[56].invoke()
        assert entry.get().strip() == midi_to_simplified_notation(56, -12)
        assert heard[-1].score.sections[0][0].bars[0].events[0].midi == 56
        entry.delete(0, "end")
        entry.insert(0, "0---")
    finally:
        dialog.destroy()
        app._toggle_measure_editor()


def test_import_autowrap_keeps_drum_mapping_in_every_section(editor, monkeypatch, tmp_path):
    from src.audio.export_midi import export_score_to_midi
    from src.core.parser import parse
    from src.core.scheduler import schedule
    from src.core.validator import validate
    from src.instruments.drum_kit import KIT
    from src.instruments.instrument_registry import midi_to_simplified_notation

    keys = sorted(KIT)
    tokens = [midi_to_simplified_notation(m) for m in keys] + ["0"] * 3
    bars = [" ".join(tokens[i:i+4]) for i in range(0, len(tokens), 4)]
    score = parse("\\tonality{D}\n& [drums] | " + " | ".join(bars) + " |")
    path, error = export_score_to_midi(score, tmp_path / "kit.mid")
    assert not error
    monkeypatch.setattr(editor, "workspace_root", tmp_path)
    monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **kw: path)
    monkeypatch.setattr(gui, "show_error_detail", lambda root, title, message, tb: pytest.fail(tb))
    editor._on_import_midi()
    source = (tmp_path / "kit.choir").read_text(encoding="utf-8")
    imported, errors = validate(source)
    assert not errors
    assert [n.midis[0] for n in schedule(imported) if n.instrument == "drums" and n.midis] == keys


def test_mixer_operates_on_measure_draft_and_keeps_legacy_balance(editor):
    app = editor
    app.current_file_path = None
    app._load_sample("\\lyrics{きょ/う}{0}{sv:teto}\n& |1- 2-|\n& [drums][15vb]|1---|")
    app._mode_button.invoke()
    app.root.update()
    sheet = app._measure_editor
    sheet.rows[0].melody.set("1- 4-")
    panel = app._on_mixer()
    panel._select(0)
    assert "expression" in panel._controls
    panel._set("style", "gentle")
    panel._select(1)
    assert "kick" in panel._controls and "strum" not in panel._controls
    panel.preset.current(2)
    panel._preset()
    panel._reset_all()
    assert panel.draft.legacy
    panel.save()
    app.root.update()
    assert "1- 4-" in sheet.book.source and sheet.book.score.mix.legacy
    if sys.platform == "win32":
        assert app.player.live_accompaniment_gain == .5
    app._mode_button.invoke()
    app._sync_mix_balance("c")


def test_mixer_spectrum_runs_off_thread_and_clears_when_editing(editor, monkeypatch):
    import numpy as np
    app = editor
    app.current_file_path = None
    app._load_sample("& |1---|2---|")
    dialog = app._on_mixer()
    t = np.arange(2*44100)/44100
    samples = np.sin(t * (2*np.pi*440)).astype("f")*.1
    monkeypatch.setattr(app.player, "_load_wav", lambda *a, **kw: samples)
    dialog.tabs.select(2)
    dialog.run("measure")
    assert dialog._player is not None
    end = time.monotonic()+5
    while dialog._player is not None and time.monotonic() < end:
        app.root.update()
        time.sleep(.01)
    assert dialog.spectrum.mix.seconds == 4
    assert dialog._player is None
    dialog._controls["gain"][1].set(-8)
    assert dialog.spectrum.mix is None
    dialog.destroy()


def test_measure_eye_preserves_draft_and_hidden_tracks_remain_editable(editor):
    app = editor
    app.current_file_path = None
    source = "// @track 1 节奏\n& |1---|2---|\n& [guitar]|5---|6---|"
    app._load_sample(source)
    app._update_preview()
    app.text.mark_set("insert", "3.12")
    app._mode_button.invoke()
    app.root.update()
    panel = app._measure_editor
    row = panel.rows[1]
    assert panel.part == 1 and row.eye.winfo_ismapped()
    row.melody.set("2- 3-")
    original = row.eye.cget("image")
    row.eye.invoke()
    app._update_preview()
    assert panel.book.hidden == {1} and row.eye.cget("image") != original
    assert "2- 3-" in panel.book.source and panel.book.names[1] == "节奏"
    assert len(panel.rows) == 2 and app._preview.document.layout.bars[0].part_indices == (0,)
    assert not app._preview.canvas.find_withtag("chosen")
    row.melody.set("3- 4-")
    row.eye.invoke()
    app._update_preview()
    assert row.eye.cget("image") == original and not panel.book.hidden
    assert "3- 4-" in panel.book.source and len(app._preview.document.layout.bars[0].staff_tops) == 2
    app._mode_button.invoke()
    app._on_undo()
    assert app.text.get("1.0", "end-1c").startswith("// @hide 1\n")


def test_visibility_undo_and_redo_keep_partially_scrolled_text(editor):
    app = editor
    app.current_file_path = None
    app._load_sample(("// " + "1" * 200 + "\n") * 90 + "& |1---|\n& |2---|")
    app.text.mark_set("insert", "50.66")
    app.text.tag_add("sel", "50.65", "50.69")
    app.text.see("insert")
    app.text.yview_scroll(7, "pixels")
    app.text.xview_moveto(.15)
    app.root.update()
    line = app.text.dlineinfo("insert")
    assert line is not None
    for action in (lambda: app._toggle_preview_track(1), app._on_undo, app._on_redo):
        action()
        app.root.update()
        assert app.text.dlineinfo("insert") == line
        assert app.text.get("sel.first", "sel.last") == "1111"


def test_preview_click_and_playback_on_last_system_do_not_share_editor_scroll(editor):
    from src.utils.bar_utils import PlayingBar
    app = editor
    app.current_file_path = None
    root = app.root
    block = "& |1---|2---|\n& |5---|6---|"
    source = "\n\n".join([block] * 281)
    app._load_sample(source)
    app.text.mark_set("insert", "2.2")
    app.text.tag_add("sel", "2.3", "2.5")
    app.text.yview_moveto(0)
    app._preview.reset()
    app._update_preview()
    deadline = time.monotonic() + 6
    while app._preview_job and time.monotonic() < deadline:
        root.update()
        time.sleep(.01)
    root.update()
    view = app._preview
    assert view.document and view.document.layout.width > 16384
    assert len({b.top for b in view.document.layout.bars}) == 1
    cursor, text_scroll, selection = app.text.index("insert"), app.text.yview(), app.text.tag_ranges("sel")
    view.track(PlayingBar(280, 1, source.rindex("|6"), .7))
    root.update()
    assert app.text.index("insert") == cursor and app.text.yview() == text_scroll
    assert app.text.tag_ranges("sel") == selection
    assert len(view.tiles) < 12 and view.canvas.xview()[1] > .99
    bar = view.current
    assert bar.number == 562
    x, y = bar.left + 5, bar.staff_tops[1] + 5
    view.canvas.event_generate("<Button-1>", x=int(x-view.canvas.canvasx(0)), y=int(y-view.canvas.canvasy(0)))
    root.update()
    assert len(app.text.get("1.0", "insert")) == source.rindex("|6")
    assert not app.text.tag_ranges("sel")
    view.track(None)
    app._toggle_measure_editor()
    assert app._measure_editor.part == 1 and app._measure_editor.number == 562
    app._toggle_measure_editor()


def test_slow_diagnostics_do_not_block_editing_or_replace_new_score(editor, monkeypatch):
    app = editor
    root = app.root
    release = threading.Event()
    started = threading.Event()
    shown = []

    def wait_for(condition):
        deadline = time.monotonic() + 4
        while not condition() and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert condition()

    def slow_check(text):
        started.set()
        release.wait(4)
        return text, []

    wait_for(lambda: not app._diagnosing)
    monkeypatch.setattr(gui, "validate", slow_check)
    monkeypatch.setattr(app, "_show_diagnostics", lambda text, _: shown.append(text))
    app._update_diagnostics()
    try:
        wait_for(started.is_set)
        assert app._diagnosing
        app.text.insert("1.0", "// new\n")
    finally:
        release.set()
    wait_for(lambda: shown)
    assert shown == [app.text.get("1.0", tk.END)]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop script")
def test_receive_dialog_starts_main_playback_once(editor, monkeypatch, tmp_path):
    from src.voice import synthv, synthv_dialog

    received = []
    played = []
    monkeypatch.setattr(synthv, "_stem_dir", lambda: tmp_path)
    monkeypatch.setattr(synthv, "plugin_path", lambda: None)
    monkeypatch.setattr(synthv, "database_path", lambda _v: None)
    monkeypatch.setattr(synthv_live, "wav_connected", lambda: True)

    def receive(tracks, stop, report):
        assert not stop.is_set()
        received.append([t.voice for t in tracks])
        report("Waiting")
        synthv._stem_file(tracks).touch()

    monkeypatch.setattr(synthv_live, "receive_wav", receive)
    dialog = synthv_dialog.SynthVDialog(
        editor.root, editor.text.get("1.0", "end-1c"), editor.workspace_root, editor.current_file_path,
        on_play=lambda: played.append(True),
    )
    dialog.withdraw()
    dialog._wav_button.invoke()
    deadline = time.monotonic() + 4
    while not played and time.monotonic() < deadline:
        editor.root.update()
        time.sleep(.01)
    assert received == [["sv:teto"]]
    assert played == [True]
    assert not dialog.winfo_exists()


def test_voicevox_status_is_visible_at_reduced_height(editor, monkeypatch):
    from src.voice.voicevox_voice_dialog import VoiceVoxVoiceDialog

    monkeypatch.setattr(VoiceVoxVoiceDialog, "_load_speakers", lambda self: None)
    dialog = VoiceVoxVoiceDialog(editor.root)
    try:
        dialog.attributes("-alpha", 0)
        dialog.geometry("1050x650")
        dialog._status.config(text="200 voices")
        dialog.update()
        assert dialog._status.winfo_height() >= dialog._status.winfo_reqheight()
        assert dialog.tree_tts.winfo_height() > 100
    finally:
        dialog.destroy()
