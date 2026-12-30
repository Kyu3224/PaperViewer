"""Highlights with notes: the list beside the PDF, and the text version for a paper's Notes.
They live in the library database only; the PDF file is never changed."""
import re
import tkinter as tk
from tkinter import ttk

from . import theme
from .theme import P, RoundButton

COLORS = (("yellow", "#ffe066"), ("green", "#a8e6a1"), ("blue", "#a5d0ff"), ("pink", "#ffb3d1"))
HEX = dict(COLORS)
START, END = "✎ Highlights", "✎ End of highlights"


def rgb(color):
    h = HEX.get(color, COLORS[0][1]).lstrip("#")
    return tuple(int(h[k:k + 2], 16) / 255 for k in (0, 2, 4))


def as_text(marks):
    out = [START]
    for m in marks:
        out.append(f"p. {m['page'] + 1}: “{' '.join(m['text'].split())}”")
        if m["note"]:
            out.append("   → " + m["note"].replace("\n", "\n     "))
    return "\n".join(out + [END])


_BLOCK = re.compile(rf"^{re.escape(START)}$.*?^{re.escape(END)}$", re.S | re.M)


def without_block(notes):
    return _BLOCK.sub("", notes or "").strip()


def into_notes(notes, marks):
    """Notes with the block of highlights added, or renewed when it is already there."""
    block, notes = as_text(marks), notes or ""
    if _BLOCK.search(notes):
        return _BLOCK.sub(lambda _m: block, notes, count=1)
    return (notes.rstrip() + "\n\n" if notes.strip() else "") + block


def swatches(parent, on_pick, bg, size=18):
    """Row of color dots; on_pick(color name)."""
    row = tk.Frame(parent, bg=bg)
    for name, color in COLORS:
        c = tk.Canvas(row, width=size, height=size, bg=bg, highlightthickness=0, cursor="hand2")
        c.create_oval(2, 2, size - 2, size - 2, fill=color, outline=P["faint"])
        c.bind("<ButtonRelease-1>", lambda e, n=name: on_pick(n))
        theme.Tooltip(c, f"Highlight in {name}")
        c.pack(side="left", padx=2)
    return row


