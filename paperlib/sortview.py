"""Review Claude's plan for loose PDFs, change it, then move the files."""
import os
import queue
import threading
import tkinter as tk
from collections import Counter
from tkinter import messagebox, ttk

from . import claude_suggest, db, importer, organize, theme


class SortView(ttk.Frame):
    LEAVE = "— leave where it is —"

    def __init__(self, parent, app, paths):
        super().__init__(parent)
        self.app, self.items = app, []
        self._stop = False
        head = ttk.Frame(self, padding=(24, 18, 18, 10)); head.pack(fill="x")
        ttk.Label(head, text="Sort Papers", style="H1.TLabel").pack(anchor="w")
        ttk.Label(head, text=f"{len(paths)} PDFs in {app.lib.root} are in no category folder. "
                  "Nothing moves until you press Move.", style="Sub.TLabel").pack(anchor="w")

        foot = ttk.Frame(self, padding=(24, 10, 24, 16)); foot.pack(side="bottom", fill="x")
        self.move_btn = ttk.Button(foot, text="Move files", style="Accent.TButton",
                                   state="disabled", command=self._move)
        self.move_btn.pack(side="left")
        ttk.Button(foot, text="Cancel", command=app.close_sort_view).pack(side="left", padx=8)
        edit = ttk.Frame(foot); edit.pack(side="right")
        ttk.Label(edit, text="Selected papers go to", style="Sub.TLabel").pack(side="left")
        self.cat = tk.StringVar()
        self.cat_box = ttk.Combobox(edit, textvariable=self.cat, width=24)
        self.cat_box.pack(side="left", padx=8)
        self.cat_box.bind("<<ComboboxSelected>>", lambda e: self._set())
        self.cat_box.bind("<Return>", lambda e: self._set())
        self.set_btn = ttk.Button(edit, text="Set", command=self._set, state="disabled")
        self.set_btn.pack(side="left")

        info = ttk.Frame(self, padding=(24, 0, 24, 8)); info.pack(fill="x")
        self.status = tk.StringVar(value="Starting…")
        ttk.Label(info, textvariable=self.status, style="Sub.TLabel", wraplength=820,
                  justify="left").pack(anchor="w")
        self.bar = ttk.Progressbar(info, mode="determinate")
        self.bar.pack(fill="x", pady=(6, 0))

        box = ttk.Frame(self, padding=(16, 0, 8, 0)); box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, columns=("cat", "title", "file"), show="headings",
                                 selectmode="extended")
        for c, label, w in (("cat", "GOES TO", 190), ("title", "PAPER", 400),
                            ("file", "FILE", 220)):
            self.tree.heading(c, text=label, anchor="w")
            self.tree.column(c, width=w, minwidth=60, anchor="w", stretch=c != "cat")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.tag_configure("leave", foreground=theme.P["faint"])
        sb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._picked)

        self._q = queue.Queue()
        threading.Thread(target=self._work, args=(app.lib.db_path, app.lib.root, paths),
                         daemon=True).start()
        self.after(120, self._poll)

    def _work(self, db_path, root, paths):
        try:
            wl = db.Library(db_path, root)
            try:
                items = organize.plan(wl, paths, say=lambda *a: self._q.put(("say", a)),
                                      stop=lambda: self._stop)
            finally:
                wl.close()
            self._q.put(("ok", items))
        except claude_suggest.ClaudeUnavailable as e:
            self._q.put(("err", str(e)))
        except Exception as e:                   # unexpected: still tell the user
            self._q.put(("err", f"{type(e).__name__}: {e}"))

    def _poll(self):
        if not self.winfo_exists():
            return
        try:
            while True:
                kind, val = self._q.get_nowait()
                if kind == "say":
                    done, total, text = val
                    self.status.set(text if done is None else f"{text}  ({done}/{total})")
                    if done is None:
                        self.bar.configure(mode="indeterminate"); self.bar.start(14)
                    else:
                        self.bar.stop()
                        self.bar.configure(mode="determinate", maximum=max(total, 1), value=done)
                    continue
                self.bar.stop(); self.bar.pack_forget()
                if kind == "err":
                    self.status.set(f"⚠ Could not sort: {val}\nNothing was moved.")
                else:
                    self.items = val
                    self._fill()
                return
        except queue.Empty:
            pass
        self.after(120, self._poll)

    # ---- the plan ----
    def _fill(self, select=()):
        self.tree.delete(*self.tree.get_children())
        order = sorted(range(len(self.items)), key=lambda i: (
            not self.items[i]["category"], self.items[i]["category"].lower(),
            self.items[i]["title"].lower()))
        for i in order:
            it = self.items[i]
            cat = it["category"]
            where = cat.replace("_", " ") + ("  (new)" if it["new"] else "") if cat else \
                "Stays: already in library" if it["duplicate"] else "Stays here"
            self.tree.insert("", "end", iid=str(i), tags=() if cat else ("leave",),
                             values=(where, it["title"], os.path.basename(it["path"])))
        if select:
            self.tree.selection_set(select)
        moving = Counter(it["category"] for it in self.items if it["category"])
        new = {it["category"] for it in self.items if it["new"]}
        n, stay = sum(moving.values()), len(self.items) - sum(moving.values())
        self.status.set(
            f"{n} papers → {len(moving)} folders ({len(new)} new)"
            + (f", {stay} stay where they are" if stay else "") + ".  "
            + ", ".join(f"{c.replace('_', ' ')} {k}" for c, k in sorted(moving.items()))
            + "\nSelect rows (⇧ / ⌘ for several) to change where they go.")
        self.move_btn.configure(text=f"Move {n} files", state="normal" if n else "disabled")
        have = {c for c, _ in self.app.lib.categories()} | set(moving)
        self.cat_box.configure(values=[self.LEAVE] + sorted(have, key=str.lower))

    def _picked(self, _e=None):
        sel = self.tree.selection()
        self.set_btn.configure(state="normal" if sel else "disabled")
        cats = {self.items[int(i)]["category"] for i in sel}
        self.cat.set((cats.pop() or self.LEAVE) if len(cats) == 1 else "")

    def _set(self):
        sel, name = self.tree.selection(), self.cat.get().strip()
        if not sel or not name:
            return
        if name == self.LEAVE:
            name = ""
        else:
            try:
                name = importer.safe_category(name.replace(" ", "_"))
            except importer.ImportError_ as e:
                self.status.set(f"⚠ {e}")
                return
        root = self.app.lib.root
        have = {e.lower(): e for e in os.listdir(root) if os.path.isdir(os.path.join(root, e))}
        have.update({it["category"].lower(): it["category"] for it in self.items
                     if it["category"] and it["category"].lower() not in have})
        name = have.get(name.lower(), name)
        for i in sel:
            self.items[int(i)].update(
                category=name, new=bool(name) and not os.path.isdir(os.path.join(root, name)))
        self._fill(select=sel)

    def _move(self):
        moves = [(it["path"], it["category"]) for it in self.items if it["category"]]
        try:
            moved, problems = organize.apply(self.app.lib, moves)
        except (importer.ImportError_, OSError) as e:
            messagebox.showerror("Nothing was moved", str(e), parent=self)
            return
        self.app.sorted_done(moved, problems)

    def destroy(self):
        self._stop = True
        super().destroy()
