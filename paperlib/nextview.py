"""Cards with the references Claude suggests reading after a paper."""
import queue
import threading
import time
import tkinter as tk
import urllib.parse
from tkinter import ttk

from . import claude_suggest, importer, links, nextread, theme
from .theme import P, RoundButton


class NextView(ttk.Frame):
    def __init__(self, parent, app, paper, back):
        super().__init__(parent)
        self.app, self.paper, self.back = app, paper, back
        self._q = queue.Queue()
        self._labels = []
        head = ttk.Frame(self, padding=(14, 10, 14, 8)); head.pack(fill="x")
        RoundButton(head, "‹ Back", command=app.close_next_view, height=28, padx=11
                    ).pack(side="left")
        RoundButton(head, "↻ Ask again", command=self.start, height=28, padx=11,
                    tooltip="Let Claude choose again").pack(side="right")
        info = ttk.Frame(self, padding=(24, 6, 24, 10)); info.pack(fill="x")
        ttk.Label(info, text="Read Next", style="H1.TLabel").pack(anchor="w")
        title = paper["title"] or paper["filename"]
        ttk.Label(info, text="From the references of “%s”" % (
            title if len(title) < 100 else title[:98] + "…"), style="Sub.TLabel").pack(anchor="w")
        self.status = tk.StringVar()
        ttk.Label(info, textvariable=self.status, style="Sub.TLabel", wraplength=760,
                  justify="left").pack(anchor="w", pady=(6, 0))
        self.bar = ttk.Progressbar(info, mode="indeterminate")

        box = ttk.Frame(self); box.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(box, bg=P["bg"], highlightthickness=0, yscrollincrement=1)
        sb = ttk.Scrollbar(box, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=P["bg"])
        win = self.canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.body.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=(0, 0, 1, max(e.height, self.canvas.winfo_height()))))

        def resize(e):
            self.canvas.itemconfigure(win, width=e.width)
            for lbl in self._labels:
                lbl.configure(wraplength=max(200, e.width - 90))
        self.canvas.bind("<Configure>", resize)
        self._wheel(self.canvas); self._wheel(self.body)

        self._job = nextread.job(app.lib, paper["id"])
        if self._job:
            self._busy()
        elif app.lib.get_next_reads(paper["id"]):
            self.refresh()
        else:
            self.start()
        self.after(150, self._poll)

    def _wheel(self, w):
        theme.bind_scroll(w, lambda px: self.canvas.yview_scroll(px, "units"))

    def start(self):
        if self._job:
            return
        if claude_suggest.backend() is None:
            self.status.set("⚠ This needs Claude: install Claude Code and sign in, or add a key in "
                            "Settings → Claude API key.")
            return
        self._job = nextread.job(self.app.lib, self.paper["id"], start=True)
        self._busy()

    def _busy(self):
        self.status.set("Claude is reading the paper and its reference list… usually under a "
                        "minute. You can leave this page; the result is kept.")
        self.bar.pack(fill="x", pady=(8, 0)); self.bar.start(14)

    def _poll(self):
        if not self.winfo_exists():
            return
        if self._job and self._job.done:
            err, self._job = self._job.error, None
            self.bar.stop(); self.bar.pack_forget()
            if err:
                self.status.set(f"⚠ {err}")
            else:
                self.refresh()
        try:
            while True:
                pick, btn, (kind, url) = self._q.get_nowait()
                if not btn.winfo_exists() or self.app._view != "next":
                    continue                     # the user has moved on
                self._label(btn, "+ Add")
                if kind == "pdf":
                    self.app.add_from_url(url, title=pick["title"])
                    return self.after(150, self._poll)
                links.open_url(url)
                self.status.set(f"No free PDF found on arXiv for “{pick['title'][:80]}”, so its page "
                                "was opened in the browser. Save the PDF there, then use Add Paper "
                                "→ From File.")
        except queue.Empty:
            pass
        self.after(150, self._poll)

    @staticmethod
    def _label(btn, text):
        btn.text = text
        btn._draw(False)

    def refresh(self):
        """Draw the saved picks; also marks the ones added since."""
        saved = self.app.lib.get_next_reads(self.paper["id"])
        if not saved or self._job:
            return
        for w in self.body.winfo_children():
            w.destroy()
        self._labels = []
        for pick in saved["picks"]:
            self._card(pick)
        self.status.set(f"{len(saved['picks'])} picks, best first · chosen by Claude "
                        + time.strftime("%Y-%m-%d", time.localtime(saved["at"]))
                        + " · every title checked against the PDF's reference list")

    def _card(self, pick):
        bg = P["panel"]
        card = tk.Frame(self.body, bg=bg, padx=16, pady=12)
        card.pack(fill="x", padx=(24, 14), pady=(0, 10))
        wrap = max(200, self.canvas.winfo_width() - 90)

        def text(value, fg, font, pady=0):
            lbl = tk.Label(card, text=value, bg=bg, fg=fg, font=font, anchor="w", justify="left",
                           wraplength=wrap)
            lbl.pack(fill="x", pady=pady)
            self._labels.append(lbl)
            self._wheel(lbl)
        text(pick["title"], P["text"], theme.F["bold"])
        text("  ·  ".join(str(v) for v in (pick["authors"], pick["year"],
                                          nextread.ROLES[pick["role"]]) if v),
             P["muted"], theme.F["small"], (2, 6))
        text(pick["reason"], P["text"], theme.F["body"])
        row = tk.Frame(card, bg=bg); row.pack(fill="x", pady=(8, 0))
        have = importer.find_duplicate(self.app.lib, pick["title"], None)
        if have:
            RoundButton(row, "Read", command=lambda: self.app.open_reader(have["id"]), bg=bg,
                        height=26, padx=12).pack(side="left")
            tk.Label(row, text="✓ In your library", bg=bg, fg=P["muted"],
                     font=theme.F["small"]).pack(side="left", padx=10)
        else:
            btn = RoundButton(row, "+ Add", kind="accent", bg=bg, height=26, padx=14,
                              tooltip="Find the PDF and add it to the library")
            btn.command = lambda: self._add(pick, btn)
            btn.pack(side="left")
            url = (f"https://arxiv.org/abs/{pick['arxiv_id']}" if pick["arxiv_id"] else
                   "https://scholar.google.com/scholar?q=" + urllib.parse.quote(pick["title"]))
            RoundButton(row, "arXiv ↗" if pick["arxiv_id"] else "Scholar ↗", bg=bg, height=26,
                        padx=12, command=lambda: links.open_url(url)).pack(side="left", padx=6)
        self._wheel(card); self._wheel(row)

    def _add(self, pick, btn):
        if btn.text != "+ Add":
            return
        self._label(btn, "Find…")
        threading.Thread(target=lambda: self._q.put((pick, btn, nextread.locate(pick))),
                         daemon=True).start()
