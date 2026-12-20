"""Windows for sharing and collections: export / import papers, pick a collection or its color,
and find papers that are in the library twice."""

import os
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
import zipfile
from tkinter import ttk, messagebox

from . import bibtex, db, dupes, importer, share, theme
from .trash import move_to_trash


def open_path(path):
    from .app import open_path as _open           # app imports this module
    _open(path)


class ExportDialog(tk.Toplevel):
    """Write papers to one .paperlib file to send to someone (PDFs + metadata), or to a .bib file."""

    def __init__(self, app, ids, col=None, fmt="share"):
        super().__init__(app)
        self.app, self.sel, self.col = app, list(ids), col
        self.col_ids = [p["id"] for p in app.lib.list_papers(collection=col)] \
            if col is not None else []
        self.col_name = app.lib.collection_name(col) if col is not None else None
        self.title("Export Papers")
        self.transient(app.winfo_toplevel())
        self.resizable(False, False)
        frm = ttk.Frame(self, padding=18); frm.pack(fill="both", expand=True)
        self.headline = tk.StringVar()
        ttk.Label(frm, textvariable=self.headline, style="H2.TLabel").pack(anchor="w")
        self.names = tk.StringVar()
        ttk.Label(frm, textvariable=self.names, style="Sub.TLabel", justify="left").pack(
            anchor="w", pady=(6, 8))
        self.scope = tk.StringVar(value="sel" if len(self.sel) > 1 or col is None else "col")
        if col is not None:
            box = ttk.Frame(frm); box.pack(anchor="w", pady=(0, 8))
            ttk.Radiobutton(box, text=f"Whole collection “{self.col_name}” ({len(self.col_ids)})",
                            value="col", variable=self.scope, command=self._update).pack(anchor="w")
            rb = ttk.Radiobutton(box, text=f"Selected papers ({len(self.sel)})", value="sel",
                                 variable=self.scope, command=self._update)
            rb.pack(anchor="w")
            if not self.sel:
                rb.state(["disabled"])
        ttk.Label(frm, text="FORMAT", style="Section.TLabel").pack(anchor="w", pady=(4, 2))
        self.fmt = tk.StringVar(value=fmt)
        ttk.Radiobutton(frm, text="Share file (.paperlib): PDFs, titles, authors, categories, "
                                  "tags, links", value="share", variable=self.fmt,
                        command=self._update).pack(anchor="w")
        ttk.Radiobutton(frm, text="BibTeX (.bib): citations for LaTeX, no PDFs", value="bib",
                        variable=self.fmt, command=self._update).pack(anchor="w")
        self.opts = ttk.Frame(frm); self.opts.pack(anchor="w", fill="x", pady=(8, 0))
        self.notes = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.opts, text="Include my notes", variable=self.notes).pack(anchor="w")
        self.as_col = tk.BooleanVar(value=True)
        self.as_col_cb = ttk.Checkbutton(self.opts, variable=self.as_col,
                                         text=f"They get it as the collection “{self.col_name}”")
        if col is not None:
            self.as_col_cb.pack(anchor="w")
        self.hint = ttk.Label(self.opts, text="The other person opens it with ↓ Import; papers "
                              "they already have are skipped.", style="Detail.TLabel",
                              wraplength=440, justify="left")
        self.hint.pack(anchor="w", pady=(6, 0))
        self.pb = ttk.Progressbar(frm, length=440, mode="determinate")
        self.msg = tk.StringVar()
        self.msg_lbl = ttk.Label(frm, textvariable=self.msg, style="Detail.TLabel",
                                 wraplength=440)
        self.msg_lbl.pack(anchor="w", pady=(10, 0))
        self.btns = ttk.Frame(frm); self.btns.pack(anchor="e", pady=(12, 0))
        ttk.Button(self.btns, text="Cancel", command=self._close).pack(side="left", padx=(0, 8))
        self.go = ttk.Button(self.btns, text="Export…", command=self._export,
                             style="Accent.TButton")
        self.go.pack(side="left")
        self.cancel = threading.Event()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda e: self._close())
        self.bind("<Return>", lambda e: self._export())
        self._update()

    @property
    def ids(self):
        return self.col_ids if self.scope.get() == "col" else self.sel

    def _update(self):
        n = len(self.ids)
        self.headline.set(f"Export {n} paper{'s' * (n != 1)}")
        names = []
        for pid in self.ids[:4]:
            p = self.app.lib.get_paper(pid)
            if p:
                names.append("•  " + (p["title"] or p["filename"])[:80])
        if n > 4:
            names.append(f"…and {n - 4} more")
        self.names.set("\n".join(names) or "(no papers)")
        if self.fmt.get() == "share":
            self.opts.pack(anchor="w", fill="x", pady=(8, 0), before=self.msg_lbl)
        else:
            self.opts.pack_forget()
        self.go.state(["!disabled"] if n else ["disabled"])

    def _close(self):
        self.cancel.set()
        self.destroy()

    def _ask_dest(self, ext, kind):
        from tkinter import filedialog
        base = re.sub(r'[\\/:*?"<>|]+', " ", self.col_name or "").strip() \
            if self.scope.get() == "col" else ""
        name = (f"{base}-{time.strftime('%Y%m%d')}{ext}" if base else
                share.default_filename(len(self.ids))[:-len(share.EXT)] + ext)
        return filedialog.asksaveasfilename(
            title="Export papers", parent=self, defaultextension=ext, initialfile=name,
            initialdir=os.path.expanduser("~/Desktop"), filetypes=[(kind, "*" + ext)])

    def _export(self):
        if "disabled" in self.go.state() or not self.ids:
            return
        if self.fmt.get() == "bib":
            dest = self._ask_dest(".bib", "BibTeX")
            if not dest:
                return
            papers = [p for p in (self.app.lib.get_paper(i) for i in self.ids) if p]
            try:
                with open(dest, "w", encoding="utf-8") as f:
                    f.write(bibtex.bibtex(papers))
            except OSError as e:
                self.msg.set(f"⚠ {e.strerror or e}")
                return
            self.destroy()
            self.app.status_var.set(f"Wrote BibTeX for {len(papers)} papers to "
                                    f"{os.path.basename(dest)}")
            return
        dest = self._ask_dest(share.EXT, "PaperLibrary export")
        if not dest:
            return
        self.go.state(["disabled"])
        ids = list(self.ids)
        self.pb.configure(maximum=len(ids))
        self.pb.pack(anchor="w", pady=(10, 0), before=self.btns)
        q, lib, notes = queue.Queue(), self.app.lib, self.notes.get()
        collection = self.col_name if self.col is not None and self.as_col.get() else None

        def worker():
            try:
                wl = db.Library(lib.db_path, lib.root)
                try:
                    q.put(("done", share.export_papers(
                        wl, ids, dest, notes, cancel=self.cancel, collection=collection,
                        progress=lambda i, n, t: q.put(("step", i, t)))))
                finally:
                    wl.close()
            except (share.ShareError, OSError, zipfile.BadZipFile) as e:
                q.put(("error", str(e)))

        def poll():
            if not self.winfo_exists():
                return
            try:
                while True:
                    m = q.get_nowait()
                    if m[0] == "step":
                        self.pb["value"] = m[1]
                        self.msg.set(f"Adding {m[1]} of {len(ids)}: {m[2][:70]}")
                    elif m[0] == "error":
                        self.msg.set(f"⚠ {m[1]}")
                        self.go.state(["!disabled"])
                        return
                    else:
                        done, skipped = m[1]
                        self.destroy()
                        text = (f"Exported {done} paper{'s' * (done != 1)} to\n{dest}")
                        if skipped:
                            text += (f"\n\nLeft out {len(skipped)} without a PDF on this Mac:\n"
                                     + "\n".join("•  " + t[:70] for t in skipped[:8]))
                        self.app.status_var.set(f"Exported {done} papers")
                        if messagebox.askyesno("Export papers", text + "\n\nShow it in Finder?",
                                               parent=self.app.winfo_toplevel()):
                            subprocess.Popen(["open", "-R", dest])
                        return
            except queue.Empty:
                pass
            self.after(120, poll)

        threading.Thread(target=worker, daemon=True).start()
        self.after(120, poll)