class HighlightsPanel(tk.Frame):
    """Covers the Claude panel while it is shown."""

    def __init__(self, parent, reader):
        super().__init__(parent, bg=P["panel"])
        self.reader = reader
        self.editing = None                    # id of the highlight in the editor
        top = tk.Frame(self, bg=P["panel"]); top.pack(fill="x", padx=12, pady=(10, 6))
        self.title = tk.Label(top, text="", bg=P["panel"], fg=P["text"], font=theme.F["bold"])
        self.title.pack(side="left")
        for text, cmd, tip in (("✕", reader.hide_highlights, "Back to Claude"),
                               ("Copy to notes", reader.highlights_to_notes,
                                "Put all highlights into this paper's Notes")):
            RoundButton(top, text, command=cmd, bg=P["panel"], height=24, padx=9,
                        font=theme.F["small"], tooltip=tip).pack(side="right", padx=(4, 0))
        self.info = tk.Label(self, text="", bg=P["panel"], fg=P["muted"], font=theme.F["small"],
                             anchor="w")
        self.info.pack(side="bottom", fill="x", padx=12, pady=(0, 8))

        self.editor = ed = tk.Frame(self, bg=P["panel"])       # shown while editing
        self.quote = tk.Label(ed, text="", bg=P["panel"], fg=P["muted"], font=theme.F["small"],
                              anchor="w", justify="left")
        self.quote.pack(fill="x")
        self.quote.bind("<Configure>", lambda e: self.quote.config(wraplength=e.width - 4))
        self.text = tk.Text(ed, height=4, wrap="word", padx=8, pady=6, undo=True)
        self.text.pack(fill="x", pady=(4, 6))
        self.text.bind("<FocusIn>", lambda e: reader.native and reader.native.focus_tk(), add="+")
        self.text.bind("<Command-Return>", lambda e: (self.finish(), "break")[1])
        row = tk.Frame(ed, bg=P["panel"]); row.pack(fill="x")
        swatches(row, lambda c: self.editing and reader.recolor_mark(self.editing, c), P["panel"]
                 ).pack(side="left")
        for text, cmd, kind in (("Save", self.finish, "accent"),
                                ("Delete", self._delete, "plain")):
            RoundButton(row, text, command=cmd, kind=kind, bg=P["panel"], height=24, padx=10,
                        font=theme.F["small"]).pack(side="right", padx=(4, 0))

        self.body = body = tk.Frame(self, bg=P["panel"])
        body.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        self.list = t = tk.Text(body, wrap="word", padx=10, pady=8, state="disabled", bg=P["bg"],
                                cursor="arrow", spacing1=2, spacing3=2)
        sb = ttk.Scrollbar(body, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        t.pack(side="left", fill="both", expand=True)
        t.tag_configure("page", foreground=P["muted"], font=theme.F["small"], spacing1=10)
        t.tag_configure("note", foreground=P["accent"], lmargin1=12, lmargin2=12)
        t.tag_configure("action", foreground=P["muted"], font=theme.F["small"], underline=True)
        for name, color in COLORS:
            t.tag_configure("c_" + name, background=color)
        self.refresh()

    def refresh(self):
        marks, t = self.reader.marks, self.list
        at = t.yview()[0]
        self.title.config(text=f"✎ Highlights ({len(marks)})")
        t.configure(state="normal")
        for tag in t.tag_names():
            if re.match(r"(go|ed|rm)_", tag):
                t.tag_delete(tag)
        t.delete("1.0", "end")
        if not marks:
            t.insert("end", "Select text in the PDF and pick a color to highlight it.", "page")
        for m in marks:
            k = m["id"]
            t.insert("end", "   ", ("c_" + m["color"],))
            t.insert("end", f"  Page {m['page'] + 1}   ", ("page", f"go_{k}"))
            t.insert("end", "Edit note" if m["note"] else "Add note", ("action", f"ed_{k}"))
            t.insert("end", "   ", "page")
            t.insert("end", "Delete", ("action", f"rm_{k}"))
            t.insert("end", "\n" + " ".join(m["text"].split()) + "\n", f"go_{k}")
            if m["note"]:
                t.insert("end", m["note"] + "\n", ("note", f"ed_{k}"))
            for tag, cmd in (("go", self.reader.go_to_mark), ("ed", self.edit),
                             ("rm", self.reader.delete_mark)):
                # after the click: the list is rebuilt by some of these
                t.tag_bind(f"{tag}_{k}", "<ButtonRelease-1>",
                           lambda e, c=cmd, k=k: self.after_idle(c, k))
                t.tag_bind(f"{tag}_{k}", "<Enter>", lambda e: t.config(cursor="hand2"))
                t.tag_bind(f"{tag}_{k}", "<Leave>", lambda e: t.config(cursor="arrow"))
        t.configure(state="disabled", cursor="arrow")
        t.yview_moveto(at)

    def edit(self, mark_id):
        """Open the note editor on a highlight; a note being typed on another one is saved."""
        if self.editing == mark_id:
            self.text.focus_set()
            return
        self.keep_typed()
        m = self.reader.mark(mark_id)
        if m is None:
            return
        self.editing = mark_id
        q = " ".join(m["text"].split())
        self.quote.config(text=f"Page {m['page'] + 1}: “{q if len(q) < 160 else q[:159] + '…'}”")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", m["note"])
        self.editor.pack(side="bottom", fill="x", padx=12, pady=(0, 8), before=self.body)
        self.text.focus_set()

    def keep_typed(self):
        if self.editing is not None:
            self.reader.set_mark_note(self.editing, self.text.get("1.0", "end").strip())

    def finish(self):
        self.keep_typed()
        self.close_editor()

    def close_editor(self):
        self.editing = None
        self.editor.pack_forget()

    def _delete(self):
        if self.editing is not None:
            self.reader.delete_mark(self.editing)
