"""Apple Music–style look for the Tk UI."""

import re
import subprocess
import sys
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

ACCENT = "#FA233B"          # Apple Music red

LIGHT = {
    "bg": "#FFFFFF", "sidebar": "#F5F5F7", "panel": "#FBFBFD",
    "text": "#1D1D1F", "muted": "#86868B", "faint": "#AEAEB2",
    "sep": "#E5E5EA", "stripe": "#F7F7F9", "field": "#F2F2F7",
    "hover": "#EBEBF0", "pill": "#E8E8ED", "accent": ACCENT,
    "accent_hover": "#E01E35", "on_accent": "#FFFFFF",
    "side_sel": "#E3E3E8",
}
DARK = {
    "bg": "#1E1E1E", "sidebar": "#252527", "panel": "#232325",
    "text": "#F5F5F7", "muted": "#98989D", "faint": "#636366",
    "sep": "#38383A", "stripe": "#232325", "field": "#2C2C2E",
    "hover": "#2F2F31", "pill": "#3A3A3C", "accent": "#FA2D48",
    "accent_hover": "#FF4560", "on_accent": "#FFFFFF",
    "side_sel": "#38383A",
}

P = dict(LIGHT)       # active palette (filled by apply())
F = {}                # fonts


def is_dark():
    if sys.platform != "darwin":
        return False
    try:
        out = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"],
                             capture_output=True, text=True, timeout=2).stdout
        return "dark" in out.lower()
    except Exception:
        return False


def _family(root):
    have = set(tkfont.families(root))
    for fam in ("SF Pro Text", "SF Pro", ".AppleSystemUIFont", "Helvetica Neue", "Helvetica"):
        if fam in have:
            return fam
    return "TkDefaultFont"


