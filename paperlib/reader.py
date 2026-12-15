"""In-app PDF reader with a Claude chat panel beside it.

Pages are rendered with PyMuPDF on demand (only the ones near the viewport)
and shown on a Canvas. The chat panel asks Claude about this paper
(claude_chat.ChatSession); conversations are kept per paper while the app runs.
"""
from __future__ import annotations

import base64
import queue
import re
import threading
import tkinter as tk
from tkinter import ttk

import fitz

from . import claude_chat, theme
from .theme import P, RoundButton

GAP = 14                       # px between pages
QUICK = (("Summarize", "Summarize this paper: problem, method, key results."),
         ("Contributions", "What are the main contributions, and what is actually new "
                           "compared to prior work?"),
         ("Limitations", "What are the limitations and open questions?"))


class ReaderView(ttk.Frame):
    def __init__(self, parent, app, paper, chats):
        super().__init__(parent)
        self.app, self.paper = app, paper
        self.chats = chats                     # pid -> (ChatSession, transcript dump)
        self.doc = None
        self._pdf = None
        self._zoom = 1.0                       # relative to fit-width
        self._pages = []                       # (y0, w, h) at current scale
        self._imgs = {}                        # page index -> PhotoImage
        self._render_job = None
        self._last_w = 0
        self._q = queue.Queue()
        self.session = None

        # ---- header ----
        head = ttk.Frame(self, padding=(14, 10, 14, 8)); head.pack(fill="x")
        RoundButton(head, "‹ Back", command=app.close_reader, height=28, padx=11
                    ).pack(side="left")
        title = paper["title"] or paper["filename"]
        ttk.Label(head, text=title if len(title) < 90 else title[:88] + "…",
                  font=theme.F["bold"]).pack(side="left", padx=(12, 0))
        self.chat_btn = RoundButton(head, "✦ Claude", command=self.toggle_chat, kind="accent",
                                    height=28, padx=11, tooltip="Show/hide the Claude panel")
        self.chat_btn.pack(side="right")
        RoundButton(head, "Open in Preview", command=self._open_external, height=28,
                    padx=11).pack(side="right", padx=(0, 6))
        for text, cmd, tip in (("+", lambda: self._set_zoom(self._zoom * 1.2), "Zoom in"),
                               ("−", lambda: self._set_zoom(self._zoom / 1.2), "Zoom out"),
                               ("Fit", lambda: self._set_zoom(1.0), "Fit width")):
            RoundButton(head, text, command=cmd, height=28, padx=9, tooltip=tip
                        ).pack(side="right", padx=(0, 4))
        self.page_var = tk.StringVar(value="")
        ttk.Label(head, textvariable=self.page_var, style="Sub.TLabel"
                  ).pack(side="right", padx=(0, 10))

        # ---- body: PDF | chat ----
        self.split = ttk.PanedWindow(self, orient="horizontal")
        self.split.pack(fill="both", expand=True)
        left = ttk.Frame(self.split)
        self.canvas = tk.Canvas(left, bg=P["sidebar"], highlightthickness=0,
                                yscrollincrement=4)
        sb = ttk.Scrollbar(left, orient="vertical", command=self._yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.split.add(left, weight=3)
        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Shift-MouseWheel>", lambda e: "break")
        self.canvas.create_text(20, 20, anchor="nw", text="Loading PDF…",
                                fill=P["muted"], font=theme.F["body"], tags="msg")

        self.chat = self._build_chat(self.split)
        self.split.add(self.chat, weight=2)
        self._chat_shown = app.lib.get_meta("reader_chat", "1") != "0"
        if not self._chat_shown:
            self.split.forget(self.chat)
        self.after(80, self._place_sash)

        threading.Thread(target=self._load, daemon=True).start()
        self.after(60, self._poll)

    # ------------------------------------------------------------------ PDF
    def _load(self):
        try:
            with open(self.paper["abspath"], "rb") as f:   # also pulls it from iCloud
                data = f.read()
            self._q.put(("pdf", data))
        except OSError as e:
            self._q.put(("pdf_err", str(e)))

    def _poll(self):
        if not self.winfo_exists():
            return
        try:
            while True:
                kind, val = self._q.get_nowait()
                if kind == "pdf":
                    self._pdf = val
                    self.doc = fitz.open(stream=val, filetype="pdf")
                    self.canvas.delete("msg")
                    self._layout()
                    self._restore_chat()
                elif kind == "pdf_err":
                    self.canvas.itemconfigure("msg", text=f"Could not open the PDF: {val}")
                elif kind == "delta":
                    self._append(val, "claude")
                elif kind == "done":
                    self._finish_answer(val)
        except queue.Empty:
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
            self._pages.append((y, w, h))
            y += h + GAP
        self.canvas.delete("page")
        self._imgs.clear()
        for i, (y0, w, h) in enumerate(self._pages):
            x0 = max(GAP, (cw - w) // 2)
            self.canvas.create_rectangle(x0, y0, x0 + w, y0 + h, fill="white",
                                         outline=P["sep"], tags=("page", f"bg{i}"))
        self.canvas.configure(scrollregion=(0, 0, max(cw, max(w for _, w, _ in self._pages)
                                                        + 2 * GAP), y))
        self._schedule_render()

    def _visible_pages(self):
        top = self.canvas.canvasy(0)
        bot = top + self.canvas.winfo_height()
        return [i for i, (y0, w, h) in enumerate(self._pages) if y0 + h >= top and y0 <= bot]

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
        cw = self.canvas.winfo_width()
        for i in sorted(want, key=lambda i: i not in vis):
            if i in self._imgs:
                continue
            y0, w, h = self._pages[i]
            page = self.doc[i]
            z = w / page.rect.width
            pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
            img = tk.PhotoImage(data=base64.b64encode(pix.tobytes("png")))
            self._imgs[i] = img
            self.canvas.create_image(max(GAP, (cw - w) // 2), y0, anchor="nw", image=img,
                                     tags=("page", f"img{i}"))

    def _yview(self, *args):
        self.canvas.yview(*args)
        self._schedule_render()

    def _on_wheel(self, e):
        self.canvas.yview_scroll(-e.delta * 2, "units")
        self._schedule_render()
        return "break"

    def _on_resize(self, e):
        if abs(e.width - self._last_w) > 2:
            self._last_w = e.width
            if self.doc:
                frac = self.canvas.yview()[0]
                self.after_idle(lambda: (self._layout(), self.canvas.yview_moveto(frac)))
        else:
            self._schedule_render()

    def _set_zoom(self, z):
        self._zoom = min(4.0, max(0.4, z))
        frac = self.canvas.yview()[0]
        self._layout()
        self.canvas.yview_moveto(frac)

    def current_page(self):
        vis = self._visible_pages()
        return vis[0] + 1 if vis else 1

    def _open_external(self):
        from .app import open_path
        open_path(self.paper["abspath"])

    def _place_sash(self):
        if not self._chat_shown:
            return
        self.split.update_idletasks()
        w = self.split.winfo_width()
        if w > 600:
            self.split.sashpos(0, max(360, w - max(340, min(460, w * 2 // 5))))

    def toggle_chat(self):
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
        tk.Label(top, text="✦ Ask Claude about this paper", bg=P["panel"], fg=P["text"],
                 font=theme.F["bold"]).pack(side="left")
        RoundButton(top, "New chat", command=self.new_chat, bg=P["panel"], height=24, padx=9,
                    font=theme.F["small"]).pack(side="right")

        quick = tk.Frame(f, bg=P["panel"]); quick.pack(fill="x", padx=12, pady=(0, 6))
        for label, q in QUICK:
            RoundButton(quick, label, command=lambda q=q: self.ask(q), bg=P["panel"],
                        height=24, padx=9, font=theme.F["small"]).pack(side="left", padx=(0, 4))
        RoundButton(quick, "This page", bg=P["panel"], height=24, padx=9, font=theme.F["small"],
                    command=lambda: self.ask(f"Explain page {self.current_page()} in plain "
                                             "words: what it says and why it matters.")
                    ).pack(side="left")

        bottom = tk.Frame(f, bg=P["panel"]); bottom.pack(side="bottom", fill="x",
                                                          padx=12, pady=(6, 12))
        self.input = tk.Text(bottom, height=3, wrap="word", padx=8, pady=6, undo=True)
        self.input.pack(side="left", fill="x", expand=True)
        self.input.bind("<Return>", self._on_return)
        self.send_btn = RoundButton(bottom, "Send", command=self._send_typed, kind="accent",
                                    bg=P["panel"], height=30, padx=12)
        self.send_btn.pack(side="left", padx=(6, 0), anchor="s")
        self.note = tk.Label(f, text="", bg=P["panel"], fg=P["muted"], font=theme.F["small"],
                             anchor="w", justify="left")
        self.note.pack(side="bottom", fill="x", padx=12)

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
        self.log.tag_configure("meta", foreground=P["muted"], font=theme.F["small"])
        self.log.tag_configure("err", foreground=P["accent"], font=theme.F["small"])
        # read-only but selectable/copyable
        self.log.bind("<1>", lambda e: self.log.focus_set())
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
        if q:
            self.input.delete("1.0", "end")
            self.ask(q)

    def _append(self, text, tag):
        self.log.configure(state="normal")
        self.log.insert("end", text, tag)
        self.log.configure(state="disabled")
        self.log.see("end")

    def _ensure_session(self):
        if self.session is None:
            p = self.paper
            authors = [a["name"] if not isinstance(a, str) else a
                       for a in (p.get("authors") or [])] if hasattr(p, "get") else []
            self.session = claude_chat.ChatSession(p["title"] or p["filename"], authors,
                                                   p["year"], self._pdf)
        return self.session

    def ask(self, question):
        if not self._pdf:
            self.note.config(text="The PDF is still loading…")
            return
        s = self._ensure_session()
        if s.busy:
            return
        if not self._chat_shown:
            self.toggle_chat()
        first = s.session_id is None and not s.history
        self._append(("" if self.log.index("end-1c") == "1.0" else "\n\n") + question + "\n",
                     "user")
        self.note.config(text="Claude is reading the paper…" if first else "Claude is thinking…")
        self._set_send(stop=True)
        s.send(question, on_delta=lambda t: self._q.put(("delta", t)),
               on_done=lambda err: self._q.put(("done", err)))

    def _finish_answer(self, err):
        if err:
            self._append(f"\n⚠ {err}", "err")
        s = self.session
        via = "Claude Code" if s and s.session_id else "Claude API"
        cut = " · paper text was cut (very long PDF)" if s and s.truncated else ""
        self.note.config(text=f"via {via}{cut}")
        self._set_send(stop=False)
        self._save_chat()

    def _set_send(self, stop):
        b = self.send_btn
        b.text = "Stop" if stop else "Send"
        b.kind = "plain" if stop else "accent"
        b._draw(False)

    def new_chat(self):
        if self.session and self.session.busy:
            self.session.stop()
        self.session = None
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.note.config(text="")
        self.chats.pop(self.paper["id"], None)

    def _save_chat(self):
        self.chats[self.paper["id"]] = (self.session, self.log.dump("1.0", "end-1c",
                                                                     text=True, tag=True))

    def _restore_chat(self):
        saved = self.chats.get(self.paper["id"])
        if not saved:
            self.note.config(text="Ask anything about this paper. Sent to Claude: the paper's "
                                  "text and your questions.")
            return
        self.session, dump = saved
        self.session._pdf = self._pdf
        tags, self.log["state"] = [], "normal"
        for key, value, _ in dump:
            if key == "tagon":
                tags.append(value)
            elif key == "tagoff" and value in tags:
                tags.remove(value)
            elif key == "text":
                self.log.insert("end", value, tuple(tags))
        self.log.configure(state="disabled")
        self.log.see("end")

    def destroy(self):
        if self.session and self.session.busy:      # leaving mid-answer: stop it
            self.session.stop()
            self._append("\n⚠ Stopped (reader closed).", "err")
            self._save_chat()
        self.doc = None
        super().destroy()
