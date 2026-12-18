"""Synthesizer V 工程导出、桌面编辑器分轨导入和插件试听。"""
from functools import partial
import os
from pathlib import Path
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from src.core.preprocessor import expand_imports
from src.ui.autocomplete import SV_GUMI_LYRICS, SV_TETO_LYRICS
from src.utils.i18n import _
from src.voice import synthv, synthv_live, synthv_project, teto_bank


def _preview_live(tracks, stop: threading.Event, on_status) -> None:
    """编辑器独立播放人声，不占用本地音频设备或启动 VST3。"""
    duration = max(start + length for track in tracks
                   for start, length, midi, *_ in track.notes if midi is not None)
    session = synthv_live.play(
        tracks, duration_seconds=duration, should_stop=stop.is_set, on_status=on_status,
    )
    try:
        if on_status:
            on_status("SynthV · " + _("正在试听…"))
        while not stop.is_set() and 0 <= session.position() < duration:
            stop.wait(0.04)
    finally:
        session.stop()


def _preview(score: str, base_dir: Path, stop: threading.Event, *, audition=False, classic=False, on_status=None) -> None:
    from src.voice.lyrics_synth import render_vocals, synthesize_acappella

    if stop.is_set():
        return
    if audition:
        track, = synthv_project.score_tracks(score, str(base_dir))
        audio = synthv.audition(track, should_stop=stop.is_set, on_progress=on_status)
    else:
        tracks = []
        if not classic and synthv_live.connected():
            tracks = synthv_project.score_tracks(score, str(base_dir))
        if tracks:
            if not synthv._stem_file(tracks).is_file():
                return _preview_live(tracks, stop, on_status)
            # 与主播放器一样优先使用已导入的分轨。这里只听 SynthV 声部。
            result = render_vocals(tracks, sample_rate=44100, should_stop=stop.is_set, on_status=on_status)
        else:
            result = synthesize_acappella(
                expand_imports(score, base_dir), sample_rate=44100, should_stop=stop.is_set,
                voice_id_override="teto" if classic else None, on_status=on_status,
            )
        if not result:
            if stop.is_set():
                return
            raise synthv.SynthVError(_(r"请在当前简谱的旋律上方添加 \lyrics 歌词，或先试听示例。"))
        audio = result[0]
    if stop.is_set():
        return
    if on_status:
        on_status(_("正在试听…"))
    import sounddevice as sd
    with sd.OutputStream(samplerate=44100, channels=2, dtype="float32") as stream:
        for start in range(0, len(audio), 2048):
            if stop.is_set():
                stream.abort()
                break
            stream.write(audio[start:start + 2048, None].repeat(2, axis=1))