def apply(root, dark=None):
    """Configure palette, fonts and ttk styles for the whole app."""
    P.clear()
    P.update(DARK if (is_dark() if dark is None else dark) else LIGHT)
    # Tk 9 on macOS draws a point a third larger than Tk 8.6 did (1.33 px), while row heights and
    # paddings are in pixels, so text got cramped.
    fam = _family(root)
    disp = "SF Pro Display" if "SF Pro Display" in tkfont.families(root) else fam
    F.update({
        "body": (fam, -13), "small": (fam, -11), "muted": (fam, -12),
        "bold": (fam, -13, "bold"), "section": (fam, -11, "bold"),
        "h1": (disp, -26, "bold"), "h2": (disp, -17, "bold"), "icon": (fam, -14),
    })
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        try:
            tkfont.nametofont(name).configure(family=fam, size=-13)
        except tk.TclError:
            pass

    root.configure(bg=P["bg"])
    # classic Tk widgets (Listbox, Text, Toplevel) pick these up
    for k, v in {"*Background": P["bg"], "*Foreground": P["text"],
                 "*Listbox.background": P["field"], "*Listbox.foreground": P["text"],
                 "*Listbox.selectBackground": P["accent"],
                 "*Listbox.selectForeground": P["on_accent"],
                 "*Listbox.relief": "flat", "*Listbox.borderWidth": 0,
                 "*Listbox.highlightThickness": 0, "*Listbox.font": F["body"],
                 "*Text.background": P["field"], "*Text.foreground": P["text"],
                 "*Text.insertBackground": P["text"], "*Text.relief": "flat",
                 "*Text.borderWidth": 0, "*Text.highlightThickness": 0,
                 "*Text.font": F["body"], "*Toplevel.background": P["bg"],
                 "*TCombobox*Listbox.background": P["bg"],
                 "*TCombobox*Listbox.foreground": P["text"]}.items():
        root.option_add(k, v)

    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(".", background=P["bg"], foreground=P["text"], font=F["body"],
                bordercolor=P["sep"], lightcolor=P["bg"], darkcolor=P["bg"],
                troughcolor=P["bg"], focuscolor=P["accent"], selectbackground=P["accent"],
                selectforeground=P["on_accent"], insertcolor=P["text"])
    s.configure("TFrame", background=P["bg"])
    s.configure("Side.TFrame", background=P["sidebar"])
    s.configure("Panel.TFrame", background=P["panel"])
    s.configure("TLabel", background=P["bg"], foreground=P["text"])
    s.configure("Panel.TLabel", background=P["panel"])
    s.configure("Detail.TLabel", foreground=P["muted"], font=F["muted"])
    s.configure("PanelMuted.TLabel", background=P["panel"], foreground=P["muted"],
                font=F["muted"])
    s.configure("Section.TLabel", background=P["panel"], foreground=P["muted"],
                font=F["section"])
    s.configure("H1.TLabel", font=F["h1"])
    s.configure("H2.TLabel", background=P["panel"], font=F["h2"])
    s.configure("Sub.TLabel", foreground=P["muted"], font=F["muted"])

    # fields: flat, filled, rounded-looking
    for w in ("TEntry", "TCombobox"):
        s.configure(w, fieldbackground=P["field"], foreground=P["text"], padding=(8, 5),
                    bordercolor=P["field"], lightcolor=P["field"], darkcolor=P["field"],
                    insertcolor=P["text"], arrowcolor=P["muted"], background=P["field"])
        s.map(w, bordercolor=[("focus", P["accent"])], lightcolor=[("focus", P["accent"])],
              fieldbackground=[("readonly", P["field"])])
    s.configure("Search.TEntry", fieldbackground=P["hover"], bordercolor=P["hover"],
                lightcolor=P["hover"], darkcolor=P["hover"])

    # buttons (ttk ones used in dialogs): flat pills
    s.configure("TButton", background=P["pill"], foreground=P["text"], borderwidth=0,
                focusthickness=0, padding=(12, 5), relief="flat", font=F["body"])
    s.map("TButton", background=[("pressed", P["side_sel"]), ("active", P["hover"]),
                                 ("disabled", P["field"])],
          foreground=[("disabled", P["faint"])])
    s.configure("Accent.TButton", background=P["accent"], foreground=P["on_accent"])
    s.map("Accent.TButton", background=[("pressed", P["accent_hover"]),
                                        ("active", P["accent_hover"]),
                                        ("disabled", P["pill"])])

    # tables
    s.configure("Treeview", background=P["bg"], fieldbackground=P["bg"],
                foreground=P["text"], rowheight=30, borderwidth=0, relief="flat",
                font=F["body"])
    s.map("Treeview", background=[("selected", P["accent"])],
          foreground=[("selected", P["on_accent"])])
    s.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])   # no border
    # no focus ring: with several rows selected clam outlined the focused one in black
    s.layout("Treeview.Row", [("Treeitem.padding", {"sticky": "nswe", "children": [
        ("Treeitem.row", {"sticky": "nswe"})]})])
    # the paper table: the tree column holds only the collection dots (no expander room)
    s.layout("Papers.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    s.layout("Papers.Treeview.Item", [("Treeitem.padding", {"sticky": "nswe", "children": [
        ("Treeitem.image", {"side": "left", "sticky": ""}),
        ("Treeitem.text", {"sticky": "nswe"})]})])
    s.configure("Treeview.Heading", background=P["bg"], foreground=P["muted"],
                font=F["section"], relief="flat", borderwidth=0, padding=(6, 6))
    s.map("Treeview.Heading", background=[("active", P["bg"])],
          foreground=[("active", P["text"])])
    s.configure("Side.Treeview", background=P["sidebar"], fieldbackground=P["sidebar"])

    s.configure("TPanedwindow", background=P["sep"])
    s.configure("Sash", sashthickness=1, gripcount=0, background=P["sep"])
    s.configure("Vertical.TScrollbar", background=P["bg"], troughcolor=P["bg"],
                bordercolor=P["bg"], arrowcolor=P["bg"], lightcolor=P["bg"],
                darkcolor=P["bg"], gripcount=0, arrowsize=0)
    s.map("Vertical.TScrollbar", background=[("active", P["pill"]), ("!active", P["sep"])])
    s.configure("TCheckbutton", background=P["bg"])
    s.configure("Horizontal.TProgressbar", background=P["accent"], troughcolor=P["field"],
                bordercolor=P["field"], lightcolor=P["accent"], darkcolor=P["accent"])
    return P


# Collection colors: (name, hex), readable on the light and the dark palette.
COLLECTION_COLORS = [("Red", "#E5484D"), ("Orange", "#F76B15"), ("Yellow", "#F5B700"),
                     ("Green", "#30A46C"), ("Teal", "#12A594"), ("Blue", "#0090FF"),
                     ("Purple", "#8E4EC6"), ("Pink", "#D6409F"), ("Gray", "#8B8D98")]
DOT, DOT_GAP, DOT_LEFT = 11, 5, 10     # dot size, gap, room on the left (px)
_dot_cache = {}


