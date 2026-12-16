"""Home: pick up where you left off, or jump to the library / Discover."""
from __future__ import annotations

import os
import time
import tkinter as tk
from tkinter import ttk

from . import __version__, theme
from .theme import P, RoundButton

_SF_DATALESS = 0x40000000


def _size(n):
    for unit, div in (("GB", 1 << 30), ("MB", 1 << 20)):
        if n >= div:
            return f"{n / div:.1f} {unit}"
    return f"{n / 1024:.0f} KB"


def _ago(t):
    if not t:
        return ""
    d = time.time() - t
    if d < 90:
        return "just now"
    if d < 3600:
        return f"{int(d // 60)} min ago"
    if d < 86400:
        return f"{int(d // 3600)} h ago"
    if d < 86400 * 14:
        n = int(d // 86400)
        return "yesterday" if n == 1 else f"{n} days ago"
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _is_local(path):
    try:
        return not (os.stat(path).st_flags & _SF_DATALESS)
    except (OSError, AttributeError):
        return False


def _short(t, n):
    t = " ".join((t or "").split())
    return t if len(t) <= n else t[:n - 1] + "…"


class HomeView(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self._thumbs = []
        # scrollable body
        self.canvas = tk.Canvas(self, bg=P["bg"], highlightthickness=0, yscrollincrement=1)
        sb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=P["bg"])
        self._win = self.canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.body.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(
            self._win, width=e.width))
        self.bind_all_wheel(self.canvas)
        self.refresh()

    def bind_all_wheel(self, w):
        theme.bind_scroll(w, lambda px: self.canvas.yview_scroll(px, "units"))

    # ------------------------------------------------------------------
    def refresh(self):
        for w in self.body.winfo_children():
            w.destroy()
        self._thumbs = []
        lib = self.app.lib
        s = lib.stats()
        pad = dict(padx=28)

        head = tk.Frame(self.body, bg=P["bg"]); head.pack(fill="x", pady=(22, 4), **pad)
        tk.Label(head, text="Home", bg=P["bg"], fg=P["text"], font=theme.F["h1"]
                 ).pack(side="left")
        tk.Label(head, text=f"PaperLibrary {__version__}", bg=P["bg"], fg=P["faint"],
                 font=theme.F["small"]).pack(side="right", anchor="s", pady=(0, 6))
        tk.Label(self.body, text=f"{s['papers']} papers · {_size(self._library_bytes())} · "
                 f"{s['categories']} categories · {s['authors']} authors",
                 bg=P["bg"], fg=P["muted"], font=theme.F["muted"]).pack(anchor="w", **pad)

        recent = lib.conn.execute(
            "SELECT r.paper_id, r.scroll, r.turns, r.updated_at FROM reader_state r "
            "JOIN papers p ON p.id = r.paper_id WHERE p.missing = 0 "
            "ORDER BY r.updated_at DESC LIMIT 4").fetchall()

        # ---- continue reading ----
        self._section("CONTINUE READING")
        if recent:
            self._resume_card(recent[0])
            if len(recent) > 1:
                row = tk.Frame(self.body, bg=P["bg"]); row.pack(fill="x", pady=(10, 0), **pad)
                for r in recent[1:]:
                    self._small_card(row, r)
        else:
            tk.Label(self.body, text="Nothing yet — double-click a paper in the library to "
                     "read it here, with Claude beside it.", bg=P["bg"], fg=P["muted"],
                     font=theme.F["body"]).pack(anchor="w", **pad)

        # ---- favorites ----
        favs = lib.conn.execute(
            "SELECT id, title, filename, category, added_at FROM papers "
            "WHERE favorite=1 AND missing=0 ORDER BY COALESCE(NULLIF(title,''), filename) "
            "COLLATE NOCASE LIMIT 8").fetchall()
        if favs:
            n = lib.favorite_count()
            self._section("FAVORITES" + (f"  ·  {n}" if n > len(favs) else ""))
            box = tk.Frame(self.body, bg=P["bg"]); box.pack(fill="x", **pad)
            for r in favs:
                self._list_row(box, r, icon="★", sub=(r["category"] or "").replace("_", " "))
            if n > len(favs):
                more = tk.Label(box, text=f"See all {n} favorites ›", bg=P["bg"],
                                fg=P["accent"], font=theme.F["small"])
                more.pack(anchor="w", pady=(4, 0))
                self._clickable(more, lambda: self.app.side.select("fav", notify=True))

        # ---- browse ----
        self._section("BROWSE")
        tiles = tk.Frame(self.body, bg=P["bg"]); tiles.pack(fill="x", **pad)
        nworks = lib.conn.execute("SELECT COUNT(*) FROM discover_works").fetchone()[0] \
            if self._has_table("discover_works") else 0
        nfollow = lib.conn.execute("SELECT COUNT(*) FROM discover_follow WHERE enabled=1"
                                   ).fetchone()[0] if self._has_table("discover_follow") else 0
        for icon, title, sub, cmd in (
                ("♫", "All Papers", f"{s['papers']} papers in {s['categories']} categories",
                 lambda: self.app.side.select("all", notify=True)),
                ("✦", "Discover", f"{nworks} recent papers from {nfollow} people you follow"
                 if nfollow else "Follow researchers, see their new papers",
                 self.app.open_discover),
                ("＋", "Add Paper", "From a link, or drop PDF files", self.app.add_from_url)):
            self._tile(tiles, icon, title, sub, cmd)

        # ---- recently added ----
        added = lib.conn.execute(
            "SELECT id, title, filename, category, added_at FROM papers WHERE missing=0 "
            "ORDER BY added_at DESC LIMIT 6").fetchall()
        if added:
            self._section("RECENTLY ADDED")
            box = tk.Frame(self.body, bg=P["bg"]); box.pack(fill="x", pady=(0, 24), **pad)
            for r in added:
                self._list_row(box, r)

        # trackpad / wheel scrolling anywhere on the page, not only over the widgets that happened
        # to get a binding
        for w in [self.body] + _descendants(self.body):
            self.bind_all_wheel(w)

    def _library_bytes(self):
        """Total size of the library's PDFs (iCloud-only files count too)."""
        root = self.app.lib.root
        total = 0
        for (rel,) in self.app.lib.conn.execute("SELECT relpath FROM papers WHERE missing=0"):
            try:
                total += os.stat(os.path.join(root, rel)).st_size
            except OSError:
                pass
        return total

    def _has_table(self, name):
        return bool(self.app.lib.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())

    def _section(self, text):
        tk.Label(self.body, text=text, bg=P["bg"], fg=P["muted"], font=theme.F["section"]
                 ).pack(anchor="w", padx=28, pady=(22, 8))

    def _clickable(self, widget, cmd, hover_bg=None, base_bg=None):
        """Make a frame and all its children one click target with hover."""
        def enter(_):
            if hover_bg:
                _set_bg(widget, hover_bg)

        def leave(e):
            x, y = widget.winfo_pointerxy()
            inside = widget.winfo_containing(x, y)
            if hover_bg and not (inside and str(inside).startswith(str(widget))):
                _set_bg(widget, base_bg)

        def inside(e):
            x, y = e.x_root, e.y_root
            return (widget.winfo_rootx() <= x < widget.winfo_rootx() + widget.winfo_width()
                    and widget.winfo_rooty() <= y < widget.winfo_rooty() + widget.winfo_height())

        for w in [widget] + _descendants(widget):
            if isinstance(w, tk.Canvas) and isinstance(w, RoundButton):
                continue
            # act on release, inside the card: opening another view on the press would hide the
            # pressed widget and lose the release
            w.bind("<ButtonRelease-1>", lambda e: inside(e) and self.after(10, cmd), add="+")
            w.bind("<Enter>", enter, add="+")
            w.bind("<Leave>", leave, add="+")
            w.configure(cursor="hand2")
            self.bind_all_wheel(w)

    def _thumb(self, parent, path, w, h, bg):
        if not _is_local(path):
            return tk.Label(parent, text="☁", bg=bg, fg=P["faint"], font=theme.F["h2"],
                            width=4)
        try:
            from .figures import scaled_png_b64
            img = tk.PhotoImage(data=scaled_png_b64(path, w, h))
        except Exception:
            return tk.Label(parent, text="PDF", bg=bg, fg=P["faint"], width=6)
        self._thumbs.append(img)
        return tk.Label(parent, image=img, bg=bg, bd=1, relief="solid",
                        highlightthickness=0)

    def _paper(self, pid):
        return self.app.lib.get_paper(pid)

    def _resume_card(self, r):
        import json
        p = self._paper(r["paper_id"])
        bg = P["panel"]
        card = tk.Frame(self.body, bg=bg, highlightthickness=1, highlightbackground=P["sep"],
                        padx=16, pady=14)
        card.pack(fill="x", padx=28)
        self._thumb(card, p["abspath"], 96, 124, bg).pack(side="left", padx=(0, 16))
        info = tk.Frame(card, bg=bg); info.pack(side="left", fill="both", expand=True)
        tk.Label(info, text=_short(p["title"] or p["filename"], 110), bg=bg, fg=P["text"],
                 font=theme.F["h2"], anchor="w", justify="left", wraplength=560
                 ).pack(anchor="w")
        authors = ", ".join(p["authors"][:4]) + (" et al." if len(p["authors"]) > 4 else "")
        meta = " · ".join(x for x in (authors, str(p["year"] or ""),
                                       (p["category"] or "").replace("_", " ")) if x)
        tk.Label(info, text=meta, bg=bg, fg=P["muted"], font=theme.F["muted"], anchor="w",
                 wraplength=560, justify="left").pack(anchor="w", pady=(2, 8))
        turns = json.loads(r["turns"] or "[]")
        bar = tk.Canvas(info, width=260, height=6, bg=bg, highlightthickness=0)
        bar.pack(anchor="w")
        frac = max(0.02, min(1.0, (r["scroll"] or 0) * 1.05))
        bar.create_rectangle(0, 0, 260, 6, fill=P["pill"], outline="")
        bar.create_rectangle(0, 0, int(260 * frac), 6, fill=P["accent"], outline="")
        extra = f" · {len(turns)} question{'s' if len(turns) != 1 else ''} to Claude" \
            if turns else ""
        tk.Label(info, text=f"{int((r['scroll'] or 0) * 100)}% read · {_ago(r['updated_at'])}"
                 f"{extra}", bg=bg, fg=P["muted"], font=theme.F["small"]
                 ).pack(anchor="w", pady=(4, 10))
        open_ = lambda pid=p["id"]: self.app.open_reader(pid)
        RoundButton(info, "Resume reading", kind="accent", bg=bg, command=open_
                    ).pack(anchor="w")
        self._clickable(card, open_, P["hover"], bg)

    def _small_card(self, row, r):
        p = self._paper(r["paper_id"])
        bg = P["panel"]
        card = tk.Frame(row, bg=bg, highlightthickness=1, highlightbackground=P["sep"],
                        padx=12, pady=10)
        card.pack(side="left", fill="both", expand=True, padx=(0, 10))
        self._thumb(card, p["abspath"], 44, 58, bg).pack(side="left", padx=(0, 10))
        info = tk.Frame(card, bg=bg); info.pack(side="left", fill="both", expand=True)
        tk.Label(info, text=_short(p["title"] or p["filename"], 60), bg=bg, fg=P["text"],
                 font=theme.F["bold"], anchor="w", justify="left", wraplength=220
                 ).pack(anchor="w")
        tk.Label(info, text=f"{int((r['scroll'] or 0) * 100)}% · {_ago(r['updated_at'])}",
                 bg=bg, fg=P["muted"], font=theme.F["small"]).pack(anchor="w", pady=(3, 0))
        self._clickable(card, lambda pid=p["id"]: self.app.open_reader(pid), P["hover"], bg)

    def _tile(self, parent, icon, title, sub, cmd):
        bg = P["panel"]
        t = tk.Frame(parent, bg=bg, highlightthickness=1, highlightbackground=P["sep"],
                     padx=16, pady=14)
        t.pack(side="left", fill="both", expand=True, padx=(0, 10))
        tk.Label(t, text=icon, bg=bg, fg=P["accent"], font=theme.F["h2"]).pack(anchor="w")
        tk.Label(t, text=title, bg=bg, fg=P["text"], font=theme.F["bold"]).pack(anchor="w",
                                                                              pady=(6, 0))
        tk.Label(t, text=sub, bg=bg, fg=P["muted"], font=theme.F["small"], wraplength=220,
                 justify="left").pack(anchor="w", pady=(2, 0))
        self._clickable(t, cmd, P["hover"], bg)

    def _list_row(self, parent, r, icon="▤", sub=None):
        bg = P["bg"]
        row = tk.Frame(parent, bg=bg, pady=5)
        row.pack(fill="x")
        tk.Label(row, text=icon, bg=bg, fg=P["accent"], font=theme.F["icon"]).pack(side="left")
        tk.Label(row, text=_short(r["title"] or r["filename"], 90), bg=bg, fg=P["text"],
                 font=theme.F["body"], anchor="w").pack(side="left", padx=(8, 0))
        if sub is None:
            sub = f"{(r['category'] or '').replace('_', ' ')} · {_ago(r['added_at'])}"
        tk.Label(row, text=sub, bg=bg, fg=P["muted"], font=theme.F["small"]).pack(side="right")
        self._clickable(row, lambda pid=r["id"]: self.app.open_reader(pid), P["hover"], bg)


def _descendants(w):
    out = []
    for c in w.winfo_children():
        out.append(c)
        out.extend(_descendants(c))
    return out


def _set_bg(w, color):
    for x in [w] + _descendants(w):
        if isinstance(x, RoundButton):
            continue
        try:
            if isinstance(x, tk.Canvas):
                x.configure(bg=color)
            else:
                x.configure(bg=color)
        except tk.TclError:
            pass