class ImportDialog(tk.Toplevel):
    """Papers in a .paperlib file: new ones are ticked, ones already in the library are not."""

    def __init__(self, app, path):
        super().__init__(app)
        self.app, self.path = app, path
        self.z, self.entries, self.picked = None, [], set()
        self.collection = None
        self.to_col = tk.BooleanVar(value=True)
        self.title("Import Papers")
        self.transient(app.winfo_toplevel())
        self.geometry("820x480")
        frm = ttk.Frame(self, padding=18); frm.pack(fill="both", expand=True)
        self.head = tk.StringVar(value=f"Reading {os.path.basename(path)}…")
        ttk.Label(frm, textvariable=self.head, style="H2.TLabel").pack(anchor="w")
        self.sub = tk.StringVar(value="Checking which papers you already have…")
        ttk.Label(frm, textvariable=self.sub, style="Detail.TLabel", wraplength=760,
                  justify="left").pack(anchor="w", pady=(4, 10))
        btns = ttk.Frame(frm); btns.pack(side="bottom", fill="x", pady=(12, 0))
        self.col_cb = ttk.Checkbutton(frm, variable=self.to_col)    # shown when the file has one
        tf = ttk.Frame(frm); tf.pack(fill="both", expand=True)
        cols = ("on", "title", "category", "status")
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="none")
        for c, label, w, st in (("on", "", 34, False), ("title", "TITLE", 360, True),
                                ("category", "CATEGORY", 150, False),
                                ("status", "STATUS", 230, True)):
            self.tree.heading(c, text=label, anchor="w")
            self.tree.column(c, width=w, minwidth=30, stretch=st,
                             anchor="center" if c == "on" else "w")
        vsb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscroll=vsb.set)
        theme.zebra(self.tree)
        self.tree.tag_configure("dup", foreground=app.P["muted"])
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<ButtonPress-1>", self._click)
        self.msg = tk.StringVar()
        ttk.Label(btns, textvariable=self.msg, style="Detail.TLabel").pack(side="left")
        self.go = ttk.Button(btns, text="Import", command=self._import, style="Accent.TButton")
        self.go.pack(side="right")
        self.go.state(["disabled"])
        ttk.Button(btns, text="Cancel", command=self._close).pack(side="right", padx=(0, 8))
        self.cancel = threading.Event()
        self.busy = False
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda e: self._close())
        self._read()

    def _close(self):
        if self.busy:
            self.cancel.set()
            self.msg.set("Stopping after this paper…")
            return
        if self.z:
            self.z.close()
        self.destroy()

    def _read(self):
        q, lib, path = queue.Queue(), self.app.lib, self.path

        def worker():
            try:
                z, entries, coll = share.read_package(path)
                wl = db.Library(lib.db_path, lib.root)
                try:
                    share.check_duplicates(wl, entries)
                finally:
                    wl.close()
                q.put(("ok", z, entries, coll))
            except (share.ShareError, OSError) as e:
                q.put(("error", str(e)))

        def poll():
            if not self.winfo_exists():
                return
            try:
                m = q.get_nowait()
            except queue.Empty:
                self.after(120, poll)
                return
            if m[0] == "error":
                self.head.set("Cannot import this file")
                self.sub.set(f"⚠ {m[1]}")
                return
            self.z, self.entries, self.collection = m[1], m[2], m[3]
            if self.collection:
                self.col_cb.configure(text=f"Add them to the collection “{self.collection}” "
                                           "(papers you already have too)")
                self.col_cb.pack(side="bottom", anchor="w", pady=(10, 0))
            self._show()

        threading.Thread(target=worker, daemon=True).start()
        self.after(120, poll)

    def _show(self):
        es = self.entries
        dups = sum(1 for e in es if e["duplicate"])
        bad = sum(1 for e in es if e["problem"])
        new = len(es) - dups - bad
        self.head.set(f"{len(es)} paper{'s' * (len(es) != 1)} in {os.path.basename(self.path)}")
        self.sub.set(f"{new} new" + (f"  ·  {dups} already in your library (not ticked)"
                                     if dups else "")
                     + (f"  ·  {bad} cannot be imported" if bad else "")
                     + ".  Click ☐ to change what is imported. PDFs are copied into the "
                       "category folder they had; existing papers are never changed.")
        for i, e in enumerate(es):
            if e["problem"]:
                status = "⚠ " + e["problem"]
            elif e["duplicate"]:
                d = e["duplicate"]
                status = ("Twice in this file" if d["id"] is None
                          else "Already have: " + (d["title"] or d["relpath"])[:60])
            else:
                status = "New"
                self.picked.add(i)
            self.tree.insert("", "end", iid=str(i),
                             values=("", e["title"] or e["filename"], e["category"] or "Imported",
                                     status),
                             tags=("odd" if i % 2 else "even",)
                             + (("dup",) if e["duplicate"] or e["problem"] else ()))
        self._refresh_marks()

    def _refresh_marks(self):
        for i, e in enumerate(self.entries):
            self.tree.set(str(i), "on", "—" if e["problem"] else
                          "☑" if i in self.picked else "☐")
        n = len(self.picked)
        self.go.configure(text=f"Import {n}" if n else "Import")
        self.go.state(["!disabled"] if n and not self.busy else ["disabled"])

    def _click(self, e):
        row = self.tree.identify_row(e.y)
        if not row or self.busy:
            return "break"
        i = int(row)
        if self.entries[i]["problem"]:
            return "break"
        self.picked.symmetric_difference_update({i})
        self._refresh_marks()
        return "break"

    def _import(self):
        if self.busy or not self.picked:
            return
        todo = sorted(self.picked)
        self.busy = True
        self._refresh_marks()
        q, lib, z = queue.Queue(), self.app.lib, self.z
        entries = self.entries

        def worker():
            done, failed = [], []
            try:
                wl = db.Library(lib.db_path, lib.root)
            except Exception as e:
                q.put(("fatal", str(e)))
                return
            try:
                for n, i in enumerate(todo, 1):
                    if self.cancel.is_set():
                        break
                    e = entries[i]
                    q.put(("step", n, i))
                    # an earlier paper of this import may be the same one
                    if not e["duplicate"] and share.find_duplicate(wl, e):
                        failed.append((i, "already in library"))
                        continue
                    try:
                        done.append((i, share.import_entry(wl, z, e)))
                    except (share.ShareError, importer.ImportError_, OSError, KeyError,
                            zipfile.BadZipFile) as err:
                        failed.append((i, str(err)))
            finally:
                wl.close()
            q.put(("done", done, failed))

        def poll():
            try:
                while True:
                    m = q.get_nowait()
                    if m[0] == "step":
                        self.tree.set(str(m[2]), "status", "Importing…")
                        self.tree.see(str(m[2]))
                        self.msg.set(f"Importing {m[1]} of {len(todo)}…")
                    elif m[0] == "fatal":
                        self.busy = False
                        self.msg.set(f"⚠ {m[1]}")
                        self._refresh_marks()
                        return
                    else:
                        self._finished(m[1], m[2])
                        return
            except queue.Empty:
                pass
            self.after(120, poll)

        threading.Thread(target=worker, daemon=True).start()
        self.after(120, poll)

    def _finished(self, done, failed):
        self.busy = False
        for i, _pid in done:
            self.tree.set(str(i), "status", "✓ Imported")
            self.tree.set(str(i), "on", "✓")
            self.picked.discard(i)
        for i, why in failed:
            self.tree.set(str(i), "status", "⚠ " + why[:80])
            self.picked.discard(i)
        self._refresh_marks()
        self.go.state(["disabled"])
        app = self.app
        if self.collection and self.to_col.get():
            ids = [pid for _i, pid in done] + [e["duplicate"]["id"] for e in self.entries
                                               if e["duplicate"] and e["duplicate"]["id"]]
            if ids:
                app.lib.add_to_collection(app.lib.collection_id(self.collection), ids)
        app.refresh_sidebar()
        app.reload_list(select_id=done[0][1] if done else None)
        if app._home_view is not None:
            app._home_view.refresh()
        self.msg.set(f"Imported {len(done)}" + (f", {len(failed)} not imported" if failed else "")
                     + ("  ·  stopped" if self.cancel.is_set() else ""))
        app.status_var.set(f"Imported {len(done)} papers from {os.path.basename(self.path)}")
        app.after(1500, app.fill_links)


