"""In-app PDF reader with a Claude chat panel beside it."""
from __future__ import annotations

import base64
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

import fitz

from . import claude_chat, highlights, nativepdf, theme
from .theme import P, RoundButton

GAP = 14                       # px between pages
MAX_IMG_W = 1500               # px: images sent to Claude
QUICK = (("Summarize", "Summarize this paper: problem, method, key results."),
         ("Contributions", "What are the main contributions, and what is actually new "
                           "compared to prior work?"),
         ("Limitations", "What are the limitations and open questions?"))
SEL_COLOR = (0.55, 0.75, 1.0)          # highlight colours (PDF annotations)
HIT_COLOR = (1.0, 0.9, 0.3)
CUR_HIT_COLOR = (1.0, 0.6, 0.2)


def _png_b64(pix):
    return base64.b64encode(pix.tobytes("png")).decode()


class ReaderView(ttk.Frame):
    def __init__(self, parent, app, paper, mark_id=None):
        super().__init__(parent)
        self._go_first = mark_id               # highlight to start at instead of the last position
        self.app, self.paper = app, paper
        self.pid = paper["id"]
        self.state = app.lib.get_reader_state(self.pid)
        self.doc = None
        self._pdf = None
        self._zoom = self.state["zoom"] or 1.0      # relative to fit-width
        self._pages = []                       # (x0, y0, w, h) at current scale
        self._imgs = {}                        # page index -> PhotoImage
        self._words = {}                       # page index -> words (reading order)
        self._render_job = None
        self._last_w = 0
        self._q = queue.Queue()
        self.session = None
        self.turns = [list(t) for t in self.state["turns"]]    # [[question, answer]]
        self._answer = None                    # answer being streamed
        self._sel = None                       # current selection
        self._drag_job = None
        self._attach = None                    # selection/page attached to the next question
        self._hits, self._hit_i = [], -1       # search hits [(page, Rect)]
        self.marks = app.lib.highlights(self.pid)      # saved highlights
        self._restored_scroll = False
        self.native = None                     # NativePDF when PDFKit is used
        self.canvas = None
        self._tick = 0
        self._hover = None                     # highlight under the pointer at the last look
        self._note_tip = None                  # its note (canvas mode)

        # ---- header ----
        head = ttk.Frame(self, padding=(14, 10, 14, 8)); head.pack(fill="x")
        RoundButton(head, "‹ Back", command=app.close_reader, height=28, padx=11
                    ).pack(side="left")
        title = paper["title"] or paper["filename"]
        ttk.Label(head, text=title if len(title) < 70 else title[:68] + "…",
                  font=theme.F["bold"]).pack(side="left", padx=(12, 0))
        self.chat_btn = RoundButton(head, "✦ Claude", command=self.toggle_chat, kind="accent",
                                    height=28, padx=11, tooltip="Show/hide the Claude panel")
        self.chat_btn.pack(side="right")
        RoundButton(head, "✎", command=self.toggle_highlights, height=28, padx=10,
                    tooltip="Highlights and notes").pack(side="right", padx=(0, 6))
        RoundButton(head, "Preview", command=self._open_external, height=28, padx=11,
                    tooltip="Open in Preview").pack(side="right", padx=(0, 6))
        RoundButton(head, "Print", command=lambda: app.print_paper(self.pid), height=28, padx=11,
                    tooltip="Print (⌘P)").pack(side="right", padx=(0, 6))
        self.fav_btn = RoundButton(head, "★" if paper.get("favorite") else "☆",
                                   command=self._toggle_fav, height=28, padx=10,
                                   tooltip="Favorite")
        self.fav_btn.pack(side="right", padx=(0, 6))
        for text, cmd, tip in (("+", self._zoom_in, "Zoom in (or pinch)"),
                               ("−", self._zoom_out, "Zoom out (or pinch)"),
                               ("Fit", self._fit, "Fit width")):
            RoundButton(head, text, command=cmd, height=28, padx=9, tooltip=tip
                        ).pack(side="right", padx=(0, 4))
        self.page_var = tk.StringVar(value="")
        ttk.Label(head, textvariable=self.page_var, style="Sub.TLabel"
                  ).pack(side="right", padx=(0, 10))
        self.hit_var = tk.StringVar(value="")
        ttk.Label(head, textvariable=self.hit_var, style="Sub.TLabel"
                  ).pack(side="right", padx=(0, 10))
        self.find_var = tk.StringVar()
        self.find_ent = ttk.Entry(head, textvariable=self.find_var, width=18)
        self.find_ent.pack(side="right", padx=(0, 6))
        self.find_ent.bind("<Return>", lambda e: self._find(+1))
        self.find_ent.bind("<Shift-Return>", lambda e: self._find(-1))
        self.find_ent.bind("<Escape>", lambda e: self._clear_find())
        ttk.Label(head, text="⌕", style="Sub.TLabel").pack(side="right", padx=(0, 2))

        # ---- selection bar (PDFKit mode: nothing can be drawn over the PDF) ----
        self.selbar = tk.Frame(self, bg=P["panel"], padx=12, pady=5)
        self.sel_lbl = tk.Label(self.selbar, text="", bg=P["panel"], fg=P["text"],
                                font=theme.F["small"], anchor="w")
        for text, cmd, kind in (("Copy", self._copy, "plain"),
                                ("✦ Ask…", self._attach_sel, "plain"),
                                ("✦ Explain", self._explain_sel, "accent")):
            RoundButton(self.selbar, text, command=cmd, kind=kind, bg=P["panel"], height=24,
                        padx=10, font=theme.F["small"]).pack(side="right", padx=(4, 0))
        RoundButton(self.selbar, "✎ Note…", command=self._note_sel, bg=P["panel"], height=24,
                    padx=10, font=theme.F["small"], tooltip="Highlight and write a note"
                    ).pack(side="right", padx=(4, 0))
        highlights.swatches(self.selbar, self.add_mark, P["panel"]).pack(side="right", padx=(8, 4))
        self.sel_lbl.pack(side="left", fill="x", expand=True)

        # ---- body: PDF | chat ----
        self.split = ttk.PanedWindow(self, orient="horizontal")
        self.split.pack(fill="both", expand=True)
        self.left = left = tk.Frame(self.split, bg=P["sidebar"])
        self._msg = tk.Label(left, text="Loading PDF…", bg=P["sidebar"], fg=P["muted"],
                             font=theme.F["body"])
        self._msg.place(x=20, y=20)
        self.split.add(left, weight=3)

        self.chat = self._build_chat(self.split)
        self.split.add(self.chat, weight=2)
        self._build_grip()
        self.hl_panel = highlights.HighlightsPanel(self.chat, self)    # placed over the chat
        self._hl_shown = False
        self._chat_shown = app.lib.get_meta("reader_chat", "1") != "0"
        if not self._chat_shown:
            self.split.forget(self.chat)
        self.after(80, self._place_sash)

        threading.Thread(target=self._load, daemon=True).start()
        self.after(60, self._poll)

    # ------------------------------------------------------------------ PDF
    def _build_canvas(self):
        """Tk canvas renderer (fallback when PDFKit is not available)."""
        left = self.left
        self.canvas = tk.Canvas(left, bg=P["sidebar"], highlightthickness=0,
                                yscrollincrement=4, cursor="xterm")
        sb = ttk.Scrollbar(left, orient="vertical", command=self._yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        c = self.canvas
        c.bind("<Configure>", self._on_resize)
        theme.bind_scroll(c, self._scroll_px)
        c.bind("<Shift-MouseWheel>", lambda e: "break")
        c.bind("<ButtonPress-1>", self._sel_start)
        c.bind("<B1-Motion>", self._sel_move)
        c.bind("<ButtonRelease-1>", self._sel_end)
        c.bind("<Double-Button-1>", self._sel_word)
        for seq in ("<Command-c>", "<Command-C>"):
            c.bind(seq, lambda e: self._copy())

    def _open_pdf(self, data):
        self._pdf = data
        self.doc = fitz.open(stream=data, filetype="pdf")
        self._msg.place_forget()
        if nativepdf.available(self.left):
            try:
                self.native = nativepdf.NativePDF(self.left, data, bg=P["sidebar"])
                for m in self.marks:
                    self.native.set_mark(m["id"], m["rects"], highlights.HEX.get(
                        m["color"], highlights.COLORS[0][1]))
                self.after(120, self._restore_native)
            except Exception:
                self.native = None
        if self.native is None:
            self._build_canvas()
            self.update_idletasks()
            self._layout()
            if self._go_first is not None:       # again after each resize while the view opens
                self.go_to_mark(self._go_first)
                self.after(1000, lambda: setattr(self, "_go_first", None))
        self._restore_chat()

    def _restore_native(self):
        n = self.native
        if n is None:
            return
        n.set_zoom(self.state.get("zoom") or 0)
        n.go_to_fraction(self.state.get("scroll") or 0)
        if self._go_first is not None:
            self.go_to_mark(self._go_first)

    def _native_tick(self):
        """Page label and selection bar, a few times a second."""
        n = self.native
        self.page_var.set(f"Page {n.current_index() + 1} / {n.page_count()}")
        clicked = n.clicked_mark()
        text, i = n.selection()
        if clicked is not None and not text:
            self.show_highlights(clicked)
        if text:
            if not self._sel or self._sel.get("text") != text:
                self._sel = {"mode": "text", "page": i, "text": text}
                self.sel_lbl.config(text=f'“{_short(text, 90)}”  · page {i + 1}')
            if not self.selbar.winfo_ismapped():
                self.selbar.pack(fill="x", before=self.split)
        elif self.selbar.winfo_ismapped():
            self._sel = None
            self.selbar.pack_forget()

    def _zoom_in(self):
        if self.native:
            self.native.zoom_in()
        else:
            self._set_zoom(self._zoom * 1.2)

    def _zoom_out(self):
        if self.native:
            self.native.zoom_out()
        else:
            self._set_zoom(self._zoom / 1.2)

    def _fit(self):
        if self.native:
            self.native.fit()
        else:
            self._set_zoom(1.0)

    def _load(self):
        try:
            with open(self.paper["abspath"], "rb") as f:   # also pulls it from iCloud
                self._q.put(("pdf", f.read()))
        except OSError as e:
            self._q.put(("pdf_err", str(e)))

    def _poll(self):
        if not self.winfo_exists():
            return
        try:
            while True:
                kind, val = self._q.get_nowait()
                if kind == "pdf":
                    self._open_pdf(val)
                elif kind == "pdf_err":
                    self._msg.config(text=f"Could not open the PDF: {val}")
                elif kind == "delta":
                    self._answer += val
                    self._append(val, "claude")
                elif kind == "done":
                    self._finish_answer(val)
        except queue.Empty:
            pass
        self._tick += 1
        if self._tick % 2 == 0 and self.doc is not None:
            try:
                self._hover_tick()
            except Exception:
                pass
        if self.native is not None and self._tick % 4 == 0:
            try:
                self._native_tick()
            except Exception:
                pass
        self.after(50, self._poll)

    def _scale(self, page):
        avail = max(200, self.canvas.winfo_width() - 2 * GAP)
        return avail / page.rect.width * self._zoom

    def _layout(self):
        if not self.doc:
            return
        cw = self.canvas.winfo_width()
        y, self._pages = GAP, []
        for page in self.doc:
            z = self._scale(page)
            w, h = int(page.rect.width * z), int(page.rect.height * z)
            self._pages.append((max(GAP, (cw - w) // 2), y, w, h))
            y += h + GAP
        self.canvas.delete("page")
        self._hide_popup()
        self._imgs.clear()
        for i, (x0, y0, w, h) in enumerate(self._pages):
            self.canvas.create_rectangle(x0, y0, x0 + w, y0 + h, fill="white",
                                         outline=P["sep"], tags=("page", f"bg{i}"))
        width = max(cw, max(w for _, _, w, _ in self._pages) + 2 * GAP)
        self.canvas.configure(scrollregion=(0, 0, width, y))
        if not self._restored_scroll:
            self._restored_scroll = True
            self.canvas.yview_moveto(self.state["scroll"] or 0.0)
        self._schedule_render()

    def _visible_pages(self):
        top = self.canvas.canvasy(0)
        bot = top + self.canvas.winfo_height()
        return [i for i, (_, y0, w, h) in enumerate(self._pages) if y0 + h >= top and y0 <= bot]

    def _schedule_render(self, delay=30):
        if self._render_job:
            self.after_cancel(self._render_job)
        self._render_job = self.after(delay, self._render_visible)

    def _render_visible(self):
        self._render_job = None
        if not self.doc or not self._pages:
            return
        vis = self._visible_pages()
        if not vis:
            return
        self.page_var.set(f"Page {vis[0] + 1} / {len(self._pages)}")
        want = set(range(max(0, vis[0] - 1), min(len(self._pages), vis[-1] + 2)))
        for i in list(self._imgs):                       # free far-away pages
            if i not in want:
                self.canvas.delete(f"img{i}")
                del self._imgs[i]
        for i in sorted(want, key=lambda i: i not in vis):
            if i not in self._imgs:
                self._render_page(i)

    def _render_page(self, i):
        """(Re)draw page i, with the selection and search hits highlighted."""
        x0, y0, w, h = self._pages[i]
        page = self.doc[i]
        z = w / page.rect.width
        annots = []
        try:
            for rects, color in self._highlights(i):
                a = page.add_highlight_annot(rects)
                a.set_colors(stroke=color)
                a.update()
                annots.append(a)
            pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, annots=True)
        finally:
            for a in annots:
                page.delete_annot(a)
        img = tk.PhotoImage(data=_png_b64(pix))
        self._imgs[i] = img
        self.canvas.delete(f"img{i}")
        self.canvas.create_image(x0, y0, anchor="nw", image=img, tags=("page", f"img{i}"))
        self.canvas.tag_raise("popup")

    def _highlights(self, i):
        out = [([self._to_fitz(i, q) for q in m["rects"] if q[0] == i], highlights.rgb(m["color"]))
               for m in self.marks if any(q[0] == i for q in m["rects"])]
        hits = [r for k, (p, r) in enumerate(self._hits) if p == i and k != self._hit_i]
        if hits:
            out.append((hits, HIT_COLOR))
        if 0 <= self._hit_i < len(self._hits) and self._hits[self._hit_i][0] == i:
            out.append(([self._hits[self._hit_i][1]], CUR_HIT_COLOR))
        s = self._sel
        if s and s["page"] == i and s["mode"] == "text" and s.get("rects"):
            out.append((s["rects"], SEL_COLOR))
        return out

    def _yview(self, *args):
        self.canvas.yview(*args)
        self._schedule_render()

    def _scroll_px(self, px):
        # yscrollincrement=4: one unit is 4 px; the old Tk 8.6 rate was 8 px per wheel step, so
        # pixel input is doubled to keep that feel
        self.canvas.yview_scroll(int(px / 2) or (1 if px > 0 else -1), "units")
        self._schedule_render()

    def _on_resize(self, e):
        if abs(e.width - self._last_w) > 2:
            self._last_w = e.width
            if self.doc:
                frac = self.canvas.yview()[0]
                self.after_idle(self._relayout, frac)
        else:
            self._schedule_render()

    def _relayout(self, frac):
        self._layout()
        self.canvas.yview_moveto(frac)
        if self._go_first is not None:
            self.go_to_mark(self._go_first)

    def _set_zoom(self, z):
        self._zoom = min(4.0, max(0.4, z))
        frac = self.canvas.yview()[0]
        self._layout()
        self.canvas.yview_moveto(frac)

    def current_page(self):
        if self.native:
            return self.native.current_index() + 1
        vis = self._visible_pages()
        return vis[0] + 1 if vis else 1

    def _toggle_fav(self):
        on = self.app.toggle_favorite(self.pid)
        self.fav_btn.text = "★" if on else "☆"
        self.fav_btn._draw(False)

    def _open_external(self):
        from .app import open_path
        open_path(self.paper["abspath"])

    # ------------------------------------------------------------ selection
    def _to_page(self, cx, cy):
        """Canvas point -> (page index, fitz.Point) or (None, None)."""
        for i, (x0, y0, w, h) in enumerate(self._pages):
            if y0 - GAP / 2 <= cy <= y0 + h + GAP / 2:
                z = w / self.doc[i].rect.width
                px = min(max(cx - x0, 0), w) / z
                py = min(max(cy - y0, 0), h) / z
                return i, fitz.Point(px, py)
        return None, None

    def _page_words(self, i):
        if i not in self._words:
            self._words[i] = self.doc[i].get_text("words")
        return self._words[i]

    def _nearest_word(self, i, pt):
        best, bd = None, 1e9
        for k, w in enumerate(self._page_words(i)):
            dx = max(w[0] - pt.x, 0, pt.x - w[2])
            dy = max(w[1] - pt.y, 0, pt.y - w[3])
            d = dx + 3 * dy                     # prefer the same line
            if d < bd:
                best, bd = k, d
        return best, bd

    def _sel_start(self, e):
        self.canvas.focus_set()
        self._hide_popup()
        old = self._sel
        self._sel = None
        if old and old["mode"] == "text" and old["page"] in self._imgs:
            self._render_page(old["page"])
        self.canvas.delete("region")
        if not self.doc:
            return
        cx, cy = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        i, pt = self._to_page(cx, cy)
        if i is None:
            return
        k, d = self._nearest_word(i, pt)
        mode = "text" if k is not None and d < 6 else "region"
        self._sel = {"page": i, "mode": mode, "a": pt, "b": pt, "ka": k, "kb": k,
                     "c0": (cx, cy), "moved": False}

    def _sel_move(self, e):
        s = self._sel
        if not s:
            return
        cx, cy = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        if abs(cx - s["c0"][0]) + abs(cy - s["c0"][1]) > 4:
            s["moved"] = True
        i, pt = self._to_page(cx, cy)
        if i != s["page"]:                       # selections stay on one page
            pt = fitz.Point(pt.x, 0 if (i or 0) > s["page"] else 1e5) if pt else s["b"]
            pt = fitz.Point(pt.x, min(max(pt.y, 0), self.doc[s["page"]].rect.height))
        s["b"] = pt
        if s["mode"] == "region":
            self._draw_region()
        else:
            s["kb"] = self._nearest_word(s["page"], pt)[0]
            if not self._drag_job:               # throttle re-rendering while dragging
                self._drag_job = self.after(40, self._drag_render)
        # auto-scroll near the edges
        h = self.canvas.winfo_height()
        if e.y < 20 or e.y > h - 20:
            self.canvas.yview_scroll(-6 if e.y < 20 else 6, "units")
            self._schedule_render()

    def _drag_render(self):
        self._drag_job = None
        s = self._sel
        if s and s["mode"] == "text":
            self._update_text_sel()
            self._render_page(s["page"])

    def _update_text_sel(self):
        s = self._sel
        words = self._page_words(s["page"])
        k0, k1 = sorted((s["ka"], s["kb"]))
        sel = words[k0:k1 + 1]
        lines = {}
        for w in sel:                            # one highlight box per text line
            key = (w[5], w[6])
            r = fitz.Rect(w[:4])
            lines[key] = lines[key] | r if key in lines else r
        s["rects"] = list(lines.values())
        text, last = [], None
        for w in sel:
            key = (w[5], w[6])
            text.append(("\n" if last and key[0] != last[0] else " " if last else "") + w[4])
            last = key
        s["text"] = "".join(text).replace("- ", "-")

    def _region_rect(self):
        s = self._sel
        r = fitz.Rect(s["a"], s["b"])
        r.normalize()
        return r

    def _draw_region(self):
        s = self._sel
        x0, y0, w, h = self._pages[s["page"]]
        z = w / self.doc[s["page"]].rect.width
        r = self._region_rect()
        self.canvas.delete("region")
        self.canvas.create_rectangle(x0 + r.x0 * z, y0 + r.y0 * z, x0 + r.x1 * z, y0 + r.y1 * z,
                                     outline=P["accent"], width=2, dash=(5, 3), tags="region")

    def _sel_end(self, e):
        s = self._sel
        if not s:
            return
        if not s["moved"]:                       # a plain click clears the selection
            self._sel = None
            return
        if self._drag_job:
            self.after_cancel(self._drag_job)
            self._drag_job = None
        if s["mode"] == "text":
            self._update_text_sel()
            self._render_page(s["page"])
            if not s.get("text", "").strip():
                self._sel = None
                return
        else:
            r = self._region_rect()
            if r.width < 12 or r.height < 12:    # too small to mean anything
                self.canvas.delete("region")
                self._sel = None
                return
        self._show_popup(self.canvas.canvasx(e.x), self.canvas.canvasy(e.y))

    def _sel_word(self, e):
        """Double-click: select the word under the pointer."""
        cx, cy = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        i, pt = self._to_page(cx, cy)
        if i is None:
            return
        k, d = self._nearest_word(i, pt)
        if k is None or d > 6:
            return
        self._sel = {"page": i, "mode": "text", "a": pt, "b": pt, "ka": k, "kb": k,
                     "c0": (cx, cy), "moved": True}
        self._update_text_sel()
        self._render_page(i)
        self._show_popup(cx, cy)

    def _show_popup(self, cx, cy):
        self._hide_popup()
        s = self._sel
        f = tk.Frame(self.canvas, bg=P["panel"], highlightthickness=1,
                     highlightbackground=P["sep"], padx=4, pady=4)
        kind = "text" if s["mode"] == "text" else "region"
        RoundButton(f, "✦ Explain", kind="accent", bg=P["panel"], height=26, padx=10,
                    font=theme.F["small"], command=self._explain_sel).pack(side="left")
        RoundButton(f, "✦ Ask…", bg=P["panel"], height=26, padx=10, font=theme.F["small"],
                    command=self._attach_sel).pack(side="left", padx=(4, 0))
        if kind == "text":
            RoundButton(f, "Copy", bg=P["panel"], height=26, padx=10, font=theme.F["small"],
                        command=self._copy).pack(side="left", padx=(4, 0))
            highlights.swatches(f, self.add_mark, P["panel"]).pack(side="left", padx=(6, 0))
            RoundButton(f, "✎ Note…", bg=P["panel"], height=26, padx=10, font=theme.F["small"],
                        command=self._note_sel).pack(side="left", padx=(4, 0))
        self._popup = f
        self.canvas.create_window(cx + 8, cy + 12, anchor="nw", window=f, tags="popup")

    def _hide_popup(self):
        """Remove the Explain/Ask/Copy bar."""
        if self.canvas is None:
            return
        self.canvas.delete("popup")
        f = getattr(self, "_popup", None)
        self._popup = None
        if f is not None:
            # destroy only after the current click has finished: destroying the button inside its
            # own ButtonRelease leaves Tk's pointer grab on a dead widget on macOS, and later
            # clicks go astray
            def gone(f=f):
                try:
                    f.destroy()
                except tk.TclError:
                    pass
            self.after(60, gone)

    def _copy(self):
        if self.native:
            self.native.copy()
            return
        s = self._sel
        if s and s["mode"] == "text" and s.get("text"):
            self.clipboard_clear()
            self.clipboard_append(s["text"])
            self._hide_popup()

    def _sel_payload(self):
        """(label, quote text or None, image b64 or None) for the selection."""
        s = self._sel
        n = (s["page"] or 0) + 1
        if s["mode"] == "text":
            t = s["text"].strip()
            return f"selection on page {n}", t[:4000], None
        r = self._region_rect()
        page = self.doc[s["page"]]
        z = min(3.0, MAX_IMG_W / max(r.width, 1))
        pix = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=r, alpha=False)
        return f"region of page {n}", None, _png_b64(pix)

    def _explain_sel(self):
        if not self._sel:
            return
        label, text, img = self._sel_payload()
        self._hide_popup()
        if text:
            self.ask(f'Explain this passage ({label}):\n"{text}"',
                     shown=f'Explain: "{_short(text)}"  ({label})')
        else:
            self.ask(f"Explain what this {label} shows (image attached).",
                     images=[img], shown=f"Explain the {label}  📎 image")

    def _attach_sel(self):
        if not self._sel:
            return
        label, text, img = self._sel_payload()
        self._hide_popup()
        self._attach = {"label": label, "text": text, "img": img}
        self.attach_lbl.config(text=f"📎 {label}" + (f': "{_short(text, 50)}"' if text else
                                                     " (image)"))
        self.attach_row.pack(side="bottom", fill="x", padx=12, before=self._bottom)
        if self._hl_shown:
            self.hide_highlights()
        if not self._chat_shown:
            self.toggle_chat()
        self.input.focus_set()

    def _clear_attach(self):
        self._attach = None
        self.attach_row.pack_forget()

    # ----------------------------------------------------------- highlights
    def _to_fitz(self, i, q):
        """[page, x0, y0, x1, y1] in PDF coordinates -> fitz.Rect on page i, before its rotation
        (as fitz gives words and takes annotations)."""
        return (fitz.Rect(q[1:]) * self.doc[i].transformation_matrix).normalize()

    def _from_fitz(self, i, r):
        r = (fitz.Rect(r) * ~self.doc[i].transformation_matrix).normalize()
        return [i] + [round(v, 2) for v in r]

    def mark(self, mark_id):
        return next((m for m in self.marks if m["id"] == mark_id), None)

    def add_mark(self, color):
        """Highlight the selection and save it; returns its id."""
        s = self._sel
        if self.native:
            text, rects = self.native.selection()[0], self.native.selection_rects()
        elif s and s["mode"] == "text" and s.get("rects"):
            text, rects = s.get("text"), [self._from_fitz(s["page"], r) for r in s["rects"]]
        else:
            return None
        if not text or not rects:
            return None
        old = next((m for m in self.marks if m["rects"] == rects), None)
        if old:                                  # the same text again: only the color changes
            mark_id = old["id"]
            self.recolor_mark(mark_id, color)
        else:
            mark_id = self.app.lib.add_highlight(self.pid, rects, color, text.strip())
            self._marks_changed(mark_id)
        self._sel = None
        self._hide_popup()
        if self.native:
            self.native.clear_selection()
        else:
            self._rerender_all()
        return mark_id

    def _marks_changed(self, mark_id):
        """Read the highlights again after one was added, changed or deleted, and redraw it."""
        before = self.mark(mark_id)
        self.marks = self.app.lib.highlights(self.pid)
        m = self.mark(mark_id)
        if self.native:
            if m:
                self.native.set_mark(mark_id, m["rects"], highlights.HEX[m["color"]])
            else:
                self.native.drop_mark(mark_id)
        elif self.canvas is not None:
            for i in {q[0] for q in (m or before or {"rects": []})["rects"]} & set(self._imgs):
                self._render_page(i)
        self.hl_panel.refresh()
        self.app.refresh_sidebar()              # number of notes

    def recolor_mark(self, mark_id, color):
        self.app.lib.update_highlight(mark_id, color=color)
        self._marks_changed(mark_id)

    def set_mark_note(self, mark_id, note):
        m = self.mark(mark_id)
        if m and m["note"] != note:
            self.app.lib.update_highlight(mark_id, note=note)
            m["note"] = note
            self.hl_panel.refresh()
            self.app.refresh_sidebar()

    def delete_mark(self, mark_id):
        if self.hl_panel.editing == mark_id:
            self.hl_panel.close_editor()
        self.app.lib.delete_highlight(mark_id)
        self._marks_changed(mark_id)

    def go_to_mark(self, mark_id):
        m = self.mark(mark_id)
        if not m or not self.doc:
            return
        first = m["rects"][0] if m["rects"] else None
        if self.native:
            self.native.go_to(m["page"], first and first[4])
        elif m["page"] < len(self._pages):
            _x, y0, w, _h = self._pages[m["page"]]
            z = w / self.doc[m["page"]].rect.width
            box = first and self._to_fitz(m["page"], first) * self.doc[m["page"]].rotation_matrix
            top = box.normalize().y0 * z if first else 0
            height = float(self.canvas.cget("scrollregion").split()[3])
            self.canvas.yview_moveto(max(0, (y0 + top - 80) / height))
            self._schedule_render()

    # note of the highlight under the pointer
    def _hover_tick(self):
        if self.native:
            mark_id, box = self.native.hovered_mark()
        else:
            mark_id, box = self._hovered_on_canvas()
        m = self.mark(mark_id) if mark_id is not None else None
        rested, self._hover = mark_id == self._hover, mark_id     # not while just passing over
        if m is None or not m["note"] or not rested:
            self._hide_note()
        elif self.native:
            self.native.show_note(m["note"], box, P["text"], P["bg"])
        else:
            self._show_note_on_canvas(m["note"], box)

    def _hide_note(self):
        if self.native:
            self.native.hide_note()
        if self._note_tip is not None:
            self._note_tip.destroy()
            self._note_tip = None

    def _hovered_on_canvas(self):
        """(highlight id, its box in canvas window pixels) or (None, None)."""
        c = self.canvas
        x, y = c.winfo_pointerxy()
        if c.winfo_containing(x, y) is not c or self._popup_open():
            return None, None
        cx, cy = c.canvasx(x - c.winfo_rootx()), c.canvasy(y - c.winfo_rooty())
        i, pt = self._to_page(cx, cy)
        if i is None:
            return None, None
        x0, y0, w, _h = self._pages[i]
        page = self.doc[i]
        z = w / page.rect.width
        for m in reversed(self.marks):
            for q in m["rects"]:
                if q[0] != i:
                    continue
                r = (self._to_fitz(i, q) * page.rotation_matrix).normalize()
                if r.contains(pt):
                    dx, dy = x0 - c.canvasx(0), y0 - c.canvasy(0)
                    return m["id"], (r.x0 * z + dx, r.y0 * z + dy, r.x1 * z + dx, r.y1 * z + dy)
        return None, None

    def _popup_open(self):
        return getattr(self, "_popup", None) is not None

    def _show_note_on_canvas(self, text, box):
        c = self.canvas
        if self._note_tip is None:
            self._note_tip = tk.Label(c, bg=P["text"], fg=P["bg"], font=theme.F["body"],
                                      justify="left", padx=10, pady=7)
        t = self._note_tip
        t.config(text=text, wraplength=max(80, min(340, c.winfo_width() - 60)))
        t.update_idletasks()
        w, h = t.winfo_reqwidth(), t.winfo_reqheight()
        y = box[3] + 6
        if y + h > c.winfo_height() - 4:             # no room below
            y = max(4, box[1] - h - 6)
        t.place(x=max(6, min(box[0], c.winfo_width() - w - 6)), y=y)

    def _note_sel(self):
        mark_id = self.add_mark("yellow")
        if mark_id is not None:
            self.show_highlights(mark_id)

    def show_highlights(self, edit=None):
        if not self._chat_shown:
            self.toggle_chat()
        self._hl_shown = True
        self.hl_panel.place(x=8, y=0, relwidth=1, width=-8, relheight=1)   # beside the grip
        self.hl_panel.lift()
        if edit is not None:
            self.hl_panel.edit(edit)

    def hide_highlights(self):
        self.hl_panel.finish()
        self._hl_shown = False
        self.hl_panel.place_forget()

    def toggle_highlights(self):
        if self._hl_shown and self._chat_shown:
            self.hide_highlights()
        else:
            self.show_highlights()

    def highlights_to_notes(self):
        self.hl_panel.keep_typed()
        if not self.marks:
            self.hl_panel.info.config(text="No highlights yet.")
            return
        p = self.app.lib.get_paper(self.pid)
        self.app.lib.update_paper(self.pid, notes=highlights.into_notes(p.get("notes"), self.marks))
        self.app.lib.conn.commit()
        if getattr(self.app, "current_id", None) == self.pid:
            self.app.load_detail(self.pid)
        self.hl_panel.info.config(text="✓ Highlights are in this paper's Notes.")

    # --------------------------------------------------------------- search
    def focus_find(self):
        if self.native:
            self.native.focus_tk()
        self.find_ent.focus_set()
        self.find_ent.select_range(0, "end")

    def _find(self, step):
        term = self.find_var.get().strip()
        if not term or not self.doc:
            return "break"
        if self.native:
            k, n = self.native.find(term, step)
            self.hit_var.set(f"{k} / {n}" if n else "no match")
            return "break"
        if getattr(self, "_hits_term", None) != term:
            self._hits_term = term
            self._hits = [(i, r) for i, page in enumerate(self.doc)
                          for r in page.search_for(term)]
            self._hit_i = -1 if step > 0 else 0
        if not self._hits:
            self.hit_var.set("no match")
            self._rerender_all()
            return "break"
        self._hit_i = (self._hit_i + step) % len(self._hits)
        self.hit_var.set(f"{self._hit_i + 1} / {len(self._hits)}")
        i, r = self._hits[self._hit_i]
        x0, y0, w, h = self._pages[i]
        z = w / self.doc[i].rect.width
        height = float(self.canvas.cget("scrollregion").split()[3])
        self.canvas.yview_moveto(max(0, (y0 + r.y0 * z - 120) / height))
        self._rerender_all()
        return "break"

    def _clear_find(self):
        self.find_var.set("")
        self._hits, self._hit_i, self._hits_term = [], -1, None
        self.hit_var.set("")
        if self.native:
            self.native.clear_find()
            return
        self._rerender_all()
        self.canvas.focus_set()

    def _rerender_all(self):
        for i in list(self._imgs):
            self.canvas.delete(f"img{i}")
        self._imgs.clear()
        self._render_visible()

    # ------------------------------------------------------------- layout
    def _place_sash(self):
        if not self._chat_shown:
            return
        self.split.update_idletasks()
        w = self.split.winfo_width()
        if w > 600:
            try:
                want = int(self.app.lib.get_meta("reader_chat_w", "0") or 0)
            except ValueError:
                want = 0
            self._set_chat_width(want or max(340, min(460, w * 2 // 5)))

    CHAT_MIN, PDF_MIN = 320, 360

    def _set_chat_width(self, want):
        w = self.split.winfo_width()
        self.split.sashpos(0, max(self.PDF_MIN, w - max(self.CHAT_MIN, want)))

    def _build_grip(self):
        """Drag handle on the Claude panel's left edge (the sash itself is only 1 px wide)."""
        g = tk.Frame(self.chat, bg=P["panel"], cursor="sb_h_double_arrow")
        g.place(x=0, y=0, width=8, relheight=1)
        g.lift()
        line = tk.Frame(g, bg=P["accent"], cursor="sb_h_double_arrow")
        self._gripping = False

        def lit(on):
            if on:
                line.place(x=0, y=0, width=3, relheight=1)
            elif not self._gripping:
                line.place_forget()

        def press(_e):
            self._gripping = True
            lit(True)

        def drag(e):
            right = self.split.winfo_rootx() + self.split.winfo_width()
            self._set_chat_width(right - e.x_root)

        def release(_e):
            self._gripping = False
            lit(False)
            self.app.lib.set_meta("reader_chat_w", str(
                self.split.winfo_width() - self.split.sashpos(0)))
            self.app.lib.conn.commit()

        def reset(_e):
            self.app.lib.set_meta("reader_chat_w", "0")
            self.app.lib.conn.commit()
            self._place_sash()

        def leave(e):                    # moving onto the line itself is not leaving
            if g.winfo_containing(e.x_root, e.y_root) not in (g, line):
                lit(False)

        g.bind("<Enter>", lambda e: lit(True))
        for w in (g, line):
            w.bind("<Leave>", leave)
            w.bind("<ButtonPress-1>", press)
            w.bind("<B1-Motion>", drag)
            w.bind("<ButtonRelease-1>", release)
            w.bind("<Double-ButtonRelease-1>", lambda e: (release(e), reset(e)))

    def toggle_chat(self):
        if self._chat_shown and self._hl_shown:     # the highlights are in front: show the chat
            self.hide_highlights()
            return
        self._chat_shown = not self._chat_shown
        if self._chat_shown:
            self.split.add(self.chat, weight=2)
            self.after(30, self._place_sash)
            self.input.focus_set()
        else:
            self.split.forget(self.chat)
        self.app.lib.set_meta("reader_chat", "1" if self._chat_shown else "0")
        self.app.lib.conn.commit()

    # ----------------------------------------------------------------- chat
    def _build_chat(self, parent):
        f = tk.Frame(parent, bg=P["panel"])
        top = tk.Frame(f, bg=P["panel"]); top.pack(fill="x", padx=12, pady=(10, 6))
        tk.Label(top, text="✦ Ask Claude", bg=P["panel"], fg=P["text"],
                 font=theme.F["bold"]).pack(side="left")
        RoundButton(top, "New chat", command=self.new_chat, bg=P["panel"], height=24, padx=9,
                    font=theme.F["small"], tooltip="Forget this conversation"
                    ).pack(side="right")
        RoundButton(top, "Save to notes", command=self.save_to_notes, bg=P["panel"],
                    height=24, padx=9, font=theme.F["small"],
                    tooltip="Add Claude's last answer to this paper's Notes"
                    ).pack(side="right", padx=(0, 4))

        quick = tk.Frame(f, bg=P["panel"]); quick.pack(fill="x", padx=12, pady=(0, 6))
        ask, show = tk.Frame(quick, bg=P["panel"]), tk.Frame(quick, bg=P["panel"])
        for label, q in QUICK:
            RoundButton(ask, label, command=lambda q=q: self.ask(q), bg=P["panel"],
                        height=24, padx=9, font=theme.F["small"]).pack(side="left", padx=(0, 4))
        RoundButton(ask, "Read next", command=lambda: self.app.open_next(self.pid), bg=P["panel"],
                    height=24, padx=9, font=theme.F["small"],
                    tooltip="Claude picks papers worth reading from this paper's references"
                    ).pack(side="left", padx=(0, 4))
        RoundButton(show, "This page", bg=P["panel"], height=24, padx=9, font=theme.F["small"],
                    tooltip="Sends an image of the page you are looking at",
                    command=self._ask_page).pack(side="left")
        RoundButton(show, "This view", bg=P["panel"], height=24, padx=9, font=theme.F["small"],
                    tooltip="Sends what is on screen — pinch into a figure first",
                    command=self._ask_view).pack(side="left", padx=(4, 0))
        ask.grid(row=0, column=0, sticky="w")

        def flow(e):                     # narrow panel: second group on its own row
            if e.width >= ask.winfo_reqwidth() + show.winfo_reqwidth():
                show.grid(row=0, column=1, sticky="w", pady=0)
            else:
                show.grid(row=1, column=0, sticky="w", pady=(4, 0))
        quick.bind("<Configure>", flow)

        self._bottom = bottom = tk.Frame(f, bg=P["panel"])
        bottom.pack(side="bottom", fill="x", padx=12, pady=(6, 12))
        self.input = tk.Text(bottom, height=3, wrap="word", padx=8, pady=6, undo=True)
        self.input.bind("<Return>", self._on_return)
        self.input.bind("<FocusIn>", lambda e: self.native and self.native.focus_tk(), add="+")
        self.send_btn = RoundButton(bottom, "Send", command=self._send_typed, kind="accent",
                                    bg=P["panel"], height=30, padx=12)
        self.send_btn.pack(side="right", padx=(6, 0), anchor="s")     # first: never squeezed out
        self.input.pack(side="left", fill="x", expand=True)
        self.attach_row = tk.Frame(f, bg=P["panel"])
        self.attach_lbl = tk.Label(self.attach_row, text="", bg=P["panel"], fg=P["accent"],
                                   font=theme.F["small"], anchor="w")
        self.attach_lbl.pack(side="left", fill="x", expand=True)
        RoundButton(self.attach_row, "✕", command=self._clear_attach, bg=P["panel"], height=20,
                    padx=6, font=theme.F["small"]).pack(side="right")
        self.note = tk.Label(f, text="", bg=P["panel"], fg=P["muted"], font=theme.F["small"],
                             anchor="w", justify="left")
        self.note.pack(side="bottom", fill="x", padx=12)
        self.note.bind("<Configure>", lambda e: self.note.configure(wraplength=e.width - 4))

        body = tk.Frame(f, bg=P["panel"]); body.pack(fill="both", expand=True, padx=12)
        self.log = tk.Text(body, wrap="word", padx=10, pady=8, state="disabled",
                           bg=P["bg"], cursor="arrow", spacing1=2, spacing3=2)
        lsb = ttk.Scrollbar(body, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=lsb.set)
        lsb.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        self.log.tag_configure("user", foreground=P["accent"], font=theme.F["bold"],
                               spacing1=10)
        self.log.tag_configure("claude", foreground=P["text"])
        self.log.tag_configure("err", foreground=P["accent"], font=theme.F["small"])
        self.log.bind("<1>", lambda e: self.log.focus_set())   # selectable / copyable
        return f

    def _on_return(self, e):
        if e.state & 0x1:                       # Shift+Return: new line
            return None
        self._send_typed()
        return "break"

    def _send_typed(self):
        if self.session and self.session.busy:
            self.session.stop()
            return
        q = self.input.get("1.0", "end").strip()
        a = self._attach
        if not q and not a:
            return
        self.input.delete("1.0", "end")
        if a:
            self._clear_attach()
            q = q or "Explain this."
            if a["text"]:
                self.ask(f'About this passage ({a["label"]}):\n"{a["text"]}"\n\n{q}',
                         shown=f'{q}  📎 "{_short(a["text"])}"')
            else:
                self.ask(f"About this {a['label']} (image attached): {q}",
                         images=[a["img"]], shown=f"{q}  📎 {a['label']}")
        else:
            self.ask(q)

    def _ask_page(self):
        if not self.doc:
            return
        n = self.current_page()
        page = self.doc[n - 1]
        z = min(2.0, MAX_IMG_W / page.rect.width)
        img = _png_b64(page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False))
        self.ask(f"Explain page {n} (image attached) in plain words: what it says, what its "
                 "figures and equations show, and why it matters.",
                 images=[img], shown=f"Explain page {n}  📎 page image")

    def _ask_view(self):
        """Ask about exactly what is on screen (PDFKit: zoom into a figure)."""
        if not self.doc:
            return
        if not self.native:
            return self._ask_page()
        i, clip = self.native.visible_clip()
        if i is None:
            return self._ask_page()
        page = self.doc[i]
        r = fitz.Rect(clip) & page.rect
        z = min(4.0, MAX_IMG_W / max(r.width, 1))
        img = _png_b64(page.get_pixmap(matrix=fitz.Matrix(z, z), clip=r, alpha=False))
        self.ask(f"Explain what this part of page {i + 1} shows (image attached): the figure, "
                 "table or equations in it and what they mean.",
                 images=[img], shown=f"Explain this view of page {i + 1}  📎 image")

    def _append(self, text, tag):
        self.log.configure(state="normal")
        self.log.insert("end", text, tag)
        self.log.configure(state="disabled")
        self.log.see("end")

    def _ensure_session(self):
        if self.session is None:
            p = self.paper
            authors = [a if isinstance(a, str) else a.get("name", "")
                       for a in (p.get("authors") or [])]
            self.session = claude_chat.ChatSession(
                p["title"] or p["filename"], authors, p["year"], self._pdf,
                session_id=self.state.get("session_id"), prior=self.turns,
                language=self.app.lib.get_meta("claude_lang", "Korean") or "Korean")
        return self.session

    def ask(self, question, images=(), shown=None):
        if not self._pdf:
            self.note.config(text="The PDF is still loading…")
            return
        s = self._ensure_session()
        if s.busy:
            return
        if self._hl_shown:
            self.hide_highlights()
        if not self._chat_shown:
            self.toggle_chat()
        first = s.session_id is None and not s.history
        shown = shown or question
        self._append(("" if self.log.index("end-1c") == "1.0" else "\n\n") + shown + "\n",
                     "user")
        self.turns.append([shown, ""])
        self._answer = ""
        self.note.config(text="Claude is reading the paper…" if first else "Claude is thinking…")
        self._set_send(stop=True)
        s.send(question, on_delta=lambda t: self._q.put(("delta", t)),
               on_done=lambda err: self._q.put(("done", err)), images=images)

    def _finish_answer(self, err):
        if self.turns:
            self.turns[-1][1] = self._answer or ""
            if not self.turns[-1][1]:
                self.turns.pop()                 # failed turn: don't keep it
        if err:
            self._append(f"\n⚠ {err}", "err")
        s = self.session
        cut = " · paper text was cut (very long PDF)" if s and s.truncated else ""
        self.note.config(text=f"via {s.via if s and s.via else 'Claude'}{cut}")
        self._set_send(stop=False)
        self._persist()

    def _set_send(self, stop):
        b = self.send_btn
        b.text = "Stop" if stop else "Send"
        b.kind = "plain" if stop else "accent"
        b._draw(False)

    def new_chat(self):
        if self.session and self.session.busy:
            self.session.stop()
        self.session = None
        self.turns = []
        self.state["session_id"] = None
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.note.config(text="")
        self._persist()

    def save_to_notes(self):
        done = [t for t in self.turns if t[1]]
        if not done:
            self.note.config(text="Nothing to save yet — ask Claude something first.")
            return
        q, a = done[-1]
        p = self.app.lib.get_paper(self.pid)
        entry = f"✦ Claude ({time.strftime('%Y-%m-%d')}) — {q}\n{a.strip()}"
        notes = (p.get("notes") or "").rstrip()
        self.app.lib.update_paper(self.pid, notes=(notes + "\n\n" if notes else "") + entry)
        self.app.lib.conn.commit()
        if getattr(self.app, "current_id", None) == self.pid:
            self.app.load_detail(self.pid)
        self.note.config(text="Saved the last answer to this paper's Notes.")

    def _persist(self):
        try:
            if self.native:
                frac, zoom = self.native.position(), self.native.zoom()
            else:
                frac = self.canvas.yview()[0] if self._pages else self.state.get("scroll", 0.0)
                zoom = self._zoom
            sid = self.session.session_id if self.session else self.state.get("session_id")
            self.state.update(scroll=frac, zoom=zoom, session_id=sid)
            self.app.lib.set_reader_state(self.pid, frac, zoom, sid, self.turns)
        except Exception:
            pass                                  # never block closing the reader

    def _restore_chat(self):
        if not self.turns:
            how = ("select text, or pinch into a figure and use “This view”" if self.native
                   else "drag over text or a figure")
            self.note.config(text=f"Ask anything about this paper, or {how}. Sent to Claude: "
                                  "the paper's text, your questions and any page/region "
                                  "images you attach.")
            return
        self.log.configure(state="normal")
        for k, (q, a) in enumerate(self.turns):
            self.log.insert("end", ("\n\n" if k else "") + q + "\n", "user")
            self.log.insert("end", a, "claude")
        self.log.configure(state="disabled")
        self.log.see("end")
        self.note.config(text="Earlier conversation restored.")

    def destroy(self):
        if self.session and self.session.busy:      # leaving mid-answer: stop it
            self.session.stop()
        if self.turns and not self.turns[-1][1] and self._answer:
            self.turns[-1][1] = self._answer + "\n[stopped]"
        self._persist()
        try:
            self.hl_panel.keep_typed()              # a note that was still being typed
        except Exception:
            pass                                    # never block closing the reader
        if self.native:
            self.native.close()
            self.native = None
        self.doc = None
        super().destroy()


def _short(text, n=70):
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[:n - 1] + "…"