class SynthVDialog(tk.Toplevel):
    def __init__(self, parent: tk.Tk, score: str, base_dir: Path, current_file: Path | None, *,
                 needs_setup=False, on_play=None):
        super().__init__(parent)
        self.title("Synthesizer V")
        self.transient(parent)
        self.resizable(False, False)
        self._stop = threading.Event()
        self._timer = None
        self._watch = None
        self._live_timer = None
        self._rows = {}
        self._score = score
        self._on_play = on_play
        self._base_dir = base_dir
        self._folder = current_file.parent if current_file else base_dir
        self._stem = current_file.stem if current_file else "vocals"
        # Tk 的英寸单位会跟随系统缩放，96 DPI 时分别为 480 和 300 像素。
        wrap = min(max(480, round(self.winfo_fpixels("5i"))), round(self.winfo_screenwidth() * 0.85))

        main = ttk.Frame(self, padding=16)
        main.pack(fill=tk.BOTH, expand=True)
        if needs_setup:
            ttk.Label(main, text=_("这份简谱还没有可用的 AI 歌声。"), font="TkHeadingFont").pack(anchor=tk.W)
            if teto_bank.is_installed():
                self._classic = ttk.Button(
                    main, text=_("先用免费 Teto 试听所有声部（非 AI）"),
                    command=partial(self._play, score, classic=True),
                )
                self._classic.pack(anchor=tk.W, pady=(6, 0))
            ttk.Separator(main).pack(fill=tk.X, pady=10)
        if os.name == "nt":
            line = ttk.Frame(main)
            line.pack(fill=tk.X)
            ttk.Label(line, text="SynthV  /  WAV", font="TkHeadingFont").pack(side=tk.LEFT)
            self._live_state = ttk.Label(line)
            self._live_state.pack(side=tk.LEFT, padx=10)
            ttk.Button(line, text=_("准备并打开工程目录"), command=self._setup_live).pack(side=tk.RIGHT)
            ttk.Label(
                main, wraplength=wrap, justify=tk.LEFT,
                text=_("打开 ASCII Choir WAV.svp，重新扫描脚本并运行 ASCII Choir Live。点「获取 WAV 并播放」，再到 SV 的「渲染」面板点「导出为文件」。"),
            ).pack(anchor=tk.W, pady=(4, 0))
            wav_line = ttk.Frame(main)
            wav_line.pack(fill=tk.X, pady=(7, 0))
            self._wav_button = ttk.Button(
                wav_line, text=_("获取 WAV 并播放"), style="Play.TButton",
                command=partial(self._play, score, receive=True),
            )
            self._wav_button.pack(side=tk.LEFT)
            self._wav_label = ttk.Label(wav_line)
            self._wav_label.pack(side=tk.LEFT, padx=10)
            self._update_wav_label()
            ttk.Separator(main).pack(fill=tk.X, pady=9)
        ttk.Label(main, text=_("桌面编辑器（无需插件）"), font="TkHeadingFont").pack(anchor=tk.W)
        ttk.Label(
            main, wraplength=wrap, justify=tk.LEFT,
            text=_("导出 .svp，在编辑器中将 sv:teto 和 sv:gumi 分轨渲染为 WAV，保留曲首静音。按轨名导入后即可播放。改词或改曲后请重新导入。"),
        ).pack(anchor=tk.W, pady=6)
        self._actions = ttk.Frame(main)
        self._actions.pack(anchor=tk.W)
        actions = [
            (_("导出为 .svp..."), self._export),
            (_("导入分轨 WAV"), self._stems),
            (_("解除导入"), partial(self._stems, clear=True)),
        ]
        for name, action in actions:
            ttk.Button(self._actions, text=name, command=action).pack(side=tk.LEFT, padx=(0, 5))
        self._acappella = ttk.Button(self._actions, text=_("清唱当前简谱"), command=partial(self._play, score))
        self._acappella.pack(side=tk.LEFT)
        if os.name == "nt":
            self._live_poll()
        self._auto = tk.BooleanVar(self, True)
        ttk.Checkbutton(
            main, variable=self._auto, command=self._cancel_watch,
            text=_("导出后自动接收同目录下匹配的新分轨（请保持此窗口打开）"),
        ).pack(anchor=tk.W, pady=(6, 0))

        ttk.Separator(main).pack(fill=tk.X, pady=12)
        ttk.Label(main, text="Synthesizer V Studio Pro 1", font="TkHeadingFont").pack(anchor=tk.W)
        ttk.Label(
            main, wraplength=wrap, justify=tk.LEFT,
            text=_("请先激活 Studio Pro 1 和对应声库。每位歌手试唱成功后，播放时才会自动调用 VST3。"),
        ).pack(anchor=tk.W, pady=(6, 12))

        files = ttk.Frame(main)
        files.pack(fill=tk.X)
        files.columnconfigure(0, weight=1)
        ttk.Label(files, text="VST3 · Windows x64").grid(row=0, column=0, sticky=tk.W)
        self._plugin = ttk.Label(files)
        self._plugin.grid(row=0, column=1, padx=10)
        self._refresh_btn = ttk.Button(files, text=_("刷新状态"), command=self._refresh)
        self._refresh_btn.grid(row=0, column=2, columnspan=2, sticky=tk.E)

        singers = [("sv:teto", _("重音 Teto") + " AI", SV_TETO_LYRICS), ("sv:gumi", "GUMI AI", SV_GUMI_LYRICS)]
        for index, (voice, name, lyrics) in enumerate(singers):
            row = 3 * index + 2
            example = lyrics + "\n& | 1 3 5 - |"
            ttk.Separator(files).grid(row=row - 1, columnspan=4, sticky=tk.EW, pady=10)
            ttk.Label(files, text=name, font="TkHeadingFont").grid(row=row, column=0, sticky=tk.W)
            state = ttk.Label(files)
            state.grid(row=row, column=1, padx=10)
            play = ttk.Button(files, text=_("试唱并启用"), command=partial(self._play, example, audition=True))
            play.grid(row=row, column=2, sticky=tk.EW, padx=(0, 5))
            copy = ttk.Button(files, text=_("复制示例"), command=partial(self._copy, example))
            copy.grid(row=row, column=3, sticky=tk.EW)
            ttk.Label(files, text=example, font="TkFixedFont").grid(row=row + 1, columnspan=4, sticky=tk.W)
            self._rows[voice] = (state, play)

        ttk.Separator(main).pack(fill=tk.X, pady=12)
        ttk.Button(main, text=_("关闭"), command=self.destroy).pack(side=tk.RIGHT)
        self._cancel = ttk.Button(main, text=_("停止"), command=self._stop_preview, state=tk.DISABLED)
        self._cancel.pack(side=tk.RIGHT, padx=5)
        self._status = ttk.Label(main, wraplength=round(wrap * 300 / 480))
        self._status.pack(side=tk.LEFT)
        self._refresh()
        self.bind("<Escape>", lambda _: self.destroy())
        self.grab_set()
        self.focus_set()

    def _setup_live(self):
        try:
            project = synthv_live.install()
            os.startfile(str(project.parent))
        except (OSError, synthv.SynthVError) as exc:
            messagebox.showerror(_("桌面联动试听"), str(exc), parent=self)
            return
        self._status.config(text=_("请打开 ASCII Choir WAV.svp，重新扫描脚本并运行 ASCII Choir Live。"))

    def _update_wav_label(self):
        if not hasattr(self, "_wav_label"):
            return
        try:
            tracks = synthv_project.score_tracks(self._score, str(self._base_dir))
            count = len(tracks) if tracks and synthv._stem_file(tracks).is_file() else 0
        except Exception:
            count = 0  # Editing an incomplete score must not block device setup.
        self._wav_label.config(text=_("已就绪 · {count} 轨本地人声").format(count=count) if count else _("尚无匹配分轨"))

    def _live_poll(self):
        connected = synthv_live.connected()
        ready = synthv_live.wav_connected()
        self._live_state.config(text=_("已连接") if ready else _("仅试听") if connected else _("未连接"))
        self._wav_button.config(state=tk.NORMAL if self._timer is None and ready else tk.DISABLED)
        self._acappella.config(text=("SynthV · " if connected else "") + _("清唱当前简谱"))
        self._live_timer = self.after(1000, self._live_poll)

    def _refresh(self):
        plugin = synthv.plugin_path() is not None
        self._plugin.config(text=_("已检测到") if plugin else _("未检测到"))
        for voice, (state, play) in self._rows.items():
            present = synthv.database_path(voice) is not None
            ready = plugin and synthv.verified(voice)
            state.config(text=_("已启用") if ready else _("未试唱") if present else _("未检测到"))
            play.config(text=_("重新试唱") if ready else _("试唱并启用"),
                        state=tk.NORMAL if plugin and present else tk.DISABLED)

    def _copy(self, example: str):
        self.clipboard_clear()
        self.clipboard_append(example)
        if self._timer is None:
            self._status.config(text=_("已复制示例，可粘贴到空白简谱。"))

    def _play(self, score: str, *, audition=False, classic=False, receive=False):
        if self._timer is not None:
            return
        stop = self._stop
        stop.clear()
        base_dir = self._base_dir
        buttons = [self._refresh_btn, *self._actions.winfo_children()]
        if hasattr(self, "_wav_button"):
            buttons.append(self._wav_button)
        if hasattr(self, "_classic"):
            buttons.append(self._classic)
        for button in buttons:
            button.config(state=tk.DISABLED)
        for _label, play in self._rows.values():
            play.config(state=tk.DISABLED)
        self._cancel.config(state=tk.NORMAL)
        status = _("正在合成并试听…")
        if receive:
            self._cancel_watch()
            status = _("正在向 SynthV 发送人声音符…")
        self._status.config(text=status)
        error = None

        def report(message):
            nonlocal status
            status = message

        def work():
            nonlocal error
            try:
                if receive:
                    tracks = synthv_project.score_tracks(score, str(base_dir))
                    synthv_live.receive_wav(tracks, stop, report)
                else:
                    _preview(score, base_dir, stop, audition=audition, classic=classic, on_status=report)
            except Exception as exc:
                error = str(exc) or type(exc).__name__

        def poll():
            if worker.is_alive():
                if not stop.is_set():
                    self._status.config(text=status)
                self._timer = self.after(100, poll)
                return
            self._timer = None
            self._cancel.config(state=tk.DISABLED)
            for button in buttons:
                button.config(state=tk.NORMAL)
            self._refresh()
            if stop.is_set():
                self._status.config(text=_("已停止"))
            elif error:
                self._status.config(text=_("导入失败") if receive else _("试听失败"))
                messagebox.showerror(_("导入失败") if receive else _("试听失败"), error, parent=self)
            elif receive:
                self._update_wav_label()
                self._status.config(text=_("已导入分轨，播放将直接使用这些人声。"))
                if self._on_play:
                    self.destroy()
                    self.master.after_idle(self._on_play)
            else:
                self._status.config(text=_("试听完成"))

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        self._timer = self.after(100, poll)

    def _stop_preview(self):
        self._stop.set()
        self._cancel.config(state=tk.DISABLED)
        self._status.config(text=_("正在停止试听…"))

    def _export(self):
        filename = filedialog.asksaveasfilename(
            parent=self, title=_("导出为 .svp..."), defaultextension=".svp",
            filetypes=[("Synthesizer V", "*.svp")],
            initialdir=str(self._folder), initialfile=self._stem + ".svp",
        )
        if not filename:
            return
        path = Path(filename)
        if path.suffix.lower() != ".svp":
            messagebox.showerror(_("导出失败"), _("请选择扩展名为 .svp 的文件。"), parent=self)
            return
        try:
            tracks = synthv_project.export_score(self._score, str(self._base_dir), path)
        except Exception as exc:
            messagebox.showerror(_("导出失败"), str(exc), parent=self)
            return
        self._folder = path.parent
        self._cancel_watch()
        if self._auto.get():
            self._status.config(text=_("等待分轨渲染，文件名不匹配时可手动导入。"))
            self._watch = self.after(1200, self._receive, path, tracks)
        messagebox.showinfo(_("导出成功"), _("已保存到 {path}").format(path=path), parent=self)

    def _cancel_watch(self):
        if self._watch is not None:
            self.after_cancel(self._watch)
            self._watch = None
            self._status.config(text="")

    def _receive(self, path, tracks, previous=None):
        self._watch = None
        try:
            paths = synthv_project.find_renders(path, tracks)
            snapshot = [(p, p.stat().st_size, p.stat().st_mtime_ns) for p in paths]
            # Wait for two identical observations so we don't import a partial WAV.
            if paths and snapshot == previous and self._timer is None:
                synthv.import_stems(tracks, paths)
                self._update_wav_label()
                self._status.config(text=_("已导入分轨，播放将直接使用这些人声。"))
                return
        except (OSError, synthv.SynthVError):
            self._status.config(text=_("未能自动接收，请在渲染完成后手动导入。"))
            return
        self._watch = self.after(1200, self._receive, path, tracks, snapshot)

    def _stems(self, *, clear: bool = False):
        self._cancel_watch()
        try:
            tracks = synthv_project.score_tracks(self._score, str(self._base_dir))
            if not tracks:
                raise ValueError(_("请先在简谱中指定 sv:teto 或 sv:gumi。"))
            if clear:
                synthv.clear_stems(tracks)
                self._update_wav_label()
                self._status.config(text=_("已解除导入，保留原始 WAV 文件。"))
                return
            folder = self._folder
            paths = []
            for index, track in enumerate(tracks, 1):
                title = _("选择 {name} 的 WAV（{index}/{count}）").format(
                    name=synthv_project.track_name(track), index=index, count=len(tracks),
                )
                filename = filedialog.askopenfilename(
                    parent=self, title=title, initialdir=str(folder), filetypes=[("WAV", "*.wav")],
                )
                if not filename:
                    return
                paths.append(Path(filename))
                folder = paths[-1].parent
            synthv.import_stems(tracks, paths)
            self._update_wav_label()
            self._folder = folder
            self._status.config(text=_("已导入分轨，播放将直接使用这些人声。"))
        except Exception as exc:
            messagebox.showerror(_("解除导入") if clear else _("导入失败"), str(exc), parent=self)

    def destroy(self):
        self._stop.set()
        self._cancel_watch()
        if self._live_timer is not None:
            self.after_cancel(self._live_timer)
        if self._timer is not None:
            self.after_cancel(self._timer)
        super().destroy()
        # The widget tree contains cycles. Release its Tcl variable here so
        # a subsequent score-rendering thread cannot finalize it off Tk's thread.
        self._auto = None