class CollectionPicker(tk.Toplevel):
    """Pick a collection for some papers, or name a new one."""

    def __init__(self, app, ids):
        super().__init__(app)
        self.app, self.ids = app, list(ids)
        self.cols = app.lib.collections()
        self.title("Add to Collection")
        self.transient(app.winfo_toplevel())
        self.resizable(False, False)
        frm = ttk.Frame(self, padding=18); frm.pack(fill="both", expand=True)
        n = len(self.ids)
        ttk.Label(frm, text=f"Add {n} paper{'s' * (n != 1)} to", style="H2.TLabel").pack(
            anchor="w", pady=(0, 8))
        self.lb = tk.Listbox(frm, height=min(max(len(self.cols), 3), 12), width=40,
                             activestyle="none", exportselection=False,
                             font=theme.F["body"], highlightthickness=1, bd=0)
        for k, (_cid, name, cnt, color) in enumerate(self.cols):
            self.lb.insert("end", f"●  {name}   ({cnt})")
            self.lb.itemconfigure(k, foreground=color or app.P["text"])
        if self.cols:
            self.lb.pack(fill="x")
            self.lb.selection_set(0)
            self.lb.bind("<Double-1>", lambda e: self._add())
        else:
            ttk.Label(frm, text="No collections yet: name the first one below.",
                      style="Detail.TLabel").pack(anchor="w")
        ttk.Label(frm, text="NEW COLLECTION", style="Section.TLabel").pack(anchor="w",
                                                                           pady=(12, 2))
        self.name = tk.StringVar()
        ent = ttk.Entry(frm, textvariable=self.name, width=40)
        ent.pack(fill="x")
        ent.bind("<KeyRelease>", lambda e: self.lb.selection_clear(0, "end")
                 if self.name.get().strip() else None)
        if not self.cols:
            ent.focus_set()
        self.sw = Swatches(frm, app.P, app.lib.next_color())
        self.sw.pack(anchor="w", pady=(6, 0))
        btns = ttk.Frame(frm); btns.pack(anchor="e", pady=(14, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="Add", command=self._add, style="Accent.TButton").pack(side="left")
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self._add())

    def _add(self):
        name = self.name.get().strip()
        if name:
            cid = self.app.lib.collection_id(name, color=self.sw.get())
        else:
            sel = self.lb.curselection() if self.cols else ()
            if not sel:
                return
            cid = self.cols[sel[0]][0]
        self.destroy()
        self.app.add_to_collection(cid, self.ids)


