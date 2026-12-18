"""Modal print preview. Workers receive snapshots and return PIL images, never Tk widgets."""
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from src.core.parser import parse
from src.core.preprocessor import expand_imports
from src.ui import studio_theme as style
from src.utils import score_print
from src.utils.bar_editor import track_names
from src.utils.i18n import _
from src.utils.renderer import PreviewNotation
from src.utils.track_visibility import hidden_tracks


class PrintDialog(tk.Toplevel):
    def __init__(self, parent, theme, source, base_dir, path=None, document=None):
        super().__init__(parent)
        self.withdraw()
        self.title(_("打印谱") + "  ·  ASCII Choir")
        self.transient(parent)
        self.configure(bg=style.NAV)
        self.theme = theme
        self.source, self.base_dir = source, base_dir
        self.folder = path.parent if path else base_dir
        self.name = path.stem if path else _("未命名乐谱")
        self.notation = (document.notation if document and document.source == source
                         and r"\import{" not in source else None)
        self.plan = self._key = self._image = None
        self.index = self._revision = 0
        self._timer = self._poll = self._cancel = None
        self._running = False
        self._build()
        px = theme.px
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(px(842), int(sw * .95)), min(px(674), int(sh * .87))
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
        self.minsize(min(px(610), w), min(px(455), h))
        self.geometry(f"{w}x{h}+{max(0, min(x, sw - w))}+{max(0, min(y, sh - h - px(60)))}")
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", self._close)
        self.bind("<Prior>", lambda e: self.go(-1))
        self.bind("<Next>", lambda e: self.go(1))
        self.deiconify()
        self.grab_set()
        style._title_bar(self)
        self._refresh()

    def _build(self):
        px, theme = self.theme.px, self.theme
        side = ttk.Frame(self, padding=px(18))
        side.pack(side=tk.RIGHT, fill=tk.Y)
        buttons = ttk.Frame(side)
        buttons.pack(side=tk.BOTTOM, fill=tk.X)
        self.close = ttk.Button(buttons, text=_("取消"), style="Quiet.TButton", width=6,
                                command=self._close, cursor="hand2")
        self.close.pack(side=tk.LEFT)
        self.save = ttk.Button(buttons, text=_("导出"), style="Live.TButton", width=9,
                               command=self._export, cursor="hand2", state="disabled")
        self.save.pack(side=tk.RIGHT)
        ttk.Label(side, text=_("打印谱"), font=theme.font(19, "bold")).pack(anchor="w")
        ttk.Label(side, text="A4   ·   210 × 297 mm   ·   300 dpi",
                  foreground=style.MINT, font=theme.small).pack(anchor="w", pady=(px(3), px(15)))
        self.format = ttk.Combobox(side, state="readonly", width=22, font=theme.ui,
                                    values=(_("多页 PDF"), _("逐页 JPG")))
        self.format.current(0)
        self.format.pack(fill=tk.X)
        self.font_pt, self.extra = tk.StringVar(self, "8"), tk.StringVar(self, "2")
        self.controls = []
        self._traces = []
        for label, var, low, high in ((_("简谱字号 (pt)"), self.font_pt, 7, 16),
                                      (_("音符间距最多增加 (mm)"), self.extra, 0, 6)):
            ttk.Label(side, text=label, font=theme.small).pack(anchor="w", pady=(px(12), px(4)))
            field = ttk.Spinbox(side, from_=low, to=high, increment=.5, textvariable=var, font=theme.ui)
            field.pack(fill=tk.X)
            self.controls.append(field)
            self._traces.append((var, var.trace_add("write", self._refresh)))
        ttk.Label(side, text=_("0 保留原间距。小节在换行时保持完整。"), font=theme.small,
                  foreground=style.MUTED, wraplength=px(230)).pack(anchor="w", pady=px(8))
        self.visible_only = tk.BooleanVar(self, False)
        visible = ttk.Checkbutton(side, text=_("仅导出预览中可见的声部"), variable=self.visible_only,
                                  cursor="hand2", command=self._refresh)
        visible.pack(anchor="w", pady=px(4))
        self.controls.append(visible)
        self.message = ttk.Label(side, width=1, font=theme.small, wraplength=px(232), justify="left")
        self.message.pack(fill=tk.X, pady=px(10))
        nav = tk.Frame(self, background=style.NAV, pady=px(8))
        nav.pack(side=tk.BOTTOM, fill=tk.X)
        inner = tk.Frame(nav, background=style.NAV)
        inner.pack()
        self.prev = ttk.Button(inner, text="‹", style="Live.TButton", width=3, state="disabled",
                               cursor="hand2", command=lambda: self.go(-1))
        self.prev.pack(side=tk.LEFT)
        self.page = tk.Label(inner, bg=style.NAV, fg=style.TEXT, font=theme.ui, width=14)
        self.page.pack(side=tk.LEFT, padx=px(4))
        self.next = ttk.Button(inner, text="›", style="Live.TButton", width=3, state="disabled",
                               cursor="hand2", command=lambda: self.go(1))
        self.next.pack(side=tk.LEFT)
        self.canvas = tk.Canvas(self, bg=style.NAV, highlightthickness=0, width=1, height=1)
        self.canvas.pack(fill=tk.BOTH, expand=True, padx=px(10), pady=(px(14), 0))
        self.canvas.bind("<Configure>", self._refresh)
        self.canvas.bind("<MouseWheel>", lambda e: self.go(-1 if e.delta > 0 else 1))

    def _message(self, text, error=False):
        self.message.configure(text=text, foreground=style.CORAL if error else style.MUTED)

    def go(self, step):
        if self.plan and not self._cancel:
            index = max(0, min(self.index + step, len(self.plan.pages) - 1))
            if self.index != index:
                self.index = index
                self._refresh(delay=10)
        return "break"

    def _refresh(self, *_args, delay=120):
        if self._cancel:
            return
        self.save.state(["disabled"])
        self._revision += 1
        if self._timer:
            self.after_cancel(self._timer)
        self._timer = self.after(delay, self._preview)

    def _preview(self):
        self._timer = None
        if self._running or self._cancel:
            return
        try:
            key = float(self.font_pt.get()), float(self.extra.get()), self.visible_only.get()
        except ValueError:
            self._message(_("请输入有效的字号和间距。"), True)
            return
        canvas_size = max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height())
        source, base_dir, title = self.source, self.base_dir, self.name
        notation = self.notation
        previous = self.plan if key == self._key else None
        revision, index = self._revision, self.index
        self._running = True
        self._message(_("正在排版…"))
        result = SimpleQueue()

        def build():
            try:
                notes = notation or PreviewNotation(parse(expand_imports(source, base_dir)))
                hidden = hidden_tracks(source) if key[2] else ()
                plan = previous or score_print.make_plan(notes, title, track_names(source),
                                                         font_pt=key[0], extra_mm=key[1], hidden=hidden)
                i = min(index, len(plan.pages) - 1)
                thumb = plan.render(i)
                thumb.thumbnail(canvas_size, getattr(Image, "Resampling", Image).LANCZOS)
                result.put((notes, plan, i, thumb))
            except Exception as error:
                result.put(str(error))

        def poll():
            self._poll = None
            try:
                value = result.get_nowait()
            except Empty:
                self._poll = self.after(30, poll)
                return
            self._running = False
            if self._revision != revision:
                if self._timer is None:
                    self._preview()
                return
            if isinstance(value, str):
                self._message(value, True)
                return
            self.notation, self.plan, self.index, thumb = value
            self._key = key
            self._image = ImageTk.PhotoImage(thumb, master=self)
            self.canvas.delete("all")
            self.canvas.create_image(canvas_size[0] // 2, canvas_size[1] // 2, image=self._image)
            count = len(self.plan.pages)
            self.page.config(text=f"{self.index + 1}   /   {count}")
            self.prev.state(["!disabled" if self.index else "disabled"])
            self.next.state(["!disabled" if self.index + 1 < count else "disabled"])
            bars = self.plan.pages[self.index]
            self._message(_("第 {a}–{b} 小节").format(a=bars[0].first, b=bars[-1].last))
            self.save.state(["!disabled"])

        Thread(target=build, daemon=True, name="print-preview").start()
        self._poll = self.after(25, poll)

    def _export(self):
        plan = self.plan
        jpeg = self.format.current() == 1
        suffix = ".jpg" if jpeg else ".pdf"
        path = filedialog.asksaveasfilename(parent=self, title=_("导出打印谱"),
            initialdir=str(self.folder), initialfile=self.name + suffix, defaultextension=suffix,
            filetypes=[("JPEG", "*.jpg *.jpeg")] if jpeg else [("PDF", "*.pdf")])
        if not path:
            return
        chosen = path = Path(path)
        if path.suffix.lower() not in ((".jpg", ".jpeg") if jpeg else (".pdf",)):
            path = path.with_suffix(suffix)
        paths = score_print.output_paths(path, len(plan.pages))
        existing = sum(target.exists() for target in paths)
        if existing and (len(paths) > 1 or paths[0] != chosen):
            if not messagebox.askyesno(_("导出打印谱"), _("将覆盖 {n} 个已有文件，是否继续？").format(n=existing),
                                       parent=self):
                return
        for control in [*self.controls, self.format, self.save, self.prev, self.next]:
            control.state(["disabled"])
        cancel = self._cancel = Event()
        result = SimpleQueue()
        self._message(_("正在导出…"))

        def save():
            try:
                score_print.export(plan, path, overwrite=bool(existing), cancelled=cancel.is_set,
                                   progress=lambda i, n: result.put(("progress", f"{i} / {n}")))
            except InterruptedError:
                result.put(("cancelled", ""))
            except Exception as error:
                result.put(("error", str(error)))
            else:
                result.put(("done", str(paths[0] if len(paths) == 1 else paths[0].parent)))

        def poll():
            self._poll = None
            while True:
                try:
                    kind, value = result.get_nowait()
                except Empty:
                    self._poll = self.after(45, poll)
                    return
                if kind == "progress":
                    self._message(_("正在导出…") + "  " + value)
                    continue
                self._cancel = None
                if kind == "error":
                    for control in [*self.controls, self.format, self.save]:
                        control.state(["!disabled"])
                    self.prev.state(["!disabled" if self.index else "disabled"])
                    self.next.state(["!disabled" if self.index + 1 < len(plan.pages) else "disabled"])
                    self._message(value, True)
                    return
                self.destroy()
                if kind == "done":
                    messagebox.showinfo(_("导出成功"), _("已保存到 {path}").format(path=value), parent=self.master)
                return

        Thread(target=save, name="print-export", daemon=True).start()
        self._poll = self.after(45, poll)

    def _close(self, event=None):
        if self._cancel:
            self._cancel.set()
        else:
            self.destroy()
        return "break"

    def destroy(self):
        if self._cancel:
            self._cancel.set()
        for variable, token in self._traces:
            variable.trace_remove("write", token)
        self._traces.clear()
        for timer in (self._timer, self._poll):
            if timer:
                self.after_cancel(timer)
        self._image = self.notation = self.plan = None
        super().destroy()
        self.font_pt = self.extra = self.visible_only = None
