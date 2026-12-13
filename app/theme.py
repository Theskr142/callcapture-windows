"""Shared CallCapture widgets. The setup program can use them before packages are installed."""

from math import cos, hypot, pi, sin
from struct import pack
import tkinter as tk
from tkinter import ttk
import zlib


NAVY = "#102537"
INK = "#172B3A"
MUTED = "#526777"
PAPER = "#F3F6F9"
WHITE = "#FFFFFF"
ACCENT = "#087665"
MINT = "#66E6C1"
SOFT = "#E2F6F0"
LINE = "#D4DFE6"
DANGER = "#AB3840"
AMBER = "#FFCE81"
SKY = "#8FCAFF"
RED = "#FF9289"
SUBTLE = "#C5D5E1"
FONT = "Segoe UI"


def px(widget, value):
    return max(1, round(widget.winfo_fpixels("1i") * value / 96))


def configure(widget):
    """Set up one shared palette per interpreter, keeping the native keyboard bindings."""
    root = widget._root()
    widget.configure(background=PAPER)
    if getattr(root, "_cc_theme", False):
        return
    root._cc_theme = True
    for cls in ("Label", "Text", "Entry", "TCombobox", "TEntry", "Button"):
        root.option_add(f"*{cls}.Font", (FONT, 10), "widgetDefault")
    root.option_add("*Menu.Font", (FONT, 10), "widgetDefault")
    root.option_add("*TCombobox*Listbox.font", (FONT, 10))
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=(FONT, 10), background=WHITE, foreground=INK,
                    selectbackground=ACCENT, selectforeground=WHITE, bordercolor=LINE,
                    lightcolor=WHITE, darkcolor=WHITE, focuscolor=ACCENT, troughcolor=PAPER)
    style.configure("Paper.TFrame", background=PAPER)
    style.configure("TSeparator", background=LINE, lightcolor=LINE, darkcolor=LINE)
    for name, size, weight, color in (("Title", 16, "bold", INK), ("Subtitle", 10, "normal", MUTED),
                                      ("Section", 11, "bold", INK), ("Body", 10, "normal", INK),
                                      ("Muted", 9, "normal", MUTED), ("Accent", 10, "bold", ACCENT)):
        style.configure(name + ".TLabel", font=(FONT, size, weight), foreground=color)
    for name, bg, fg, edge, hover, down, weight in (
        ("TButton", WHITE, INK, "#C3D1DB", "#EBF3F7", "#DDEAF1", "normal"),
        ("TMenubutton", WHITE, INK, "#C3D1DB", "#EBF3F7", "#DDEAF1", "normal"),
        ("Start.TButton", ACCENT, WHITE, ACCENT, "#056355", "#044B42", "bold"),
        ("Danger.TButton", "#FFF2F1", DANGER, "#F1CED0", "#FFE4E3", "#F7D5D7", "bold"),
        ("Quiet.TButton", WHITE, ACCENT, WHITE, SOFT, "#C8EDE4", "normal"),
        ("Link.TButton", PAPER, MUTED, PAPER, "#E1EAF1", "#D4DFE6", "normal"),
        ("Good.TButton", SOFT, "#065E51", SOFT, "#C8EDE4", "#B6E2D7", "bold")):
        style.configure(name, background=bg, foreground=fg, bordercolor=edge, borderwidth=1,
                        lightcolor=bg, darkcolor=bg, focuscolor=fg, relief="flat", anchor="center",
                        font=(FONT, 10, weight), padding=(10, 6))
        colors = [("disabled", "#E8EEF2"), ("pressed", down), ("active", hover)]
        style.map(name, background=colors, lightcolor=colors, darkcolor=colors,
                  bordercolor=[("disabled", "#DFE7EC"), ("pressed", down), ("active", hover)],
                  foreground=[("disabled", "#607281")], relief=[("pressed", "flat"), ("active", "flat")])
    for name in ("TCheckbutton", "TRadiobutton"):
        style.configure(name, background=WHITE, padding=(1, 3), indicatormargin=(1, 2, 6, 2),
                        indicatorbackground=WHITE, indicatorforeground=WHITE, indicatorsize=px(root, 15))
        style.map(name, background=[("active", WHITE)], foreground=[("disabled", MUTED)],
                  indicatorbackground=[("disabled", LINE), ("selected", ACCENT), ("active", SOFT)],
                  bordercolor=[("selected", ACCENT), ("active", ACCENT), ("!disabled", "#8194A1")])
    # A tick reads as enabled more clearly than the default crossed box.
    size = px(root, 16)

    def indicator(edge, fill, selected=False):
        box = tk.PhotoImage(master=root, width=size + px(root, 6), height=size)
        box.put(edge, to=(0, 0, size, size))
        box.put(fill, to=(1, 1, size - 1, size - 1))
        if selected:
            root.tk.call(box, "copy", icon(root, "check", 16, WHITE))
        return box

    root._cc_checks = (indicator("#8194A1", WHITE), indicator(ACCENT, ACCENT, True),
                       indicator(ACCENT, SOFT), indicator(MUTED, MUTED, True), indicator(LINE, PAPER))
    empty, checked, hover, locked_on, locked_off = root._cc_checks
    style.element_create("Tick.indicator", "image", empty, ("disabled", "selected", locked_on),
                         ("disabled", locked_off), ("selected", checked), ("active", hover))
    style.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
        ("Tick.indicator", {"side": "left"}),
        ("Checkbutton.focus", {"side": "left", "children": [("Checkbutton.label", {"sticky": "nswe"})]})
    ]})])
    for name in ("TEntry", "TCombobox"):
        style.configure(name, padding=(7, 5), fieldbackground=WHITE, bordercolor="#C1D0DB",
                        arrowsize=px(root, 14), arrowcolor=MUTED, insertcolor=INK)
        style.map(name, bordercolor=[("focus", ACCENT), ("active", "#8EA5B3")],
                  fieldbackground=[("disabled", PAPER), ("readonly", WHITE)],
                  background=[("disabled", PAPER), ("active", SOFT), ("!disabled", WHITE)],
                  selectbackground=[("readonly", WHITE), ("!focus", WHITE)],
                  selectforeground=[("readonly", INK), ("!focus", INK)], foreground=[("disabled", MUTED)])
    style.configure("TNotebook", background=PAPER, borderwidth=0, tabmargins=0)
    style.configure("TNotebook.Tab", padding=(12, 8), foreground=MUTED, background=PAPER,
                    bordercolor=PAPER, lightcolor=PAPER, darkcolor=PAPER, font=(FONT, 10, "bold"))
    style.map("TNotebook.Tab", background=[("selected", WHITE), ("active", SOFT)],
              foreground=[("selected", ACCENT), ("active", INK)], expand=[("selected", (0, 0, 0, 0))],
              bordercolor=[("selected", WHITE)], darkcolor=[("selected", WHITE)], lightcolor=[("selected", WHITE)])
    style.configure("Treeview", background=WHITE, fieldbackground=WHITE, rowheight=px(root, 34),
                    borderwidth=0, font=(FONT, 10))
    style.map("Treeview", background=[("selected", SOFT)], foreground=[("selected", "#065C51")])
    style.configure("Treeview.Heading", padding=(7, 7), background=PAPER, borderwidth=0,
                    font=(FONT, 9, "bold"), foreground=MUTED, relief="flat")
    style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor="#E6EEF2",
                    lightcolor=ACCENT, darkcolor=ACCENT, borderwidth=0)
    style.configure("Horizontal.TScale", background=ACCENT, troughcolor=LINE, sliderlength=px(root, 14))