class Swatches(tk.Canvas):
    """A row of collection colors to click; the chosen one has a ring. get() -> hex."""

    SIZE, GAP = 26, 10

    def __init__(self, parent, P, color, on_pick=None):
        n = len(theme.COLLECTION_COLORS)
        super().__init__(parent, width=n * (self.SIZE + self.GAP) - self.GAP + 10,
                         height=self.SIZE + 10, bg=P["bg"], highlightthickness=0)
        self.P, self.color, self.on_pick = P, color, on_pick
        self.hover = tk.StringVar(value="")
        self._draw()

    def _draw(self):
        self.delete("all")
        s, g = self.SIZE, self.GAP
        for k, (name, hexc) in enumerate(theme.COLLECTION_COLORS):
            x = 5 + k * (s + g)
            if hexc.lower() == (self.color or "").lower():
                self.create_oval(x - 3, 2, x + s + 3, s + 8, outline=self.P["text"], width=2)
            dot = self.create_oval(x, 5, x + s, s + 5, fill=hexc, outline="")
            self.tag_bind(dot, "<Button-1>", lambda e, h=hexc: self._pick(h))
            self.tag_bind(dot, "<Enter>", lambda e, nm=name: (self.hover.set(nm),
                                                               self.configure(cursor="hand2")))
            self.tag_bind(dot, "<Leave>", lambda e: (self.hover.set(""),
                                                      self.configure(cursor="")))

    def _pick(self, hexc):
        self.color = hexc
        self._draw()
        if self.on_pick:
            self.on_pick(hexc)

    def get(self):
        return self.color


