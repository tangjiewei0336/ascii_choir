"""Tk styling shared by the editor and its tool panels."""
import sys
import tkinter as tk
from tkinter import font as tkfont, ttk

from src.ui.studio_icons import icon

NAV = "#0b131e"
PANEL = "#141f2f"
SURFACE = "#101925"
EDGE = "#293b50"
TEXT = "#e4eef8"
MUTED = "#9bafc6"
MINT = "#61e2cf"
INK = "#08232a"
ACTIVE = "#153846"
HOVER = "#1d3044"
LILAC = "#bca6ff"
GOLD = "#ffc67f"
CORAL = "#ff8797"


def enable_dpi_awareness():
    """Ask Windows for physical pixels before Tk creates the first window."""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        ctypes.windll.user32.SetProcessDPIAware()


def display_scale(root):
    # Aqua provides logical coordinates even on Retina screens.
    if root.tk.call("tk", "windowingsystem") == "aqua":
        return 1.0
    return max(1.0, round(root.winfo_fpixels("1i") / 96, 2))


def _title_bar(root):
    if sys.platform == "win32":
        import ctypes
        try:
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
            flag = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 20, ctypes.byref(flag), ctypes.sizeof(flag)
            )
        except (AttributeError, OSError):
            pass


class Scrollbar(ttk.Scrollbar):
    """Blend the thumb into its track while the entire document is visible."""

    def set(self, first, last):
        disabled = float(first) <= 0 and float(last) >= 1
        self.state(["disabled" if disabled else "!disabled"])
        super().set(first, last)


class StudioTheme:
    def __init__(self, root):
        self.root = root
        self.scale = display_scale(root)
        self._images = {}
        families = set(tkfont.families(root))
        self.family = next((name for name in (
            "Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", "Segoe UI",
        ) if name in families), tkfont.nametofont("TkDefaultFont").actual("family"))
        self.ui = self.font(14)
        self.small = self.font(13)
        self.strong = self.font(14, "bold")
        self._styles()
        root.configure(bg=NAV)
        root.after_idle(_title_bar, root)

    def px(self, value):
        return max(1, round(value * self.scale))

    def font(self, size, weight="normal"):
        return (self.family, -self.px(size), weight)

    def image(self, name, size=17, color=MUTED):
        key = (name, size, color)
        if key not in self._images:
            self._images[key] = icon(self.root, name, self.px(size), color)
        return self._images[key]

    def size_window(self):
        root = self.root
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        width = min(self.px(1400), int(sw * .94))
        height = min(self.px(810), int(sh * .84))
        root.minsize(min(width, self.px(760)), min(height, self.px(510)))
        x, y = (sw - width) // 2, max(0, (sh - height - self.px(80)) // 2)
        root.geometry(f"{width}x{height}+{x}+{y}")

    def _styles(self):
        s = ttk.Style(self.root)
        s.theme_use("clam")
        p = self.px
        s.configure(".", background=PANEL, foreground=TEXT, font=self.ui,
                    bordercolor=EDGE, darkcolor=EDGE, lightcolor=EDGE,
                    troughcolor=NAV, selectbackground=ACTIVE, selectforeground=MINT,
                    focuscolor=MINT)
        s.map(".", foreground=[("disabled", "#788da4")],
              background=[("active", HOVER)])
        s.configure("TLabel", background=PANEL, foreground=TEXT)
        s.configure("TLabelframe.Label", foreground=MINT)
        s.configure("TSeparator", background=EDGE)
        s.configure("TCheckbutton", indicatorbackground=NAV, indicatormargin=(0, 0, p(6), 0),
                    indicatorsize=p(13), font=self.small, foreground=MUTED)
        s.map("TCheckbutton", indicatorbackground=[("selected", MINT)],
              foreground=[("selected", MINT), ("active", TEXT)])
        for widget in ("TEntry", "TCombobox", "TSpinbox"):
            s.configure(widget, fieldbackground=NAV, foreground=TEXT, insertcolor=MINT,
                        arrowcolor=MUTED, padding=p(4))
            s.map(widget, fieldbackground=[("readonly", NAV), ("disabled", SURFACE)],
                  foreground=[("readonly", TEXT), ("disabled", MUTED)])
        s.configure("Treeview", fieldbackground=SURFACE, rowheight=p(26))
        s.layout("Files.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        s.layout("Files.Treeview.Item", [
            ("Treeitem.padding", {"sticky": "nswe", "children": [
                ("Treeitem.image", {"side": "left", "sticky": ""}),
                ("Treeitem.text", {"side": "left", "sticky": ""}),
            ]}),
        ])
        s.configure("Files.Treeview", background=NAV, fieldbackground=NAV, foreground="#bfd1e6",
                    rowheight=p(32), indent=0, borderwidth=0)
        s.configure("Files.Treeview.Item", padding=(p(7), 0))
        s.map("Files.Treeview", background=[("selected", ACTIVE)], foreground=[("selected", MINT)])
        s.configure("Horizontal.TProgressbar", background=MINT, thickness=p(6))
        s.configure("Mix.Horizontal.TScale", background=MINT, troughcolor=EDGE,
                    lightcolor=MINT, darkcolor=MINT, bordercolor=NAV, sliderlength=p(12),
                    sliderthickness=p(12), gripcount=0)
        s.map("Mix.Horizontal.TScale", background=[("disabled", MUTED), ("active", TEXT)])
        for axis in ("Vertical", "Horizontal"):
            style = f"{axis}.TScrollbar"
            s.layout(style, [(f"{axis}.Scrollbar.trough", {"sticky": "nswe", "children": [
                (f"{axis}.Scrollbar.thumb", {"sticky": "nswe", "expand": "1"})
            ]})])
            s.configure(style, arrowsize=p(10), background="#31455c", troughcolor=NAV,
                        gripcount=0, borderwidth=0, lightcolor="#31455c", darkcolor="#31455c")
            s.map(style, background=[("disabled", NAV), ("pressed", MINT), ("active", "#587590")],
                  lightcolor=[("disabled", NAV)], darkcolor=[("disabled", NAV)])
        for name, bg, fg, hover in (
            ("TButton", "#213149", TEXT, "#304660"),
            ("Play.TButton", MINT, INK, "#83f6e5"),
            ("Flat.TButton", PANEL, TEXT, HOVER),
            ("Quiet.TButton", PANEL, MUTED, HOVER),
            ("Nav.TButton", NAV, MUTED, HOVER),
            ("Live.TButton", ACTIVE, MINT, "#205261"),
        ):
            accent = name == "Play.TButton"
            s.configure(name, background=bg, foreground=fg, borderwidth=0,
                        font=self.strong if accent else self.ui,
                        padding=(p(12 if accent else 9), p(6)), anchor="center",
                        relief="flat", focusthickness=1, focuscolor=INK if accent else MINT)
            s.map(name, background=[("disabled", "#1a2739"), ("pressed", hover), ("active", hover)],
                  foreground=[("disabled", "#8194ab"), ("active", fg)],
                  relief=[("pressed", "flat")])
        s.configure("Quiet.TButton", padding=(p(5), p(3)), font=self.small)
        s.configure("Live.TButton", font=self.small)
        s.configure("Small.TLabel", foreground=MUTED, font=self.small)
        s.configure("Status.TLabel", foreground=MINT, font=self.small)
