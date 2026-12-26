"""
乐器面板对话框：展示 sound_library 中所有音色、音域，并提供试听。
左右分栏：左选乐器+MIDI范围，右快捷插入。鼓声部插入简谱格式（.1 .2 .3 等）。
"""
import threading
import tkinter as tk
from tkinter import font, ttk, messagebox
from pathlib import Path
from typing import Callable

from src.instruments.drum_kit import KIT
from src.instruments.instrument_registry import (
    RECORDED_RANGE,
    get_all_instruments,
    can_play_chord,
    guitar_bank_available,
    midi_to_note_name,
    midi_to_simplified_notation,
    parse_note_or_chord_input,
)
from src.audio.sound_loader import load_sound_library
from src.core.mix import GUITARS, MixSettings, apply_mix
from src.ui.studio_theme import display_scale
from src.utils.i18n import _

# 乐器显示名
INSTRUMENT_DISPLAY_NAMES = {
    "grand_piano": "钢琴",
    "violin": "小提琴",
    "cello": "大提琴",
    "trumpet": "小号",
    "clarinet": "单簧管",
    "oboe": "双簧管",
    "alto_sax": "中音萨克斯",
    "tenor_sax": "次中音萨克斯",
    "bass": "贝斯",
    "guitar": "木吉他",
    "guitar_string_a": "吉他弦 A",
    "guitar_string_d": "吉他弦 D",
    "guitar_string_g": "吉他弦 G",
    "guitar_string_b": "吉他弦 B",
    "drums": "鼓",
    "guitar_electric": "电吉他",
    "bass_electric": "电贝斯",
}

DRUM_MAP = [(midi, kit.name, kit.sound) for midi, kit in sorted(KIT.items())]


def _guitar_preview_score(instrument, midis, mix, part):
    """Audition the selected part's guitar and performance settings in isolation."""
    opts = {key: value for key, value in mix.tracks.get(part, {}).items() if key not in ("mute", "solo")}
    single = MixSettings(mix.preset, {0: opts} if opts else {})
    notes = "/".join(midi_to_simplified_notation(midi) for midi in midis)
    return apply_mix(f"& [{instrument}] |{notes}- 0-|", single)


def _play_preview(library_path: str, midi: int, sample_rate: int = 44100, *, score=None) -> None:
    """在后台线程播放单音或吉他和弦。"""
    try:
        import numpy as np
        import soundfile as sf
        import sounddevice as sd

        if score:
            from src.audio.player import Player
            player = Player()
            player.sample_rate = sample_rate
            audio, _ = player.render_audio(score, cache=False)
            sd.play(audio, sample_rate)
            sd.wait()
            return

        mapping = load_sound_library(library_path)
        path = mapping.get(midi)
        if not path or not Path(path).exists():
            return
        data, sr = sf.read(path, dtype="float32")
        if len(data.shape) > 1:
            data = data.mean(axis=1)
        if sr != sample_rate:
            ratio = sample_rate / sr
            new_len = int(len(data) * ratio)
            indices = np.linspace(0, len(data) - 1, new_len)
            data = np.interp(indices, np.arange(len(data)), data)
        audio = np.column_stack([data, data])
        sd.play(audio, sample_rate)
        sd.wait()
    except Exception:
        pass


