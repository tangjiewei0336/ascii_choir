"""
简谱演奏程序 GUI
"""
import json
import re
import sys
import subprocess
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, scrolledtext, messagebox, filedialog, simpledialog
from pathlib import Path
import os
import threading
import time
from contextlib import contextmanager
from queue import Empty, SimpleQueue

from src.utils.chord_utils import (
    chord_sort,
    chord_swap_two,
    duration_divide_two,
    duration_multiply_two,
    find_note_tokens_in_range,
    get_chords_to_operate,
    get_tonality_offset,
)
from src.core.parser import ParseError, parse
from src.audio.player import Player
from src.audio.audition import MeasureAudition
from src.core.preprocessor import expand_imports
from src.utils.renderer import render_to_image
from src.ui.score_preview import DrumLegend, PreviewDocument, ScorePreview, TrackMenu
from src.ui.measure_editor import MeasureEditor
from src.ui.lyric_editor import LyricEditor
from src.ui.print_dialog import PrintDialog
from src.utils.bar_editor import BarBook
from src.utils.track_visibility import hidden_tracks, visibility_edits, visibility_mapping
from src.core.validator import validate, VOICEVOX_UNREACHABLE_MSG
from src.utils.breakpoints import load_breakpoints, save_breakpoints, rename_breakpoints
from src.utils.accompaniment import rename_accompaniment
from src.voice.voicevox_client import VOICEVOX_BASE
from src.ui import studio_theme as studio
from src.ui.progress_window import ProgressWindow
from src.ui.autocomplete import (
    SV_GUMI_LYRICS,
    SV_TETO_LYRICS,
    TETO_LYRICS,
    get_backslash_suggestions,
    get_bracket_suggestions,
    get_chord_completion_context,
    get_chord_suggestions,
    ChordAutocompletePopup,
)
from src.utils.bar_utils import get_bar_ranges_at_cursor, playing_bar, build_playback_timeline, extract_single_bar_for_preview
from src.utils.frozen_path import get_app_root
from src.utils.i18n import _, get_language, set_language, SUPPORTED_LANGUAGES, LANGUAGE_LABELS


def _extract_defines_map(text: str) -> dict[str, str]:
    """提取 \\define{key}{value}，返回 {key: value}。同 key 后者覆盖。"""
    result: dict[str, str] = {}
    for m in re.finditer(r"\\define\{([^{}]+)\}\{([^{}]*)\}\s*", text, re.I):
        key, val = m.group(1).strip(), m.group(2)
        if key:
            result[key] = val
    return result


def show_error_detail(parent: tk.Tk, title: str, message: str, traceback_str: str | None = None) -> None:
    """展示详细错误信息，含堆栈或较长时用可滚动对话框"""
    full = message
    if traceback_str:
        full = f"{message}\n\n--- 详细堆栈 ---\n{traceback_str}"
    if not traceback_str and len(message) < 200 and message.count("\n") < 2:
        messagebox.showerror(title, message, parent=parent)
        return
    dlg = tk.Toplevel(parent)
    dlg.title(title)
    dlg.transient(parent)
    scale = studio.display_scale(parent)
    dlg.geometry(f"{round(520 * scale)}x{round(360 * scale)}")
    ttk.Label(dlg, text=message.split("\n")[0][:80] + ("..." if len(message.split("\n")[0]) > 80 else ""), wraplength=480).pack(anchor=tk.W, padx=10, pady=(10, 5))
    txt = scrolledtext.ScrolledText(dlg, wrap=tk.WORD, font=("Consolas", 10), height=14, width=60)
    txt.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)
    txt.insert(tk.END, full)
    txt.config(state=tk.DISABLED)
    ttk.Button(dlg, text=_("关闭"), command=dlg.destroy).pack(pady=(0, 10))
    dlg.geometry(f"+{parent.winfo_rootx() + 80}+{parent.winfo_rooty() + 120}")


def _ask_rename(prompt: str, initial: str, parent: tk.Tk) -> str | None:
    """重命名对话框：只选中文件名部分，不选中后缀"""
    result: list[str | None] = [None]

    def on_ok():
        result[0] = entry.get().strip() or None
        dlg.destroy()

    def on_cancel():
        dlg.destroy()

    dlg = tk.Toplevel(parent)
    dlg.title(_("重命名"))
    dlg.transient(parent)
    dlg.grab_set()
    ttk.Label(dlg, text=prompt).pack(anchor=tk.W, padx=10, pady=(10, 0))
    entry = ttk.Entry(dlg, width=40)
    entry.pack(padx=10, pady=5, fill=tk.X)
    entry.insert(0, initial)
    entry.focus_set()

    def _select_stem():
        stem_len = len(initial)
        if initial.endswith(".choir"):
            stem_len = len(initial) - 6
        elif initial.endswith(".txt"):
            stem_len = len(initial) - 4
        entry.selection_range(0, stem_len)
        entry.icursor(stem_len)

    dlg.after(50, _select_stem)

    btn_frame = ttk.Frame(dlg)
    btn_frame.pack(pady=(5, 10))
    ttk.Button(btn_frame, text=_("确定"), command=on_ok).pack(side=tk.LEFT, padx=5)
    ttk.Button(btn_frame, text=_("取消"), command=on_cancel).pack(side=tk.LEFT)
    entry.bind("<Return>", lambda e: on_ok())
    entry.bind("<Escape>", lambda e: on_cancel())
    dlg.protocol("WM_DELETE_WINDOW", on_cancel)
    dlg.geometry(f"+{parent.winfo_rootx() + 50}+{parent.winfo_rooty() + 100}")
    dlg.wait_window()
    return result[0]


def _mono_font(size: int = 12) -> tuple:
    """获取等宽字体，便于小节对齐（跨平台）"""
    for name in ("Consolas", "Menlo", "Monaco", "DejaVu Sans Mono", "Liberation Mono", "Courier New"):
        try:
            if name in tkfont.families():
                return (name, size)
        except tk.TclError:
            pass
    return ("Courier New", size)


DEFAULT_NEW_FILE = r"""\tonality{0}
\beat{4/4}
\bpm{120}

"""

# 示例简谱
SAMPLE_SCORE = r"""\tonality{0}
\beat{4/4}
\bpm{120}

|1 2 3 4|5 6 7 1.|1 2 3 4|5 4 3 2|1 - - -|
"""

SAMPLE_NO_BAR = r"""\no_bar_check
\bpm{80}

1 2 3 4 5 6 7 1.
"""
# \no_bar_check 时禁用小节号检查，beat 无效，适合自由记谱

SAMPLE_MULTI = r"""\tonality{0}
\beat{4/4}
\bpm{30}

& [8vb](|.3---|3---|.4---|4---|)
& |(1 2 5 1 2 5 1 2 5 1 2 5)3|8|8|8|

& [8vb](|.5---|5---|[fine].6---|6- 5-[dc]|)
& |8|8|8|8|
"""

SAMPLE_KEY_CHANGE = r"""\tonality{C}
\beat{4/4}
\bpm{60}

|1 2 3 2|5 4 3 2|1 - - -|0 - - - |

\tonality{#C}

|1 2 3 4|5 4 3 2|1 - - -|0 - - - |

\tonality{D}

|1 2 3 4|5 4 3 2|1 - - -|0 - - - |

\tonality{#D}

|1 2 3 4|5 4 3 2|1 - - -|0 - - - |

\tonality{E}

|1 2 3 4|5 4 3 2|1 - - -|0 - - - |
"""

SAMPLE_AUTO_HARMONY = r"""\tonality{0}
\beat{4/4}
\bpm{60}

|0 - 0 [-3]((1 2)_ | 3 (4 5)_ 0_ 5 5_ | ~5 3 5 1. | 7 1._ 7_ ~7_ 5 5_ | ~5 -) 0 3_ 2_|
|1 0 (.5/1 .7/2 1/3 2/4)_| ~2/4 1/3 .7/2 (.5/1 .5/1)_| ~.5/1 - - -|
"""

SAMPLE_HARMONY = r"""\tonality{0}
\beat{4/4}
\bpm{60}

|0 - 0 (.6/1 .7/2)_ | 1/3 (2/4 3/5 0)_  3/5 3/5_ | ~3/~5 1/3 3/5 6/1. |
"""

# 帮助条目：(显示名, 可插入示例, 详细中文说明)
HELP_ENTRIES: list[tuple[str, str, str]] = [
    ("1-7 音符", "1 2 3 4 5 6 7", "数字 1 到 7 表示 do、re、mi、fa、sol、la、si 七个音。根据调性自动换算音高。"),
    ("0 休止符", "0 - - -", "0 表示休止符，不发音。后面可加 - 表示时值，如 0 - - - 为四拍休止。"),
    ("- 增加一拍", "1- 2- 3-", "音符后的 - 表示增加一拍。1 为四分音符，1- 为二分音符（两拍），1- - 为三拍。"),
    ("_ 缩短时值", "1_ 2_ 3_ 4_", "音符后的 _ 将时值缩短一半。1 为四分，1_ 为八分，1__ 为十六分。"),
    (". 高八度", "1. 2. 3.", "音符后的 . 表示高八度。1. 为高音 do，1.. 为更高八度。"),
    ("( ) 和弦", "(1 3 5) (2 4 6)", "括号内多个音符同时演奏，形成和弦。如 (1 3 5) 为 do mi sol 大三和弦。"),
    ("& 多声部", "& |1 2 3 4|\n& |5 6 7 1.|", "& 开始新声部，每行一个声部。用于多声部合奏或伴奏。"),
    ("| 小节线", "|1 2 3 4|5 6 7 1.|", "| 为小节分隔符。根据拍号检查每小节时值是否正确。"),
    ("( )n n连音", "(1 2 3)3", "括号后加数字 n 表示 n 连音。如 (1 2 3)3 将两拍均分为三个音。"),
    ("~ 连音线", "1~ 2~ 3~ 4~", "~ 表示连音线，连接相邻同音高音符，使时值延续不重复触发。输入 ~ 时自动重复上一音符。"),
    ("# b ^ 变音", "#1 b2 ^3", "# 升半音，b 降半音，^ 还原。作用于其后音符，如 #1 为升 do。"),
    ("[音色]", "[cello]|1 2 3 4|", "方括号内指定音色名称，如 [cello]、[guitar]。作用于其后的小节或记号范围。"),
    ("[记号](...)", "[8vb](|.3---|3---|)", "记号作用域：方括号定义记号，圆括号内为作用范围。如 [8vb] 表示低八度。"),
    ("[gliss]", "[gliss](1 5)", "滑音：从起音滑到止音，默认 1 拍。可用 | 或 _ 改变时长。"),
    ("[r]", "[r]", "重复上一个音，支持连音线。可用 - 和 _ 调整时值。"),
    ("[tr]", "[tr](1) 或 [tr] 1 - (.5 1 2 3)_", "颤音：主音与上方音快速交替。[tr+] 上颤音、[tr-] 下颤音。可用 - 和 _ 调整时值。"),
    ("[distortion]", "[guitar_electric][distortion:50]", "电吉他失真度 0-100。[drive:N] 同义。仅对 guitar_electric、bass_electric 生效。"),
    ("[dc][fine]", "[dc]|1 2|[fine]|3 4|", "反复记号：[dc] 从头反复，[fine] 结束。常用于 D.C. al Fine 结构。"),
    ("// 注释", "// 这是注释", "双斜杠开始单行注释，该行内容不会被解析。"),
    ("\\tonality", "\\tonality{0}", "设置调性。0 表示 C 大调，数字为半音偏移。如 \\tonality{2} 为 D 大调。"),
    ("\\beat", "\\beat{4/4}", "设置拍号。4/4 表示每小节四拍、四分音符为一拍。"),
    ("\\bpm", "\\bpm{120}", "设置速度，单位 BPM（每分钟拍数）。120 表示每分钟 120 个四分音符。"),
    ("\\no_bar_check", "\\no_bar_check", "禁用小节时值检查。适合自由记谱，此时 beat 无效。"),
    ("\\tts", "\\tts{你好}{zh}{0}", "篇章间 TTS 语音。参数：文本、语言(zh/ja/en)、VOICEVOX 音色 ID。"),
    ("\\lyrics", "\\lyrics{あ/あ}{0}{0}{0}{60}", "音节后依次填写声部、歌手、和弦音序和音量。声部和音序从 0 开始。不同音序同时唱，同一音序接着唱。点「配词对齐」可分别设置各行。"),
    ("重音 Teto", TETO_LYRICS, "在「音色 → 重音 Teto」安装日语声库，然后将歌词写在旋律上方，中间不留空行。用 / 分隔音节，每个音节对应一个音符。"),
    ("Synthesizer V · Teto", SV_TETO_LYRICS, "sv:teto 使用 Synthesizer V 的重音 Teto 声库，需单独安装。要用免费 UTAU 声库，请填 teto。"),
    ("Synthesizer V · GUMI", SV_GUMI_LYRICS, "sv:gumi 使用 Synthesizer V 的 GUMI 声库，需单独安装。用 / 分隔音节，每个音节对应一个音符。"),
    ("1(啊) 行内歌词", "1(啊) 2(呀) 3(哈)", "音符后括号内为行内歌词，一个字对应一个音。用于简谱下方歌词。"),
    ("\\import", "\\import{其他.choir}", "导入其他 .choir 或 .txt 文件内容。路径相对于当前文件所在目录。"),
]

HELP_EXAMPLES = {
    "单声部": SAMPLE_SCORE,
    "无小节": SAMPLE_NO_BAR,
    "多声部": SAMPLE_MULTI,
    "变调": SAMPLE_KEY_CHANGE,
    "自动和声": SAMPLE_AUTO_HARMONY,
    "和声": SAMPLE_HARMONY,
}


BRACKET_COLORS_DARK = ["#213950", "#2c2d50", "#423642", "#123b40", "#3c2941", "#233e3d"]

# 应用根目录，用于预设工作区（打包后使用 sys._MEIPASS）
APP_ROOT = get_app_root()
WORKSPACES_DIR = APP_ROOT / "workspaces"
EXAMPLE_WORKSPACE = WORKSPACES_DIR / "示例"

# 记住上次工作区的配置路径
def _config_dir() -> Path:
    if sys.platform == "win32":
        return Path.home() / "AppData" / "Roaming" / "ASCII Choir"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ASCII Choir"
    return Path.home() / ".config" / "ascii_choir"


def _load_last_workspace() -> Path | None:
    """读取上次打开的工作区路径"""
    cfg = _config_dir() / "last_workspace.txt"
    if not cfg.exists():
        return None
    try:
        path = Path(cfg.read_text(encoding="utf-8").strip())
        return path if path.is_dir() else None
    except Exception:
        return None


def _save_last_workspace(path: Path) -> None:
    """保存工作区路径供下次启动使用"""
    cfg = _config_dir() / "last_workspace.txt"
    try:
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(str(path.resolve()), encoding="utf-8")
    except Exception:
        pass


def _load_last_file_in_workspace(workspace: Path) -> Path | None:
    """读取该工作区上次打开的文件路径"""
    cfg = _config_dir() / "workspace_state.json"
    if not cfg.exists():
        return None
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
        ws = str(workspace.resolve())
        path_str = data.get(ws)
        if not path_str:
            return None
        path = Path(path_str)
        return path if path.is_file() else None
    except Exception:
        return None


def _save_last_file_in_workspace(workspace: Path, file_path: Path) -> None:
    """保存该工作区当前打开的文件路径"""
    cfg = _config_dir() / "workspace_state.json"
    try:
        cfg.parent.mkdir(parents=True, exist_ok=True)
        data = {}
        if cfg.exists():
            data = json.loads(cfg.read_text(encoding="utf-8"))
        data[str(workspace.resolve())] = str(file_path.resolve())
        cfg.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


# 示例工作区文件内容
EXAMPLE_FILES = {
    "单声部.choir": SAMPLE_SCORE,
    "无小节.choir": SAMPLE_NO_BAR,
    "多声部.choir": SAMPLE_MULTI,
    "变调.choir": SAMPLE_KEY_CHANGE,
    "自动和声.choir": SAMPLE_AUTO_HARMONY,
    "和声.choir": SAMPLE_HARMONY,
}


def _ensure_example_workspace() -> Path:
    """确保示例工作区存在并写入示例文件"""
    EXAMPLE_WORKSPACE.mkdir(parents=True, exist_ok=True)
    for name, content in EXAMPLE_FILES.items():
        path = EXAMPLE_WORKSPACE / name
        if not path.exists():
            path.write_text(content, encoding="utf-8")
    return EXAMPLE_WORKSPACE


