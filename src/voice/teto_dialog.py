"""重音 Teto 日语声库安装与清唱试听。"""
from functools import partial
from pathlib import Path
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable
import webbrowser

from src.core.preprocessor import expand_imports
from src.ui.autocomplete import TETO_LYRICS
from src.utils.i18n import _
from src.voice import teto_bank


EXAMPLE = TETO_LYRICS + "\n& | 1_ 2_ 3 5 3 |"


def _preview(score: str, base_dir: Path, stop: threading.Event) -> None:
    import sounddevice as sd
    from src.voice.lyrics_synth import synthesize_acappella

    score = expand_imports(score, base_dir)
    result = synthesize_acappella(score, sample_rate=44100, voice_id_override="teto")
    if stop.is_set():
        return
    if not result:
        raise ValueError(_(r"请在当前简谱的旋律上方添加 \lyrics 歌词，或先试听示例。"))
    audio = result[0]
    # 使用独立的流，关闭试听时不影响主窗口的播放。
    with sd.OutputStream(samplerate=44100, channels=2, dtype="float32") as stream:
        for start in range(0, len(audio), 2048):
            if stop.is_set():
                stream.abort()
                break
            stream.write(audio[start:start + 2048, None].repeat(2, axis=1))


class TetoDialog(tk.Toplevel):
    def __init__(self, parent: tk.Tk, score: str, base_dir: Path):
        super().__init__(parent)
        self.title(_("重音 Teto"))
        self.transient(parent)
        self.resizable(False, False)
        self._stop = threading.Event()
        self._timer = None
        self._base_dir = base_dir

        main = ttk.Frame(self, padding=16)
        main.pack(fill=tk.BOTH, expand=True)
        header = ttk.Frame(main)
        header.pack(fill=tk.X)
        ttk.Label(header, text=_("重音 Teto · UTAU 日语单独音"), font="TkHeadingFont").pack(side=tk.LEFT)
        self._state = ttk.Label(header)
        self._state.pack(side=tk.RIGHT)
        ttk.Label(main, text=_("安装官方免费声库后，可直接在简谱中离线合成歌声。")).pack(anchor=tk.W, pady=(6, 0))
        ttk.Label(main, text=_("本地安装请选择 TETO-tandoku-100619.zip 或其解压目录。")).pack(anchor=tk.W)

        actions = ttk.Frame(main)
        actions.pack(fill=tk.X, pady=(10, 6))
        self._download = ttk.Button(actions, command=self._install)
        self._zip = ttk.Button(actions, text=_("选择 ZIP"), command=self._choose_zip)
        self._folder = ttk.Button(actions, text=_("选择目录"), command=self._choose_directory)
        for btn in (self._download, self._zip, self._folder):
            btn.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))

        links = ttk.Frame(main)
        links.pack(fill=tk.X)
        for label, url in ((_("官方声库说明"), teto_bank.HOMEPAGE), (_("使用条款"), teto_bank.GUIDELINES)):
            ttk.Button(links, text=label, command=partial(webbrowser.open, url)).pack(side=tk.LEFT, padx=(0, 4))

        example = ttk.LabelFrame(main, text=_("简谱示例"), padding=10)
        example.pack(fill=tk.X, pady=14)
        ttk.Label(example, text=EXAMPLE, font="TkFixedFont", justify=tk.LEFT).pack(anchor=tk.W)
        ttk.Label(example, text=_("用 / 分隔日语音节，歌词和旋律之间不留空行。")).pack(anchor=tk.W, pady=(6, 10))
        ttk.Button(example, text=_("复制示例"), command=self._copy).pack(side=tk.LEFT, padx=(0, 4))
        self._demo = ttk.Button(example, text=_("试听示例"), command=lambda: self._play(EXAMPLE))
        self._demo.pack(side=tk.LEFT, padx=(0, 4))
        self._current = ttk.Button(example, text=_("清唱当前简谱"), command=lambda: self._play(score))
        self._current.pack(side=tk.LEFT, padx=(0, 4))
        self._cancel = ttk.Button(example, text=_("停止"), command=self._stop_preview)
        self._cancel.pack(side=tk.LEFT)

        footer = ttk.Frame(main)
        footer.pack(fill=tk.X)
        self._status = ttk.Label(footer)
        self._status.pack(side=tk.LEFT)
        ttk.Button(footer, text=_("关闭"), command=self.destroy).pack(side=tk.RIGHT)
        self._refresh()
        self.bind("<Escape>", lambda _: self.destroy())
        self.grab_set()
        self.focus_set()

    def _refresh(self):
        ready = teto_bank.is_installed()
        self._state.config(text=_("已安装") if ready else _("未安装"))
        self._download.config(text=_("重新下载安装") if ready else _("从官网下载安装"))
        for btn in (self._download, self._zip, self._folder):
            btn.config(state=tk.NORMAL)
        for btn in (self._demo, self._current):
            btn.config(state=tk.NORMAL if ready else tk.DISABLED)
        self._cancel.config(state=tk.DISABLED)
        self._status.config(text=_("可以试听，或返回编辑器播放。") if ready else _("请先阅读使用条款并安装声库。"))

    def _copy(self):
        self.clipboard_clear()
        self.clipboard_append(EXAMPLE)
        if self._timer is None:
            self._status.config(text=_("已复制示例，可粘贴到空白简谱。"))

    def _choose_zip(self):
        path = filedialog.askopenfilename(parent=self, title=_("选择重音 Teto 单独音"), filetypes=[(_("ZIP 压缩包"), "*.zip")])
        if path:
            self._install(Path(path))

    def _choose_directory(self):
        path = filedialog.askdirectory(parent=self, title=_("选择重音 Teto 单独音解压目录"), mustexist=True)
        if path:
            self._install(Path(path))

    def _install(self, source: Path | None = None):
        status = _("正在安装本地声库…") if source else _("正在下载，关闭窗口后仍会继续安装。")
        self._run(partial(teto_bank.install, source), status)

    def _play(self, score: str):
        self._stop.clear()
        self._cancel.config(state=tk.NORMAL)
        self._run(partial(_preview, score, self._base_dir, self._stop), _("正在合成并试听…"), preview=True)

    def _stop_preview(self):
        self._stop.set()
        self._cancel.config(state=tk.DISABLED)
        self._status.config(text=_("正在停止试听…"))

    def _run(self, task: Callable[[], None], status: str, preview: bool = False):
        """工作线程只处理声库和音频，UI 由主线程轮询更新。"""
        for btn in (self._download, self._zip, self._folder, self._demo, self._current):
            btn.config(state=tk.DISABLED)
        self._status.config(text=status)
        error = None

        def work():
            nonlocal error
            try:
                task()
            except Exception as exc:
                error = str(exc) or type(exc).__name__

        def poll():
            if worker.is_alive():
                self._timer = self.after(100, poll)
                return
            self._timer = None
            self._refresh()
            if preview and self._stop.is_set():
                self._status.config(text=_("已停止"))
            elif error:
                messagebox.showerror(_("试听失败") if preview else _("安装失败"), error, parent=self)
            elif preview:
                self._status.config(text=_("试听完成"))

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        self._timer = self.after(100, poll)

    def destroy(self):
        self._stop.set()
        if self._timer is not None:
            self.after_cancel(self._timer)
        super().destroy()