def _png(w, h, rgba):
    """Bytes of an RGBA PNG (rgba: bytes, w*h*4)."""
    import struct
    import zlib

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    raw = b"".join(b"\0" + rgba[y * w * 4:(y + 1) * w * 4] for y in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def dots_image(colors, master=None):
    """A PhotoImage with one round dot per color, side by side, after DOT_LEFT px of room. The
    edges are anti-aliased (4×4 samples per pixel), so the dots look round, not stepped."""
    key = tuple(colors)
    img = _dot_cache.get(key)
    if img is not None:
        return img
    import base64
    n = len(colors)
    w, h = DOT_LEFT + n * DOT + (n - 1) * DOT_GAP, DOT + 2
    px = bytearray(w * h * 4)
    r, ss = DOT / 2, 4
    cover = []                       # coverage of one dot, per pixel
    for y in range(DOT):
        line = []
        for x in range(DOT):
            hit = sum(1 for sy in range(ss) for sx in range(ss)
                      if (x + (sx + .5) / ss - r) ** 2 + (y + (sy + .5) / ss - r) ** 2 <= r * r)
            line.append(hit / (ss * ss))
        cover.append(line)
    for k, col in enumerate(colors):
        cr, cg, cb = (int(col[i:i + 2], 16) for i in (1, 3, 5))
        x0 = DOT_LEFT + k * (DOT + DOT_GAP)
        for y in range(DOT):
            for x in range(DOT):
                a = cover[y][x]
                if a:
                    i = ((y + 1) * w + x0 + x) * 4
                    px[i:i + 4] = bytes((cr, cg, cb, round(a * 255)))
    img = tk.PhotoImage(master=master, format="png",
                        data=base64.b64encode(_png(w, h, bytes(px))))
    _dot_cache[key] = img
    return img


def zebra(tree):
    """Soft alternating row stripes, Apple Music style, with a visible selection."""
    tree.tag_configure("odd", background=P["stripe"])
    tree.tag_configure("even", background=P["bg"])
    tree.tag_configure("selrow", background=P["accent"], foreground=P["on_accent"])
    saved = {}                                   # item -> its own tags

    def sync(_e=None):
        sel = set(tree.selection())
        for item in list(saved):
            if item not in sel:
                tags = saved.pop(item)
                if tree.exists(item):
                    tree.item(item, tags=tags)
        for item in sel:
            if item not in saved and tree.exists(item):
                tags = tuple(t for t in tree.item(item, "tags") if t != "selrow")
                saved[item] = tags
                tree.item(item, tags=("selrow",))

    def forget(_e=None):
        # items were deleted/re-inserted (table reloaded): drop stale entries
        for item in list(saved):
            if not tree.exists(item):
                saved.pop(item)
            elif "selrow" not in tree.item(item, "tags"):
                saved.pop(item)
    tree.bind("<<TreeviewSelect>>", lambda e: (forget(), sync()), add="+")


# --------------------------------------------------------------------------
def _round_rect(c, x1, y1, x2, y2, r, **kw):
    r = min(r, (x2 - x1) / 2, (y2 - y1) / 2)
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, **kw)


class Tooltip:
    """Small delayed hover label."""

    def __init__(self, widget, text):
        self.widget, self.text, self.tip, self.job = widget, text, None, None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _e):
        self.job = self.widget.after(450, self._show)

    def _show(self):
        # A label placed inside the window, not a Toplevel: on macOS a new window deactivates the
        # main one, and the next click is then spent re-activating it instead of reaching the
        # button.
        w = self.widget
        if self.tip or not w.winfo_ismapped():
            return
        top = w.winfo_toplevel()
        self.tip = tk.Label(top, text=self.text, bg=P["text"], fg=P["bg"], font=F["small"],
                            padx=8, pady=3)
        self.tip.update_idletasks()
        tw, th = self.tip.winfo_reqwidth(), self.tip.winfo_reqheight()
        x = w.winfo_rootx() - top.winfo_rootx() + w.winfo_width() // 2 - tw // 2
        y = w.winfo_rooty() - top.winfo_rooty() + w.winfo_height() + 6
        if y + th > top.winfo_height() - 4:                 # no room below: go above
            y = w.winfo_rooty() - top.winfo_rooty() - th - 6
        x = max(4, min(x, top.winfo_width() - tw - 4))
        self.tip.place(x=x, y=y)
        self.tip.lift()

    def _hide(self, _e=None):
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.tip:
            self.tip.destroy()
            self.tip = None