class NewCollectionDialog(tk.Toplevel):
    """Name and color of a new collection; `ids` go into it."""

    def __init__(self, app, ids=None):
        super().__init__(app)
        self.app, self.ids = app, list(ids or [])
        self.title("New Collection")
        self.transient(app.winfo_toplevel())
        self.resizable(False, False)
        frm = ttk.Frame(self, padding=18); frm.pack(fill="both", expand=True)
        n = len(self.ids)
        ttk.Label(frm, text="New Collection", style="H2.TLabel").pack(anchor="w")
        ttk.Label(frm, text=(f"For the {n} selected paper{'s' * (n != 1)}. " if n else "")
                  + "A list apart from the folders: a project, a talk, a reading list.",
                  style="Detail.TLabel").pack(anchor="w", pady=(4, 10))
        ttk.Label(frm, text="NAME", style="Section.TLabel").pack(anchor="w", pady=(0, 2))
        self.name = tk.StringVar()
        ent = ttk.Entry(frm, textvariable=self.name, width=44)
        ent.pack(fill="x")
        ttk.Label(frm, text="COLOR", style="Section.TLabel").pack(anchor="w", pady=(12, 2))
        self.sw = Swatches(frm, app.P, app.lib.next_color())
        self.sw.pack(anchor="w")
        ttk.Label(frm, textvariable=self.sw.hover, style="Detail.TLabel").pack(anchor="w")
        self.msg = tk.StringVar()
        ttk.Label(frm, textvariable=self.msg, style="Detail.TLabel").pack(anchor="w")
        btns = ttk.Frame(frm); btns.pack(anchor="e", pady=(10, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="Create", command=self._create,
                   style="Accent.TButton").pack(side="left")
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self._create())
        self.after(50, ent.focus_set)

    def _create(self):
        name = " ".join(self.name.get().split())
        if not name:
            self.msg.set("⚠ Give it a name.")
            return
        if self.app.lib.collection_id(name, create=False):
            self.msg.set(f"⚠ There is already a collection “{name}”.")
            return
        cid = self.app.lib.collection_id(name, color=self.sw.get())
        self.destroy()
        self.app._collection_made(cid, self.ids)