class App:
    def __init__(self):
        studio.enable_dpi_awareness()
        self.root = tk.Tk()
        self.root.title(_("简谱演奏 - ASCII Choir"))
        self.theme = studio.StudioTheme(self.root)
        self.root.iconphoto(True, *(self.theme.image("logo", n, studio.MINT) for n in (16, 24, 32, 48, 64)))
        self.theme.size_window()
        self.player = Player()
        self.play_thread: threading.Thread | None = None
        self.is_playing = False
        self._stopping = False
        self._exporting = False
        self._quitting = False
        self._pending_preview: str | MeasureAudition | None = None
        self._listening = None
        self._progress_win: ProgressWindow | None = None
        self.current_file_path: Path | None = None
        self.workspace_root: Path | None = None
        
        self._build_menu()
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_quit)
    
    def _build_menu(self):
        """构建菜单栏：文件、编辑"""
        if sys.platform == "darwin":
            menubar = tk.Menu(self.root)
            self.root.config(menu=menubar)
        else:
            menubar = tk.Frame(self.root, bg=studio.NAV, padx=self.theme.px(5))
            menubar.pack(fill=tk.X)
            tk.Frame(self.root, bg=studio.EDGE, height=1).pack(fill=tk.X)
            if sys.platform == "win32":
                self._build_live_mix(menubar)

        def submenu(name):
            if isinstance(menubar, tk.Menu):
                menu = tk.Menu(menubar, tearoff=0)
                menubar.add_cascade(label=name, menu=menu)
            else:
                button = tk.Menubutton(
                    menubar, text=name, font=self.theme.small, bg=studio.NAV, fg=studio.MUTED,
                    activebackground=studio.HOVER, activeforeground=studio.TEXT, bd=0,
                    relief=tk.FLAT, padx=self.theme.px(10), pady=self.theme.px(5),
                )
                menu = tk.Menu(button, tearoff=0)
                button.configure(menu=menu)
                button.pack(side=tk.LEFT)
            return menu

        file_menu = submenu(_("文件"))
        file_menu.add_command(label=_("新建"), command=self._on_new, accelerator="Ctrl+N")
        file_menu.add_command(label=_("打开..."), command=self._on_open, accelerator="Ctrl+O")
        file_menu.add_command(label=_("保存"), command=self._on_save, accelerator="Ctrl+S")
        file_menu.add_command(label=_("另存为..."), command=self._on_save_as)
        file_menu.add_command(label=_("导出打印谱 (A4 PDF / JPG)…"), command=self._on_export_a4)
        file_menu.add_command(label=_("导出带歌词简谱 (JPG)..."), command=self._on_export_lyrics_jpg)
        file_menu.add_command(label=_("导出为 MP3..."), command=self._on_export_mp3)
        mp3_index = file_menu.index(tk.END)
        file_menu.add_command(label=_("导出为 WAV (24-bit)..."), command=lambda: self._on_export_mp3(wav=True))
        self._audio_export_menu = file_menu
        self._audio_export_indices = (mp3_index, file_menu.index(tk.END))
        file_menu.add_command(label=_("导出为 MIDI..."), command=self._on_export_midi)
        file_menu.add_command(label=_("导入 MIDI..."), command=self._on_import_midi)
        file_menu.add_separator()
        file_menu.add_command(label=_("打开工作区..."), command=self._on_open_workspace)
        file_menu.add_separator()
        file_menu.add_command(label=_("退出"), command=self._on_quit)
        
        edit_menu = submenu(_("编辑"))
        undo_accel = "⌘Z" if sys.platform == "darwin" else "Ctrl+Z"
        redo_accel = "⌘⇧Z" if sys.platform == "darwin" else "Ctrl+Shift+Z"
        edit_menu.add_command(label=_("撤销"), command=self._on_undo, accelerator=undo_accel)
        edit_menu.add_command(label=_("恢复"), command=self._on_redo, accelerator=redo_accel)
        edit_menu.add_separator()
        edit_menu.add_command(label=_("剪切"), command=self._on_cut, accelerator="Ctrl+X")
        edit_menu.add_command(label=_("复制"), command=self._on_copy_selection, accelerator="Ctrl+C")
        edit_menu.add_command(label=_("粘贴"), command=self._on_paste, accelerator="Ctrl+V")
        edit_menu.add_command(label=_("全选"), command=self._on_select_all, accelerator="Ctrl+A")
        edit_menu.add_separator()
        find_accel = "⌘F" if sys.platform == "darwin" else "Ctrl+F"
        edit_menu.add_command(label=_("查找"), command=self._on_find, accelerator=find_accel)
        replace_accel = "⌘⌥F" if sys.platform == "darwin" else "Ctrl+H"
        edit_menu.add_command(label=_("替换"), command=self._on_find_replace, accelerator=replace_accel)
        fmt_accel = "⌘⇧F" if sys.platform == "darwin" else "Ctrl+Shift+F"
        edit_menu.add_command(label=_("格式化"), command=self._on_format, accelerator=fmt_accel)
        edit_menu.add_command(label=_("复制全部到剪贴板"), command=self._on_copy_all, accelerator="Ctrl+Shift+C")

        voice_menu = submenu(_("音色"))
        voice_menu.add_command(label=_("混音与演奏..."), command=self._on_mixer)
        voice_menu.add_separator()
        voice_menu.add_command(label=_("VOICEVOX 音色选择..."), command=self._on_voicevox_voices)
        voice_menu.add_command(label=_("VOICEVOX 音声模型管理..."), command=self._on_voicevox_models)
        voice_menu.add_command(label=_("重音 Teto..."), command=self._on_teto)
        voice_menu.add_command(label="Synthesizer V...", command=self._on_synthv)
        voice_menu.add_command(label=_("乐器面板..."), command=self._on_instrument_panel)

        settings_menu = submenu(_("设置"))
        settings_menu.add_command(label=_("AI 设置..."), command=self._on_ai_settings)
        settings_menu.add_command(label=_("VOICEVOX 设置..."), command=self._on_voicevox_settings)
        settings_menu.add_command(label=_("缓存设置..."), command=self._on_cache_settings)
        settings_menu.add_command(label=_("语言..."), command=self._on_language_settings)

        help_menu = submenu(_("帮助"))
        help_menu.add_command(label=_("用法说明"), command=self._on_help)
        
        self.root.bind("<Control-n>", lambda e: self._on_new())
        self.root.bind("<Control-o>", lambda e: self._on_open())
        self.root.bind("<Control-s>", lambda e: self._on_save())
        self.root.bind("<Control-Shift-C>", lambda e: self._on_copy_all())
    
    def _on_new(self):
        """新建文件：先询问名称，然后直接保存"""
        if not self._finish_measure_edit(close=True):
            return
        name = simpledialog.askstring(_("新建"), _("请输入文件名："), parent=self.root)
        if not name or not name.strip():
            return
        name = name.strip()
        if not name.endswith(".choir") and not name.endswith(".txt"):
            name += ".choir"
        if self._auto_save_timer:
            self.root.after_cancel(self._auto_save_timer)
            self._auto_save_timer = None
        self.text.delete(1.0, tk.END)
        self.text.insert(tk.END, DEFAULT_NEW_FILE)
        self.text.edit_reset()
        if self.workspace_root and self.workspace_root.is_dir():
            path = self.workspace_root / name
        else:
            path = filedialog.asksaveasfilename(
                title=_("保存新建文件"),
                initialfile=name,
                defaultextension=".choir",
                filetypes=[("简谱文件", "*.choir *.txt"), ("所有文件", "*.*")],
            )
            if not path:
                return
            path = Path(path)
        self._save_to(path)
        self._do_highlights()
        self._preview.reset()
        self._update_track_count(0, ())
        self._schedule_preview(delay=1)
    
    def _on_open(self):
        initialdir = str(self.current_file_path.parent) if self.current_file_path else None
        path = filedialog.askopenfilename(
            title=_("打开简谱文件"),
            initialdir=initialdir,
            filetypes=[("简谱文件", "*.choir *.txt"), ("所有文件", "*.*")],
        )
        if path:
            self._load_file(Path(path))
    
    def _on_save(self):
        if not self._finish_measure_edit():
            return
        if self.current_file_path:
            self._save_to(self.current_file_path)
        else:
            self._on_save_as()

    def _on_quit(self):
        """关闭软件时触发一次保存，然后退出"""
        if not self._finish_measure_edit():
            return
        if self._quitting:
            return
        self._quitting = True
        if self.current_file_path:
            self._save_to(self.current_file_path, silent=True)
        if self.is_playing:
            # 保留 Tk 事件循环，等后台任务回收自己的宿主进程后退出。
            self._on_stop()
        else:
            self.root.quit()
    
    def _on_save_as(self):
        if not self._finish_measure_edit():
            return
        initialdir = str(self.current_file_path.parent) if self.current_file_path else None
        initialfile = self.current_file_path.name if self.current_file_path else None
        path = filedialog.asksaveasfilename(
            title=_("另存为"),
            initialdir=initialdir,
            initialfile=initialfile,
            defaultextension=".choir",
            filetypes=[("简谱文件", "*.choir *.txt"), ("所有文件", "*.*")],
        )
        if path:
            self._save_to(Path(path))

    def _on_export_a4(self):
        if not self._finish_measure_edit():
            return
        source = self.text.get("1.0", "end-1c")
        if not source.strip():
            messagebox.showwarning(_("打印谱"), _("请输入简谱内容"), parent=self.root)
            return
        path = self.current_file_path
        base_dir = self.workspace_root or (path.parent if path else Path.cwd())
        return PrintDialog(self.root, self.theme, source, base_dir, path, self._preview.document)

    def _on_export_lyrics_jpg(self):
        """导出带歌词简谱为 JPG"""
        if not self._finish_measure_edit():
            return
        content = self.text.get(1.0, tk.END)
        if not content.strip():
            messagebox.showwarning("提示", "请输入简谱内容")
            return
        base_dir = (
            self.workspace_root
            if self.workspace_root and self.workspace_root.is_dir()
            else (self.current_file_path.parent if self.current_file_path else Path.cwd())
        )
        try:
            content = expand_imports(content, base_dir)
        except (FileNotFoundError, ValueError, OSError) as e:
            import traceback
            show_error_detail(self.root, "导入错误", str(e), traceback.format_exc())
            return
        try:
            score = parse(content)
        except Exception as e:
            import traceback
            show_error_detail(self.root, "解析错误", str(e), traceback.format_exc())
            return
        initialdir = str(self.current_file_path.parent) if self.current_file_path else None
        initialfile = (self.current_file_path.stem + ".jpg") if self.current_file_path else None
        path = filedialog.asksaveasfilename(
            title="导出带歌词简谱",
            initialdir=initialdir,
            initialfile=initialfile,
            defaultextension=".jpg",
            filetypes=[("JPEG 图片", "*.jpg *.jpeg"), ("所有文件", "*.*")],
        )
        if not path:
            return
        layout = simpledialog.askstring("布局", "输入布局: vertical(上下) 或 horizontal(左右)，直接回车默认 vertical", initialvalue="vertical")
        layout = (layout or "vertical").strip().lower() or "vertical"
        if layout not in ("vertical", "horizontal"):
            layout = "vertical"
        try:
            out = render_to_image(score, path, layout=layout)
            messagebox.showinfo("导出成功", f"已保存到 {out}")
        except ImportError as e:
            import traceback
            show_error_detail(self.root, "导出失败", "请安装 Pillow: pip install Pillow", traceback.format_exc())
        except Exception as e:
            import traceback
            show_error_detail(self.root, "导出失败", str(e), traceback.format_exc())

    def _on_export_mp3(self, *, wav=False):
        """Export the same local mix used for playback."""
        if not self._finish_measure_edit():
            return
        if self.is_playing:
            return
        content = self.text.get(1.0, tk.END)
        if not content.strip():
            messagebox.showwarning("提示", "请输入简谱内容")
            return
        base_dir = (
            self.workspace_root
            if self.workspace_root and self.workspace_root.is_dir()
            else (self.current_file_path.parent if self.current_file_path else Path.cwd())
        )
        try:
            content = expand_imports(content, base_dir)
        except (FileNotFoundError, ValueError, OSError) as e:
            import traceback
            show_error_detail(self.root, "导入错误", str(e), traceback.format_exc())
            return
        try:
            parse(content)
        except ParseError as e:
            show_error_detail(self.root, _("解析错误"), str(e))
            return
        except Exception as e:
            import traceback
            show_error_detail(self.root, _("解析错误"), str(e), traceback.format_exc())
            return

        initialdir = str(self.current_file_path.parent) if self.current_file_path else None
        extension = ".wav" if wav else ".mp3"
        fmt = "WAV" if wav else "MP3"
        initialfile = (self.current_file_path.stem if self.current_file_path else "export") + extension
        path = filedialog.asksaveasfilename(
            title=_("导出为 WAV (24-bit)...") if wav else _("导出为 MP3..."),
            initialdir=initialdir,
            initialfile=initialfile,
            defaultextension=extension,
            filetypes=[(fmt, "*" + extension)],
        )
        if not path:
            return

        self._begin_audio(exporting=True)
        pw = self._progress_win = ProgressWindow(
            self.root, title=fmt, status_frame=self.status_frame, on_stop=self._on_stop,
        )
        pw.show()
        pw.update("生成音频中...", 0)

        def progress_cb(current, total, phase="generating", status=None):
            if total > 0:
                pct = current / total * 100
            else:
                pct = 0
            s = status if status else f"生成中 {int(current)}/{int(total)} 段"
            self.root.after(0, lambda st=s, p=pct: pw.update(st, p))

        def render():
            try:
                result = self.player.render_audio(content)
                self.root.after(0, rendered, result)
            except Exception as e:
                import traceback
                self.root.after(0, _done, False, e, False, traceback.format_exc())

        def rendered(result):
            if self._stopping or result is None:
                _done(False, "曲目为空，无法导出")
                return
            # 真正开始写文件前允许取消，之后等待写入结束以保留完整文件。
            self.btn_stop.config(state=tk.DISABLED)
            pw.disable_stop()
            pw.update("导出文件中...", 90)
            self.play_thread = threading.Thread(target=write, args=(result[0],), daemon=True)
            self.play_thread.start()

        def write(audio):
            try:
                from src.audio.export_mp3 import export_audio_to_mp3, export_wav
                if wav:
                    out_path, is_mp3 = export_wav(audio, self.player.sample_rate, path), False
                else:
                    out_path, is_mp3 = export_audio_to_mp3(audio, self.player.sample_rate, path)
                self.root.after(0, _done, True, out_path, is_mp3)
            except Exception as e:
                import traceback
                self.root.after(0, _done, False, e, False, traceback.format_exc())

        def _done(ok: bool, msg: str | Exception, is_mp3: bool = False, tb: str | None = None):
            if not self._finish_audio():
                return
            if ok:
                if is_mp3 or wav:
                    messagebox.showinfo("导出成功", f"已保存到 {msg}")
                else:
                    messagebox.showinfo("导出完成", f"ffmpeg 不可用，已导出为 WAV：\n{msg}")
            else:
                self._show_audio_error(_("导出失败"), msg, tb)

        self.player.set_progress_callback(progress_cb)
        self.play_thread = threading.Thread(target=render, daemon=True)
        self.play_thread.start()

    def _on_export_midi(self):
        """导出当前简谱为 MIDI 文件"""
        if not self._finish_measure_edit():
            return
        content = self.text.get(1.0, tk.END)
        if not content.strip():
            messagebox.showwarning(_("提示"), _("请输入简谱内容"))
            return
        base_dir = (
            self.workspace_root
            if self.workspace_root and self.workspace_root.is_dir()
            else (self.current_file_path.parent if self.current_file_path else Path.cwd())
        )
        try:
            content = expand_imports(content, base_dir)
        except (FileNotFoundError, ValueError, OSError) as e:
            import traceback
            show_error_detail(self.root, _("导入错误"), str(e), traceback.format_exc())
            return
        try:
            parsed = parse(content)
        except Exception as e:
            import traceback
            show_error_detail(self.root, _("解析错误"), str(e), traceback.format_exc())
            return

        initialdir = str(self.current_file_path.parent) if self.current_file_path else None
        initialfile = (self.current_file_path.stem + ".mid") if self.current_file_path else "export.mid"
        path = filedialog.asksaveasfilename(
            title=_("导出为 MIDI"),
            initialdir=initialdir,
            initialfile=initialfile,
            defaultextension=".mid",
            filetypes=[("MIDI 文件", "*.mid"), ("所有文件", "*.*")],
        )
        if not path:
            return

        try:
            from src.audio.export_midi import export_score_to_midi

            out_path, err = export_score_to_midi(parsed, path)
            if out_path:
                messagebox.showinfo(_("导出成功"), _("已保存到 {path}").format(path=out_path))
            else:
                messagebox.showwarning(_("导出失败"), _(err) if err else _("无法导出 MIDI"))
        except Exception as e:
            import traceback
            show_error_detail(self.root, _("导出失败"), str(e), traceback.format_exc())

    def _on_import_midi(self):
        """导入 MIDI 文件，转换为 choir 格式并自动创建新文件（重名则加 (1)、(2)）"""
        if not self._finish_measure_edit(close=True):
            return
        initialdir = str(self.current_file_path.parent) if self.current_file_path else None
        mid_path = filedialog.askopenfilename(
            title=_("导入 MIDI 文件"),
            initialdir=initialdir,
            filetypes=[(_("MIDI 文件"), "*.mid *.midi"), (_("所有文件"), "*.*")],
        )
        if not mid_path:
            return
        try:
            from src.utils.midi_to_choir import midi_to_choir_text
            choir_text = midi_to_choir_text(Path(mid_path))
            choir_text = self._format_choir_text(choir_text)
            save_dir = (
                self.workspace_root
                if self.workspace_root and self.workspace_root.is_dir()
                else (self.current_file_path.parent if self.current_file_path else Path.cwd())
            )
            base_name = Path(mid_path).stem
            out_path = save_dir / f"{base_name}.choir"
            n = 1
            while out_path.exists():
                out_path = save_dir / f"{base_name}({n}).choir"
                n += 1
            out_path.write_text(choir_text, encoding="utf-8")
            self._load_file(out_path)
            if self.workspace_root and save_dir.resolve() == self.workspace_root.resolve():
                self._refresh_workspace_list()
            self.status_label.config(text=_("已导入 MIDI: {path}").format(path=out_path.name))
        except Exception as e:
            import traceback
            show_error_detail(self.root, _("导入失败"), str(e), traceback.format_exc())

    def _format_choir_text(self, text: str, force_auto_wrap: bool = True) -> str:
        """对 choir 文本执行格式化（小节对齐、自动换行等），不修改当前编辑器内容"""
        prev_content = self.text.get(1.0, tk.END)
        self.text.delete(1.0, tk.END)
        self.text.insert(tk.END, text)
        self._on_align(force_auto_wrap=force_auto_wrap)
        result = self.text.get(1.0, tk.END)
        self.text.delete(1.0, tk.END)
        self.text.insert(tk.END, prev_content)
        return result

    def _insert_and_format(self, s: str):
        """插入内容后自动格式化（用于伴奏生成、导入 MIDI 等）"""
        if not self._finish_measure_edit(close=True):
            return
        self.text.insert(tk.INSERT, s)
        self._on_format()

    def _on_format(self):
        """格式化：对齐小节号"""
        self._on_align()

    def _on_find(self):
        """查找：打开查找对话框"""
        if not self._finish_measure_edit(close=True):
            return
        self._show_find_replace_dialog(focus_replace=False)

    def _on_find_replace(self):
        """替换：打开查找替换对话框"""
        if not self._finish_measure_edit(close=True):
            return
        self._show_find_replace_dialog(focus_replace=True)

    def _show_find_replace_dialog(self, focus_replace: bool = False):
        """显示查找/替换对话框（类似 VSCode）"""
        dlg = tk.Toplevel(self.root)
        dlg.title(_("查找"))
        dlg.transient(self.root)
        dlg.resizable(True, False)
        main_f = ttk.Frame(dlg, padding=10)
        main_f.pack(fill=tk.X)
        ttk.Label(main_f, text=_("查找:")).grid(row=0, column=0, sticky=tk.W, pady=(0, 2))
        find_var = tk.StringVar()
        try:
            sel = self.text.get(tk.SEL_FIRST, tk.SEL_LAST)
            if sel and "\n" not in sel:
                find_var.set(sel)
        except tk.TclError:
            pass
        find_entry = ttk.Entry(main_f, textvariable=find_var, width=36)
        find_entry.grid(row=0, column=1, sticky=tk.EW, padx=(8, 0), pady=(0, 2))
        ttk.Label(main_f, text=_("替换为:")).grid(row=1, column=0, sticky=tk.W, pady=(0, 2))
        replace_var = tk.StringVar()
        replace_entry = ttk.Entry(main_f, textvariable=replace_var, width=36)
        replace_entry.grid(row=1, column=1, sticky=tk.EW, padx=(8, 0), pady=(0, 2))
        main_f.columnconfigure(1, weight=1)
        case_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(main_f, text=_("区分大小写"), variable=case_var).grid(row=2, column=1, sticky=tk.W, pady=(8, 0))
        btn_f = ttk.Frame(main_f)
        btn_f.grid(row=3, column=0, columnspan=2, pady=(12, 0))

        def _do_find(backward: bool = False) -> bool:
            needle = find_var.get()
            if not needle:
                return False
            nocase = 0 if case_var.get() else 1
            start = self.text.index(tk.INSERT)
            if backward:
                pos = self.text.search(needle, "1.0", start, backwards=True, nocase=nocase)
            else:
                pos = self.text.search(needle, start, tk.END, nocase=nocase)
                if not pos and start != "1.0":
                    pos = self.text.search(needle, "1.0", tk.END, nocase=nocase)
            if pos:
                end_idx = f"{pos}+{len(needle)}c"
                self.text.tag_remove(tk.SEL, "1.0", tk.END)
                self.text.tag_add(tk.SEL, pos, end_idx)
                self.text.mark_set(tk.INSERT, end_idx)
                self.text.see(pos)
                self.text.focus_set()
                return True
            return False

        def _on_find_next():
            if not _do_find(backward=False):
                self.status_label.config(text=_("未找到"))

        def _on_find_prev():
            if not _do_find(backward=True):
                self.status_label.config(text=_("未找到"))

        def _on_replace():
            needle = find_var.get()
            if not needle:
                return
            try:
                sel = self.text.get(tk.SEL_FIRST, tk.SEL_LAST)
                if sel == needle or (not case_var.get() and sel.lower() == needle.lower()):
                    self.text.delete(tk.SEL_FIRST, tk.SEL_LAST)
                    self.text.insert(tk.INSERT, replace_var.get())
                    self._undo_separator()
                    self._schedule_auto_save()
                    self._schedule_preview()
            except tk.TclError:
                pass
            _on_find_next()

        def _on_replace_all():
            needle = find_var.get()
            repl = replace_var.get()
            if not needle:
                return
            content = self.text.get(1.0, tk.END)
            if case_var.get():
                count = content.count(needle)
                new_content = content.replace(needle, repl)
            else:
                import re
                pattern = re.escape(needle)
                matches = re.findall(pattern, content, re.IGNORECASE)
                count = len(matches)
                new_content = re.sub(pattern, lambda m: repl, content, flags=re.IGNORECASE)
            self.text.delete(1.0, tk.END)
            self.text.insert(tk.END, new_content)
            self._undo_separator()
            self._schedule_auto_save()
            self._schedule_preview()
            self.status_label.config(text=_("已替换 {count} 处").format(count=count))
            self.root.after(2000, lambda: self.status_label.config(text=_("就绪")))
            dlg.destroy()

        ttk.Button(btn_f, text=_("查找下一个"), command=_on_find_next).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(btn_f, text=_("查找上一个"), command=_on_find_prev).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(btn_f, text=_("替换"), command=_on_replace).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(btn_f, text=_("全部替换"), command=_on_replace_all).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(btn_f, text=_("关闭"), command=dlg.destroy).pack(side=tk.LEFT)
        dlg.geometry(f"+{self.root.winfo_rootx() + 80}+{self.root.winfo_rooty() + 120}")
        find_entry.focus_set()
        if focus_replace:
            replace_entry.focus_set()
        dlg.bind("<Return>", lambda e: _on_find_next())
        dlg.bind("<Escape>", lambda e: dlg.destroy())

    def _on_cut(self):
        """剪切选中内容到剪贴板"""
        if not self._finish_measure_edit(close=True):
            return
        try:
            sel = self.text.get(tk.SEL_FIRST, tk.SEL_LAST)
            self.root.clipboard_clear()
            self.root.clipboard_append(sel)
            self.root.update()
            self.text.delete(tk.SEL_FIRST, tk.SEL_LAST)
            self._undo_separator()
            self._schedule_auto_save()
            self._schedule_preview()
        except tk.TclError:
            pass  # 无选中内容

    def _on_copy_selection(self):
        """复制选中内容到剪贴板"""
        try:
            sel = self.text.get(tk.SEL_FIRST, tk.SEL_LAST)
            self.root.clipboard_clear()
            self.root.clipboard_append(sel)
            self.root.update()
            self.status_label.config(text=_("已复制"))
            self.root.after(2000, lambda: self.status_label.config(text=_("就绪")))
        except tk.TclError:
            pass  # 无选中内容

    def _on_paste(self):
        """从剪贴板粘贴到光标位置；全角｜自动替换为半角|"""
        if not self._finish_measure_edit(close=True):
            return
        try:
            content = self.root.clipboard_get().replace("｜", "|")
            self.text.insert(tk.INSERT, content)
            self._undo_separator()
            self._schedule_auto_save()
            self._schedule_preview()
        except tk.TclError:
            pass  # 剪贴板为空或不可用

    def _on_select_all(self):
        """全选编辑器内容"""
        self.text.tag_add(tk.SEL, "1.0", tk.END)
        self.text.mark_set(tk.INSERT, "1.0")
        self.text.see(tk.INSERT)

    def _on_undo(self):
        """撤销"""
        if not self._finish_measure_edit(close=True):
            return
        try:
            with self._keep_preview_position():
                self.text.edit_undo()
            self._schedule_auto_save()
            self._schedule_preview()
        except tk.TclError:
            pass  # 无可撤销操作

    def _on_redo(self):
        """重做"""
        if not self._finish_measure_edit(close=True):
            return
        try:
            with self._keep_preview_position():
                self.text.edit_redo()
            self._schedule_auto_save()
            self._schedule_preview()
        except tk.TclError:
            pass  # 无可重做操作

    def _on_text_context_menu(self, event):
        """编辑器右键菜单：剪切、复制、粘贴、全选；若光标在和弦上则显示和弦操作"""
        self.text.focus_set()
        idx = self.text.index(f"@{event.x},{event.y}")
        content = self.text.get(1.0, tk.END)
        cursor_pos = len(self.text.get(1.0, idx))
        try:
            sel_first = self.text.index(tk.SEL_FIRST)
            sel_last = self.text.index(tk.SEL_LAST)
            sel_start = len(self.text.get(1.0, sel_first))
            sel_end = len(self.text.get(1.0, sel_last))
            if sel_start == sel_end:
                sel_start = sel_end = None
        except tk.TclError:
            sel_start = sel_end = None
        chords = get_chords_to_operate(content, sel_start, sel_end, cursor_pos)
        has_two_note = any(len(c[2].rstrip("_").split("/")) == 2 for c in chords)

        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label=_("撤销"), command=self._on_undo)
        menu.add_command(label=_("重做"), command=self._on_redo)
        menu.add_separator()
        menu.add_command(label=_("剪切"), command=self._on_cut)
        menu.add_command(label=_("复制"), command=self._on_copy_selection)
        menu.add_command(label=_("粘贴"), command=self._on_paste)
        menu.add_separator()
        menu.add_command(label=_("全选"), command=self._on_select_all)
        if chords:
            menu.add_separator()
            swap_state = tk.NORMAL if has_two_note else tk.DISABLED
            menu.add_command(label=_("和弦：交换两音"), command=self._on_chord_swap, state=swap_state)
            menu.add_command(label=_("和弦：按音高升序"), command=self._on_chord_sort_asc)
            menu.add_command(label=_("和弦：按音高降序"), command=self._on_chord_sort_desc)
        menu.add_separator()
        dur_state = tk.NORMAL if (sel_start is not None and sel_end is not None) else tk.DISABLED
        menu.add_command(label=_("时值÷2"), command=self._on_duration_divide_two, state=dur_state)
        menu.add_command(label=_("时值×2"), command=self._on_duration_multiply_two, state=dur_state)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _on_copy_all(self):
        """复制全部内容到剪贴板"""
        if not self._finish_measure_edit():
            return
        content = self.text.get(1.0, tk.END)
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.root.update()
        self.status_label.config(text=_("已复制全部到剪贴板"))
        self.root.after(2000, lambda: self.status_label.config(text=_("就绪")))

    def _get_selection_and_cursor(self) -> tuple[int | None, int | None, int | None]:
        """返回 (sel_start, sel_end, cursor_pos) 字符位置，0-based"""
        content = self.text.get(1.0, tk.END)
        try:
            sel_first = self.text.index(tk.SEL_FIRST)
            sel_last = self.text.index(tk.SEL_LAST)
            sel_start = len(self.text.get(1.0, sel_first))
            sel_end = len(self.text.get(1.0, sel_last))
            if sel_start == sel_end:
                sel_start = sel_end = None
        except tk.TclError:
            sel_start = sel_end = None
        try:
            insert_idx = self.text.index(tk.INSERT)
            cursor_pos = len(self.text.get(1.0, insert_idx))
        except tk.TclError:
            cursor_pos = None
        return sel_start, sel_end, cursor_pos

    def _apply_chord_operation(self, transform):
        """对选区/光标处的和弦应用变换。transform(chord_text, tonality_offset) -> new_text"""
        content = self.text.get(1.0, tk.END)
        sel_start, sel_end, cursor_pos = self._get_selection_and_cursor()
        chords = get_chords_to_operate(content, sel_start, sel_end, cursor_pos)
        if not chords:
            return
        tonality = get_tonality_offset(content)
        # 从后往前替换，避免位置偏移
        for start, end, chord_text in reversed(chords):
            new_text = transform(chord_text, tonality)
            if new_text is not None and new_text != chord_text:
                self.text.delete(f"1.0+{start}c", f"1.0+{end}c")
                self.text.insert(f"1.0+{start}c", new_text)
        self._undo_separator()
        self._schedule_auto_save()
        self._schedule_preview()
        self._do_highlights()

    def _on_chord_swap(self):
        """交换和弦中两音顺序（仅两音和弦）"""
        def transform(ct, _):
            return chord_swap_two(ct)
        self._apply_chord_operation(transform)

    def _on_chord_sort_asc(self):
        """按音高升序排列和弦内各音"""
        def transform(ct, to):
            return chord_sort(ct, ascending=True, tonality_offset=to)
        self._apply_chord_operation(transform)

    def _on_chord_sort_desc(self):
        """按音高降序排列和弦内各音"""
        def transform(ct, to):
            return chord_sort(ct, ascending=False, tonality_offset=to)
        self._apply_chord_operation(transform)

    def _apply_duration_operation(self, transform):
        """对选区内的音符应用时值变换。无选区则不操作。transform(token) -> new_token or None"""
        sel_start, sel_end, _ = self._get_selection_and_cursor()
        if sel_start is None or sel_end is None:
            return
        content = self.text.get(1.0, tk.END)
        tokens = find_note_tokens_in_range(content, sel_start, sel_end)
        if not tokens:
            return
        for start, end, tok in reversed(tokens):
            new_tok = transform(tok)
            if new_tok is not None and new_tok != tok:
                self.text.delete(f"1.0+{start}c", f"1.0+{end}c")
                self.text.insert(f"1.0+{start}c", new_tok)
        self._undo_separator()
        self._schedule_auto_save()
        self._schedule_preview()
        self._do_highlights()

    def _on_duration_divide_two(self):
        """时值除以2：每个音符后加 _（四分→八分→十六分，最多十六分）"""
        self._apply_duration_operation(duration_divide_two)

    def _on_duration_multiply_two(self):
        """时值乘以2：每个音符去掉一个 _（十六分→八分→四分，最多四分）"""
        self._apply_duration_operation(duration_multiply_two)

    def _on_voicevox_models(self):
        """打开 VOICEVOX 音声模型管理（下载音色、安装本地库，无需 Docker）"""
        try:
            from src.voice.voicevox_model_dialog import show_voicevox_model_dialog
            show_voicevox_model_dialog(self.root)
        except Exception as e:
            import traceback
            show_error_detail(self.root, "错误", f"无法加载模型管理: {e}", traceback.format_exc())

    def _on_voicevox_voices(self):
        """打开 VOICEVOX 音色选择对话框（音色列表 + 利用規約 + 试听 + 清唱生成）"""
        try:
            from src.voice.voicevox_voice_dialog import show_voicevox_dialog
            get_score = lambda: self.text.get(1.0, tk.END)
            get_current_file = lambda: self.current_file_path
            show_voicevox_dialog(self.root, get_score_callback=get_score, get_current_file_callback=get_current_file)
        except ImportError as e:
            import traceback
            show_error_detail(self.root, "错误", f"无法加载 VOICEVOX 模块: {e}", traceback.format_exc())

    def _on_teto(self):
        from src.voice.teto_dialog import TetoDialog
        base_dir = self.workspace_root or (self.current_file_path.parent if self.current_file_path else Path.cwd())
        TetoDialog(self.root, self.text.get("1.0", tk.END), base_dir)

    def _on_synthv(self, *, needs_setup=False):
        if not self._finish_measure_edit():
            return
        from src.voice.synthv_dialog import SynthVDialog
        if self.is_playing:
            self.status_label.config(text=_("请先停止播放或导出。"))
            return
        base_dir = self.workspace_root or (self.current_file_path.parent if self.current_file_path else Path.cwd())
        SynthVDialog(self.root, self.text.get("1.0", "end-1c"), base_dir, self.current_file_path,
                     needs_setup=needs_setup, on_play=self._on_play)

    def _show_audio_error(self, title: str, error: str | Exception, tb: str | None = None, *, preview: bool = False):
        """在主线程引导安装对应的声库。单小节预览仅提示声库问题。"""
        from src.voice.teto_bank import TetoBankNotInstalled, TetoError
        if isinstance(error, TetoBankNotInstalled):
            self._on_teto()
            return
        if isinstance(error, (TetoError, ParseError)):
            show_error_detail(self.root, title, str(error))
            return
        from src.voice.synthv import SynthVError, SynthVSetupRequired
        if isinstance(error, SynthVSetupRequired):
            self.status_label.config(text=_("请导入分轨或先试唱 Synthesizer V 歌手。"))
            if not preview:
                self._on_synthv(needs_setup=True)
            return
        if isinstance(error, SynthVError):
            message = str(error) or _("请检查 Synthesizer V 和所选声库。")
            show_error_detail(self.root, _("Synthesizer V 合成失败"), message)
            return
        from src.voice.voicevox_model_dialog import should_show_vvm_download_for_error, show_style_not_found_dialog
        if should_show_vvm_download_for_error(str(error), type(error).__name__):
            show_style_not_found_dialog(self.root, for_sing=True, err_msg=str(error))
        elif not preview:
            show_error_detail(self.root, title, str(error), tb)

    def _on_instrument_panel(self):
        """打开乐器面板对话框"""
        try:
            from src.instruments.instrument_dialog import show_instrument_dialog
            from src.utils.bar_utils import drum_octave_offset

            def drum_offset():
                sheet = self._measure_editor
                if not sheet:
                    return drum_octave_offset(self.text.get("1.0", tk.INSERT))
                row = sheet.rows.get(sheet.part)
                if not row or not row.original:
                    return 0
                entry = row.entry
                end = entry.index("sel.first" if entry.selection_present() else tk.INSERT)
                return sheet.book.drum_offset(sheet.number, sheet.part, entry.get()[:end])

            def insert_cb(value):
                sheet = self._measure_editor
                if sheet and not value.startswith("["):
                    row = sheet.rows.get(sheet.part)
                    if not row or not row.original:
                        return
                    entry = row.entry
                    if entry.selection_present():
                        entry.delete("sel.first", "sel.last")
                    entry.insert(tk.INSERT, value)
                    entry.xview(tk.INSERT)
                else:
                    self.text.insert(tk.INSERT, value)

            content = self.text.get("1.0", tk.END)
            tonality = get_tonality_offset(content)
            try:
                if self._measure_editor:
                    book, part = self._measure_editor.book, self._measure_editor.part
                else:
                    book = self._editor_book()
                    _number, part = book.at(len(self.text.get("1.0", "insert")))
                mix = book.score.mix
            except (ValueError, ParseError, OSError):
                # The instrument palette must also work midway through typing a bar.
                mix, part = None, 0
            show_instrument_dialog(self.root, insert_callback=insert_cb, tonality_offset=tonality,
                                   mix=mix, part=part, audition_drum=self._audition_drum,
                                   drum_offset=drum_offset)
        except ImportError as e:
            import traceback
            show_error_detail(self.root, _("错误"), _("无法加载乐器面板: {e}").format(e=e), traceback.format_exc())

    def _on_accompaniment_panel(self):
        """打开伴奏辅助插入面板"""
        try:
            from src.ui.accompaniment_panel import show_accompaniment_panel
            base_dir = (
                self.workspace_root
                if self.workspace_root and self.workspace_root.is_dir()
                else (self.current_file_path.parent if self.current_file_path else None)
            )
            show_accompaniment_panel(
                self.root,
                workspace_root=self.workspace_root,
                current_filename=self.current_file_path.name if self.current_file_path else None,
                base_dir=base_dir,
                get_content=lambda: self.text.get(1.0, tk.END),
                on_insert=lambda s: self._insert_and_format(s),
            )
        except ImportError as e:
            import traceback
            show_error_detail(self.root, _("错误"), _("无法加载伴奏辅助: {e}").format(e=e), traceback.format_exc())

    def _on_help(self):
        """打开用法说明：左侧条目列表，右侧详细中文解释"""
        dlg = tk.Toplevel(self.root)
        dlg.title(_("用法说明"))
        dlg.transient(self.root)
        dlg.geometry(f"{self.theme.px(720)}x{self.theme.px(480)}")
        main = ttk.Frame(dlg, padding=10)
        main.pack(fill=tk.BOTH, expand=True)
        content = ttk.Frame(main)
        content.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
        left_frame = ttk.LabelFrame(content, text=_("条目"), padding=5)
        left_frame.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 10))
        left_scroll = ttk.Scrollbar(left_frame)
        left_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        lst = tk.Listbox(
            left_frame,
            font=("", 11),
            height=20,
            width=22,
            selectmode=tk.SINGLE,
            yscrollcommand=left_scroll.set,
        )
        lst.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        left_scroll.config(command=lst.yview)
        for name, _ex, _detail in HELP_ENTRIES:
            lst.insert(tk.END, _(name))
        lst.selection_set(0)
        lst.see(0)

        right_frame = ttk.LabelFrame(content, text=_("详细说明"), padding=5)
        right_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        detail_txt = scrolledtext.ScrolledText(
            right_frame, wrap=tk.WORD, font=("", 11), height=22, width=55
        )
        detail_txt.pack(fill=tk.BOTH, expand=True, pady=(5, 0))
        detail_txt.config(state=tk.DISABLED)

        def _update_detail():
            sel = lst.curselection()
            if sel and sel[0] < len(HELP_ENTRIES):
                name, example, detail = HELP_ENTRIES[sel[0]]
                detail_txt.config(state=tk.NORMAL)
                detail_txt.delete(1.0, tk.END)
                detail_txt.insert(tk.END, f"{_(name)}\n\n{_(detail)}\n\n{_('示例：')}\n{example}")
                detail_txt.config(state=tk.DISABLED)

        def _on_select(event=None):
            sel = lst.curselection()
            if sel and sel[0] < len(HELP_ENTRIES):
                _name, example, _detail = HELP_ENTRIES[sel[0]]
                self.text.insert(tk.INSERT, example)
                dlg.destroy()

        lst.bind("<<ListboxSelect>>", lambda e: _update_detail())
        lst.bind("<Double-Button-1>", _on_select)
        lst.bind("<Return>", _on_select)
        _update_detail()

        btn_frame = ttk.Frame(main)
        btn_frame.pack(fill=tk.X)
        ttk.Button(btn_frame, text=_("插入选中条目 (双击或回车)"), command=_on_select).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Separator(btn_frame, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=5)
        ttk.Label(btn_frame, text=_("完整示例：")).pack(side=tk.LEFT, padx=(0, 5))
        for ex_name, ex_content in HELP_EXAMPLES.items():
            def _insert(c=ex_content):
                self.text.delete(1.0, tk.END)
                self.text.insert(tk.END, c)
                self.text.edit_reset()
                dlg.destroy()
            ttk.Button(btn_frame, text=_(ex_name), command=_insert).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(main, text=_("关闭"), command=dlg.destroy).pack(pady=(10, 0))
        dlg.geometry(f"+{self.root.winfo_rootx() + 80}+{self.root.winfo_rooty() + 80}")

    def _on_ai_settings(self):
        """打开 AI 服务设置对话框"""
        try:
            from src.utils.ai_settings import (
                AI_PROVIDERS,
                AI_PROVIDER_LABELS,
                get_all,
                save_all,
            )
        except ImportError:
            messagebox.showwarning("AI 设置", "无法加载 ai_settings 模块", parent=self.root)
            return

        dlg = tk.Toplevel(self.root)
        dlg.title("AI 服务设置")
        dlg.transient(self.root)
        dlg.resizable(False, False)

        main = ttk.Frame(dlg, padding=15)
        main.pack(fill=tk.BOTH, expand=True)

        cfg = get_all()

        # AI 服务提供商
        ttk.Label(main, text="AI 服务提供商：").pack(anchor=tk.W)
        provider_var = tk.StringVar(value=cfg["ai_provider"])
        provider_frame = ttk.Frame(main)
        provider_frame.pack(fill=tk.X, pady=(5, 10))
        for pv in AI_PROVIDERS:
            ttk.Radiobutton(
                provider_frame,
                text=AI_PROVIDER_LABELS.get(pv, pv),
                variable=provider_var,
                value=pv,
            ).pack(side=tk.LEFT, padx=(0, 15))

        # OpenAI API Key
        ttk.Label(main, text="OpenAI API Key：").pack(anchor=tk.W, pady=(10, 0))
        openai_key_var = tk.StringVar(value=cfg["openai_apikey"])
        openai_key_entry = ttk.Entry(main, textvariable=openai_key_var, width=50, show="*")
        openai_key_entry.pack(fill=tk.X, pady=(5, 0))

        # OpenAI Endpoint（自定义时使用）
        ttk.Label(main, text="OpenAI Endpoint（可选，自定义时填写）：").pack(anchor=tk.W, pady=(10, 0))
        openai_ep_var = tk.StringVar(value=cfg["openai_endpoint"])
        ttk.Entry(main, textvariable=openai_ep_var, width=50).pack(fill=tk.X, pady=(5, 0))
        ttk.Label(main, text="默认 https://api.openai.com/v1", font=("", 9), foreground=studio.MUTED).pack(anchor=tk.W)

        # Dashscope API Key
        ttk.Label(main, text="通义千问 API Key（Dashscope）：").pack(anchor=tk.W, pady=(10, 0))
        dashscope_key_var = tk.StringVar(value=cfg["dashscope_api_key"])
        ttk.Entry(main, textvariable=dashscope_key_var, width=50, show="*").pack(fill=tk.X, pady=(5, 0))

        def _on_ok():
            save_all(
                provider_var.get(),
                openai_key_var.get(),
                openai_ep_var.get(),
                dashscope_key_var.get(),
            )
            messagebox.showinfo("保存", "已保存 AI 设置", parent=dlg)
            dlg.destroy()

        btn_frame = ttk.Frame(main)
        btn_frame.pack(pady=(20, 0))
        ttk.Button(btn_frame, text="确定", command=_on_ok).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="取消", command=dlg.destroy).pack(side=tk.LEFT)

        dlg.geometry(f"+{self.root.winfo_rootx() + 80}+{self.root.winfo_rooty() + 80}")
        dlg.grab_set()
        dlg.focus_set()

    def _on_voicevox_settings(self):
        """打开 VOICEVOX 后端设置（本地库 / Docker）"""
        try:
            from src.utils.voicevox_settings import (
                VOICEVOX_BACKENDS,
                VOICEVOX_BACKEND_LABELS,
                get_voicevox_backend,
                set_voicevox_backend,
            )
            from src.voice.voicevox_client import clear_singers_cache
        except ImportError:
            messagebox.showwarning(_("VOICEVOX 设置"), _("无法加载设置模块"), parent=self.root)
            return

        dlg = tk.Toplevel(self.root)
        dlg.title(_("VOICEVOX 设置"))
        dlg.transient(self.root)
        dlg.resizable(False, False)

        main = ttk.Frame(dlg, padding=15)
        main.pack(fill=tk.BOTH, expand=True)

        ttk.Label(main, text=_("VOICEVOX 后端：")).pack(anchor=tk.W)
        backend_var = tk.StringVar(value=get_voicevox_backend())
        backend_frame = ttk.Frame(main)
        backend_frame.pack(fill=tk.X, pady=(5, 10))
        for b in VOICEVOX_BACKENDS:
            ttk.Radiobutton(
                backend_frame,
                text=_(VOICEVOX_BACKEND_LABELS.get(b, b)),
                variable=backend_var,
                value=b,
            ).pack(side=tk.LEFT, padx=(0, 15))

        ttk.Label(main, text=_("• 自动选择：本地库可用时优先使用，否则用 Docker\n• 本地库：需安装 voicevox_core 和音声模型（音色 → 音声模型管理）\n• Docker：需运行 voicevox_engine 容器（默认端口 50021）"), font=("", 9), foreground=studio.MUTED).pack(anchor=tk.W, pady=(0, 15))

        def _on_ok():
            set_voicevox_backend(backend_var.get())
            clear_singers_cache()
            messagebox.showinfo(_("保存"), _("已保存 VOICEVOX 设置"), parent=dlg)
            dlg.destroy()

        btn_frame = ttk.Frame(main)
        btn_frame.pack(pady=(10, 0))
        ttk.Button(btn_frame, text=_("确定"), command=_on_ok).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text=_("取消"), command=dlg.destroy).pack(side=tk.LEFT)

        dlg.geometry(f"+{self.root.winfo_rootx() + 80}+{self.root.winfo_rooty() + 80}")
        dlg.grab_set()
        dlg.focus_set()

    def _on_language_settings(self):
        """打开语言设置对话框"""
        dlg = tk.Toplevel(self.root)
        dlg.title(_("语言设置"))
        dlg.transient(self.root)
        dlg.resizable(False, False)

        main = ttk.Frame(dlg, padding=15)
        main.pack(fill=tk.BOTH, expand=True)

        ttk.Label(main, text=_("选择界面语言（重启后生效）")).pack(anchor=tk.W, pady=(0, 10))

        lang_var = tk.StringVar(value=get_language())
        for lang in SUPPORTED_LANGUAGES:
            rb = ttk.Radiobutton(
                main,
                text=LANGUAGE_LABELS[lang],
                variable=lang_var,
                value=lang,
            )
            rb.pack(anchor=tk.W, pady=2)

        def _on_ok():
            set_language(lang_var.get())
            messagebox.showinfo(_("设置"), _("语言设置已保存，重启后生效"), parent=dlg)
            dlg.destroy()

        btn_frame = ttk.Frame(main)
        btn_frame.pack(pady=(15, 0))
        ttk.Button(btn_frame, text=_("确定"), command=_on_ok).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text=_("取消"), command=dlg.destroy).pack(side=tk.LEFT)

        dlg.geometry(f"+{self.root.winfo_rootx() + 80}+{self.root.winfo_rooty() + 120}")
        dlg.grab_set()
        dlg.focus_set()

    def _on_cache_settings(self):
        """打开缓存设置对话框"""
        try:
            from src.audio.audio_cache import (
                clear_cache,
                get_cache_size_limit_mb,
                get_cache_size_mb,
                set_cache_size_limit_mb,
            )
        except ImportError:
            messagebox.showwarning(_("缓存设置"), _("无法加载 audio_cache 模块"), parent=self.root)
            return

        dlg = tk.Toplevel(self.root)
        dlg.title(_("缓存设置"))
        dlg.transient(self.root)
        dlg.resizable(False, False)

        main = ttk.Frame(dlg, padding=15)
        main.pack(fill=tk.BOTH, expand=True)

        ttk.Label(main, text=_("音频缓存用于加速重复播放，减少 VOICEVOX/TTS 调用。")).pack(anchor=tk.W)

        # 当前缓存大小
        size_frame = ttk.Frame(main)
        size_frame.pack(fill=tk.X, pady=(10, 5))
        ttk.Label(size_frame, text=_("当前缓存大小：")).pack(side=tk.LEFT)
        size_var = tk.StringVar()

        def _refresh_size():
            size_var.set(f"{get_cache_size_mb():.1f} MB")

        _refresh_size()
        ttk.Label(size_frame, textvariable=size_var).pack(side=tk.LEFT, padx=(0, 10))

        # 缓存大小限制
        limit_frame = ttk.Frame(main)
        limit_frame.pack(fill=tk.X, pady=(10, 5))
        ttk.Label(limit_frame, text=_("缓存大小限制（MB）：")).pack(side=tk.LEFT)
        limit_var = tk.StringVar(value=str(int(get_cache_size_limit_mb())))
        limit_entry = ttk.Entry(limit_frame, textvariable=limit_var, width=8)
        limit_entry.pack(side=tk.LEFT, padx=(5, 0))
        ttk.Label(limit_frame, text=_("（超出后按最近使用时间逐出）")).pack(side=tk.LEFT, padx=(8, 0))

        # 清空缓存
        def _on_clear():
            if messagebox.askyesno(_("确认"), _("确定要清空所有缓存吗？"), parent=dlg):
                n = clear_cache()
                _refresh_size()
                messagebox.showinfo(_("完成"), _("已删除 {n} 个缓存文件").format(n=n), parent=dlg)

        btn_clear = ttk.Button(main, text=_("清空缓存"), command=_on_clear)
        btn_clear.pack(pady=(15, 0))

        # 确定/取消
        def _on_ok():
            try:
                mb = float(limit_var.get().strip())
                if 10 <= mb <= 10000:
                    set_cache_size_limit_mb(mb)
                    messagebox.showinfo(_("保存"), _("已保存设置"), parent=dlg)
                    dlg.destroy()
                else:
                    messagebox.showwarning(_("输入错误"), _("请输入 10 ～ 10000 之间的数值"), parent=dlg)
            except ValueError:
                messagebox.showwarning(_("输入错误"), _("请输入有效的数字"), parent=dlg)

        btn_frame = ttk.Frame(main)
        btn_frame.pack(pady=(20, 0))
        ttk.Button(btn_frame, text=_("确定"), command=_on_ok).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text=_("取消"), command=dlg.destroy).pack(side=tk.LEFT)

        dlg.geometry(f"+{self.root.winfo_rootx() + 80}+{self.root.winfo_rooty() + 120}")
        dlg.grab_set()
        dlg.focus_set()

    def _on_open_workspace(self):
        default_dir = WORKSPACES_DIR
        default_dir.mkdir(parents=True, exist_ok=True)
        path = filedialog.askdirectory(title="选择工作区文件夹", initialdir=str(default_dir))
        if path:
            self._set_workspace(Path(path))
    
    def _load_file(self, path: Path):
        if not self._finish_measure_edit(close=True):
            return
        try:
            if self._auto_save_timer:
                self.root.after_cancel(self._auto_save_timer)
                self._do_auto_save()
            content = path.read_text(encoding="utf-8")
            self.text.delete(1.0, tk.END)
            self.text.insert(tk.END, content)
            self.text.edit_reset()
            self.text.edit_modified(False)
            self.text.mark_set(tk.INSERT, "1.0")
            self.current_file_path = path
            self.root.title(f"简谱演奏 - {path.name}")
            if self.workspace_root and path.parent.resolve() == self.workspace_root.resolve():
                _save_last_file_in_workspace(self.workspace_root, path)
            base = self._get_breakpoint_base_dir()
            self._breakpoints = set(load_breakpoints(base, path.name)) if base else set()
            self._clamp_breakpoints_to_line_count(len(content.splitlines()))
            self._do_highlights()
            self._highlight_current_file_in_workspace()
            self._preview.reset()
            self._update_track_count(0, ())
            self._schedule_preview(delay=60)
        except Exception as e:
            import traceback
            show_error_detail(self.root, "打开失败", str(e), traceback.format_exc())
    
    def _can_write(self, path: Path) -> bool:
        """检查是否有写入权限（mac 复制来的文件可能无写权限）"""
        if path.exists():
            return os.access(path, os.W_OK)
        return os.access(path.parent, os.W_OK)

    def _save_to(self, path: Path, silent: bool = False):
        try:
            if silent and path == self.current_file_path and not self.text.edit_modified():
                return
            content = self.text.get("1.0", "end-1c")
            if not self._can_write(path):
                if messagebox.askyesno(
                    "无写入权限",
                    f"文件无写入权限（可能从 Finder 复制而来）：\n{path}\n\n是否另存为到其他位置？",
                    parent=self.root,
                ):
                    self._on_save_as()
                return
            path.write_text(content, encoding="utf-8")
            self.text.edit_modified(False)
            prev_path = self.current_file_path
            self.current_file_path = path
            self.root.title(f"简谱演奏 - {path.name}")
            if self.workspace_root and path.parent.resolve() == self.workspace_root.resolve():
                _save_last_file_in_workspace(self.workspace_root, path)
            if prev_path != path:
                base = self._get_breakpoint_base_dir()
                self._breakpoints = set(load_breakpoints(base, path.name)) if base else set()
            if not silent:
                self.status_label.config(text=_("已保存"))
                self.root.after(2000, lambda: self.status_label.config(text=_("就绪")))
            if path != prev_path:
                self._refresh_workspace_list()
        except PermissionError as e:
            if messagebox.askyesno(
                "保存失败",
                f"文件无写入权限（可能从 Finder 复制而来）：\n{path}\n\n是否另存为到其他位置？",
                parent=self.root,
            ):
                self._on_save_as()
            else:
                import traceback
                show_error_detail(self.root, "保存失败", str(e), traceback.format_exc())
        except OSError as e:
            if e.errno == 13:  # Permission denied
                if messagebox.askyesno(
                    "保存失败",
                    f"文件无写入权限（可能从 Finder 复制而来）：\n{path}\n\n是否另存为到其他位置？",
                    parent=self.root,
                ):
                    self._on_save_as()
                else:
                    import traceback
                    show_error_detail(self.root, "保存失败", str(e), traceback.format_exc())
            else:
                import traceback
                show_error_detail(self.root, "保存失败", str(e), traceback.format_exc())
        except Exception as e:
            import traceback
            show_error_detail(self.root, "保存失败", str(e), traceback.format_exc())
    
    def _set_workspace(self, path: Path):
        if not self._finish_measure_edit(close=True):
            return
        self.workspace_root = path
        name = path.name if path else ""
        self._workspace_title.config(text=_("工作区: {name}").format(name=name))
        self._refresh_workspace_list()
        _save_last_workspace(path)
        # 切换工作区时加载该工作区上次打开的文件，否则加载第一个（仅当编辑器已创建时）
        files = self._get_workspace_files()
        if files and hasattr(self, "text"):
            last_file = _load_last_file_in_workspace(path)
            target = last_file if (last_file and last_file in files) else files[0]
            self._load_file(target)
    
    def _refresh_workspace_list(self):
        """刷新左侧工作区文件列表"""
        tree = self._workspace_list
        tree.delete(*tree.get_children())
        self._workspace_hover = ""
        for path in self._get_workspace_files():
            tree.insert("", tk.END, iid=path.name, text=" " + path.name, image=self.theme.image("file", 15))
        self._highlight_current_file_in_workspace()

    def _highlight_current_file_in_workspace(self):
        tree = self._workspace_list
        name = self.current_file_path.name if self.current_file_path else _("未命名")
        if hasattr(self, "_current_name"):
            self._current_name.configure(text="  " + name)
        for item in tree.get_children():
            selected = (self.current_file_path and self.current_file_path.parent == self.workspace_root
                        and item == name)
            tree.item(item, tags=("open",) if selected else ())
            if selected:
                tree.selection_set(item)
                tree.focus(item)
                tree.see(item)

    def _on_workspace_drag_start(self, event=None):
        """记录拖拽源文件，供输入框 ButtonRelease 插入 \\import{文件名}"""
        item = self._workspace_list.identify_row(event.y)
        self._drag_file = item or None

    def _on_workspace_file_select(self, event=None):
        self._drag_file = None  # 双击打开文件，非拖拽，清除以免后续点文本框误插入
        sel = self._workspace_list.selection()
        if not sel or not self.workspace_root:
            return
        if event and event.type == tk.EventType.ButtonPress and not self._workspace_list.identify_row(event.y):
            return
        path = self.workspace_root / sel[0]
        if path.is_file():
            self._load_file(path)

    def _get_workspace_files(self) -> list:
        """获取工作区内的 .choir/.txt 文件列表（已排序）"""
        if not self.workspace_root or not self.workspace_root.is_dir():
            return []
        exts = {".choir", ".txt"}
        return sorted(
            f for f in self.workspace_root.iterdir()
            if f.is_file() and f.suffix.lower() in exts
        )

    def _on_workspace_motion(self, event):
        tree = self._workspace_list
        item = tree.identify_row(event.y)
        if item == self._workspace_hover:
            return
        self._on_workspace_leave()
        if item and not tree.tag_has("open", item):
            tree.item(item, tags=("hover",))
            self._workspace_hover = item

    def _on_workspace_leave(self, event=None):
        if self._workspace_hover:
            self._workspace_list.item(self._workspace_hover, tags=())
            self._workspace_hover = ""

    def _on_workspace_context_menu(self, event):
        """右键菜单：重命名、删除"""
        item = self._workspace_list.identify_row(event.y)
        if not item:
            return
        path = self.workspace_root / item
        self._workspace_list.selection_set(item)
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label=_("在 Finder 中显示") if sys.platform == "darwin" else _("在文件资源管理器中显示"), command=lambda: self._on_workspace_reveal_in_finder(path))
        menu.add_separator()
        menu.add_command(label=_("重命名"), command=lambda: self._on_workspace_rename(path))
        menu.add_command(label=_("删除"), command=lambda: self._on_workspace_delete(path))
        menu.tk_popup(event.x_root, event.y_root)

    def _on_workspace_reveal_in_finder(self, path: Path):
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", "-R", str(path)], check=True)
            elif sys.platform == "win32":
                subprocess.run(["explorer", '/select,"' + str(path.resolve()) + '"'], check=True)
            else:
                subprocess.run(["xdg-open", str(path.parent)], check=True)
        except Exception as e:
            show_error_detail(self.root, _("打开失败"), str(e), None)

    def _on_workspace_rename(self, old_path: Path):
        new_name = _ask_rename("请输入新文件名：", old_path.name, self.root)
        if not new_name or not new_name.strip():
            return
        new_name = new_name.strip()
        if not new_name.endswith(".choir") and not new_name.endswith(".txt"):
            new_name += ".choir"
        new_path = old_path.parent / new_name
        if new_path == old_path:
            return
        if new_path.exists():
            show_error_detail(self.root, "重命名失败", f"文件已存在：{new_name}")
            return
        try:
            old_path.rename(new_path)
            base = self._get_breakpoint_base_dir()
            if base:
                rename_breakpoints(base, old_path.name, new_path.name)
                rename_accompaniment(base, old_path.name, new_path.name)
            if self.current_file_path == old_path:
                self.current_file_path = new_path
                self._breakpoints = set(load_breakpoints(base, new_path.name)) if base else set()
                self.root.title(f"简谱演奏 - {new_path.name}")
            self._refresh_workspace_list()
            self.status_label.config(text=_("已重命名"))
            self.root.after(2000, lambda: self.status_label.config(text=_("就绪")))
        except Exception as e:
            import traceback
            show_error_detail(self.root, "重命名失败", str(e), traceback.format_exc())

    def _on_workspace_delete(self, path: Path):
        if not messagebox.askyesno("确认删除", f"确定要删除文件吗？\n{path.name}"):
            return
        try:
            path.unlink()
            if self.current_file_path == path:
                self.current_file_path = None
                self.text.delete(1.0, tk.END)
                self.text.edit_reset()
                self.root.title("简谱演奏 - 未命名")
            self._refresh_workspace_list()
            self.status_label.config(text=_("已删除"))
            self.root.after(2000, lambda: self.status_label.config(text=_("就绪")))
        except Exception as e:
            import traceback
            show_error_detail(self.root, "删除失败", str(e), traceback.format_exc())
    
    def _build_workspace(self, container):
        theme, px = self.theme, self.theme.px
        side = tk.Frame(container, bg=studio.NAV, width=px(210))
        side.pack(side=tk.LEFT, fill=tk.Y)
        side.pack_propagate(False)
        tk.Frame(container, bg=studio.EDGE, width=1).pack(side=tk.LEFT, fill=tk.Y)
        logo = tk.Frame(side, bg=studio.NAV, height=px(58))
        logo.pack(fill=tk.X)
        logo.pack_propagate(False)
        tk.Label(logo, text="  ASCII CHOIR", image=theme.image("logo", 29, studio.MINT),
                 compound=tk.LEFT, bg=studio.NAV, fg=studio.TEXT,
                 font=("Segoe UI", -px(17), "bold")).pack(side=tk.LEFT, padx=px(16))
        tk.Frame(side, bg=studio.EDGE, height=1).pack(fill=tk.X)
        header = tk.Frame(side, bg=studio.NAV)
        header.pack(fill=tk.X, padx=px(11), pady=(px(10), px(6)))
        ttk.Button(header, image=theme.image("plus"), style="Nav.TButton",
                   command=self._on_new, cursor="hand2").pack(side=tk.RIGHT)
        self._workspace_title = tk.Label(header, text=_("工作区"), bg=studio.NAV,
                                         fg=studio.MUTED, font=theme.strong, anchor=tk.W)
        self._workspace_title.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=px(5))
        ttk.Button(side, text="  " + _("打开工作区..."), image=theme.image("folder", 17, studio.MINT),
                   style="Nav.TButton", compound=tk.LEFT, cursor="hand2",
                   command=self._on_open_workspace).pack(side=tk.BOTTOM, fill=tk.X, padx=px(8), pady=px(8))
        if sys.platform == "win32":
            self._live_badge = ttk.Button(side, command=self._on_synthv, cursor="hand2")
            self._live_badge.pack(side=tk.BOTTOM, fill=tk.X, padx=px(10), pady=px(2))
            self._poll_live_badge()
        tk.Frame(side, bg=studio.EDGE, height=1).pack(side=tk.BOTTOM, fill=tk.X, pady=px(10))
        files = tk.Frame(side, bg=studio.NAV)
        files.pack(fill=tk.BOTH, expand=True, padx=(px(9), px(3)))
        self._workspace_list = ttk.Treeview(
            files, style="Files.Treeview", show="tree", selectmode="browse", height=1,
        )
        self._workspace_list.column("#0", width=px(160), minwidth=1)
        self._workspace_list.tag_configure("open", foreground=studio.MINT, background=studio.ACTIVE)
        self._workspace_list.tag_configure("hover", background=studio.HOVER)
        ws_scroll = studio.Scrollbar(files, orient=tk.VERTICAL, command=self._workspace_list.yview)
        self._workspace_list.configure(yscrollcommand=ws_scroll.set)
        ws_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._workspace_list.pack(fill=tk.BOTH, expand=True)
        self._workspace_list.bind("<Return>", self._on_workspace_file_select)
        self._workspace_list.bind("<Double-Button-1>", self._on_workspace_file_select)
        self._workspace_list.bind("<ButtonPress-1>", self._on_workspace_drag_start)
        self._workspace_list.bind("<Motion>", self._on_workspace_motion)
        self._workspace_list.bind("<Leave>", self._on_workspace_leave)
        self._workspace_list.bind("<Button-3>", self._on_workspace_context_menu)
        self._workspace_list.bind("<Button-2>", self._on_workspace_context_menu)  # macOS 右键
        self._drag_file: str | None = None  # 拖拽到输入框时插入 \import{文件名}
        self._workspace_hover = ""

        # 工作区：优先使用上次打开的，否则示例工作区
        _ensure_example_workspace()
        last = _load_last_workspace()
        initial_workspace = last if last else EXAMPLE_WORKSPACE
        self._set_workspace(initial_workspace)
        # 优先加载该工作区上次打开的文件，否则加载第一个
        files = self._get_workspace_files()
        if files:
            last_file = _load_last_file_in_workspace(self.workspace_root)
            target = last_file if last_file in files else files[0]
            if target.exists():
                self.current_file_path = target
                self.root.title(f"{_('简谱演奏 - ASCII Choir').split(' - ')[0]} - {target.name}")
                _save_last_file_in_workspace(self.workspace_root, target)
        
        self._highlight_current_file_in_workspace()

    def _build_live_mix(self, menubar):
        """Set the instrumental balance for both rendered and live vocals."""
        px = self.theme.px
        self._balances = {"classic": 50, "c": 100, "b": 100}
        self._balance_preset = "c"
        self._live_mix = tk.Frame(menubar, bg=studio.NAV)
        tk.Label(self._live_mix, text=_("SynthV 伴奏"), font=self.theme.small,
                 bg=studio.NAV, fg=studio.MUTED).pack(side=tk.LEFT)
        value = tk.Label(self._live_mix, width=5, font=self.theme.small, anchor=tk.E,
                         bg=studio.NAV, fg=studio.MINT)

        def change_gain(percent):
            gain = round(float(percent))
            self._balances[self._balance_preset] = gain
            value.configure(text=f"{gain}%")
            self.player.live_accompaniment_gain = gain / 100

        self._mix_slider = ttk.Scale(self._live_mix, from_=0, to=100, length=px(104),
                                     style="Mix.Horizontal.TScale", command=change_gain)
        self._mix_slider.pack(side=tk.LEFT, padx=(px(10), px(2)))
        value.pack(side=tk.LEFT)
        self._mix_slider.set(100)

    def _sync_mix_balance(self, preset):
        if hasattr(self, "_mix_slider") and preset != self._balance_preset and not self.is_playing:
            self._balance_preset = preset
            self._mix_slider.set(self._balances[preset])

    def _poll_live_badge(self):
        from src.voice import synthv_live

        if self._quitting:
            return
        linked = synthv_live.connected()
        stem = getattr(self, "_score_stem", None)
        local = stem is not None and stem.is_file()
        state = linked, stem is not None, local
        if state != getattr(self, "_live_linked", None):
            self._live_linked = state
            if linked or stem is not None:
                self._live_mix.pack(side=tk.RIGHT, padx=self.theme.px(10))
            else:
                self._live_mix.pack_forget()
            label = _("本地 WAV") if local else _("已连接") if linked else _("未连接")
            self._live_badge.configure(
                text=f"{'●' if linked or local else '○'}  SynthV  ·  {label}",
                style="Live.TButton" if linked or local else "Nav.TButton",
            )
        self.root.after(1500, self._poll_live_badge)

    def _build_toolbar(self, main):
        theme, px = self.theme, self.theme.px
        toolbar = tk.Frame(main, height=px(58), bg=studio.PANEL)
        toolbar.pack(fill=tk.X)
        self._toolbar = toolbar
        groups = []

        def group():
            frame = ttk.Frame(toolbar)
            groups.append(frame)
            return frame

        def button(parent, label, command, symbol=None, color=studio.MUTED, style="TButton", disabled=False):
            options = {}
            if symbol:
                options.update(image=theme.image(symbol, 17, color), compound=tk.LEFT)
                label = " " + label
            btn = ttk.Button(parent, text=label, width=0, style=style, command=command,
                             state=tk.DISABLED if disabled else tk.NORMAL, cursor="hand2", **options)
            btn.pack(side=tk.LEFT, padx=px(2))
            return btn

        transport = group()
        self.btn_play = button(transport, _("▶ 播放").lstrip("▶ "), self._on_play,
                               "play", studio.INK, "Play.TButton")
        self.btn_play_segment = button(transport, _("▶ A-B 区间").lstrip("▶ "), self._on_play_segment,
                                       "segment", studio.MINT)
        self.btn_stop = button(transport, _("■ 停止").lstrip("■ "), self._on_stop,
                               "stop", studio.CORAL, disabled=True)
        duration = group()
        self.btn_duration_divide = button(duration, _("时值÷2"), self._on_duration_divide_two, disabled=True)
        self.btn_duration_multiply = button(duration, _("时值×2"), self._on_duration_multiply_two, disabled=True)
        voices = group()
        self.btn_voicevox = button(voices, "VOICEVOX", self._on_voicevox_voices, "mic", studio.MINT, "Flat.TButton")
        button(voices, "Teto UTAU", self._on_teto, style="Flat.TButton")
        button(voices, "SynthV", self._on_synthv, "logo", studio.LILAC, "Flat.TButton")
        tools = group()
        button(tools, _("混音"), self._on_mixer, style="Live.TButton")
        button(tools, _("乐器面板"), self._on_instrument_panel, "piano", style="Flat.TButton")
        button(tools, _("伴奏辅助"), self._on_accompaniment_panel, "drums", style="Flat.TButton")
        self.auto_wrap_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(group(), text=_("格式化时自动换篇"),
                        variable=self.auto_wrap_var).pack(side=tk.LEFT, padx=px(4))
        self._toolbar_groups = groups

        def arrange(event):
            # Keep each action group together on narrow windows and in longer translations.
            margin, row = px(12), px(43)
            spare = event.width - 2 * margin - sum(g.winfo_reqwidth() for g in groups)
            gap = max(px(3), min(px(14), spare // max(1, len(groups)-1)))
            x, y = margin, 0
            for g in groups:
                w, h = g.winfo_reqwidth(), g.winfo_reqheight()
                if x > margin and x + w + margin > event.width:
                    x, y = margin, y + row
                g.place(x=x, y=y + (px(58) - h) // 2)
                x += w + gap
            toolbar.configure(height=px(58) + y)

        toolbar.bind("<Configure>", arrange)

    def _build_ui(self):
        theme, px = self.theme, self.theme.px
        self._zoom = 100
        self._editor_font = tkfont.Font(root=self.root, family=_mono_font()[0], size=-px(17))
        container = tk.Frame(self.root, bg=studio.NAV)
        container.pack(fill=tk.BOTH, expand=True)
        self._build_workspace(container)
        main = ttk.Frame(container)
        main.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._build_toolbar(main)

        self.progress_var = tk.DoubleVar(value=0)
        self._progress_status_var = tk.StringVar(value="")
        self._playback_elapsed = 0.0
        self._playback_total = 0.0
        self._playback_progress_poll_id: str | None = None
        self._playback_bar_pos: int | None = None  # 播放时用于小节高亮的虚拟光标位置
        self._playback_timeline: list | None = None  # 含 TTS 时长的时间轴
        self._playback_content: str = ""  # 展开导入前的谱面，保留光标位置
        self._playback_offset = 0

        tk.Frame(main, bg=studio.EDGE, height=1).pack(fill=tk.X)
        header = tk.Frame(main, bg=studio.NAV, height=px(38))
        header.pack(fill=tk.X)
        header.pack_propagate(False)
        self._current_name = tk.Label(
            header, text="  " + (self.current_file_path.name if self.current_file_path else _("未命名")),
            font=theme.strong, bg=studio.SURFACE, fg=studio.TEXT, padx=px(12),
            image=theme.image("file", 17, studio.MINT), compound=tk.LEFT, anchor=tk.W,
        )
        self._measure_editor: MeasureEditor | None = None
        self._inactive_measure_editor: MeasureEditor | None = None
        self._prepare_rows_timer = None
        self._mode_button = ttk.Button(header, text=_("小节编辑"), style="Live.TButton", width=0,
                                       cursor="hand2", command=self._toggle_measure_editor)
        self._mode_button.pack(side=tk.RIGHT, padx=px(8), pady=px(2))
        self._lyric_editor = None
        self._lyrics_button = ttk.Button(header, text=_("配词对齐"), style="Live.TButton", width=0,
                                         cursor="hand2", command=self._open_lyrics)
        self._lyrics_button.pack(side=tk.RIGHT, pady=px(2))
        self.status_bar = tk.Label(header, bg=studio.NAV, fg=studio.MUTED, font=theme.small)
        self.status_bar.pack(side=tk.RIGHT, padx=px(16))
        self._current_name.pack(side=tk.LEFT, fill=tk.Y)
        tk.Frame(self._current_name, bg=studio.MINT, height=px(2)).place(x=0, y=0, relwidth=1)

        self.status_frame = ttk.Frame(main, padding=(px(12), px(3)))
        self.status_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.status_label = ttk.Label(self.status_frame, text=_("就绪"), style="Status.TLabel")
        self.status_label.pack(side=tk.LEFT, padx=px(8))
        self._status_progress_frame: ttk.Frame | None = None
        self._split = tk.PanedWindow(main, orient=tk.VERTICAL, sashwidth=px(5), bd=0,
                                     relief=tk.FLAT, sashrelief=tk.FLAT, bg=studio.EDGE,
                                     opaqueresize=True, showhandle=False)
        self._split.pack(fill=tk.BOTH, expand=True)
        self._source_frame = editor = tk.Frame(self._split, bg=studio.SURFACE)
        self._split.add(editor, stretch="always", minsize=px(88), height=px(416))
        editor_frame = tk.Frame(editor, bg=studio.SURFACE)
        editor_frame.pack(fill=tk.BOTH, expand=True)
        self._breakpoint_gutter = tk.Canvas(
            editor_frame, width=px(20), highlightthickness=0, bg=studio.SURFACE,
            cursor="hand2",
        )
        self._breakpoint_gutter.pack(side=tk.LEFT, fill=tk.Y)
        self._breakpoint_gutter.bind("<Button-1>", self._on_breakpoint_click)
        self._breakpoint_gutter.bind("<Motion>", self._on_breakpoint_motion)
        self._breakpoint_gutter.bind("<Leave>", self._on_breakpoint_leave)
        self._bp_tooltip: tk.Toplevel | None = None
        self._bp_tooltip_after_id: str | None = None
        self._text_tooltip: tk.Toplevel | None = None
        self._text_tooltip_after_id: str | None = None
        self._text_tooltip_voice_id: int = -1
        self._breakpoints: set[int] = set()  # 当前文件的断点行号
        self._line_numbers = tk.Canvas(
            editor_frame, width=px(38), highlightthickness=0, bg=studio.SURFACE,
        )
        self._line_numbers.pack(side=tk.LEFT, fill=tk.Y)
        tk.Frame(editor_frame, bg=studio.EDGE, width=1).pack(side=tk.LEFT, fill=tk.Y)
        self.text = tk.Text(
            editor_frame, wrap=tk.NONE, font=self._editor_font, height=1, width=1,
            padx=px(16), pady=px(11), spacing1=px(2), spacing3=px(2), relief=tk.FLAT,
            bg=studio.SURFACE, fg=studio.TEXT, bd=0, highlightthickness=0,
            insertbackground=studio.MINT, insertwidth=px(2), selectbackground="#205774",
            selectforeground="#ffffff", inactiveselectbackground="#224157",
            undo=True, autoseparators=False,
        )
        hscroll = studio.Scrollbar(editor, orient=tk.HORIZONTAL, command=self.text.xview)
        vscroll = studio.Scrollbar(editor_frame, orient=tk.VERTICAL, command=self.text.yview)
        hscroll.pack(fill=tk.X)
        vscroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        def sync_gutter(start, end):
            vscroll.set(start, end)
            self._redraw_line_numbers()
            self._redraw_breakpoints()
            self._syntax_scrolled()

        self.text.configure(xscrollcommand=hscroll.set, yscrollcommand=sync_gutter)
        self.text.bind("<Motion>", self._on_text_motion)
        self.text.bind("<Leave>", self._on_text_leave)

        self._preview_frame = ttk.Frame(self._split)
        self._split.add(self._preview_frame, stretch="always", minsize=px(122), height=px(235))
        controls = ttk.Frame(self._preview_frame, padding=(px(14), px(5)))
        controls.pack(fill=tk.X)
        self._preview_heading = ttk.Label(controls, text="  " + _("带歌词简谱预览"), font=theme.strong,
                                          image=theme.image("preview", 18, studio.MINT), compound=tk.LEFT)
        self._preview_heading.pack(side=tk.LEFT)
        self._preview_count = tk.StringVar()
        self._follow_score = tk.BooleanVar(value=True)
        ttk.Label(controls, textvariable=self._preview_count, style="Small.TLabel", foreground=studio.MINT).pack(
            side=tk.LEFT, padx=px(10))
        ttk.Checkbutton(controls, text=_("跟随播放"), variable=self._follow_score,
                        command=self._resume_follow).pack(side=tk.LEFT, padx=px(4))
        self._tracks_button = ttk.Button(
            controls, text=_("音轨"), image=theme.image("eye", 16, studio.MINT), compound=tk.LEFT,
            style="Quiet.TButton", cursor="hand2", state=tk.DISABLED, width=0, command=self._open_preview_tracks,
        )
        self._tracks_button.pack(side=tk.LEFT, padx=px(4))
        self._drum_legend = None
        self._tracks_menu = TrackMenu(self._tracks_button, self._set_preview_hidden, self._toggle_preview_track,
                                      self._show_drum_legend)
        self._meter = ttk.Label(controls, style="Small.TLabel")
        for name, step in (("plus", 10), ("", 0), ("minus", -10)):
            btn = ttk.Button(controls, width=0, style="Quiet.TButton", cursor="hand2",
                             command=lambda n=step: self._change_zoom(n))
            if name:
                btn.config(image=theme.image(name, 16, studio.TEXT))
            else:
                self._zoom_button = btn
                btn.config(text="100%", width=5)
            btn.pack(side=tk.RIGHT, padx=px(2))
        self._meter.pack(side=tk.LEFT, padx=px(12))
        body = tk.Frame(self._preview_frame, bg=studio.SURFACE)
        body.pack(fill=tk.BOTH, expand=True)
        self._preview_canvas = tk.Canvas(
            body, bg=studio.SURFACE, highlightthickness=0, height=1, width=1, yscrollincrement=1,
        )
        prev_scroll_y = studio.Scrollbar(body, orient=tk.VERTICAL, command=self._preview_canvas.yview)
        prev_scroll_x = studio.Scrollbar(body, orient=tk.HORIZONTAL, command=self._preview_canvas.xview)
        self._preview = ScorePreview(
            self._preview_canvas, prev_scroll_x, prev_scroll_y, on_click=self._jump_from_preview,
            counter=self._preview_count, follow=self._follow_score, px=px, on_legend=self._show_drum_legend,
        )
        self._preview_job = None
        self._preview_request = None
        self._preview_key = None
        prev_scroll_x.pack(side=tk.BOTTOM, fill=tk.X)
        prev_scroll_y.pack(side=tk.RIGHT, fill=tk.Y)
        self._preview_canvas.pack(fill=tk.BOTH, expand=True)
        self._restore_tracks = ttk.Button(
            self._preview_canvas, text=_("音轨已全部隐藏，点击显示全部"), style="Live.TButton",
            cursor="hand2", command=lambda: self._set_preview_hidden(set()),
        )
        self._preview_timer = None
        self._preview_width = None
        self._preview_canvas.bind("<Configure>", self._preview_resized)
        modifier = "Command" if sys.platform == "darwin" else "Control"
        for key, step in (("plus", 10), ("equal", 10), ("minus", -10), ("0", 0)):
            self.root.bind(f"<{modifier}-{key}>", lambda e, n=step: self._change_zoom(n))
        for widget in (self.text, self._preview_canvas):
            widget.bind(f"<{modifier}-MouseWheel>", lambda e: self._change_zoom(10 if e.delta > 0 else -10))
            widget.bind(f"<{modifier}-Button-4>", lambda e: self._change_zoom(10))
            widget.bind(f"<{modifier}-Button-5>", lambda e: self._change_zoom(-10))

        def _preview_wheel(e):
            if getattr(e, "num", None) in (4, 5):
                steps = -1 if e.num == 4 else 1
            else:
                steps = -e.delta / (4 if sys.platform == "darwin" else 120)
            return self._preview.scroll(steps, vertical=bool(e.state & 1))
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self._preview_canvas.bind(event, _preview_wheel)
        try:
            self._preview_canvas.bind("<MouseWheelHorizontal>", lambda e: self._preview.scroll(e.delta / 120))
        except tk.TclError:
            pass  # Older Tk versions expose horizontal motion through Shift+wheel.

        # 默认加载工作区第一个文件（已由上方 _set_workspace 设置 current_file_path）
        if self.current_file_path and self.current_file_path.exists():
            self.text.insert(tk.END, self.current_file_path.read_text(encoding="utf-8"))
        else:
            fallback = EXAMPLE_WORKSPACE / "单声部.choir"
            if fallback.exists():
                self.text.insert(tk.END, fallback.read_text(encoding="utf-8"))
                self.current_file_path = fallback
            else:
                self.text.insert(tk.END, SAMPLE_SCORE)
        self.text.edit_reset()
        self.text.edit_modified(False)
        self.text.mark_set(tk.INSERT, "1.0")
        self.text.focus_set()
        def _find_handler(e):
            self._on_find()
            return "break"
        def _format_handler(e):
            self._on_format()
            return "break"
        def _replace_handler(e):
            self._on_find_replace()
            return "break"
        self.text.bind("<Control-f>", _find_handler)
        self.text.bind("<Control-h>", _replace_handler)
        self.text.bind("<Control-Shift-F>", _format_handler)
        if sys.platform == "darwin":
            self.text.bind("<Command-f>", _find_handler)
            self.text.bind("<Command-Shift-F>", _format_handler)
            # ⌘⌥F 替换（避免 ⌘H 与系统 Hide 冲突）
            self.text.bind("<Command-Mod1-f>", _replace_handler)
        def _edit_bind(seq, handler):
            def _handler(e):
                handler()
                return "break"
            self.text.bind(seq, _handler)

        _edit_bind("<Control-x>", self._on_cut)
        _edit_bind("<Control-c>", self._on_copy_selection)
        _edit_bind("<Control-v>", self._on_paste)
        _edit_bind("<Control-a>", self._on_select_all)
        _edit_bind("<Control-Shift-C>", self._on_copy_all)
        _edit_bind("<Control-z>", self._on_undo)
        _edit_bind("<Control-Shift-Z>", self._on_redo)
        if sys.platform == "darwin":
            _edit_bind("<Command-x>", self._on_cut)
            _edit_bind("<Command-c>", self._on_copy_selection)
            _edit_bind("<Command-v>", self._on_paste)
            _edit_bind("<Command-a>", self._on_select_all)
            _edit_bind("<Command-z>", self._on_undo)
            _edit_bind("<Command-Shift-Z>", self._on_redo)
        self.root.after(100, self._do_highlights)
        self._preview_timer = self.root.after(150, self._update_preview)
        self.root.after(200, self._update_duration_buttons_state)
        self.text.bind("<KeyPress>", self._on_key_press, add="+")
        self.text.bind("<KeyRelease>", self._on_key_release)
        self.text.bind("<Up>", self._on_autocomplete_nav, add="+")
        self.text.bind("<Down>", self._on_autocomplete_nav, add="+")
        self.text.bind("<Return>", self._on_autocomplete_return, add="+")
        self.text.bind("<Escape>", self._on_autocomplete_escape, add="+")
        self.text.bind("<ButtonRelease-1>", self._on_text_button_release)
        self.text.bind("<Button-1>", self._on_text_button_press, add="+")
        self.root.bind_all("<KeyPress>", self._on_command_key_press, add="+")
        self.root.bind_all("<KeyRelease>", self._on_command_key_release, add="+")
        self.text.bind("<Button-3>", self._on_text_context_menu)
        self.text.bind("<Button-2>", self._on_text_context_menu)  # macOS 右键
        # 拖拽从 Listbox 到 Text 时，释放事件会发给 Listbox（鼠标被捕获），故用全局监听
        self.root.bind_all("<ButtonRelease-1>", self._on_global_drop_check)

        # 可折叠的错误/警告面板
        self._diag_expanded = False
        self._diag_frame = ttk.Frame(main)
        self._diag_frame.pack(side=tk.BOTTOM, fill=tk.X, before=self._split)
        self._diag_toggle_btn = ttk.Button(
            self.status_frame, style="Quiet.TButton", cursor="hand2",
            text=_("▶ 错误与警告 (0)"), command=self._toggle_diagnostics,
        )
        self._diag_toggle_btn.pack(side=tk.RIGHT)
        self._diag_content_frame = ttk.Frame(self._diag_frame)
        # 初始折叠，不 pack content
        self._diag_list = tk.Listbox(
            self._diag_content_frame,
            height=4,
            font=theme.small, bg=studio.NAV, fg=studio.GOLD, bd=0, highlightthickness=0,
            selectbackground=studio.ACTIVE, selectforeground=studio.TEXT,
            selectmode=tk.SINGLE,
        )
        self._diag_list.bind("<Button-1>", self._on_diag_select)
        diag_scroll = ttk.Scrollbar(self._diag_content_frame, orient=tk.VERTICAL, command=self._diag_list.yview)
        self._diag_list.configure(yscrollcommand=diag_scroll.set)
        self._diag_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        diag_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        for i, color in enumerate(BRACKET_COLORS_DARK):
            self.text.tag_configure(f"bracket{i}", background=color)
        for tag, color in (
            ("bar_line", "#6789a7"), ("command", studio.LILAC), ("lyrics", studio.MINT),
            ("voice", studio.GOLD), ("part", "#74baff"), ("comment", "#829ab4"),
        ):
            self.text.tag_configure(tag, foreground=color)
        self.text.tag_configure("bar_current", background="#174d57")
        self.text.tag_configure("bar_simultaneous", background="#1b3445")
        self.text.tag_configure("bar_clickable", underline=True, underlinefg=studio.MINT)
        self.text.tag_configure("diag_error", background="#622b43")
        self.text.tag_configure("diag_warning", background="#534123")
        self._bar_check_enabled = True  # \no_bar_check 时可关闭
        self._highlight_timer = None
        self._syntax_window = None
        self._syntax_timer = None
        self._diag_source = None
        self._last_book = None
        self._diag_timer = None  # 诊断单独防抖，避免 validate() 在每次高亮时执行
        self._diagnosing = False
        self._auto_save_timer = None
        self._autocomplete_popup: ChordAutocompletePopup | None = None
        self._autocomplete_timer = None
        self._command_held = False
        self._bar_mouse_pos: tuple[int, int] | None = None

        self._update_diagnostics()
    
    def _change_zoom(self, step):
        zoom = max(70, min(220, self._zoom + step)) if step else 100
        if zoom != self._zoom:
            self._zoom = zoom
            self._editor_font.configure(size=-self.theme.px(17 * zoom / 100))
            self._zoom_button.configure(text=f"{zoom}%")
            self._redraw_line_numbers()
            self._redraw_breakpoints()
            self._schedule_preview()
        return "break"

    def _preview_resized(self, event):
        if event.width > 1 and event.width != self._preview_width:
            self._preview_width = event.width
            px = self.theme.px
            # Leave space for a four-digit bar counter and zoom at high DPI.
            self._preview_heading.config(text="  " + _("带歌词简谱预览") if event.width >= px(820) else "")
            if event.width < px(665):
                self._meter.pack_forget()
            elif not self._meter.winfo_manager():
                self._meter.pack(side=tk.LEFT, padx=px(12))
            self._preview.paint()

    def _load_sample(self, text: str):
        if not self._finish_measure_edit(close=True):
            return
        self.text.delete(1.0, tk.END)
        self.text.insert(tk.END, text)
        self.text.edit_reset()
    
    def _on_align(self, event=None, force_auto_wrap: bool = False):
        """⌘⇧F/Ctrl+Shift+F: 对齐小节号；勾选时行超宽则自动换新篇章。force_auto_wrap=True 时强制换行（用于导入生成）"""
        if not self._finish_measure_edit(close=True):
            return
        content = self.text.get(1.0, tk.END)
        lines = content.split("\n")
        # 按双换行分篇章，保留篇章间的非 & 行（如 \tonality{D}、空行等）
        # & 或 | 开头的行视为声部内容（| 开头为单声部小节行）
        header_lines: list[str] = []
        sections: list[tuple[list[tuple[int, str]], list[str]]] = []
        current: list[tuple[int, str]] = []
        trailing: list[str] = []
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("&") or stripped.startswith("|"):
                if current and trailing:
                    sections.append((current, trailing))
                    current = []
                    trailing = []
                elif not current:
                    trailing = []
                current.append((i, line))
            else:
                if current:
                    trailing.append(line)
                else:
                    header_lines.append(line)
        if current:
            sections.append((current, trailing))
        
        if not sections:
            return "break"
        
        # 估算每行可显示字符数（等宽）。上限 100 确保勾选自动换行时能触发
        try:
            cw = self.text.winfo_width() or 600
            f = tkfont.Font(self.text, self.text.cget("font"))
            char_w = max(f.measure("0"), 1)
            max_chars = max(60, min(100, int(cw / char_w) - 4))
        except Exception:
            max_chars = 80
        
        def simple_split(s: str) -> tuple[str, list[str], str]:
            """拆分行：返回 (prefix, bars, suffix)。支持 [xxx](|bar1|bar2|) 记号内的小节"""
            parts = []
            cur = []
            i = 0
            n = len(s)
            in_notation_scope = False
            notation_paren_depth = 0
            depth = 0

            while i < n:
                c = s[i]
                # 检测 ]( 进入记号作用域；嵌套 ]( 如 [gliss](.1 1) [gliss](1 .1) 需累加深度
                # ] 会关闭前面的 [，需先 decrement depth，否则后续 | 无法正确拆分
                if c == "]" and i + 1 < n and s[i + 1] == "(":
                    depth -= 1  # ] 关闭 [gliss] 等
                    cur.append(c)
                    i += 1
                    if in_notation_scope:
                        notation_paren_depth += 1
                    else:
                        in_notation_scope = True
                        notation_paren_depth = 1
                    cur.append("(")
                    i += 1
                    continue
                if in_notation_scope:
                    if c == "(":
                        notation_paren_depth += 1
                        cur.append(c)
                    elif c == ")":
                        notation_paren_depth -= 1
                        if notation_paren_depth == 0:
                            in_notation_scope = False
                        cur.append(c)
                    elif c == "|":
                        if cur and cur[-1] == ":":
                            cur.append(c)
                        elif i + 1 < n and s[i + 1] == ":":
                            parts.append("".join(cur))
                            cur = [c]
                        else:
                            parts.append("".join(cur))
                            cur = []
                    else:
                        cur.append(c)
                    i += 1
                    continue
                # 非记号作用域：仅 depth==0 时拆分 |
                if c == "[":
                    depth += 1
                    cur.append(c)
                elif c == "]":
                    depth -= 1
                    cur.append(c)
                elif c == "(":
                    depth += 1
                    cur.append(c)
                elif c == ")":
                    depth -= 1
                    cur.append(c)
                elif c == "|" and depth == 0:
                    # 不拆分重复记号：:| 的 | 属于前一 bar；|: 的 | 属于下一 bar
                    if cur and cur[-1] == ":":
                        cur.append(c)  # :| 保持在一起
                    elif i + 1 < n and s[i + 1] == ":":
                        parts.append("".join(cur))
                        cur = [c]  # |: 的 | 归入下一 bar
                    else:
                        parts.append("".join(cur))
                        cur = []
                else:
                    cur.append(c)
                i += 1

            if cur:
                parts.append("".join(cur))
            prefix = parts[0].rstrip() if parts else ""
            suffix = ""
            if len(parts) >= 2 and "](|" in s:
                if parts[-1].strip() == ")":
                    suffix = ")"
                    # 过滤空部分，避免 bar5||||...|) 被解析为多个空小节导致每次格式化多出 |
                    bars = [p.strip() for p in parts[1:-1] if p.strip()]
                elif parts[-1].rstrip().endswith(")"):
                    suffix = ")"
                    last_bar = parts[-1].rstrip()[:-1].rstrip()
                    if last_bar.endswith("|") and not last_bar.endswith(":|"):
                        last_bar = last_bar.rstrip("|").rstrip()
                    bars = [p.strip() for p in parts[1:-1]] + [last_bar]
                else:
                    bars = [p.strip() for p in parts[1:] if p.strip()]
            else:
                bars = [p.strip() for p in parts[1:] if p.strip()]
            # 记号作用域 ](| 以 ) 结束时，末尾的 |空白| 会多拆出一小节，需移除
            if "](|" in s and bars:
                while len(bars) > 1 and bars[-1].strip() == "":
                    bars.pop()
            for i in range(len(bars) - 1, -1, -1):
                b = bars[i].rstrip()
                if b and b.endswith("|"):
                    if b.endswith(":|"):
                        continue
                    bars[i] = b.rstrip("|").rstrip()
                    break
            return prefix, bars, suffix
        
        def align_section(part_lines: list[tuple[int, str]]) -> list[str]:
            all_data = []
            for _, line in part_lines:
                prefix, bars, suffix = simple_split(line)
                # 移除末尾空小节，避免格式化时 padding 产生 |空| 导致下次解析多出一小节
                while bars and bars[-1].strip() == "":
                    bars.pop()
                all_data.append((prefix, bars, suffix))
            max_bars = max(len(bars) for _, bars, _ in all_data)
            if max_bars == 0:
                return [L for _, L in part_lines]
            for item in all_data:
                prefix, bars, _ = item
                while len(bars) < max_bars:
                    bars.append("")
            col_widths = [max(max(len(bars[j]) for _, bars, _ in all_data), 1) for j in range(max_bars)]
            # 前缀（含 [8va] 等记号）需对齐，使小节号 | 起始列一致
            max_prefix_len = 0
            for prefix, bars, suffix in all_data:
                sep = " |" if prefix.rstrip().endswith("&") else "|"
                max_prefix_len = max(max_prefix_len, len(prefix.rstrip()) + len(sep))
            result = []
            single_voice = len(part_lines) == 1
            for (_, line), (prefix, bars, suffix) in zip(part_lines, all_data):
                if not bars and max_bars > 0:
                    result.append(line)
                    continue
                if single_voice:
                    padded = [b.rstrip() for b in bars]
                    sep = " |" if prefix.rstrip().endswith("&") else "|"
                    before_bars = (prefix.rstrip() + sep).ljust(max_prefix_len)
                    out = before_bars + "|".join(padded) + suffix
                    result.append(out.rstrip())
                else:
                    padded = [b.ljust(col_widths[j]) for j, b in enumerate(bars)]
                    sep = " |" if prefix.rstrip().endswith("&") else "|"
                    before_bars = (prefix.rstrip() + sep).ljust(max_prefix_len)
                    result.append(before_bars + "|".join(padded) + suffix)
            return result
        
        new_sections: list[tuple[list[str], list[str]]] = []
        sections_to_process: list[tuple[list[tuple[int, str]], list[str]]] = list(sections)
        while sections_to_process:
            section, sep_lines = sections_to_process.pop(0)
            part_lines = section
            if force_auto_wrap or self.auto_wrap_var.get():
                any_long = any(len(L) > max_chars for _, L in part_lines)
                if any_long:
                    all_data = [simple_split(L) for _, L in part_lines]
                    n_bars = max(len(bars) for _, bars, _ in all_data)
                    split_at = 1
                    for k in range(1, n_bars + 1):
                        ok = True
                        for prefix, bars, suffix in all_data:
                            seg = bars[:k]
                            sep = " |" if prefix.rstrip().endswith("&") else "|"
                            test_len = len(prefix.rstrip()) + len(sep) + sum(len(b) + 1 for b in seg) - (1 if seg else 0)
                            if test_len > max_chars:
                                ok = False
                                break
                        if ok:
                            split_at = k
                        else:
                            break
                    head_section = []
                    tail_section = []
                    for (prefix, bars, suffix) in all_data:
                        h = bars[:split_at] if len(bars) >= split_at else bars
                        t = bars[split_at:] if len(bars) > split_at else []
                        sep = " |" if prefix.rstrip().endswith("&") else "|"
                        if h:
                            head_section.append(prefix.rstrip() + sep + "|".join(h) + suffix)
                        if t:
                            tail_section.append(prefix.rstrip() + sep + "|".join(t) + suffix)
                    if head_section:
                        new_sections.append((align_section([(0, s) for s in head_section]), []))
                    if tail_section:
                        tail_part_lines = [(0, s) for s in tail_section]
                        if any(len(s) > max_chars for _, s in tail_part_lines):
                            sections_to_process.insert(0, (tail_part_lines, sep_lines))
                        else:
                            new_sections.append((align_section(tail_part_lines), sep_lines))
                    continue
            aligned = align_section(part_lines)
            new_sections.append((aligned, sep_lines))
        
        # 重建内容：每篇章内对齐，篇章间插入保留行（如 \tonality），双换行分隔
        def _normalize_sep(sep: list[str]) -> list[str]:
            """合并连续空行，避免每次格式化空行增多"""
            out: list[str] = []
            prev_blank = False
            for s in sep:
                is_blank = not s.strip()
                if is_blank:
                    if not prev_blank:
                        out.append(s)
                    prev_blank = True
                else:
                    out.append(s)
                    prev_blank = False
            while out and not out[-1].strip():
                out.pop()
            return out

        output_blocks = []
        for aligned, sep in new_sections:
            block = "\n".join(aligned)
            norm = _normalize_sep(sep)
            if norm:
                block += "\n" + "\n".join(norm)
            output_blocks.append(block)
        new_content = "\n\n".join(output_blocks)
        if header_lines:
            new_content = "\n".join(header_lines).rstrip() + "\n\n" + new_content
        self.text.delete(1.0, tk.END)
        self.text.insert(tk.END, new_content)
        self._undo_separator()
        self._clamp_breakpoints_to_line_count(len(new_content.splitlines()))
        return "break"
    
    def _syntax_bounds(self):
        """Extra lines keep short scrolls entirely within the colored region."""
        last = int(self.text.index("end-1c").split(".")[0])
        if last <= 64:
            return 1, last
        top = int(self.text.index("@0,0").split(".")[0])
        bottom = int(self.text.index(f"@0,{self.text.winfo_height()}").split(".")[0])
        return max(1, top - 10), min(last, bottom + 10)

    def _syntax_scrolled(self):
        if not hasattr(self, "_syntax_timer") or self._syntax_timer is not None:
            return
        first, last = self._syntax_bounds()
        if self._syntax_window:
            a, b = self._syntax_window
            if a <= first + 6 and last - 6 <= b:
                return

        def repaint():
            self._syntax_timer = None
            self._highlight_brackets()
            self._highlight_notation()
            self.text.tag_raise("sel")

        self._syntax_timer = self.text.after_idle(repaint)

    def _highlight_brackets(self):
        """A capture can span lines. Track its nesting, only color the visible slice."""
        first, last = self._syntax_bounds()
        start, end = f"{first}.0", f"{last}.end"
        for n in range(len(BRACKET_COLORS_DARK)):
            self.text.tag_remove(f"bracket{n}", start, end)
        content = self.text.get("1.0", "end-1c")
        lo = len(self.text.get("1.0", start))
        hi = lo + len(self.text.get(start, end))
        stack, depth = [], 0
        for match in re.finditer(r"\[[^][\n]*\]\s*\(|[()]", content):
            if match.start() >= hi and not depth:
                break
            if match[0].startswith("["):
                stack.append((match.start(), depth))
                depth += 1
            elif match[0] == "(":
                stack.append(None)
            elif stack:
                capture = stack.pop()
                if capture is None:
                    continue
                depth -= 1
                a, level = capture
                a, b = max(a, lo) - lo, min(hi, match.end()) - lo
                if a < b:
                    tag = f"bracket{min(level, len(BRACKET_COLORS_DARK) - 1)}"
                    self.text.tag_add(tag, f"{start}+{a}c", f"{start}+{b}c")

    def _redraw_line_numbers(self):
        """重绘左侧行号"""
        try:
            self._line_numbers.delete("all")
            cursor = self.text.index(tk.INSERT).split(".")[0]
            digits = len(self.text.index("end-1c").split(".")[0])
            pad = self.theme.px(9)
            x = max(self.theme.px(28), self._editor_font.measure("0" * digits) + pad)
            if int(self._line_numbers["width"]) != x + pad:
                self._line_numbers.configure(width=x + pad)
            i = self.text.index("@0,0")
            while True:
                dline = self.text.dlineinfo(i)
                if dline is None:
                    break
                y = dline[1] + dline[4] - self._editor_font.metrics("ascent")
                linenum = i.split(".")[0]
                self._line_numbers.create_text(
                    x, y, anchor="ne", text=linenum, font=self._editor_font,
                    fill=studio.MINT if linenum == cursor else "#768da7",
                )
                i = self.text.index(f"{i}+1line")
        except (tk.TclError, AttributeError):
            pass

    def _get_breakpoint_base_dir(self) -> Path | None:
        """返回断点存储的目录（工作区根或文件所在目录）"""
        if self.workspace_root and self.workspace_root.is_dir():
            return self.workspace_root
        if self.current_file_path:
            return self.current_file_path.parent
        return None

    def _clamp_breakpoints_to_line_count(self, line_count: int) -> None:
        """移除超出文件行数的断点，避免断点行被删后无法添加 B 点"""
        if line_count <= 0:
            return
        invalid = {ln for ln in self._breakpoints if ln > line_count or ln < 1}
        if invalid:
            self._breakpoints -= invalid
            self._save_breakpoints()
            self._redraw_breakpoints()

    def _breakpoint_line_at_y(self, y: float) -> int | None:
        """返回 y 坐标对应的行号，若不在任一行则返回 None"""
        try:
            i = self.text.index("@0,0")
            while True:
                dline = self.text.dlineinfo(i)
                if dline is None:
                    return None
                _, dy, _, h = dline[:4]
                if dy <= y < dy + h:
                    return int(str(i).split(".")[0])
                i = self.text.index(f"{i}+1line")
        except (tk.TclError, ValueError):
            return None

    def _on_breakpoint_click(self, event) -> None:
        """断点 gutter 点击：切换该行断点，最多 2 个（A、B 区间）"""
        line_no = self._breakpoint_line_at_y(event.y)
        if line_no is None:
            return
        if line_no in self._breakpoints:
            self._breakpoints.discard(line_no)
        else:
            if len(self._breakpoints) >= 2:
                # 移除第一个（A），新行成为 A
                first = min(self._breakpoints)
                self._breakpoints.discard(first)
            self._breakpoints.add(line_no)
        self._save_breakpoints()
        self._redraw_breakpoints()

    def _on_breakpoint_motion(self, event) -> None:
        """断点 gutter 悬浮：状态栏 + 淡色悬浮提示（防抖 400ms）"""
        if self._bp_tooltip_after_id:
            self.root.after_cancel(self._bp_tooltip_after_id)
            self._bp_tooltip_after_id = None
        line_no = self._breakpoint_line_at_y(event.y)
        if line_no is None or line_no not in self._breakpoints:
            self._hide_bp_tooltip()
            self.status_label.config(text=_("点击行左侧设置 A、B 断点（最多 2 个）"))
            return
        bp_list = sorted(self._breakpoints)
        idx = bp_list.index(line_no)
        label = "A" if idx == 0 else "B"
        text = _("{label} 断点（第 {line} 行）").format(label=label, line=line_no)
        self.status_label.config(text=text)
        ev_x, ev_y = event.x, event.y

        def _show():
            self._bp_tooltip_after_id = None
            self._show_bp_tooltip(ev_x, ev_y, text)

        self._bp_tooltip_after_id = self.root.after(400, _show)

    def _show_bp_tooltip(self, x: int, y: int, text: str) -> None:
        """显示淡色悬浮断点提示"""
        if self._bp_tooltip is None:
            self._bp_tooltip = tk.Toplevel(self.root)
            self._bp_tooltip.withdraw()
            self._bp_tooltip.overrideredirect(True)
            self._bp_tooltip.attributes("-topmost", True)
            self._bp_tooltip_lbl = tk.Label(
                self._bp_tooltip,
                text="",
                bg=studio.HOVER,
                fg=studio.TEXT,
                font=("", 10),
                padx=8,
                pady=4,
                relief=tk.SOLID,
                borderwidth=1,
            )
            self._bp_tooltip_lbl.pack()
        self._bp_tooltip_lbl.config(text=text)
        self._bp_tooltip.deiconify()
        try:
            rx = self._breakpoint_gutter.winfo_rootx() + x + 6
            ry = self._breakpoint_gutter.winfo_rooty() + y + 2
            self._bp_tooltip.geometry(f"+{rx}+{ry}")
        except tk.TclError:
            pass

    def _hide_bp_tooltip(self) -> None:
        """隐藏断点悬浮提示"""
        if self._bp_tooltip_after_id:
            try:
                self.root.after_cancel(self._bp_tooltip_after_id)
            except tk.TclError:
                pass
            self._bp_tooltip_after_id = None
        if self._bp_tooltip is not None:
            try:
                self._bp_tooltip.withdraw()
            except tk.TclError:
                pass

    def _on_breakpoint_leave(self, event) -> None:
        """离开断点 gutter 时恢复状态栏并隐藏悬浮提示"""
        self._hide_bp_tooltip()
        if not self.is_playing:
            self.status_label.config(text=_("就绪"))
        self._update_status_bar()

    def _parse_hover_token(self, content: str, char_pos: int) -> tuple[str, int] | None:
        """解析 char_pos 处的 token，返回 (提示文本, voice_id 或 -1)。"""
        lines = content.split("\n")
        offset = 0
        for line in lines:
            line_len = len(line) + 1
            if offset <= char_pos < offset + len(line):
                col = char_pos - offset
                # \bpm{120} \tonality{0} \beat{4/4} \no_bar_check
                for m in re.finditer(r"\\(bpm|tonality|beat|no_bar_check)\s*(\{[^}]*\})?", line, re.I):
                    if m.start() <= col <= m.end():
                        key = m.group(1).lower()
                        if key == "bpm" and m.group(2):
                            val = m.group(2)[1:-1]
                            return (_("BPM: {val}").format(val=val), -1)
                        if key == "tonality" and m.group(2):
                            val = m.group(2)[1:-1]
                            return (_("调性: {val}").format(val=val), -1)
                        if key == "beat" and m.group(2):
                            val = m.group(2)[1:-1]
                            return (_("拍号: {val}").format(val=val), -1)
                        if key == "no_bar_check":
                            return (_("禁用小节时值检查"), -1)
                        return (f"\\{key}", -1)
                # \lyrics{...}{part}{voice_id}{melody} 或 \tts{...}{lang}{voice_id}
                for m in re.finditer(r"\\lyrics\s*\{[^{}]*\}\s*\{[^{}]*\}\s*\{([^{}]+)\}", line, re.I):
                    if m.start(1) <= col <= m.end(1):
                        vid = m.group(1).strip()
                        if vid.lower() == "teto":
                            return (_("重音 Teto · 日语歌声（音色 → 重音 Teto）"), -1)
                        if vid.lower() == "sv:teto":
                            return (_("Synthesizer V · 重音 Teto（需单独安装声库）"), -1)
                        if vid.lower() == "sv:gumi":
                            return (_("Synthesizer V · GUMI（需单独安装声库）"), -1)
                        if vid.isdigit():
                            return (_("歌词音色 ID: {vid}").format(vid=vid), int(vid))
                for m in re.finditer(r"\\tts\s*\{[^{}]*\}\s*\{[^{}]*\}\s*\{([^{}]+)\}", line, re.I):
                    if m.start(1) <= col <= m.end(1):
                        vid = m.group(1).strip()
                        if vid.isdigit():
                            return (_("TTS 音色 ID: {vid}").format(vid=vid), int(vid))
                break
            offset += line_len
        return None

    def _on_text_motion_tooltip(self, event) -> None:
        """正文悬浮：\\bpm、\\tonality、\\beat、voice_id 等提示（防抖 500ms）"""
        if self._text_tooltip_after_id:
            self.root.after_cancel(self._text_tooltip_after_id)
            self._text_tooltip_after_id = None
        try:
            idx = self.text.index(f"@{event.x},{event.y}")
        except tk.TclError:
            self._hide_text_tooltip()
            return
        line = self.text.get(f"{idx} linestart", f"{idx} lineend")
        parsed = self._parse_hover_token(line, len(self.text.get(f"{idx} linestart", idx)))
        if parsed is None:
            self._hide_text_tooltip()
            return
        text, voice_id = parsed

        def _show():
            self._text_tooltip_after_id = None
            self._show_text_tooltip(event, text, voice_id)

        self._text_tooltip_after_id = self.root.after(500, _show)

    def _show_text_tooltip(self, event, text: str, voice_id: int) -> None:
        """显示正文悬浮提示，voice_id>=0 时异步加载头像"""
        self._text_tooltip_voice_id = voice_id
        if self._text_tooltip is None:
            self._text_tooltip = tk.Toplevel(self.root)
            self._text_tooltip.withdraw()
            self._text_tooltip.overrideredirect(True)
            self._text_tooltip.attributes("-topmost", True)
            self._text_tooltip_frame = tk.Frame(
                self._text_tooltip,
                bg=studio.HOVER,
                relief=tk.SOLID,
                borderwidth=1,
            )
            self._text_tooltip_frame.pack()
            self._text_tooltip_lbl = tk.Label(
                self._text_tooltip_frame,
                text="",
                bg=studio.HOVER,
                fg=studio.TEXT,
                font=("", 10),
                padx=8,
                pady=4,
            )
            self._text_tooltip_lbl.pack()
            self._text_tooltip_img = tk.Label(self._text_tooltip_frame, image="", bg=studio.HOVER)
        self._text_tooltip_img.pack_forget()
        self._text_tooltip_lbl.config(text=text)
        self._text_tooltip_lbl.pack()
        try:
            rx = self.text.winfo_rootx() + event.x + 6
            ry = self.text.winfo_rooty() + event.y + 8
            self._text_tooltip.deiconify()
            self._text_tooltip.geometry(f"+{rx}+{ry}")
        except tk.TclError:
            return
        if voice_id >= 0:
            self._load_voice_avatar_async(voice_id, voice_id)

    def _load_voice_avatar_async(self, style_id: int, request_id: int) -> None:
        """后台加载 VOICEVOX 音色头像并更新 tooltip"""
        cache = getattr(self, "_voice_avatar_cache", None)
        if cache is None:
            self._voice_avatar_cache = {}
            cache = self._voice_avatar_cache
        if style_id in cache:
            self._update_tooltip_avatar(cache[style_id], style_id)
            return

        def _fetch():
            try:
                from src.voice.voicevox_client import fetch_speakers, fetch_singers, fetch_speaker_info, resolve_speakers_style_id
                base = VOICEVOX_BASE
                singers = fetch_singers(base)
                uuid_val = None
                for s in singers:
                    for st in s.get("styles", []):
                        if st.get("id") == style_id:
                            uuid_val = s.get("speaker_uuid") or s.get("uuid")
                            break
                    if uuid_val:
                        break
                if not uuid_val:
                    speakers = fetch_speakers(base)
                    for sp in speakers:
                        for st in sp.get("styles", []):
                            if st.get("id") == style_id:
                                uuid_val = sp.get("speaker_uuid") or sp.get("uuid")
                                break
                        if uuid_val:
                            break
                if not uuid_val:
                    return
                from src.voice.voicevox_client import resolve_speakers_style_id
                match_id = resolve_speakers_style_id(style_id, base) or style_id
                for fmt in ("url", "base64"):
                    try:
                        info = fetch_speaker_info(str(uuid_val), base, resource_format=fmt)
                        portrait = None
                        for si in info.get("style_infos") or []:
                            if si.get("id") in (style_id, match_id) and si.get("portrait"):
                                portrait = si["portrait"]
                                break
                        if not portrait:
                            portrait = info.get("portrait") or ""
                        if not portrait and info.get("style_infos"):
                            portrait = info["style_infos"][0].get("portrait", "")
                        if portrait:
                            is_url = fmt == "url" and (portrait.startswith("http://") or portrait.startswith("https://"))
                            from src.voice.voicevox_voice_dialog import _load_portrait_image
                            img = _load_portrait_image(portrait, is_url, (64, 64))
                            if img:
                                rid = request_id
                                self.root.after(0, lambda i=img, r=rid: self._update_tooltip_avatar(i, r))
                                self._voice_avatar_cache[style_id] = img
                            break
                    except Exception:
                        continue
            except Exception:
                pass

        threading.Thread(target=_fetch, daemon=True).start()

    def _update_tooltip_avatar(self, photo: tk.PhotoImage, request_id: int) -> None:
        """更新正文 tooltip 显示头像，仅当 request_id 与当前 tooltip 的 voice_id 一致时更新"""
        if self._text_tooltip is None or not self._text_tooltip.winfo_viewable():
            return
        if getattr(self, "_text_tooltip_voice_id", -1) != request_id:
            return
        try:
            self._text_tooltip_img.config(image=photo)
            self._text_tooltip_img.image = photo
            self._text_tooltip_img.pack(pady=(0, 4))
        except tk.TclError:
            pass

    def _hide_text_tooltip(self) -> None:
        """隐藏正文悬浮提示"""
        self._text_tooltip_voice_id = -1
        if self._text_tooltip_after_id:
            try:
                self.root.after_cancel(self._text_tooltip_after_id)
            except tk.TclError:
                pass
            self._text_tooltip_after_id = None
        if self._text_tooltip is not None:
            try:
                self._text_tooltip.withdraw()
            except tk.TclError:
                pass

    def _on_text_leave(self, event) -> None:
        """离开正文时隐藏悬浮提示"""
        self._hide_text_tooltip()

    def _save_breakpoints(self) -> None:
        """将当前断点写入隐藏文件"""
        base = self._get_breakpoint_base_dir()
        if not base or not self.current_file_path:
            return
        save_breakpoints(base, self.current_file_path.name, list(self._breakpoints))

    def _redraw_breakpoints(self) -> None:
        """重绘断点 gutter，A 用红、B 用蓝区分"""
        try:
            self._breakpoint_gutter.delete("all")
            bp_list = sorted(self._breakpoints)
            color_a, color_b = studio.CORAL, "#72baff"
            radius = self.theme.px(5)
            i = self.text.index("@0,0")
            while True:
                dline = self.text.dlineinfo(i)
                if dline is None:
                    break
                y = dline[1]
                line_no = int(str(i).split(".")[0])
                if line_no in self._breakpoints:
                    idx = bp_list.index(line_no)
                    color = color_a if idx == 0 else color_b
                    cx = self._breakpoint_gutter.winfo_width() // 2
                    cy = y + dline[3] // 2
                    self._breakpoint_gutter.create_oval(cx - radius, cy - radius, cx + radius, cy + radius,
                                                        fill=color, outline=color)
                i = self.text.index(f"{i}+1line")
        except (tk.TclError, AttributeError):
            pass

    def _toggle_diagnostics(self):
        """折叠/展开错误与警告面板"""
        self._diag_expanded = not self._diag_expanded
        if self._diag_expanded:
            self._diag_content_frame.pack(fill=tk.BOTH, expand=False)
        else:
            self._diag_content_frame.pack_forget()
        self._update_diag_header()

    def _update_diag_header(self):
        count = self._diag_list.size()
        arrow = "▼" if self._diag_expanded else "▶"
        self._diag_toggle_btn.config(text=f"{arrow} {_('错误与警告')} ({count})")

    def _on_global_drop_check(self, event=None):
        """全局 ButtonRelease：从工作区拖到输入框时，释放事件会发给 Listbox，需在此处理"""
        if not getattr(self, "_drag_file", None):
            return
        try:
            rx, ry = self.root.winfo_pointerxy()
            w = self.root.winfo_containing(rx, ry)
            over_text = w == self.text or self._is_descendant(w, self.text)
            if not over_text:
                self._drag_file = None  # 释放在非输入框处，清除，避免双击打开后点文本框误插入
                return
            tx, ty = self.text.winfo_rootx(), self.text.winfo_rooty()
            rel_x, rel_y = rx - tx, ry - ty
            idx = self.text.index(f"@{rel_x},{rel_y}")
            self.text.insert(idx, f"\\import{{{self._drag_file}}}")
            self._drag_file = None
            self._schedule_auto_save()
            self.root.after(50, self._do_highlights)
            self.root.after(50, self._update_status_bar)
            self._schedule_preview()
        except (tk.TclError, AttributeError):
            pass

    def _is_descendant(self, w: tk.Widget, ancestor: tk.Widget) -> bool:
        """判断 w 是否为 ancestor 的后代"""
        while w:
            if w == ancestor:
                return True
            try:
                w = w.master
            except AttributeError:
                break
        return False

    _COMMAND_KEYS = frozenset({"Meta_L", "Meta_R", "Super_L", "Super_R", "Command", "Control_L", "Control_R"})

    def _on_command_key_press(self, event=None):
        if event and getattr(event, "keysym", None) in self._COMMAND_KEYS:
            self._command_held = True
            # 按下 Command 时若鼠标已在文本框内，立即获取坐标（否则需等 Motion 才更新）
            try:
                x = self.text.winfo_pointerx() - self.text.winfo_rootx()
                y = self.text.winfo_pointery() - self.text.winfo_rooty()
                if 0 <= x < self.text.winfo_width() and 0 <= y < self.text.winfo_height():
                    self._bar_mouse_pos = (x, y)
                else:
                    self._bar_mouse_pos = None
            except tk.TclError:
                self._bar_mouse_pos = None
            self._highlight_bars()

    def _on_command_key_release(self, event=None):
        if event and getattr(event, "keysym", None) in self._COMMAND_KEYS:
            self._command_held = False
            self._bar_mouse_pos = None
            self.text.config(cursor="xterm")
            self.text.tag_remove("bar_clickable", "1.0", tk.END)

    def _on_text_leave(self, event=None):
        if self._command_held:
            self._command_held = False
        self._bar_mouse_pos = None
        self.text.config(cursor="xterm")
        self.text.tag_remove("bar_clickable", "1.0", tk.END)

    def _on_text_motion(self, event=None):
        # Command/Ctrl：macOS 可能用 Mod4(0x80000)、Mod2(0x10)、Mod3(0x10000)；Windows/Linux 用 Control(0x4)
        # 注意：macOS 上 Motion 事件有时不包含 modifier，故仅用 event.state 设 True，不据此设 False
        cmd_in_event = (
            event
            and (
                (event.state & 0x4)
                | (event.state & 0x10)
                | (event.state & 0x10000)
                | (event.state & 0x80000)
            )
        ) if event else 0
        if cmd_in_event:
            self._command_held = True
        # 无论 event 是否带 modifier，只要 _command_held 为 True 就更新鼠标位置（解决「先按 Command 再移入」无下划线）
        if self._command_held and event:
            self._bar_mouse_pos = (event.x, event.y)
            self.text.config(cursor="hand2")
            self._schedule_cursor_highlight()
        elif self._bar_mouse_pos is not None:
            self._bar_mouse_pos = None
            self.text.config(cursor="xterm")
            self.text.tag_remove("bar_clickable", "1.0", tk.END)
        # 非 Command 时执行 tooltip 逻辑
        if not self._command_held and event:
            self._on_text_motion_tooltip(event)

    def _on_text_button_press(self, event=None):
        """Command/Ctrl+点击小节时即时预览该小节（仅当前声部）"""
        mod = (
            (event.state & 0x4) | (event.state & 0x10)
            | (event.state & 0x10000) | (event.state & 0x80000)
        ) if event else 0
        if (not getattr(self, "_command_held", False) and not mod) or not event or event.widget != self.text:
            return
        try:
            idx = self.text.index(f"@{event.x},{event.y}")
            cursor_pos = len(self.text.get("1.0", idx))
        except tk.TclError:
            return
        content = self.text.get("1.0", "end-1c")
        current_ranges, _ = get_bar_ranges_at_cursor(content, cursor_pos)
        if not current_ranges:
            return
        bar_start, bar_end = current_ranges[0]
        # Keep the full singer assignment, ties, tempo and stem fingerprint.
        # Extracting the digits alone would silently replace a singer with piano.
        current = self._preview.document
        if not current or current.source != content:
            try:
                current = self._editor_book() if r"\import{" not in content else None
            except (ValueError, ParseError) as error:
                if r"\lyrics{" in content.lower():
                    self.status_label.config(text=str(error))
                    return "break"
                current = None
        if current:
            for (si, pi, bi), span in current.ranges.items():
                if span[0] == bar_start:
                    self._preview_bar(MeasureAudition(current.score, (si, bi), pi))
                    return "break"
        # Partial or imported notation without a range may still have a playable bar.
        excerpt = extract_single_bar_for_preview(content, bar_start, bar_end)
        if not excerpt:
            return
        base_dir = (
            self.workspace_root
            if self.workspace_root and self.workspace_root.is_dir()
            else (self.current_file_path.parent if self.current_file_path else Path.cwd())
        )
        try:
            excerpt = expand_imports(excerpt, base_dir)
        except (FileNotFoundError, ValueError, OSError):
            pass
        self._preview_bar(excerpt)
        return "break"

    def _audition_measure(self):
        panel = self._measure_editor
        if not panel or not panel.book.bars:
            return
        if self._listening is not None:
            self._on_stop()
            return
        if panel.commit():
            self._preview_bar(MeasureAudition(panel.book.score, panel.book.bars[panel.number - 1], None))

    def _preview_bar(self, score_text: str | MeasureAudition):
        """切换预览前等待上次播放完全停止。多次点击时只保留最新小节。"""
        if self._exporting or self._quitting:
            return
        if self.is_playing:
            self._on_stop()
            self._pending_preview = score_text
            return
        self._begin_audio()
        self._listening = score_text
        if self._measure_editor:
            self._measure_editor.listen.config(text=_("停止试听"))
        self.status_label.config(text=_("预览小节..."))
        self._start_playback(score_text, preview=True)

    def _on_text_button_release(self, event=None):
        """处理输入框内点击/释放，更新状态栏；拖放由 _on_global_drop_check 处理"""
        self.text.tag_raise("sel")  # 选区显示在高亮之上
        self._on_cursor_move(event)
        # 点击后光标已移动，若新位置前无 \ 或 [ 则关闭补全，避免回车误替换
        if event and event.widget == self.text:
            self._try_autocomplete(event)

    def _update_duration_buttons_state(self):
        """无选区时灰掉时值按钮"""
        has_selection = bool(self.text.tag_ranges("sel"))
        state = tk.NORMAL if has_selection else tk.DISABLED
        self.btn_duration_divide.config(state=state)
        self.btn_duration_multiply.config(state=state)

    def _on_cursor_move(self, event=None):
        self._update_status_bar()
        self._update_duration_buttons_state()
        self._schedule_cursor_highlight()

    def _schedule_cursor_highlight(self):
        if getattr(self, "_cursor_timer", None) is not None:
            return

        def update():
            self._cursor_timer = None
            self._highlight_bars()
            self._redraw_line_numbers()
            self.text.tag_raise("sel")

        self._cursor_timer = self.text.after(20, update)

    def _update_status_bar(self, score=None):
        """更新状态栏：行列号、总拍数、小节数"""
        try:
            idx = self.text.index(tk.INSERT)
            line, col = map(int, idx.split("."))
        except Exception:
            line, col = 1, 1
        beats_str = "—"
        bars_str = "—"
        if score is None:
            score = getattr(self, "_cached_score", None)
        if score and score.parts:
            part0 = score.parts[0]
            total_beats = sum(
                ev.duration_beats
                for bar in part0.bars
                for ev in bar.events
                if hasattr(ev, "duration_beats")
            )
            bar_count = sum(len(s[0].bars) for s in score.sections) if score.sections else len(part0.bars)
            beats_str = f"{total_beats:.1f}"
            bars_str = str(bar_count)
        self.status_bar.config(text=_("行: {line}  列: {col}  |  总拍: {beats_str}  小节: {bars_str}").format(line=line, col=col, beats_str=beats_str, bars_str=bars_str))

    def _update_diagnostics(self):
        """VOICEVOX 的首次连接可能很慢。后台只检查一份快照，完成后追上最新编辑。"""
        if self._diagnosing or self._quitting:
            return
        content = self.text.get("1.0", tk.END)
        self._diag_source = content
        result = SimpleQueue()
        base_dir = self.workspace_root or (self.current_file_path.parent if self.current_file_path else Path.cwd())

        previous = self._preview.document
        def check():
            try:
                if previous and len(content) >= 4000:
                    score, diags = validate(content, previous=previous.score)
                else:
                    score, diags = validate(content)
            except Exception:
                score, diags = None, []
            stem = None
            if sys.platform == "win32" and ("sv:" in content.lower() or "\\import" in content):
                from src.voice import synthv, synthv_project
                try:
                    if score and "\\import" not in content:
                        from src.core.scheduler import schedule_segments
                        from src.voice.lyrics_synth import collect_synthv_tracks
                        tracks = collect_synthv_tracks(score, schedule_segments(score))
                    else:
                        tracks = synthv_project.score_tracks(content, str(base_dir))
                    if tracks:
                        stem = synthv._stem_file(tracks)
                except Exception:
                    pass  # Incomplete input still needs the diagnostics above.
            result.put((score, diags, stem))

        def apply_result():
            if self._quitting:
                return
            try:
                score, diags, stem = result.get_nowait()
            except Empty:
                self.root.after(50, apply_result)
                return
            self._diagnosing = False
            if content != self.text.get("1.0", tk.END):
                self._schedule_diagnostics()
                return
            self._score_stem = stem
            self._show_diagnostics(score, diags)

        self._diagnosing = True
        threading.Thread(target=check, daemon=True, name="score-validation").start()
        self.root.after(30, apply_result)

    def _show_diagnostics(self, score, diags):
        self._cached_score = score
        if score:
            self._sync_mix_balance(score.mix.preset)
        meter = ""
        if score and score.parts:
            settings = score.section_settings[0] if score.section_settings else score.settings
            meter = f"{settings.bpm} BPM     {settings.beat_numerator}/{settings.beat_denominator}"
        self._meter.configure(text=meter)
        self._diag_list.delete(0, tk.END)
        self._diag_data = diags
        voicevox_unreachable = any(
            d.message == VOICEVOX_UNREACHABLE_MSG
            or ("voicevox" in d.message.lower() and ("请" in d.message or "连接" in d.message))
            for d in diags
        )
        if hasattr(self, "btn_voicevox"):
            self.btn_voicevox.config(state=tk.DISABLED if voicevox_unreachable else tk.NORMAL)
        self._update_status_bar(score)
        for d in diags:
            icon = "✕" if d.level == "error" else "⚠"
            self._diag_list.insert(tk.END, f"{icon} 第{d.line}行 第{d.column}列: {d.message}")
        self._update_diag_header()
        if diags and not self._diag_expanded:
            self._diag_expanded = True
            self._diag_content_frame.pack(fill=tk.BOTH, expand=False)
            self._update_diag_header()
        # 应用错误/警告波浪线（红色错误、黄色警告）
        self.text.tag_remove("diag_error", "1.0", tk.END)
        self.text.tag_remove("diag_warning", "1.0", tk.END)
        for d in diags:
            if d.start_pos is not None and d.end_pos is not None:
                tag = "diag_error" if d.level == "error" else "diag_warning"
                self.text.tag_add(tag, f"1.0+{d.start_pos}c", f"1.0+{d.end_pos}c")

    def _on_diag_select(self, event=None):
        """点击诊断项时跳转到对应位置"""
        if not self._finish_measure_edit(close=True):
            return
        if not getattr(self, "_diag_data", None):
            return
        if event is not None and event.widget == self._diag_list:
            idx = self._diag_list.nearest(event.y)
        else:
            sel = self._diag_list.curselection()
            if not sel:
                return
            idx = sel[0]
        if idx < len(self._diag_data):
            d = self._diag_data[idx]
            if d.start_pos is not None:
                try:
                    target = self.text.index(f"1.0+{d.start_pos}c")
                    self.text.see(target)
                    self.text.mark_set(tk.INSERT, target)
                except tk.TclError:
                    self.text.see(f"{d.line}.{d.column}")
                    self.text.mark_set(tk.INSERT, f"{d.line}.{d.column}")
            else:
                self.text.see(f"{d.line}.{d.column}")
                self.text.mark_set(tk.INSERT, f"{d.line}.{d.column}")
            self.text.focus_set()

    def _highlight_notation(self):
        """Use local line indices. Walking from 1.0 for every token is quadratic on a full score."""
        first, last = self._syntax_bounds()
        self._syntax_window = first, last
        lo, hi = f"{first}.0", f"{last}.end"
        content = self.text.get(lo, hi)
        tokens = {
            "command": r"\\[a-zA-Z_]+",
            "lyrics": r"\\lyrics\{([^{}\n]+)",
            "voice": r"\{((?:sv:)?(?:teto|gumi))\}",
            "part": r"^\s*(&)|(\[[^\]\n]+\])",
            "bar_line": r"[|｜]",
            "comment": r"//[^\n]*",
        }
        lines = content.split("\n")
        for tag, pattern in tokens.items():
            self.text.tag_remove(tag, lo, hi)
            indices = []
            regex = re.compile(pattern, re.IGNORECASE)
            for number, line in enumerate(lines, first):
                for m in regex.finditer(line):
                    start, end = m.span(m.lastindex or 0)
                    indices.extend((f"{number}.0+{start}c", f"{number}.0+{end}c"))
            if indices:
                self.text.tag_add(tag, *indices)

    def _highlight_bars(self):
        """文字只跟随用户编辑或点击谱面，播放位置单独画在下方。"""
        self.text.tag_remove("bar_current", "1.0", tk.END)
        self.text.tag_remove("bar_simultaneous", "1.0", tk.END)
        self.text.tag_remove("bar_clickable", "1.0", tk.END)
        try:
            insert_idx = self.text.index("insert")
            cursor_pos = len(self.text.get("1.0", insert_idx))
        except tk.TclError:
            return
        content = self.text.get(1.0, tk.END)
        current_ranges, simultaneous_ranges = get_bar_ranges_at_cursor(content, cursor_pos)
        for start, end in simultaneous_ranges:
            if 0 <= start < end <= len(content):
                self.text.tag_add("bar_simultaneous", f"1.0+{start}c", f"1.0+{end}c")
        for start, end in current_ranges:
            if 0 <= start < end <= len(content):
                self.text.tag_add("bar_current", f"1.0+{start}c", f"1.0+{end}c")
        for tag in ("bar_simultaneous", "bar_current"):
            self.text.tag_raise(tag)
        if self.is_playing:
            return
        cmd_held = getattr(self, "_command_held", False)
        mouse_pos = getattr(self, "_bar_mouse_pos", None)
        if cmd_held and mouse_pos:
            try:
                idx = self.text.index(f"@{mouse_pos[0]},{mouse_pos[1]}")
                mouse_char_pos = len(self.text.get("1.0", idx))
                hover_current, _ = get_bar_ranges_at_cursor(content, mouse_char_pos)
                for start, end in hover_current:
                    if 0 <= start < end <= len(content):
                        self.text.tag_add("bar_clickable", f"1.0+{start}c", f"1.0+{end}c")
                self.text.tag_raise("bar_clickable")
            except tk.TclError:
                pass

    def _schedule_highlights(self, delay_ms: int = 50):
        """防抖高亮，避免 Motion 等高频事件导致卡顿"""
        if self._highlight_timer:
            self.text.after_cancel(self._highlight_timer)
        try:
            line_count = int(self.text.index("end-1c").split(".")[0])
        except (tk.TclError, ValueError):
            line_count = 0
        d = delay_ms * 2 if line_count > 80 else delay_ms
        self._highlight_timer = self.text.after(d, self._run_highlights)

    def _run_highlights(self):
        self._highlight_timer = None
        self._do_highlights()

    def _schedule_diagnostics(self):
        """诊断（含 validate）单独防抖，避免复杂谱子时每次高亮都跑完整验证"""
        if self._diag_timer:
            self.root.after_cancel(self._diag_timer)
        try:
            line_count = int(self.text.index("end-1c").split(".")[0])
        except (tk.TclError, ValueError):
            line_count = 0
        delay = 350 if line_count > 60 else 200
        self._diag_timer = self.root.after(delay, self._run_diagnostics)

    def _run_diagnostics(self):
        self._diag_timer = None
        self._update_diagnostics()

    def _do_highlights(self):
        """执行括号高亮、注释高亮、小节号加粗、小节高亮、行号、断点；诊断单独防抖"""
        self._highlight_brackets()
        self._highlight_notation()
        self._highlight_bars()
        if self.text.get("1.0", tk.END) != self._diag_source:
            self._schedule_diagnostics()
        self._redraw_line_numbers()
        self._redraw_breakpoints()
        self.text.tag_raise("sel")  # 选区显示在高亮之上
    
    _UNDO_MODIFIER_KEYS = frozenset({
        "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
        "Meta_L", "Meta_R", "Super_L", "Super_R", "Command", "Caps_Lock", "Num_Lock",
    })

    def _undo_separator(self):
        """在撤销栈中插入分隔符，使后续撤销粒度更细"""
        try:
            self.text.edit_separator()
        except tk.TclError:
            pass

    def _get_prev_section_voice_prefixes(self, content_before_cursor: str, content_full: str = "") -> list[str] | None:
        """从上一乐章提取各声部「从 & 到第一个 |」的头部。若不在新乐章开头或上一乐章无 & 行则返回 None。"""
        idx = content_before_cursor.rfind("\n\n")
        if idx == -1:
            return None
        remainder = content_before_cursor[idx + 2 :]
        if remainder.strip():
            return None
        # 若当前行（& 所在行）已有别的非空字符，不触发（避免在 "& |1 2 3|" 等行首再输入 & 时误触发）
        cursor_pos = len(content_before_cursor)
        line_start = content_before_cursor.rfind("\n") + 1
        line_end = content_full.find("\n", cursor_pos) if content_full else cursor_pos
        if line_end < 0:
            line_end = len(content_full) if content_full else cursor_pos
        current_line = (content_full or content_before_cursor)[line_start:line_end]
        stripped = current_line.strip()
        if stripped and stripped != "&":
            return None
        prev_section = content_before_cursor[:idx]
        last_sec_start = prev_section.rfind("\n\n")
        prev_section = prev_section[last_sec_start + 2 :] if last_sec_start != -1 else prev_section
        prefixes: list[str] = []
        for line in prev_section.split("\n"):
            stripped = line.strip()
            if not stripped.startswith("&"):
                continue
            pipe_pos = stripped.find("|")
            if pipe_pos == -1:
                continue
            prefix = stripped[: pipe_pos + 1]
            prefixes.append(prefix)
        return prefixes if prefixes else None

    _BRACKET_PAIRS = {"(": "()", ")": "()", "[": "[]", "]": "[]", "{": "{}", "}": "{}"}

    def _get_prev_note_token(self, content_before_cursor: str) -> str | None:
        """从光标前内容提取最后一个音符 token（用于 ~ 自动重复）。不含 ~ 前缀。"""
        before = content_before_cursor.rstrip()
        if not before:
            return None
        # 从末尾向前找 token 边界（空格、|、[]() 等）
        i = len(before) - 1
        while i >= 0 and before[i] not in " \t\n|[]()":
            i -= 1
        tok = before[i + 1 :].lstrip("~")
        if not tok or not any(c.isdigit() for c in tok):
            return None
        return tok

    def _on_key_press(self, event):
        """选中内容时输入括号：在两侧加对称括号；输入 ~ 时自动重复上一音符；双换行后输入 & 时复刻上一乐章头部；全角｜自动替换为半角|"""
        if event.char == "｜":
            try:
                self.text.delete(tk.SEL_FIRST, tk.SEL_LAST)
            except tk.TclError:
                pass
            self.text.insert("insert", "|")
            return "break"
        if event.char == "~" and not (event.state & (0x1 | 0x4 | 0x8)):
            content = self.text.get("1.0", tk.END)
            insert_idx = self.text.index("insert")
            cursor_pos = len(self.text.get("1.0", insert_idx))
            prev = self._get_prev_note_token(content[:cursor_pos])
            if prev:
                # 若光标前非空格，先插入空格再插入 ~音符，避免 3~3 连成一体
                before = content[:cursor_pos].rstrip()
                insert_text = (" " if before and before[-1] not in " \t\n|" else "") + "~" + prev
                self.text.insert("insert", insert_text)
                return "break"
        if not (event.state & (0x1 | 0x4 | 0x8)):
            pair = self._BRACKET_PAIRS.get(event.char)
            if pair:
                try:
                    sel_first = self.text.index(tk.SEL_FIRST)
                    sel_last = self.text.index(tk.SEL_LAST)
                except tk.TclError:
                    sel_first = sel_last = None
                if sel_first and sel_last:
                    sel_text = self.text.get(sel_first, sel_last)
                    wrapped = pair[0] + sel_text + pair[1]
                    self.text.delete(sel_first, sel_last)
                    self.text.insert(sel_first, wrapped)
                    self.text.mark_set("insert", f"{sel_first}+{len(pair[0]) + len(sel_text)}c")
                    return "break"
        if event.char != "&" or event.state & (0x4 | 0x8):
            return
        content = self.text.get("1.0", tk.END)
        insert_idx = self.text.index("insert")
        cursor_pos = len(self.text.get("1.0", insert_idx))
        before = content[:cursor_pos]
        prefixes = self._get_prev_section_voice_prefixes(before, content)
        if not prefixes:
            return
        repl = "\n".join(prefixes)
        start = self.text.index("insert")
        self.text.insert("insert", repl)
        first_line_end = repl.find("\n")
        if first_line_end < 0:
            first_line_end = len(repl)
        self.text.mark_set("insert", f"{start}+{first_line_end}c")
        return "break"

    def _on_key_release(self, event=None):
        if event and (event.keysym in self._UNDO_MODIFIER_KEYS or
                      event.keysym in ("Up", "Down", "Left", "Right", "Home", "End", "Prior", "Next", "Escape")):
            self._on_cursor_move(event)
            return
        self._schedule_highlights()
        self._update_status_bar()
        self._update_duration_buttons_state()
        self._schedule_auto_save()
        self._schedule_preview()
        # 每次按键后添加撤销分隔符，使撤销粒度更细（至少每个字符/空格一次）
        if event and event.keysym not in self._UNDO_MODIFIER_KEYS:
            self._undo_separator()
        # 输入补全：\ 或 [ 后弹出候选（跳过导航键，否则会重置选中项）
        if event and event.keysym not in ("Up", "Down", "Return", "Escape"):
            self._try_autocomplete(event)

    def _try_autocomplete(self, event=None):
        """检测 \\ 或 [ 后弹出/更新补全列表"""
        if self._autocomplete_timer:
            self.text.after_cancel(self._autocomplete_timer)
        self._autocomplete_timer = self.text.after(80, self._do_autocomplete)

    def _do_autocomplete(self):
        self._autocomplete_timer = None
        content = self.text.get("1.0", tk.END)
        insert_idx = self.text.index("insert")
        cursor_pos = len(self.text.get("1.0", insert_idx))
        before = content[:cursor_pos]

        # 查找光标前最近的 \ 或 [
        trigger_char = None
        trigger_pos = max(before.rfind("\\"), before.rfind("["))
        if trigger_pos >= 0:
            trigger_char = before[trigger_pos]

        if trigger_char is not None and trigger_pos >= 0:
            # 已有 \ 或 [ 触发，使用原有补全（仅当与光标同「行内」时，否则尝试和弦补全）
            prefix = before[trigger_pos + 1 :]
            if "\n" in prefix or "|" in prefix:
                # 换行或小节线后的输入，不算 \ 或 [ 触发，fall through 到和弦补全
                trigger_char = None
            elif trigger_char == "\\" and "{" in prefix:
                if self._autocomplete_popup:
                    self._autocomplete_popup.close()
                    self._autocomplete_popup = None
                return
            elif trigger_char == "[" and "]" in prefix:
                # [Cmaj] 后输入字母应触发和弦补全，而非 [ 补全，fall through
                trigger_char = None

        if trigger_char is not None and trigger_pos >= 0:
            # \ 或 [ 触发有效，使用原有补全
            prefix = before[trigger_pos + 1 :]
            base_dir = (
                self.workspace_root
                if self.workspace_root and self.workspace_root.is_dir()
                else (self.current_file_path.parent if self.current_file_path else Path.cwd())
            )
            if trigger_char == "\\":
                suggestions = get_backslash_suggestions(prefix)
            else:
                suggestions = get_bracket_suggestions(
                    prefix, content, base_dir,
                    current_filename=self.current_file_path.name if self.current_file_path else None,
                )
            if not suggestions:
                if self._autocomplete_popup:
                    self._autocomplete_popup.close()
                    self._autocomplete_popup = None
                return
            def on_select(insert_val: str, cursor_offset: int | None = None):
                start_idx = f"1.0+{trigger_pos}c"
                end_idx = "insert"
                self.text.delete(start_idx, end_idx)
                self.text.insert(start_idx, insert_val)
                if cursor_offset is not None and cursor_offset > 0:
                    self.text.mark_set("insert", f"{start_idx}+{len(insert_val) - cursor_offset}c")
                if self._autocomplete_popup:
                    self._autocomplete_popup.close()
                    self._autocomplete_popup = None

            def on_close():
                self._autocomplete_popup = None

            if self._autocomplete_popup:
                self._autocomplete_popup.update_suggestions(suggestions, prefix)
            else:
                self._autocomplete_popup = ChordAutocompletePopup(
                    self.root,
                    self.text,
                    suggestions,
                    trigger_pos,
                    prefix,
                    on_select,
                    on_close=on_close,
                )
            return

        # 和弦补全：输入字母时触发（可插入 [chord] 或 \define{chord}{展开内容}）
        chord_ctx = get_chord_completion_context(content, cursor_pos)
        if chord_ctx:
            trigger_pos, prefix, inside_brackets = chord_ctx
            tonality = get_tonality_offset(content)
            base_dir = (
                self.workspace_root
                if self.workspace_root and self.workspace_root.is_dir()
                else (self.current_file_path.parent if self.current_file_path else Path.cwd())
            )
            suggestions = get_chord_suggestions(
                prefix,
                tonality_offset=tonality,
                workspace_root=self.workspace_root,
                current_filename=self.current_file_path.name if self.current_file_path else None,
                base_dir=base_dir,
                insert_as_define=not inside_brackets,  # 在 [ 内只插和弦，否则插 define + [chord]
            )
            if suggestions:
                def on_select(insert_val: str, cursor_offset: int | None = None):
                    # 使用当前光标位置作为删除结束，避免用户继续输入后 len(prefix) 过时导致多余字符
                    cursor_pos_now = len(self.text.get("1.0", "insert"))
                    if insert_val.startswith("\\define"):
                        # define 插入到文件头部；若已存在同名但不同内容，用 chord_1、chord_2 等
                        m = re.match(r"\\define\{([^{}]+)\}\{([^{}]*)\}", insert_val)
                        chord = m.group(1) if m else ""
                        new_content = m.group(2) if m and m.lastindex >= 2 else ""
                        content_before = self.text.get("1.0", tk.END)
                        existing = _extract_defines_map(content_before)
                        final_chord = chord
                        if chord in existing:
                            if existing[chord] == new_content:
                                pass  # 完全相同，不插 define
                            else:
                                for k in range(1, 100):
                                    cand = f"{chord}_{k}"
                                    if cand not in existing or existing[cand] == new_content:
                                        final_chord = cand
                                        break
                        define_line = f"\\define{{{final_chord}}}{{{new_content}}}\n"
                        if f"\\define{{{final_chord}}}{{{new_content}}}" not in content_before:
                            self.text.insert("1.0", define_line)
                            head_len = len(define_line)
                        else:
                            head_len = 0
                        bracket_val = f"[{final_chord}]"
                        start_idx = f"1.0+{trigger_pos + head_len}c"
                        end_idx = f"1.0+{cursor_pos_now + head_len}c"
                        self.text.delete(start_idx, end_idx)
                        self.text.insert(start_idx, bracket_val)
                        self.text.mark_set("insert", f"{start_idx}+{len(bracket_val)}c")
                    elif inside_brackets and insert_val.startswith("[") and insert_val.endswith("]"):
                        val = insert_val[1:-1]
                        start_idx = f"1.0+{trigger_pos}c"
                        end_idx = "insert"
                        self.text.delete(start_idx, end_idx)
                        self.text.insert(start_idx, val)
                    else:
                        val = insert_val
                        start_idx = f"1.0+{trigger_pos}c"
                        end_idx = "insert"
                        self.text.delete(start_idx, end_idx)
                        self.text.insert(start_idx, val)
                        if cursor_offset is not None and cursor_offset > 0:
                            self.text.mark_set("insert", f"{start_idx}+{len(val) - cursor_offset}c")
                    if self._autocomplete_popup:
                        self._autocomplete_popup.close()
                        self._autocomplete_popup = None

                def on_close():
                    self._autocomplete_popup = None

                if self._autocomplete_popup:
                    self._autocomplete_popup.update_suggestions(suggestions, prefix)
                else:
                    self._autocomplete_popup = ChordAutocompletePopup(
                        self.root,
                        self.text,
                        suggestions,
                        trigger_pos,
                        prefix,
                        on_select,
                        on_close=on_close,
                    )
                return

        if self._autocomplete_popup:
            self._autocomplete_popup.close()
            self._autocomplete_popup = None

    def _on_autocomplete_nav(self, event):
        """补全弹窗打开时，Up/Down 选择候选"""
        if self._autocomplete_popup:
            if event.keysym == "Up":
                self._autocomplete_popup._on_up()
            else:
                self._autocomplete_popup._on_down()
            return "break"

    def _on_autocomplete_return(self, event):
        """补全弹窗打开时，回车插入选中项"""
        if self._autocomplete_popup:
            try:
                if self._autocomplete_popup.popup.winfo_exists():
                    self._autocomplete_popup._on_enter()
                    return "break"
            except tk.TclError:
                pass
            self._autocomplete_popup = None

    def _on_autocomplete_escape(self, event):
        """补全弹窗打开时，Escape 关闭"""
        if self._autocomplete_popup:
            self._autocomplete_popup._on_escape()
            return "break"

    def _schedule_auto_save(self):
        """延迟 1.5 秒后自动保存"""
        if self._auto_save_timer:
            self.root.after_cancel(self._auto_save_timer)
        self._auto_save_timer = self.root.after(1500, self._do_auto_save)
    
    def _do_auto_save(self):
        """执行自动保存"""
        self._auto_save_timer = None
        if self.current_file_path:
            self._save_to(self.current_file_path, silent=True)

    def _editor_book(self):
        source = self.text.get("1.0", "end-1c")
        if self._last_book and self._last_book.source == source:
            return self._last_book
        current = self._preview.document
        if current and current.source == source:
            book = BarBook(source, current.score, ranges=current.ranges, lanes=current.notation.lanes)
        else:
            book = BarBook(source, parse(source, previous=current.score if current else None))
        self._last_book = book
        return book

    def _on_mixer(self):
        from src.core.mix import mix_edits
        from src.ui.mixer_dialog import MixerDialog

        if not self._finish_measure_edit():
            return
        if self.is_playing:
            self.status_label.config(text=_("请先停止主窗口播放。"))
            return
        panel = self._measure_editor
        source = self.text.get("1.0", "end-1c")
        try:
            if panel:
                book, number, part = panel.book, panel.number, panel.part
            elif r"\import{" in source:
                base = self.workspace_root or (self.current_file_path.parent if self.current_file_path else Path.cwd())
                book = BarBook(expand_imports(source, base))
                number, part = 1, 0
            else:
                book = self._editor_book()
                number, part = book.at(len(self.text.get("1.0", "insert")))
            if not book.bars:
                self.status_label.config(text=_("请先输入旋律或在小节编辑中新增音轨。"))
                return
        except (ValueError, ParseError, OSError) as error:
            self.status_label.config(text=str(error))
            return

        def publish(settings):
            if source != self.text.get("1.0", "end-1c"):
                raise ValueError(_("文本已经改变，请还原后重新打开小节编辑。"))
            edits = mix_edits(source, settings)
            if not edits:
                return
            self._undo_separator()
            with self._keep_preview_position():
                for start, end, line in edits:
                    self.text.replace(f"1.0+{start}c", f"1.0+{end}c", line)
            self._undo_separator()
            self._sync_mix_balance(settings.preset)
            if panel:
                panel.book = self._editor_book()
                panel.show(number, part, discard=True, focus=True)
            self._schedule_auto_save()
            self._schedule_preview(delay=10)
            self._schedule_highlights()

        def audition(preset):
            if self.is_playing:
                return None
            draft_player = self.player.for_audition()
            if hasattr(self, "_balances"):
                draft_player.live_accompaniment_gain = self._balances[preset] / 100
            return draft_player

        return MixerDialog(self.root, self.theme, book, number, part, publish, audition_player=audition)

    def _open_lyrics(self, part=None):
        if self._lyric_editor and self._lyric_editor.winfo_exists():
            self._lyric_editor.lift()
            return
        if not self._finish_measure_edit():
            return
        panel = self._measure_editor
        ref = None
        try:
            if panel:
                book, number = panel.book, panel.number
                if part is None:
                    part = panel.part
            else:
                book = self._editor_book()
                position = len(self.text.get("1.0", "insert"))
                number, part = book.at(position)
                ref = next((key for key, match in book.commands.items()
                            if match.start() <= position < match.end()), None)
            if not book.bars:
                self.status_label.config(text=_("请先输入旋律或在小节编辑中新增音轨。"))
                return
        except (ValueError, ParseError) as error:
            self.status_label.config(text=str(error))
            return

        def publish(updated, selected_bar, selected_part):
            self._write_measure(book, updated)
            if panel:
                panel.book = updated
                panel.show(selected_bar, selected_part, discard=True, focus=True)
            else:
                self._locate_measure(updated, selected_bar, selected_part)
                self.text.see("insert")
                self.text.focus_set()

        self._lyric_editor = LyricEditor(
            self.root, self.theme, book, number, part, publish, ref=ref,
            audition_player=lambda: None if self.is_playing else self.player.for_audition(),
        )

    def _new_measure_editor(self, book=None):
        return MeasureEditor(
            self._source_frame, self.theme, book, publish=self._write_measure, navigate=self._locate_measure,
            align=self._open_lyrics, toggle_visibility=self._toggle_preview_track, audition=self._audition_measure,
        )

    def _prepare_measure_rows(self):
        """Amortize the first native layout of a large score over quiet UI cycles."""
        self._prepare_rows_timer = None
        doc = self._preview.document
        if (self._quitting or self._measure_editor or self.is_playing or self._listening is not None
                or self._preview_timer or self._preview_job or self._highlight_timer
                or not doc or doc.part_count < 4 or r"\import{" in doc.source
                or (self._lyric_editor and self._lyric_editor.winfo_exists())
                or doc.source != self.text.get("1.0", "end-1c")):
            return
        # Yield to scrolling, dragging and keyboard navigation, which do not
        # queue a new score layout. Tk returns -1 on unsupported displays.
        try:
            idle = int(self.root.tk.call("tk", "inactive", "-displayof", self.root))
        except tk.TclError:
            return
        if 0 <= idle < 450:
            self._prepare_rows_timer = self.root.after(550, self._prepare_measure_rows)
            return
        panel = self._inactive_measure_editor
        try:
            book = self._editor_book()
            if not book.bars:
                return
            if panel is None:
                panel = self._inactive_measure_editor = self._new_measure_editor()
                panel.body.itemconfigure(panel.window_id, width=self._source_frame.winfo_width())
            else:
                number, _part = book.at(len(self.text.get("1.0", "insert")))
                if not panel.prepare_row(book, number):
                    return
        except (ParseError, ValueError):
            return
        self._prepare_rows_timer = self.root.after(85, self._prepare_measure_rows)

    def _toggle_measure_editor(self):
        if self._prepare_rows_timer:
            self.root.after_cancel(self._prepare_rows_timer)
            self._prepare_rows_timer = None
        if self._measure_editor:
            self._finish_measure_edit(close=True)
            return
        try:
            book = self._editor_book()
        except (ValueError, ParseError) as error:
            self.status_label.config(text=str(error))
            return
        position = len(self.text.get("1.0", "insert"))
        number, part = book.at(position)
        panel = self._inactive_measure_editor or self._new_measure_editor(book)
        self._inactive_measure_editor = None
        self._measure_editor = panel
        panel.book = book
        panel.show(number, part, discard=True)
        panel.listen.config(text=_("停止试听") if self._listening is not None else _("试听合奏"))
        panel.place(x=0, y=0, relwidth=1, relheight=1)
        panel.lift()
        self._mode_button.config(text=_("文本编辑"))
        if book.bars:
            panel.rows[panel.part].entry.focus_set()
        else:
            panel.add_part.focus_set()

    def _finish_measure_edit(self, *, close=False):
        panel = getattr(self, "_measure_editor", None)
        if not panel:
            return True
        if not panel.commit():
            return False
        if close:
            # Keep one native widget pool. Re-opening always reloads a fresh
            # snapshot and never commits values from the hidden pane.
            panel.hide()
            self._inactive_measure_editor = panel
            self._measure_editor = None
            self._mode_button.config(text=_("小节编辑"))
            self.text.focus_set()
            self.text.see("insert")
            self._update_status_bar()
            self._schedule_highlights()
        return True

    def _write_measure(self, old, new):
        if old.source != self.text.get("1.0", "end-1c"):
            raise ValueError(_("文本已经改变，请还原后重新打开小节编辑。"))
        if old.source == new.source:
            return
        # One undo step per completed cell, including its associated lyrics.
        self._undo_separator()
        self.text.replace("1.0", "end-1c", new.source)
        self._last_book = new
        self._undo_separator()
        self._schedule_auto_save()
        self._schedule_preview(delay=30)
        self._schedule_highlights()

    def _locate_measure(self, book, number, part):
        si, bi = book.bars[number - 1]
        span = book.ranges.get((si, part, bi))
        if span:
            self.text.mark_set("insert", f"1.0+{span[0]}c")
            self._update_status_bar()
        view = self._preview
        if view.document and view.document.source == book.source and number <= len(view.document.layout.bars):
            view.select(view.document.layout.bars[number - 1], part, reveal=not self.is_playing)

    @property
    def _preview_photo(self):
        """First visible tile, also useful for widget-level smoke tests."""
        return next((photo for _, photo in self._preview.tiles.values()), None)

    def _schedule_preview(self, *, delay=None):
        if self._preview_timer:
            self.root.after_cancel(self._preview_timer)
        self._preview_timer = self.root.after(260 if delay is None else delay, self._update_preview)

    def _update_preview(self):
        """Lay out long scores off the Tk thread. Coalesce edits and discard stale results."""
        if self._preview_timer:
            self.root.after_cancel(self._preview_timer)
            self._preview_timer = None
        source = self.text.get("1.0", "end-1c")
        if not source.strip():
            self._preview_request = self._preview_key = None
            self._preview.reset()
            self._update_track_count(0, ())
            return
        base_dir = self.workspace_root or (self.current_file_path.parent if self.current_file_path else Path.cwd())
        # Continuous systems do not depend on the width of the window.
        request = (source, base_dir, self.theme.px(18 * self._zoom / 100), 0)
        self._preview_request = request
        if self._preview.document and request == self._preview_key:
            self._preview.paint()
            return
        if self._preview_job is not None:
            return

        previous = self._preview.document
        book = self._measure_editor.book if self._measure_editor else self._last_book

        def build():
            try:
                return PreviewDocument.build(*request, previous=previous, book=book)
            except (FileNotFoundError, OSError, ValueError, ParseError):
                return None  # incomplete notation while typing

        def install(document):
            if self._quitting:
                return
            if request != self._preview_request:
                self._update_preview()
                return
            if source != self.text.get("1.0", "end-1c"):
                self._schedule_preview()
                return
            if document is None:
                self._preview_count.set(_("等待修正"))
                return
            self._preview_key = request
            self._preview.show(document)
            self._update_track_count(document.part_count, document.hidden)
            panel = self._measure_editor
            if panel and panel.book.bars:
                self._locate_measure(panel.book, panel.number, panel.part)
            elif not panel and document.part_count >= 4:
                cached = self._inactive_measure_editor
                if not cached or len(cached.rows) < min(MeasureEditor.PREPARE_LIMIT, document.part_count):
                    if self._prepare_rows_timer:
                        self.root.after_cancel(self._prepare_rows_timer)
                    self._prepare_rows_timer = self.root.after(1200, self._prepare_measure_rows)

        if len(source) < 4000 and r"\import{" not in source:
            install(build())
            return

        result = SimpleQueue()

        def worker():
            try:
                result.put(build())
            except Exception:
                result.put(None)

        def poll():
            if self._quitting:
                return
            try:
                document = result.get_nowait()
            except Empty:
                self.root.after(25, poll)
                return
            self._preview_job = None
            install(document)

        self._preview_job = threading.Thread(target=worker, name="score-layout", daemon=True)
        self._preview_job.start()
        self.root.after(25, poll)

    def _update_track_count(self, count, hidden):
        shown = sum(pi not in hidden for pi in range(count))
        label = _("音轨") + (f" {shown}/{count} ▾" if count else "")
        self._tracks_button.configure(text=label, state=tk.NORMAL if count else tk.DISABLED)
        if count and not shown:
            self._restore_tracks.place(relx=.5, rely=.5, anchor=tk.CENTER)
        else:
            self._restore_tracks.place_forget()

    def _show_drum_legend(self, part=None):
        if self._drum_legend and self._drum_legend.winfo_exists():
            self._drum_legend.destroy()
        document = self._preview.document
        keys = document.notation.drum_keys if document else {}
        notes = {m for pi, midis in keys.items() if part is None or pi == part for m in midis}
        self._drum_legend = DrumLegend(self.root, self.theme, notes, self._audition_drum)

    def _audition_drum(self, token):
        if self._exporting or self._quitting or (self.is_playing and self._listening is None):
            return False
        # One isolated hit with enough time for the cymbal tail. Rapid clicks
        # use the same cancellable preview queue as the measure editor.
        score = parse("\\bpm{180}\n& [drums]|" + token + "---|")
        self._preview_bar(MeasureAudition(score, (0, 0), 0))
        return True

    def _open_preview_tracks(self):
        if not self._finish_measure_edit():
            return
        source = self.text.get("1.0", "end-1c")
        document = self._preview.document
        if self._measure_editor:
            score = self._measure_editor.book.score
        elif document and visibility_mapping(document.source, source) is not None:
            score = document.score
        else:
            self._update_preview()
            if not self._preview.document or self._preview.document.source != source:
                return
            score = self._preview.document.score
        self._tracks_menu.fill(score, source)
        button = self._tracks_button
        self._tracks_menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def _toggle_preview_track(self, part):
        hidden = hidden_tracks(self.text.get("1.0", "end-1c"))
        self._set_preview_hidden(hidden ^ {part})

    @contextmanager
    def _keep_preview_position(self):
        """Anchor actual text lines, including their partial scroll, through a visibility edit."""
        text = self.text
        before = text.get("1.0", "end-1c")
        x, y = text.xview()[0], text.yview()[0]
        marks = {"_view_top": "@0,0 linestart", "_view_caret": "insert"}
        selection = text.tag_ranges("sel")
        if selection:
            marks.update(_view_first=selection[0], _view_last=selection[1])
        breaks = {f"_view_bp{n}": f"{n}.0" for n in self._breakpoints}
        marks.update(breaks)
        for name, pos in marks.items():
            text.mark_set(name, pos)
        top = text.dlineinfo("_view_top")
        try:
            yield
            after = text.get("1.0", "end-1c")
            if before == after or visibility_mapping(before, after) is None:
                return
            text.mark_set("insert", "_view_caret")
            if selection:
                text.tag_remove("sel", "1.0", tk.END)
                text.tag_add("sel", "_view_first", "_view_last")
            if top and y:
                text.yview("_view_top")
                line = text.dlineinfo("_view_top")
                if line:
                    text.yview_scroll(line[1] - top[1], "pixels")
            elif not y:
                text.yview_moveto(0)
            text.xview_moveto(x)
            moved = {int(text.index(name).split(".")[0]) for name in breaks}
            if moved != self._breakpoints:
                self._breakpoints = moved
                self._save_breakpoints()
            self._schedule_highlights()
        finally:
            text.mark_unset(*marks)

    def _set_preview_hidden(self, hidden):
        if not self._finish_measure_edit():
            return
        source = self.text.get("1.0", "end-1c")
        edits = visibility_edits(source, hidden)
        if not edits:
            return
        # Touch only the directive lines, preserving the selection and text scroll.
        self._undo_separator()
        with self._keep_preview_position():
            for start, end, line in edits:
                self.text.replace(f"1.0+{start}c", f"1.0+{end}c", line)
        self._undo_separator()
        panel = self._measure_editor
        if panel:
            panel.book = panel.book.with_visibility(self.text.get("1.0", "end-1c"))
            for row in panel.rows.values():
                row.update_eye()
        if self._preview.document:
            self._update_track_count(self._preview.document.part_count, hidden)
        self._schedule_auto_save()
        self._schedule_preview(delay=10)

    def _resume_follow(self):
        if self._follow_score.get() and self._preview.current:
            coords = self._preview_canvas.coords("needle")
            if coords:
                self._preview.reveal(self._preview.current, coords[0])

    def _jump_from_preview(self, document, bar, part, span):
        """Only an explicit click in the music is allowed to move the insertion mark."""
        if document.source != self.text.get("1.0", "end-1c"):
            self._schedule_preview(delay=1)
            return False
        if self._measure_editor:
            return self._measure_editor.show(bar.number, part, reveal=False)
        start, end = span
        self.text.tag_remove("sel", "1.0", tk.END)
        self.text.mark_set("insert", f"1.0+{start}c")
        self.text.see("insert")
        self.text.focus_set()
        self._highlight_bars()
        self._update_status_bar()
        return True

    def _on_play_segment(self):
        """从 A 断点播放到 B 断点"""
        if not self._finish_measure_edit():
            return
        if self.is_playing:
            return
        bp_list = sorted(self._breakpoints)
        if len(bp_list) < 2:
            messagebox.showinfo("A-B 区间", "请设置 A、B 两个断点（点击行左侧，最多 2 个）")
            return
        start_line, end_line = bp_list[0], bp_list[1]
        content = self.text.get(1.0, tk.END)
        lines = content.split("\n")
        # 收集 A 断点之前的 tonality、beat、bpm、no_bar_check 等全局设置
        setting_pat = re.compile(r"\\tonality\{|\\beat\{|\\bpm\{|\\reverb\{|\\no_bar_check", re.I)
        header_lines = [
            ln for ln in lines[: start_line - 1]
            if setting_pat.search(ln)
        ]
        if "@mix" in content:
            from src.core.mix import mix_lines, parse_mix
            try:
                header_lines.extend(mix_lines(parse_mix(content)))
            except ValueError as error:
                self.status_label.config(text=str(error))
                return
        segment_lines = lines[start_line - 1 : end_line - 1]
        header = "\n".join(header_lines) + "\n\n" if header_lines else ""
        source = header + "\n".join(segment_lines)
        offset = sum(len(line) + 1 for line in lines[:start_line - 1]) - len(header)
        excerpt = source
        if not excerpt.strip():
            messagebox.showinfo("断点区间", "区间内无内容")
            return
        base_dir = (
            self.workspace_root
            if self.workspace_root and self.workspace_root.is_dir()
            else (self.current_file_path.parent if self.current_file_path else Path.cwd())
        )
        try:
            excerpt = expand_imports(excerpt, base_dir)
        except (FileNotFoundError, ValueError, OSError) as e:
            import traceback
            show_error_detail(self.root, "导入错误", str(e), traceback.format_exc())
            return
        self._play_with_progress(excerpt, _("播放 A-B 区间..."), source=source, offset=offset)

    def _on_play(self):
        if not self._finish_measure_edit():
            return
        if self.is_playing:
            return
        source = self.text.get(1.0, tk.END)
        if not source.strip():
            messagebox.showwarning("提示", "请输入简谱内容")
            return
        base_dir = (
            self.workspace_root
            if self.workspace_root and self.workspace_root.is_dir()
            else (self.current_file_path.parent if self.current_file_path else Path.cwd())
        )
        try:
            score = expand_imports(source, base_dir)
        except (FileNotFoundError, ValueError, OSError) as e:
            import traceback
            show_error_detail(self.root, "导入错误", str(e), traceback.format_exc())
            return

        self._play_with_progress(score, _("播放中..."), source=source)

    def _begin_audio(self, *, exporting: bool = False):
        """同一个 Player 同时只服务于一个播放、试听或导出任务。"""
        if hasattr(self, "_mix_slider"):
            from src.core.mix import parse_mix
            try:
                self._sync_mix_balance(parse_mix(self.text.get("1.0", "end-1c")).preset)
            except ValueError:
                pass  # Full validation reports the line and original error.
        self.player.prepare_playback()
        self.is_playing = True
        self._exporting = exporting
        self._stopping = False
        self.btn_play.config(state=tk.DISABLED)
        self.btn_play_segment.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL)
        if hasattr(self, "_mix_slider"):
            self._mix_slider.state(["disabled"])
        for index in self._audio_export_indices:
            self._audio_export_menu.entryconfig(index, state=tk.DISABLED)
        self.progress_var.set(0)

    def _play_with_progress(self, score: str, label: str, *, source: str | None = None, offset: int = 0):
        self._playback_content = source if source is not None else score
        self._playback_document = self.text.get("1.0", "end-1c")
        self._playback_offset = offset
        self._playback_timeline = None
        self._begin_audio()
        self.status_label.config(text=label)
        pw = self._progress_win = ProgressWindow(
            self.root, title="生成进度", status_frame=self.status_frame, on_stop=self._on_stop,
        )

        def generating(status, percent):
            if self._stopping or pw is not self._progress_win:
                return
            self.progress_var.set(percent)
            pw.update(status, percent)
            if not pw.win:
                pw.show()

        def playing(timeline):
            if self._stopping or pw is not self._progress_win:
                return
            pw.close()
            self._progress_win = None
            self._playback_timeline = timeline
            self._ensure_status_progress()
            self._start_playback_progress_poll()

        # Only reuse an exact snapshot. Imported files may have changed on disk.
        document = self._preview.document
        parsed = None
        if (document and r"\import{" not in document.source
                and document.source.rstrip("\n") == score.rstrip("\n")):
            parsed = document.score
        self._start_playback(score, source=source, parsed=parsed, generating=generating, playing=playing)

    def _start_playback(self, score: str | MeasureAudition, *, preview: bool = False, parsed=None, source=None,
                        generating=None, playing=None):
        events = SimpleQueue()
        timeline = None
        started = False

        def on_timing(snapshot, segments, timing):
            # Build the follow line on the mixing thread before the audio device starts.
            nonlocal timeline
            timeline = build_playback_timeline(score, timing, source=source, parsed=snapshot, segments=segments)

        def progress(current, total, phase="playing", status=None):
            nonlocal started
            if phase == "generating":
                percent = current / total * 100 if total else 0
                events.put((generating, (status or f"生成中 {int(current)}/{int(total)} 段", percent)))
                return
            self._playback_elapsed, self._playback_total = current, total
            if not started:
                started = True
                events.put((playing, (timeline,)))

        player = self.player
        player.set_progress_callback(None if preview else progress)

        def run():
            error = tb = None
            try:
                if isinstance(score, MeasureAudition):
                    score.play(player)
                else:
                    player.play_score(score, parsed=parsed, on_timing=None if preview else on_timing)
            except Exception as e:
                import traceback
                error, tb = e, traceback.format_exc()
            events.put((None, (error, tb, preview)))

        def poll():
            # A cached song can emit hundreds of progress updates at once.
            # Only the latest generation status needs to be painted.
            pending = None
            while True:
                try:
                    callback, args = events.get_nowait()
                except Empty:
                    if pending:
                        generating(*pending)
                    self.root.after(24 if started else 35, poll)
                    return
                if callback is None:
                    self._on_play_finished(*args)
                    return
                if callback is generating:
                    pending = args
                else:
                    pending = None
                    callback(*args)

        self.play_thread = threading.Thread(target=run, daemon=True, name="score-playback")
        self.play_thread.start()
        self.root.after(15, poll)

    def _ensure_status_progress(self) -> None:
        """在状态栏显示嵌入的进度条（播放阶段）"""
        if self._status_progress_frame and self._status_progress_frame.winfo_exists():
            self._progress_status_var.set(self._progress_status_var.get())
            return
        self._status_progress_frame = ttk.Frame(self.status_frame)
        self._status_progress_frame.pack(side=tk.RIGHT, padx=(0, 15))
        ttk.Label(self._status_progress_frame, textvariable=self._progress_status_var, font=("", 9)).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Progressbar(self._status_progress_frame, variable=self.progress_var, maximum=100, length=self.theme.px(120)).pack(side=tk.LEFT)

    def _hide_status_progress(self) -> None:
        """隐藏状态栏中的嵌入进度条"""
        if self._status_progress_frame and self._status_progress_frame.winfo_exists():
            self._status_progress_frame.destroy()
            self._status_progress_frame = None

    def _start_playback_progress_poll(self) -> None:
        """启动播放进度轮询（主线程定时器，避免播放线程频繁 after 导致卡顿）"""
        self._stop_playback_progress_poll()
        last_position = None
        advanced_at = time.monotonic()
        last_document = None
        last_status = None
        excerpt = self._playback_content.rstrip("\n") != self._playback_document.rstrip("\n")

        def _poll():
            nonlocal last_position, advanced_at, last_document, last_status
            self._playback_progress_poll_id = None
            if not self.is_playing:
                return
            e, t = self._playback_elapsed, self._playback_total
            moved = e != last_position
            if moved:
                last_position = e
                advanced_at = time.monotonic()
            if t > 0 and moved:
                self.progress_var.set(e / t * 100)
            status = _("等待音频…") if time.monotonic() - advanced_at > .65 else _("播放中")
            display = f"{status} {e:.1f}s / {t:.1f}s"
            if display != last_status:
                self._progress_status_var.set(display)
                last_status = display
            if t > 0 and self._playback_timeline and (moved or last_document is not self._preview.document):
                last_document = self._preview.document
                bar = playing_bar(self._playback_timeline, e / t, actual_total=t)
                if bar and bar.position >= 0:
                    bar = bar._replace(position=bar.position + self._playback_offset)
                self._playback_bar_pos = bar.position if bar else -1
                self._preview.track(bar, excerpt=excerpt, source=self._playback_document)
            if self.is_playing:
                self._playback_progress_poll_id = self.root.after(24, _poll)

        self._playback_progress_poll_id = self.root.after(1, _poll)

    def _stop_playback_progress_poll(self) -> None:
        """停止播放进度轮询"""
        if self._playback_progress_poll_id is not None:
            try:
                self.root.after_cancel(self._playback_progress_poll_id)
            except tk.TclError:
                pass
            self._playback_progress_poll_id = None

    def _finish_audio(self) -> bool:
        """归还播放器。已取消任务的返回值及迟到错误不应再更新界面。"""
        self.player.set_progress_callback(None)
        self.is_playing = False
        self._exporting = False
        self.btn_play.config(state=tk.NORMAL)
        self.btn_play_segment.config(state=tk.NORMAL)
        self.btn_stop.config(state=tk.DISABLED)
        if hasattr(self, "_mix_slider"):
            self._mix_slider.state(["!disabled"])
        for index in self._audio_export_indices:
            self._audio_export_menu.entryconfig(index, state=tk.NORMAL)
        if self._progress_win:
            self._progress_win.close()
            self._progress_win = None
        if self._quitting:
            self.root.quit()
            return False
        if self._stopping:
            self._stopping = False
            self.progress_var.set(0)
            self.status_label.config(text=_("已停止"))
            if self._pending_preview:
                score, self._pending_preview = self._pending_preview, None
                self._preview_bar(score)
            return False
        return True

    def _on_play_finished(self, error: Exception | None = None, tb: str | None = None, preview: bool = False):
        self._listening = None
        if self._measure_editor:
            self._measure_editor.listen.config(text=_("试听合奏"))
        self._playback_bar_pos = None
        self._playback_timeline = None
        self._playback_content = ""
        self._playback_document = ""
        self._playback_offset = 0
        self._preview.track(None)
        self._stop_playback_progress_poll()
        self._hide_status_progress()
        self._schedule_highlights()
        if not self._finish_audio():
            return
        self.progress_var.set(0 if preview or error else 100)
        if preview:
            self.status_label.config(text=_("试听失败") if error else _("预览完成"))
        else:
            self.status_label.config(text=_("播放失败") if error else _("播放完成"))
        if error:
            self._show_audio_error(_("播放错误"), error, tb, preview=preview)

    def _on_stop(self):
        if not self.is_playing:
            return
        self._pending_preview = None
        self._stopping = True
        self.player.stop()
        self.btn_stop.config(state=tk.DISABLED)
        if self._progress_win:
            self._progress_win.disable_stop()
        self.status_label.config(text=_("已停止"))

    def run(self):
        def _grab_focus():
            self.root.lift()
            self.root.focus_force()
        self.root.after(100, _grab_focus)
        self.root.mainloop()


def main():
    from src.utils.i18n import _init_lang
    _init_lang()
    app = App()
    app.run()


if __name__ == "__main__":
    main()