class RoundButton(tk.Canvas):
    """Pill-shaped button. kind: 'accent' (red, white text) or 'plain' (grey)."""

    def __init__(self, parent, text, command=None, kind="plain", bg=None, padx=14,
                 height=30, font=None, tooltip=None):
        self._font = tkfont.Font(font=font or F["body"])
        w = self._font.measure(text) + 2 * padx
        super().__init__(parent, width=w, height=height, highlightthickness=0, bd=0,
                         bg=bg or P["bg"], cursor="hand2")
        self.kind, self.command, self.text = kind, command, text
        self._bh, self._bw = height, w
        self._draw(False)
        self.bind("<Enter>", lambda e: self._draw(True), add="+")
        self.bind("<Leave>", lambda e: self._draw(False), add="+")
        self.bind("<ButtonRelease-1>", self._click)
        if tooltip:
            Tooltip(self, tooltip)

    def _draw(self, hover):
        self.delete("all")
        if self.kind == "accent":
            fill, fg = (P["accent_hover"] if hover else P["accent"]), P["on_accent"]
        else:
            fill, fg = (P["side_sel"] if hover else P["pill"]), P["text"]
        _round_rect(self, 1, 1, self._bw - 1, self._bh - 1, self._bh / 2, fill=fill, outline=fill)
        self.create_text(self._bw / 2, self._bh / 2, text=self.text, fill=fg, font=self._font)

    def _click(self, e):
        if self.command and 0 <= e.x <= self._bw and 0 <= e.y <= self._bh:
            self.command()


_cg_since = None


def _since(event_type):
    """macOS: seconds since the last event of a CoreGraphics type, anywhere."""
    global _cg_since
    try:
        if _cg_since is None:
            import ctypes
            cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            _cg_since = cg.CGEventSourceSecondsSinceLastEventType
            _cg_since.restype = ctypes.c_double
            _cg_since.argtypes = [ctypes.c_int32, ctypes.c_uint32]
        return _cg_since(0, event_type)       # combined session state
    except Exception:
        return None


def _seconds_since_mouse_down():
    return _since(1)                          # kCGEventLeftMouseDown


def _activated_by_mouse():
    """True when the most recent user input before activation was a click (not ⌘-Tab / a key) and
    recent."""
    m = _seconds_since_mouse_down()
    if m is None:
        return False, "no CoreGraphics"
    k = min(x for x in (_since(10), _since(12), 1e9) if x is not None)  # keyDown, flags
    # Replay at the *current* pointer position, so only when the click was recent enough that the
    # pointer is still where it clicked.
    return (m < 0.9 and m < k), f"mouse={m:.2f}s key={k:.2f}s"


# Two-set Korean layout -> the Latin key on the same physical key.
_KO2LAT = dict(zip("ㅂㅈㄷㄱㅅㅛㅕㅑㅐㅔㅁㄴㅇㄹㅎㅗㅓㅏㅣㅋㅌㅊㅍㅠㅜㅡㅃㅉㄸㄲㅆㅒㅖ",
                   "qwertyuiopasdfghjklzxcvbnmQWERTOP"))
# macOS virtual key codes (physical keys, independent of the input source)
_VK2LAT = {0: "a", 1: "s", 2: "d", 3: "f", 4: "h", 5: "g", 6: "z", 7: "x", 8: "c",
           9: "v", 11: "b", 12: "q", 13: "w", 14: "e", 15: "r", 16: "y", 17: "t",
           31: "o", 32: "u", 34: "i", 35: "p", 37: "l", 38: "j", 40: "k", 45: "n",
           46: "m"}


def _latin_key(e):
    """Latin letter of the physical key pressed, whatever the input source."""
    ks = e.keysym or ""
    ch = e.char or ""
    # The ⌘ key itself, other modifiers, and anything already Latin (Tk's own bindings handle
    # those) are left alone.
    if ks.startswith(("Meta", "Shift", "Control", "Alt", "Option", "Super", "Caps")):
        return None
    if (len(ks) == 1 and ks.isascii()) or (len(ch) == 1 and ch.isascii()):
        return None
    for c in (ch, ks):
        if len(c) == 1 and c in _KO2LAT:
            return _KO2LAT[c].lower()
    m = re.match(r"^U\+?([0-9A-Fa-f]{4,5})$", ks)
    if m and chr(int(m.group(1), 16)) in _KO2LAT:
        return _KO2LAT[chr(int(m.group(1), 16))].lower()
    return None