class ColorPicker(tk.Toplevel):
    """The color of a collection: a row of swatches."""

    def __init__(self, app, cid):
        super().__init__(app)
        self.app, self.cid = app, cid
        current = next((c for i, _n, _k, c in app.lib.collections() if i == cid), None)
        self.title("Collection Color")
        self.transient(app.winfo_toplevel())
        self.resizable(False, False)
        frm = ttk.Frame(self, padding=18); frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=app.lib.collection_name(cid) or "", style="H2.TLabel").pack(
            anchor="w", pady=(0, 10))
        sw = Swatches(frm, app.P, current, on_pick=self._pick)
        sw.pack()
        ttk.Label(frm, textvariable=sw.hover, style="Detail.TLabel").pack(pady=(6, 0))
        ttk.Button(frm, text="Cancel", command=self.destroy).pack(anchor="e", pady=(8, 0))
        self.bind("<Escape>", lambda e: self.destroy())

    def _pick(self, color):
        self.app.lib.set_collection_color(self.cid, color)
        self.destroy()
        self.app.refresh_sidebar()
        self.app._update_dots()


class DuplicatesDialog(tk.Toplevel):
    """Papers that are in the library more than once; keep one, the others go to the Trash."""

    def __init__(self, app):
        super().__init__(app)
        self.app, self.groups = app, []
        self.title("Find Duplicates")
        self.transient(app.winfo_toplevel())
        self.geometry("900x500")
        frm = ttk.Frame(self, padding=18); frm.pack(fill="both", expand=True)
        self.head = tk.StringVar(value="Looking for duplicates…")
        ttk.Label(frm, textvariable=self.head, style="H2.TLabel").pack(anchor="w")
        ttk.Label(frm, text="Same DOI, nearly the same title, or an identical PDF. Pick the copy to "
                            "keep and press Keep This One: it gets the others' tags, notes, "
                            "collections and links, and their PDFs go to the Trash.",
                  style="Detail.TLabel", wraplength=840, justify="left").pack(anchor="w",
                                                                             pady=(4, 10))
        btns = ttk.Frame(frm); btns.pack(side="bottom", fill="x", pady=(12, 0))
        tf = ttk.Frame(frm); tf.pack(fill="both", expand=True)
        cols = ("title", "year", "file", "why")
        self.tree = ttk.Treeview(tf, columns=cols, show="tree headings", selectmode="browse")
        self.tree.column("#0", width=28, stretch=False)
        for c, label, w, st in (("title", "TITLE", 330, True), ("year", "YEAR", 50, False),
                                ("file", "FILE", 300, True), ("why", "WHY", 150, False)):
            self.tree.heading(c, text=label, anchor="w")
            self.tree.column(c, width=w, minwidth=40, stretch=st)
        vsb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscroll=vsb.set)
        self.tree.tag_configure("group", foreground=app.P["muted"])
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._update())
        self.tree.bind("<Double-1>", lambda e: self._show_paper())
        self.msg = tk.StringVar()
        ttk.Label(btns, textvariable=self.msg, style="Detail.TLabel").pack(side="left")
        ttk.Button(btns, text="Close", command=self.destroy).pack(side="right")
        self.keep = ttk.Button(btns, text="Keep This One", command=self._keep,
                               style="Accent.TButton")
        self.keep.pack(side="right", padx=(0, 8))
        self.notdup = ttk.Button(btns, text="Not Duplicates", command=self._not_dup)
        self.notdup.pack(side="right", padx=(0, 8))
        self.open_btn = ttk.Button(btns, text="Open PDF", command=self._open)
        self.open_btn.pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda e: self.destroy())
        self._update()
        self._search()

    def _search(self):
        q, lib = queue.Queue(), self.app.lib

        def worker():
            try:
                wl = db.Library(lib.db_path, lib.root)
                try:
                    q.put(dupes.find(wl))
                finally:
                    wl.close()
            except Exception as e:
                q.put(e)

        def poll():
            if not self.winfo_exists():
                return
            try:
                res = q.get_nowait()
            except queue.Empty:
                self.after(120, poll)
                return
            if isinstance(res, Exception):
                self.head.set("Could not look for duplicates")
                self.msg.set(f"⚠ {res}")
                return
            self.groups = res
            self._fill()

        threading.Thread(target=worker, daemon=True).start()
        self.after(120, poll)

    def _fill(self):
        self.tree.delete(*self.tree.get_children())
        n = len(self.groups)
        self.head.set(f"{n} paper{'s' * (n != 1)} in your library more than once" if n
                      else "No duplicates found")
        for g, group in enumerate(self.groups):
            gid = f"g{g}"
            self.tree.insert("", "end", iid=gid, open=True, tags=("group",),
                             values=(f"{len(group)} copies", "", "", ""))
            for p, why in group:
                self.tree.insert(gid, "end", iid=f"p{p['id']}",
                                 values=(p["title"] or p["filename"], p["year"] or "",
                                         p["relpath"], why))
        self._update()

    def _picked(self):
        sel = self.tree.selection()
        if not sel or not sel[0].startswith("p"):
            return None, None
        return int(sel[0][1:]), self.tree.parent(sel[0])

    def _update(self):
        pid, gid = self._picked()
        for b in (self.keep, self.open_btn):
            b.state(["!disabled"] if pid else ["disabled"])
        self.notdup.state(["!disabled"] if pid or (self.tree.selection() and
                                                   self.tree.selection()[0].startswith("g"))
                          else ["disabled"])

    def _group_ids(self, gid):
        return [int(c[1:]) for c in self.tree.get_children(gid)]

    def _open(self):
        pid, _ = self._picked()
        p = pid and self.app.lib.get_paper(pid)
        if p:
            open_path(p["abspath"])

    def _show_paper(self):
        pid, _ = self._picked()
        if pid:
            self.app.side.select("all", notify=True)
            self.app.reload_list(select_id=pid)

    def _not_dup(self):
        sel = self.tree.selection()
        if not sel:
            return
        gid = sel[0] if sel[0].startswith("g") else self.tree.parent(sel[0])
        dupes.ignore_group(self.app.lib, self._group_ids(gid))
        self.tree.delete(gid)
        self.msg.set("They will not be shown as duplicates again.")
        self._update()

    def _keep(self):
        pid, gid = self._picked()
        if not pid:
            return
        lib, app = self.app.lib, self.app
        others = [i for i in self._group_ids(gid) if i != pid]
        keep = lib.get_paper(pid)
        names = "\n".join("•  " + lib.get_paper(i)["relpath"] for i in others)
        if not messagebox.askyesno(
                "Keep This One", f"Keep\n{keep['relpath']}\n\nand move to the Trash:\n{names}"
                "\n\nTags, notes, collections and links of the others are copied over first.",
                icon="warning", default="no", parent=self):
            return
        failed = []
        for i in others:
            p = lib.get_paper(i)
            lib.merge_papers(pid, i)
            if os.path.exists(p["abspath"]) and not move_to_trash(p["abspath"]):
                failed.append(p["relpath"])
                continue
            lib.delete_paper(i)
        self.tree.delete(gid)
        self.msg.set(f"Kept {keep['title'] or keep['filename']}"[:90]
                     + (f"  ·  ⚠ could not move {len(failed)} to the Trash" if failed else ""))
        app.refresh_sidebar()
        app.reload_list()
        if app._home_view is not None:
            app._home_view.refresh()
        self._update()