# Draw simple 24-unit line symbols at the current display scale. Keeping the
# image cache on the Tk root also keeps the images alive while windows reopen.
def _circle(x, y, r):
    return [(x + r * cos(i * pi / 16), y + r * sin(i * pi / 16)) for i in range(33)]


_STAR = [(12 + sin(i * pi / 5) * r, 12 - cos(i * pi / 5) * r)
         for i, r in enumerate([10, 5] * 5 + [10])]
_GLYPHS = {
    "wave": [[(x, 12 - h), (x, 12 + h)] for x, h in [(3, 2), (7.5, 6), (12, 10), (16.5, 5), (21, 2)]],
    "mic": [[(9, 6), (9, 11), (10, 13), (12, 14), (14, 13), (15, 11), (15, 6), (14, 4), (12, 3), (10, 4), (9, 6)],
            [(5, 11), (6, 14), (8, 16), (12, 17), (16, 16), (18, 14), (19, 11)],
            [(12, 17), (12, 21)], [(9, 21), (15, 21)]],
    "history": [[(3, 10), (5, 6), (8, 4), (12, 3), (16, 4), (19, 7), (21, 12), (20, 16),
                 (17, 19), (12, 21), (8, 20), (5, 18)], [(3, 5), (3, 10), (8, 10)], [(12, 7), (12, 12), (16, 14)]],
    "storage": [[(3, 13), (6, 5), (18, 5), (21, 13), (21, 19), (3, 19), (3, 13), (21, 13)],
                [(6, 16), (7, 16)], [(10, 16), (11, 16)]],
    "settings": [[(3, 7), (6, 7)], _circle(9, 7, 2.8), [(12, 7), (21, 7)],
                 [(3, 17), (12, 17)], _circle(15, 17, 2.8), [(18, 17), (21, 17)]],
    "search": [_circle(10, 10, 6.8), [(15, 15), (21, 21)]],
    "refresh": [[(4, 10), (6, 6), (9, 4), (14, 4), (18, 6), (20, 10)],
                [(15, 10), (20, 10), (20, 5)], [(20, 14), (18, 18), (15, 20), (10, 20), (6, 18), (4, 14)],
                [(4, 19), (4, 14), (9, 14)]],
    "check": [[(4, 12), (10, 18), (20, 6)]],
    "download": [[(12, 3), (12, 15)], [(7, 10), (12, 15), (17, 10)], [(3, 16), (3, 20), (21, 20), (21, 16)]],
    "folder": [[(3, 6), (10, 6), (12, 9), (21, 9), (21, 19), (3, 19), (3, 6)]],
    "transcript": [[(5, 3), (15, 3), (19, 7), (19, 21), (5, 21), (5, 3)],
                   [(9, 10), (15, 10)], [(9, 14), (15, 14)], [(9, 17), (13, 17)]],
    "edit": [[(4, 20), (5, 15), (17, 3), (21, 7), (9, 19), (4, 20)], [(14, 6), (18, 10)]],
    "trash": [[(4, 6), (20, 6)], [(9, 5), (9, 3), (15, 3), (15, 5)],
              [(6, 7), (7, 21), (17, 21), (18, 7)], [(10, 10), (10, 17)], [(14, 10), (14, 17)]],
    "star": [_STAR], "star-fill": [_STAR],
    "play": [[(6, 4), (20, 12), (6, 20), (6, 4)]],
    "pause": [[(7, 5), (7, 19)], [(17, 5), (17, 19)]],
    "record": [_circle(12, 12, 7)], "stop": [[(5, 5), (19, 5), (19, 19), (5, 19), (5, 5)]],
    "audio": [[(3, 9), (7, 9), (12, 5), (12, 19), (7, 15), (3, 15), (3, 9)],
              [(16, 8), (17, 12), (16, 16)], [(19, 5), (21, 12), (19, 19)]],
    "keyboard": [[(2, 5), (22, 5), (22, 19), (2, 19), (2, 5)], [(8, 16), (16, 16)]]
                + [[(x, y), (x+.3, y)] for y in (9, 12.5) for x in (6, 10, 14, 18)],
    "info": [_circle(12, 12, 9), [(12, 11), (12, 16)], [(12, 7), (12, 7.2)]],
    "guide": [[(3, 4), (9, 4), (12, 6), (15, 4), (21, 4), (21, 19), (15, 19), (12, 21),
               (9, 19), (3, 19), (3, 4)], [(12, 6), (12, 20)]],
    "chevron": [[(9, 5), (16, 12), (9, 19)]],
    "close": [[(6, 6), (18, 18)], [(18, 6), (6, 18)]],
}
_GLYPHS["retry"] = _GLYPHS["refresh"]
_GLYPHS["recover"] = _GLYPHS["history"]