def show_instrument_dialog(
    parent: tk.Tk,
    insert_callback: Callable[[str], None] | None = None,
    tonality_offset: int = 0,
    mix: MixSettings | None = None,
    part: int = 0,
    audition_drum: Callable[[str], bool] | None = None,
    drum_offset: Callable[[], int] | None = None,
) -> None:
    """打开乐器面板。鼓件预听使用绝对编号，插入时只需抵消光标处的八度标记。"""
    dlg = tk.Toplevel(parent)
    dlg.title(_("乐器面板"))
    dlg.transient(parent)
    scale = display_scale(parent)
    width = min(round(930 * scale), parent.winfo_screenwidth() - 48)
    height = min(round(540 * scale), parent.winfo_screenheight() - 96)
    dlg.geometry(f"{width}x{height}")
    dlg.minsize(min(width, round(790 * scale)), min(height, round(455 * scale)))

    main = ttk.Frame(dlg, padding=10)
    main.pack(fill=tk.BOTH, expand=True)

    # 左右分栏
    paned = ttk.PanedWindow(main, orient=tk.HORIZONTAL)
    paned.pack(fill=tk.BOTH, expand=True)

    # ========== 左侧：乐器选择 + MIDI 范围 ==========
    left = ttk.Frame(paned, padding=(0, 5))
    paned.add(left, weight=0)

    ttk.Label(left, text=_("乐器与音域"), font=("", 11, "bold")).pack(anchor=tk.W)

    columns = ("instrument", "range", "min_midi", "max_midi")
    tree = ttk.Treeview(left, columns=columns, show="headings", height=12, selectmode="browse")
    tree.heading("instrument", text=_("乐器"))
    tree.heading("range", text=_("音域"))
    tree.heading("min_midi", text=_("最低"))
    tree.heading("max_midi", text=_("最高"))
    for col, size in zip(columns, (126, 94, 46, 46)):
        tree.column(col, width=round(size * scale))
    tree.pack(fill=tk.BOTH, expand=True, pady=(5, 8))

    instruments = get_all_instruments()
    mix = mix or MixSettings()
    recorded = mix.guitar_source(part) == "shiny" and guitar_bank_available("guitar")
    ordinary = [n for n in instruments if not n.startswith("guitar")]
    ordinary.sort(key=lambda n: (instruments[n]["min_midi"], n))
    display_order = ordinary.copy()
    if "guitar" in instruments:
        display_order.append("guitar")
    if "guitar_electric" in instruments:
        display_order.append("guitar_electric")
    for s in ("a", "d", "g", "b"):
        key = f"guitar_string_{s}"
        if key in instruments:
            display_order.append(key)

    for name in display_order:
        if name not in instruments:
            continue
        info = instruments[name]
        lo, hi = info["min_midi"], info["max_midi"]
        if name == "guitar" and recorded:
            lo, hi = RECORDED_RANGE
        range_str = f"{midi_to_note_name(lo)} - {midi_to_note_name(hi)}"
        display_name = _(INSTRUMENT_DISPLAY_NAMES.get(name, name))
        tree.insert("", tk.END, values=(display_name, range_str, lo, hi), tags=(name,))

    # 试听、可弹（两行，降低横向占地）
    preview_frame = ttk.Frame(left)
    preview_frame.pack(fill=tk.X, pady=(5, 0))
    row1 = ttk.Frame(preview_frame)
    row1.pack(fill=tk.X, pady=(0, 2))
    ttk.Label(row1, text=_("试听:")).pack(side=tk.LEFT, padx=(0, 5))
    midi_var = tk.StringVar(value="C4")
    ttk.Entry(row1, textvariable=midi_var, width=15).pack(side=tk.LEFT, padx=(0, 5))

    def _preview_hit(midi):
        token = midi_to_simplified_notation(midi)
        if audition_drum is not None:
            audition_drum(token)
        else:
            score = "\\bpm{180}\n& [drums]|" + token + "---|"
            threading.Thread(target=_play_preview, args=(instruments["drums"]["path"], midi),
                             kwargs={"score": score}, daemon=True).start()

    def _on_preview():
        sel = tree.selection()
        if not sel:
            messagebox.showinfo(_("试听"), _("请先选择乐器"), parent=dlg)
            return
        item = tree.item(sel[0])
        tags = item.get("tags", ())
        if not tags:
            return
        inst_id = tags[0]
        if inst_id not in instruments:
            return
        parsed = parse_note_or_chord_input(midi_var.get())
        if not parsed or (len(parsed) != 1 and inst_id not in GUITARS):
            tip = ("吉他可输入单音或和弦，例如 E2 或 C4/E4/G4。" if inst_id in GUITARS
                   else "请输入单个 MIDI(21-108) 或音名(如 C4)")
            messagebox.showwarning(_("试听"), _(tip), parent=dlg)
            return
        if not can_play_chord(inst_id, parsed, recorded=recorded):
            reason = (_("该乐器音域不包含 MIDI {midi}").format(midi=parsed[0]) if len(parsed) == 1
                      else _("该和弦超出吉他音域，或需要多音共用一根弦。"))
            messagebox.showwarning(_("试听"), _("没有对应的鼓采样。") if inst_id == "drums" else reason, parent=dlg)
            return
        if inst_id == "drums":
            _preview_hit(parsed[0])
            return
        score = _guitar_preview_score(inst_id, parsed, mix, part) if inst_id in GUITARS else None
        threading.Thread(target=_play_preview, args=(instruments[inst_id]["path"], parsed[0]),
                         kwargs={"score": score}, daemon=True).start()

    ttk.Button(row1, text=_("▶ 试听"), command=_on_preview).pack(side=tk.LEFT)

    row2 = ttk.Frame(preview_frame)
    row2.pack(fill=tk.X)
    ttk.Label(row2, text=_("可弹:")).pack(side=tk.LEFT, padx=(0, 5))
    test_var = tk.StringVar(value="C4")
    ttk.Entry(row2, textvariable=test_var, width=10).pack(side=tk.LEFT, padx=(0, 5))
    result_label = ttk.Label(row2, text="", foreground="gray")
    result_label.pack(side=tk.LEFT, padx=(0, 5))

    def _on_check():
        raw = test_var.get().strip()
        if not raw:
            result_label.config(text="")
            return
        midis = parse_note_or_chord_input(raw)
        if midis is None:
            result_label.config(text=_("格式错误"), foreground="red")
            return
        sel = tree.selection()
        if not sel:
            result_label.config(text=_("请选乐器"), foreground="orange")
            return
        inst_id = tree.item(sel[0]).get("tags", ("",))[0]
        check = can_play_chord(inst_id, midis, recorded=recorded)
        result_label.config(text=_("✓ 可弹") if check else _("✗ 不可弹"), foreground="green" if check else "red")

    ttk.Button(row2, text=_("检查"), command=_on_check).pack(side=tk.LEFT)

    # ========== 右侧：快捷插入 ==========
    right = ttk.LabelFrame(paned, text=_("快捷插入"), padding=8)
    paned.add(right, weight=1)

    def _do_insert(text: str):
        if insert_callback and text:
            insert_callback(text)

    preview_only_var = tk.BooleanVar(value=False)

    def _click_drum(midi):
        _preview_hit(midi)
        if not preview_only_var.get():
            shift = drum_offset() if drum_offset else 0
            _do_insert(midi_to_simplified_notation(midi, shift) + " ")

    def _size_pads(event):
        """Fit the longest translated label and the note number as the split pane moves."""
        frame = event.widget
        if event.width < 8 or event.height < 8:
            return
        buttons = frame.winfo_children()
        if not buttons:
            return
        available = event.width // 4 - 16
        line = (event.height // ((len(buttons) + 3) // 4) - 12) // 2
        style = ttk.Style(dlg)
        face = font.Font(root=dlg, font=style.lookup("TButton", "font") or "TkDefaultFont")
        texts = [text for b in buttons for text in b.cget("text").splitlines()]
        widest = max(texts, key=face.measure)
        for size in range(round(14 * scale), 9, -1):
            face.configure(size=-size)
            if face.measure(widest) <= available and face.metrics("linespace") <= line:
                break
        name = f"Drum{size}.TButton"
        if buttons[0].cget("style") != name:
            style.configure(name, font=(face.actual("family"), -size), padding=(3, 1))
            for button in buttons:
                button.configure(style=name)

    def _update_right():
        for w in right.winfo_children():
            w.destroy()
        sel = tree.selection()
        inst_id = ""
        if sel:
            tags = tree.item(sel[0]).get("tags", ())
            inst_id = tags[0] if tags else ""
        if not inst_id:
            ttk.Label(right, text=_("请先在左侧选择乐器"), foreground="gray").pack(expand=True)
            return
        if inst_id == "drums":
            row_top = ttk.Frame(right)
            row_top.pack(fill=tk.X)
            ttk.Label(row_top, text=_("点击插入鼓音（简谱）:"), font=("", 9)).pack(side=tk.LEFT, padx=(0, 10))
            ttk.Checkbutton(row_top, text=_("仅试听"), variable=preview_only_var).pack(side=tk.LEFT)
            ttk.Button(row_top, text=_("插入 [drums]"), command=lambda: _do_insert("[drums]")).pack(side=tk.RIGHT)
            tabs = ttk.Notebook(right)
            tabs.pack(fill=tk.BOTH, expand=True, pady=(5, 0))
            extra = {54, 56, 58, *range(60, 82)}
            for extended, title in ((False, _("架子鼓")), (True, _("扩展打击乐"))):
                frame = ttk.Frame(tabs)
                tabs.add(frame, text=title)
                group = [(m, name) for m, name, _sound in DRUM_MAP if (m in extra) == extended]
                for col in range(4):
                    frame.columnconfigure(col, weight=1, uniform="drum")
                for row in range((len(group) + 3) // 4):
                    frame.rowconfigure(row, weight=1, uniform="drum_row")
                for i, (midi, name) in enumerate(group):
                    token = midi_to_simplified_notation(midi)
                    button = ttk.Button(frame, text=f"{_(name)}\n{token} · {midi}", width=1,
                                        command=lambda m=midi: _click_drum(m))
                    if not can_play_chord("drums", [midi]):
                        button.state(["disabled"])
                    button.grid(row=i // 4, column=i % 4, padx=2, pady=2, sticky=tk.NSEW)
                frame.bind("<Configure>", _size_pads)
        else:
            # 非鼓：列表插入乐器标记
            ttk.Label(right, text=_("点击插入乐器标记:"), font=("", 9)).pack(anchor=tk.W)
            btn_frame = ttk.Frame(right)
            btn_frame.pack(fill=tk.BOTH, expand=True, pady=5)
            for c in range(3):
                btn_frame.columnconfigure(c, uniform="inst", minsize=90)
            names = [n for n in display_order if n in instruments]
            for r in range((len(names) + 2) // 3):
                btn_frame.rowconfigure(r, uniform="inst_row", minsize=28)
            for i, name in enumerate(names):
                row, col = i // 3, i % 3
                display_name = _(INSTRUMENT_DISPLAY_NAMES.get(name, name))
                ttk.Button(
                    btn_frame, text=f"[{display_name}]", width=10,
                    command=lambda n=name: _do_insert(f"[{n}]"),
                ).grid(row=row, column=col, padx=2, pady=2, sticky=tk.NSEW)

    tree.bind("<<TreeviewSelect>>", lambda e: _update_right())
    # 默认选中第一项
    first = tree.get_children()
    if first:
        tree.selection_set(first[0])
        tree.focus(first[0])
    _update_right()

    x = max(0, min(parent.winfo_rootx() + 80, parent.winfo_screenwidth() - width))
    y = max(0, min(parent.winfo_rooty() + 60, parent.winfo_screenheight() - height - 70))
    dlg.geometry(f"+{x}+{y}")