def enable_shortcuts_any_layout(root):
    """⌘V/⌘C/⌘X/⌘A/⌘Z (and ⌘I etc.) also with the Korean input source on."""
    if sys.platform != "darwin":
        return

    def on_cmd_key(e):
        letter = _latin_key(e)
        if not letter:
            return
        w = e.widget
        virt = {"v": "<<Paste>>", "c": "<<Copy>>", "x": "<<Cut>>", "z": "<<Undo>>",
                "a": "<<SelectAll>>"}.get(letter)
        try:
            if virt and w.winfo_class() in ("Entry", "TEntry", "TCombobox", "Text",
                                             "Spinbox", "TSpinbox"):
                if letter == "a" and w.winfo_class() != "Text":
                    w.select_range(0, "end"); w.icursor("end")
                else:
                    w.event_generate(virt)
            else:
                w.event_generate(f"<Command-{letter}>")
        except tk.TclError:
            return
        return "break"

    root.bind_all("<Command-KeyPress>", on_cmd_key, add="+")


def enable_first_click(root):
    """Replay the click that activated the window, which Tk on macOS swallows."""
    if sys.platform != "darwin":
        return
    # quiet for the first seconds: the double-click that launched the app (Dock, Finder alias) must
    # not be replayed onto the first screen
    state = {"pending": False, "last_tk_click": 0.0,
             "quiet_until": time.monotonic() + 2.5}

    def real_press(e):
        state["pending"] = False
        state["last_tk_click"] = time.monotonic()

    # Closing a native dialog (askyesno, file pickers…) re-activates the main window right after a
    # mouse-down that the dialog consumed: that click must not be replayed on whatever lies under
    # the pointer.
    from tkinter import messagebox, commondialog

    def quiet(fn):
        def wrapper(*a, **k):
            try:
                return fn(*a, **k)
            finally:
                state["quiet_until"] = time.monotonic() + 1.0
        return wrapper
    if not getattr(messagebox._show, "_pl_quiet", False):
        messagebox._show = quiet(messagebox._show)
        messagebox._show._pl_quiet = True
        commondialog.Dialog.show = quiet(commondialog.Dialog.show)

    def replay(top, x, y):
        if not state["pending"]:
            return
        state["pending"] = False
        try:
            w = top.winfo_containing(x, y)
        except tk.TclError:                     # window closed meanwhile
            return
        if w is None:
            return
        lx, ly = x - w.winfo_rootx(), y - w.winfo_rooty()
        w.event_generate("<ButtonPress-1>", x=lx, y=ly, rootx=x, rooty=y)
        w.event_generate("<ButtonRelease-1>", x=lx, y=ly, rootx=x, rooty=y)

    def activated(e):
        # every window of the app: main window, Discover, dialogs
        if not isinstance(e.widget, (tk.Tk, tk.Toplevel)):
            return
        now = time.monotonic()
        if now < state["quiet_until"]:          # a dialog of ours just closed
            return
        ok, _ = _activated_by_mouse()
        if not ok:                              # keyboard (⌘-Tab) or Dock
            return
        if now - state["last_tk_click"] < 0.9:  # Tk already got that click
            return
        top = e.widget
        x, y = top.winfo_pointerxy()
        state["pending"] = True
        top.after(180, lambda: replay(top, x, y))

    root.bind_all("<Activate>", activated, add="+")
    root.bind_all("<ButtonPress-1>", real_press, add="+")
    root.bind_all("<ButtonRelease-1>",
                  lambda e: state.__setitem__("last_tk_click", time.monotonic()), add="+")


TK9 = tk.TkVersion >= 9.0


def bind_scroll(widget, scroll_px):
    """Vertical scrolling for a custom-drawn widget: scroll_px(n) moves the view n pixels (positive
    = down)."""
    def wheel(e):
        if TK9:
            px = -e.delta / 4                         # Tk 9: 120 per notch → 30 px
        elif abs(e.delta) >= 120:
            px = -e.delta / 120 * 40                  # Windows-style notches
        else:
            px = -e.delta * 4                         # Tk 8.6 on macOS
        if px:
            scroll_px(int(px) or (1 if px > 0 else -1))
        return "break"

    def touchpad(e):
        try:
            dx, dy = (float(v) for v in
                      widget.tk.splitlist(widget.tk.call("tk::PreciseScrollDeltas", e.delta)))
        except (tk.TclError, ValueError):
            return "break"
        if dy:
            scroll_px(int(round(-dy)) or (1 if dy < 0 else -1))
        return "break"

    widget.bind("<MouseWheel>", wheel)
    if TK9:
        widget.bind("<TouchpadScroll>", touchpad)