def _image_data(name, size, color):
    # Round line ends and a one-pixel antialiased edge, even on fractional DPI.
    drawn = bytearray(size * size)
    unit = size / 24
    radius = unit * (1.8 if name == "pause" else 1.15)
    for path in _GLYPHS[name]:
        for (a, b), (x, y) in zip(path, path[1:]):
            a, b, x, y = (v * unit for v in (a, b, x, y))
            dx, dy = x-a, y-b
            length = dx*dx + dy*dy or 1
            for j in range(max(0, int(min(b, y)-radius-1)), min(size, int(max(b, y)+radius+2))):
                for i in range(max(0, int(min(a, x)-radius-1)), min(size, int(max(a, x)+radius+2))):
                    u, v = i+.5-a, j+.5-b
                    t = min(1, max(0, (u*dx+v*dy)/length))
                    cover = radius + .5 - hypot(u-t*dx, v-t*dy)
                    if cover > 0:
                        drawn[j*size+i] = max(drawn[j*size+i], round(255*min(1, cover)))
        if name in ("record", "star-fill", "play", "stop"):
            for j in range(size):
                y = (j+.5) / unit
                crosses = sorted(round((a + (c-a)*(y-b)/(d-b))*unit)
                                 for (a, b), (c, d) in zip(path, path[1:]) if (b > y) != (d > y))
                for left, right in zip(crosses[::2], crosses[1::2]):
                    drawn[j*size+left:j*size+right] = b"\xff" * (right-left)

    def chunk(tag, data):
        return pack(">I", len(data)) + tag + data + pack(">I", zlib.crc32(tag+data))

    rgb = bytes.fromhex(color.lstrip("#"))
    data = b"".join(b"\0" + b"".join(rgb + bytes([n]) for n in drawn[k:k+size])
                    for k in range(0, len(drawn), size))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(data)) + chunk(b"IEND", b""))


