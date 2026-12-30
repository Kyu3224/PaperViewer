"""All notes of the library in one place: on highlights, and in the papers' Notes field."""
import tkinter as tk
from tkinter import ttk

from . import highlights, theme
from .theme import P, RoundButton


def collect(lib, with_note_only=True, query=""):
    """[{id, title, paper_note, marks}, ...], the paper marked or added last first."""
    papers = {}
    for m in lib.all_highlights(with_note_only):
        g = papers.setdefault(m["paper_id"], {"id": m["paper_id"], "title": m["title"], "marks": [],
                                              "paper_note": "", "at": 0})
        g["marks"].append(m)
        g["at"] = max(g["at"], m["created_at"] or 0)
    for r in lib.papers_with_notes():
        note = highlights.without_block(r["notes"])      # those highlights are listed themselves
        if note:
            g = papers.setdefault(r["id"], {"id": r["id"], "title": r["title"], "marks": [],
                                            "paper_note": "", "at": r["added_at"] or 0})
            g["paper_note"] = note
    q = query.strip().casefold()
    if q:
        for pid, g in list(papers.items()):
            if q in g["title"].casefold():
                continue                                 # the whole paper matches
            g["marks"] = [m for m in g["marks"] if q in (m["note"] + "\n" + m["text"]).casefold()]
            if q not in g["paper_note"].casefold():
                g["paper_note"] = ""
            if not g["marks"] and not g["paper_note"]:
                del papers[pid]
    return sorted(papers.values(), key=lambda g: -g["at"])


def count(lib):
    return sum(len(g["marks"]) + bool(g["paper_note"]) for g in collect(lib))


def as_text(groups):
    out = []
    for g in groups:
        out.append(f"## {g['title']}")
        if g["paper_note"]:
            out.append(g["paper_note"])
        for m in g["marks"]:
            out.append(f"- p. {m['page'] + 1}: “{' '.join(m['text'].split())}”")
            if m["note"]:
                out.append("  → " + m["note"].replace("\n", "\n    "))
        out.append("")
    return "\n".join(out).rstrip()


class NotesView(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.groups = []
        self.with_note_only = True

        head = ttk.Frame(self, padding=(24, 18, 18, 8)); head.pack(fill="x")
        right = ttk.Frame(head); right.pack(side="right", anchor="n", pady=(6, 0))
        self.copy_btn = RoundButton(right, "Copy", command=self._copy,
                                    tooltip="Copy the notes listed here as text")
        self.copy_btn.pack(side="right")
        self.find_var = tk.StringVar()
        self.find_ent = ttk.Entry(right, textvariable=self.find_var, width=20)
        self.find_ent.pack(side="right", padx=(0, 8))
        self.find_ent.bind("<Escape>", lambda e: self.find_var.set(""))
        ttk.Label(right, text="⌕", style="Sub.TLabel").pack(side="right", padx=(0, 4))
        ttk.Label(head, text="Notes", style="H1.TLabel").pack(anchor="w")
        self.info = tk.StringVar()
        ttk.Label(head, textvariable=self.info, style="Sub.TLabel").pack(anchor="w")

        modes = ttk.Frame(self, padding=(24, 0, 18, 8)); modes.pack(fill="x")
        self._modes = [(True, RoundButton(modes, "With notes", height=26, padx=12,
                                          command=lambda: self._mode(True))),
                       (False, RoundButton(modes, "All highlights", height=26, padx=12,
                                           command=lambda: self._mode(False)))]
        for _on, b in self._modes:
            b.pack(side="left", padx=(0, 6))

        body = ttk.Frame(self, padding=(16, 0, 0, 0)); body.pack(fill="both", expand=True)
        self.list = t = tk.Text(body, wrap="word", padx=12, pady=6, state="disabled", bg=P["bg"],
                                bd=0, highlightthickness=0, cursor="arrow", spacing1=2, spacing3=2)
        sb = ttk.Scrollbar(body, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        t.pack(side="left", fill="both", expand=True)
        t.tag_configure("paper", font=theme.F["bold"], spacing1=16, spacing3=4)
        t.tag_configure("page", foreground=P["muted"], font=theme.F["small"], spacing1=6)
        t.tag_configure("quote", foreground=P["muted"], lmargin1=22, lmargin2=22)
        t.tag_configure("note", foreground=P["text"], lmargin1=22, lmargin2=22)
        for name, color in highlights.COLORS:
            t.tag_configure("c_" + name, background=color)
        self.find_var.trace_add("write", lambda *_: self.refresh())
        self.refresh()

    def _mode(self, with_note_only):
        self.with_note_only = with_note_only
        self.refresh()

    def refresh(self):
        self.groups = collect(self.app.lib, self.with_note_only, self.find_var.get())
        for on, b in self._modes:
            b.kind = "accent" if on == self.with_note_only else "plain"
            b._draw(False)
        n = sum(len(g["marks"]) + bool(g["paper_note"]) for g in self.groups)
        k = len(self.groups)
        what = "note" if self.with_note_only else "highlight or note"
        plural = what if n == 1 else "notes" if self.with_note_only else "highlights and notes"
        self.info.set(f"{n} {plural} in {k} paper{'' if k == 1 else 's'}")
        t = self.list
        at = t.yview()[0]
        t.configure(state="normal")
        for tag in t.tag_names():
            if tag.startswith("open_"):
                t.tag_delete(tag)
        t.delete("1.0", "end")
        if not self.groups:
            t.insert("end", "No match." if self.find_var.get().strip() else
                     "Nothing yet. In the reader, select text and press ✎ Note… to write a note.",
                     "page")
        for g in self.groups:
            pid = g["id"]
            t.insert("end", g["title"] + "\n", ("paper", self._link(f"open_p{pid}", self._open, pid)))
            if g["paper_note"]:
                tag = self._link(f"open_n{pid}", self.app.goto_paper, pid)
                t.insert("end", "Paper notes\n", ("page", tag))
                t.insert("end", g["paper_note"] + "\n", ("note", tag))
            for m in g["marks"]:
                tag = self._link(f"open_m{m['id']}", self._open, pid, m["id"])
                t.insert("end", "   ", ("c_" + m["color"], tag))
                t.insert("end", f"  Page {m['page'] + 1}\n", ("page", tag))
                q = " ".join(m["text"].split())
                t.insert("end", f"“{q if len(q) < 300 else q[:299] + '…'}”\n", ("quote", tag))
                if m["note"]:
                    t.insert("end", m["note"] + "\n", ("note", tag))
        t.configure(state="disabled", cursor="arrow")
        t.yview_moveto(at)

    def _link(self, tag, cmd, *args):
        t = self.list
        t.tag_bind(tag, "<ButtonRelease-1>", lambda e: self.after_idle(cmd, *args))
        t.tag_bind(tag, "<Enter>", lambda e: t.config(cursor="hand2"))
        t.tag_bind(tag, "<Leave>", lambda e: t.config(cursor="arrow"))
        return tag

    def _open(self, pid, mark_id=None):
        self.app.open_reader(pid, mark_id)

    def _copy(self):
        if self.groups:
            self.clipboard_clear()
            self.clipboard_append(as_text(self.groups))
            self.info.set("✓ Copied to the clipboard")