class Sidebar(tk.Frame):
    """Scrollable list of sections and items with rounded selection pills."""

    ROW = 30
    HEAD = 30

    def __init__(self, parent, on_select, collapse=12, on_menu=None):
        super().__init__(parent, bg=P["sidebar"])
        self.on_select = on_select
        self.on_menu = on_menu              # on_menu(iid, event): right-click on an item
        self.collapse = collapse
        # yscrollincrement=1: scroll in pixels, not in 1/10-of-a-page jumps, so trackpad (and its
        # inertia) never yanks rows from under the pointer
        self.canvas = tk.Canvas(self, bg=P["sidebar"], highlightthickness=0, bd=0,
                                yscrollincrement=1)
        self.canvas.pack(fill="both", expand=True)
        self.sections = []
        self.selected = None
        self._hover = None
        self._drop = None        # item papers are being dragged onto
        self._expanded = set()
        self._rows = []          # (y1, y2, kind, payload)
        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<Motion>", self._motion)
        self.canvas.bind("<Leave>", lambda e: self._set_hover(None))
        # Select on press (like Firefox tabs).
        self._pressed = False
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<Double-1>", self._press)
        for seq in ("<Button-2>", "<Button-3>", "<Control-Button-1>"):  # Tk 9: right = 3
            self.canvas.bind(seq, self._menu)
        bind_scroll(self.canvas, lambda px: self.canvas.yview_scroll(px, "units"))
        self.canvas.bind("<Button-4>", lambda e: self.canvas.yview_scroll(-40, "units"))
        self.canvas.bind("<Button-5>", lambda e: self.canvas.yview_scroll(40, "units"))
        self._cursor = ""
        self._width = 0
        self._fbody = tkfont.Font(font=F["body"])
        self._fbold = tkfont.Font(font=F["bold"])

    def _on_configure(self, e):
        if e.width != self._width:              # height-only changes: no redraw
            self.redraw()

    def set_items(self, sections):
        self.sections = sections
        self.redraw()

    def select(self, iid, notify=False):
        self.selected = iid
        self.redraw()
        if notify:
            self.on_select(iid)


    def redraw(self):
        c = self.canvas
        c.delete("all")
        w = max(c.winfo_width(), 180)
        y = 8
        self._rows = []
        for sec in self.sections:
            title, items = sec[0], sec[1]
            if title == "::tabs":                # segmented control: [(key, label)], active
                y = self._draw_tabs(c, w, y, items, sec[2])
                continue
            collapsible = title.endswith("…")
            label = title.rstrip("…").upper()
            c.create_text(18, y + self.HEAD - 9, text=label, anchor="sw",
                          fill=P["muted"], font=F["section"])
            y += self.HEAD
            shown = items
            if collapsible and title not in self._expanded and len(items) > self.collapse:
                shown = items[:self.collapse]
            for iid, icon, text, count, *rest in shown:
                color = rest[0] if rest else None
                y1, y2 = y, y + self.ROW
                sel = iid == self.selected
                if sel:
                    _round_rect(c, 8, y1 + 1, w - 8, y2 - 1, 7,
                                fill=P["side_sel"], outline="", tags=("selpill",))
                if color:                           # a collection: its color dot
                    cy = (y1 + y2) / 2
                    c.create_oval(24, cy - 5, 34, cy + 5, fill=color, outline="")
                else:
                    c.create_text(22, (y1 + y2) / 2, text=icon, anchor="w",
                                  fill=P["accent"], font=F["icon"])
                maxw = w - 90
                t = text
                fnt = self._fbold if sel else self._fbody
                while fnt.measure(t) > maxw and len(t) > 3:
                    t = t[:-2]
                if t != text:
                    t = t.rstrip() + "…"
                c.create_text(46, (y1 + y2) / 2, text=t, anchor="w", fill=P["text"],
                              font=F["bold"] if sel else F["body"])
                if count is not None:
                    c.create_text(w - 18, (y1 + y2) / 2, text=str(count), anchor="e",
                                  fill=P["muted"], font=F["small"])
                self._rows.append((y1, y2, "item", iid))
                y = y2
            if collapsible and len(items) > self.collapse:
                more = "Show less" if title in self._expanded else f"Show all {len(items)}"
                c.create_text(46, y + 13, text=more, anchor="w", fill=P["accent"],
                              font=F["small"])
                self._rows.append((y, y + 26, "toggle", title))
                y += 26
            y += 10
        c.configure(scrollregion=(0, 0, w, y + 10))
        self._width = w
        self._draw_hover()

    def _draw_tabs(self, c, w, y, tabs, active):
        y += 6
        x0, x1, h = 12, w - 12, 28
        _round_rect(c, x0, y, x1, y + h, 8, fill=P["pill"], outline="")
        seg = (x1 - x0) / len(tabs)
        fam = F["small"][0]
        for k, (key, label) in enumerate(tabs):
            sx0, sx1 = x0 + k * seg, x0 + (k + 1) * seg
            on = key == active
            if on:
                _round_rect(c, sx0 + 2, y + 2, sx1 - 2, y + h - 2, 7, fill=P["bg"],
                            outline=P["sep"])
            # largest font (12 → 9 pt) whose label fits inside its segment
            room = seg - 10
            for size in (-12, -11, -10, -9):
                font = (fam, size, "bold") if on else (fam, size)
                if tkfont.Font(font=font).measure(label) <= room:
                    break
            c.create_text((sx0 + sx1) / 2, y + h / 2, text=label,
                          fill=P["text"] if on else P["muted"], font=font)
            self._rows.append((y, y + h, "tab", (key, sx0, sx1)))
        return y + h + 4

    def item_at(self, x_root, y_root):
        """The item under a screen point, or None."""
        c = self.canvas
        x, y = x_root - c.winfo_rootx(), y_root - c.winfo_rooty()
        if not (0 <= x < c.winfo_width() and 0 <= y < c.winfo_height()):
            return None
        y = c.canvasy(y)
        return next((p for y1, y2, kind, p in self._rows if kind == "item" and y1 <= y < y2),
                    None)

    def set_drop(self, iid):
        """Outline `iid` as the place a drag would drop on (None: no outline)."""
        if iid == self._drop:
            return
        self._drop = iid
        c = self.canvas
        c.delete("droppill")
        for y1, y2, kind, payload in self._rows:
            if kind == "item" and payload == iid:
                _round_rect(c, 8, y1 + 1, self._width - 8, y2 - 1, 7, fill="",
                            outline=P["accent"], width=2, tags=("droppill",))
                break

    def _draw_hover(self):
        """Hover pill only: cheap, no full redraw on every mouse move."""
        c = self.canvas
        c.delete("hoverpill")
        if self._hover is None or self._hover == self.selected:
            return
        for y1, y2, kind, payload in self._rows:
            if kind == "item" and payload == self._hover:
                item = _round_rect(c, 8, y1 + 1, self._width - 8, y2 - 1, 7,
                                   fill=P["hover"], outline="", tags=("hoverpill",))
                c.tag_lower(item)          # behind icon/text
                break

    def _hit(self, e):
        y = self.canvas.canvasy(e.y)
        for y1, y2, kind, payload in self._rows:
            if y1 <= y < y2:
                if kind == "tab":
                    if payload[1] <= e.x < payload[2]:
                        return kind, payload[0]
                    continue
                return kind, payload
        return None, None

    def _set_hover(self, iid):
        if iid != self._hover:
            self._hover = iid
            self._draw_hover()

    def _motion(self, e):
        kind, payload = self._hit(e)
        self._set_hover(payload if kind == "item" else None)
        cur = "hand2" if kind else ""
        if cur != self._cursor:                 # only touch Cocoa when it changes
            self._cursor = cur
            self.canvas.configure(cursor=cur)

    def _press(self, e):
        self._pressed = True
        self._click(e)

    def _menu(self, e):
        kind, payload = self._hit(e)
        if kind == "item" and self.on_menu:
            self.on_menu(payload, e)
        return "break"

    def _release(self, e):
        if not self._pressed:                   # press was lost: act now
            self._click(e)
        self._pressed = False

    def _click(self, e):
        kind, payload = self._hit(e)
        if kind == "item":
            self.select(payload, notify=True)
        elif kind == "tab":
            self.on_select("tab::" + payload)
            self.canvas.yview_moveto(0)
        elif kind == "toggle":
            self._expanded ^= {payload}
            self.redraw()