def _icon(widget, name, size=18, color=INK):
    root = widget._root()
    if not hasattr(root, "_cc_icons"):
        root._cc_icons = {}
    key = name, px(widget, size), color
    if key not in root._cc_icons:
        root._cc_icons[key] = tk.PhotoImage(master=root, data=_image_data(*key), format="png")
    return root._cc_icons[key]


icon = _icon


def header(parent, title, subtitle="", icon="wave"):
    bar = tk.Frame(parent, bg=NAVY, padx=px(parent, 20), pady=px(parent, 14))
    mark = _icon(bar, icon, 28, MINT)
    tk.Label(bar, bg=NAVY, image=mark).pack(side="left", padx=(0, 13))
    text = tk.Frame(bar, bg=NAVY)
    text.pack(side="left", fill="x", expand=True)
    tk.Label(text, text=title, font=(FONT, 15, "bold"), fg=WHITE, bg=NAVY).pack(anchor="w")
    if subtitle:
        tk.Label(text, text=subtitle, font=(FONT, 9), fg=SUBTLE, bg=NAVY).pack(anchor="w")
    return bar


class ScrollBody(tk.Frame):
    """Only scroll when a form would push controls past the work area."""

    def __init__(self, parent, limit, *, bg=WHITE):
        super().__init__(parent, bg=bg)
        self.limit = limit
        self.view = tk.Canvas(self, highlightthickness=0, width=1, height=1, bg=bg)
        self.rail = ttk.Scrollbar(self, orient="vertical", command=self.view.yview)
        self.view.configure(yscrollcommand=self.rail.set, yscrollincrement=1)
        self.view.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.view, bg=bg)
        self.item = self.view.create_window(0, 0, window=self.body, anchor="nw")
        self.body.bind("<Configure>", self.fit)
        self.view.bind("<Configure>", self.fit)
        top = self.winfo_toplevel()
        wheel = top.bind("<MouseWheel>", self.wheel, add="+")
        focus = top.bind("<FocusIn>", self.reveal, add="+")

        def detach(event):
            # Setup replaces a page without closing the containing window.
            top.unbind("<MouseWheel>", wheel)
            top.unbind("<FocusIn>", focus)

        self.bind("<Destroy>", detach)

    def fit(self, event=None):
        width, height = self.body.winfo_reqwidth(), self.body.winfo_reqheight()
        maximum = max(96, self.limit())
        wanted = min(height, maximum)
        if (int(self.view["width"]), int(self.view["height"])) != (width, wanted):
            self.view.configure(width=width, height=wanted)
        self.view.configure(scrollregion=(0, 0, width, height))
        self.view.itemconfigure(self.item, width=max(width, self.view.winfo_width()))
        if height > maximum and not self.rail.winfo_manager():
            self.rail.pack(side="right", fill="y", before=self.view)
        elif height <= maximum and self.rail.winfo_manager():
            self.rail.pack_forget()
            self.view.yview_moveto(0)

    def inside(self, widget):
        return self.rail.winfo_ismapped() and str(widget).startswith(str(self.body) + ".")

    def wheel(self, event):
        if self.inside(event.widget) and not isinstance(event.widget, (tk.Text, ttk.Combobox)):
            self.view.yview_scroll(-round(event.delta / 120 * px(self, 42)), "units")

    def reveal(self, event):
        if self.inside(event.widget):
            start = event.widget.winfo_rooty() - self.view.winfo_rooty()
            end = start + event.widget.winfo_height() - self.view.winfo_height()
            if start < 0 or end > 0:
                self.view.yview_scroll(start - 4 if start < 0 else end + 4, "units")
