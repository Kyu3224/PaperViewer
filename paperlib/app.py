"""Tkinter desktop UI for the paper library."""

import json
import os
import platform
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

from . import db, scanner, config, enrich, importer, discover, theme, figures, claude_suggest
from . import backup, bibtex, categories, filedrop, labs, links, nativepdf, organize, share
from . import notesview
from .nextview import NextView
from .sortview import SortView
from .reader import ReaderView
from .home import HomeView
from .collectview import (CollectionPicker, ColorPicker, DuplicatesDialog, ExportDialog,
                          ImportDialog, NewCollectionDialog)
from .trash import move_to_trash
from . import __version__
from .theme import RoundButton, Sidebar
from .db import MAX_ALSO, RELATION_KINDS

ALL = "__ALL__"


def _title_queries(p):
    """Titles to search online: the stored one, then one from the file name (hand-written names are
    a good fallback when PDF extraction went wrong)."""
    from .metadata import filename_query
    return [t for t in (p["title"], filename_query(p["filename"])) if t]


def _pdf_check(abspath):
    """accept() for enrich.lookup: a candidate's authors must appear in the PDF, so a similar title
    from a different paper never sticks."""
    from .metadata import authors_on_page
    return lambda authors: authors_on_page(abspath, authors)


def open_path(path):
    """Open a file or folder with the OS default handler."""
    try:
        if platform.system() == "Darwin":
            subprocess.Popen(["open", path])
        elif platform.system() == "Windows":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception as e:
        messagebox.showerror("Cannot open", str(e))


_SF_DATALESS = 0x40000000   # macOS: file content lives only in iCloud


def local_state(path):
    """'local' (on this Mac), 'cloud' (iCloud placeholder only) or 'missing'."""
    try:
        st = os.stat(path)
    except OSError:
        return "missing"
    return "cloud" if getattr(st, "st_flags", 0) & _SF_DATALESS else "local"


LOCAL_MARK = {"local": "✓", "cloud": "☁", "missing": "!"}
LOCAL_TEXT = {"local": "On this Mac", "cloud": "In iCloud only — downloads when opened",
              "missing": "File missing"}


def prefetch(path):
    """If iCloud has evicted this PDF ("Optimize Mac Storage"), start pulling it down in the
    background now, so "Open PDF" is instant a moment later."""
    def work():
        try:
            if os.stat(path).st_flags & _SF_DATALESS:
                with open(path, "rb") as f:   # reading materialises the file
                    f.read(1)
        except (OSError, AttributeError):
            pass
    threading.Thread(target=work, daemon=True).start()


class App(ttk.Frame):
    def __init__(self, master, lib):
        super().__init__(master, padding=0)
        self.lib = lib
        self.pack(fill="both", expand=True)
        self.current_id = None
        self.papers = []          # currently displayed paper dicts
        self.cat_filter = ALL
        self.tag_filter = None
        self.author_filter = None
        self.fav_filter = False
        self.col_filter = None    # collection id
        self._last_lib_side = "all"

        self._build_style()
        self._build_panes()
        self._build_menu()
        self.refresh_sidebar()
        self.reload_list()
        self.update_status()
        self.open_home()
        self.after(1500, self.fill_links)
        self._backup_msgs = queue.Queue()
        self._backup_jobs = [self.after(4000, self._auto_backup)]

    # ---- backups of the database ----
    def _auto_backup(self):
        """One backup a day, checked hourly."""
        backup.run_in_background(self.lib.db_path, self._backup_msgs.put)
        self._backup_jobs = [self.after(5000, self._backup_result),
                             self.after(backup.CHECK_EVERY * 1000, self._auto_backup)]

    def destroy(self):
        for job in self._backup_jobs:            # another library may take this one's place
            self.after_cancel(job)
        super().destroy()

    def _backup_result(self):
        if not self._backup_msgs.empty():
            self.status_var.set(f"⚠ Automatic backup failed: {self._backup_msgs.get()}")

    def backup_now(self):
        try:
            path = backup.run(self.lib.db_path, force=True)
        except (backup.BackupError, OSError) as e:
            messagebox.showwarning("No backup made", str(e), parent=self.winfo_toplevel())
            return
        self.status_var.set(f"Backed up: {os.path.basename(path)}")

    def restore_backup(self):
        from tkinter import filedialog
        top = self.winfo_toplevel()
        if getattr(self, "_scanning", False) or getattr(self, "_enriching", False):
            messagebox.showinfo("Busy", "Wait until the current scan or update has finished.",
                                parent=top)
            return
        path = filedialog.askopenfilename(parent=top, title="Choose a backup",
                                          initialdir=backup.folder(),
                                          filetypes=[("PaperLibrary backup", "*.db")])
        if path:
            self._restore_from(path)

    def _restore_from(self, path):
        top = self.winfo_toplevel()
        try:
            n = backup.paper_count(path)
            if not messagebox.askyesno(
                    "Restore this backup?", f"{os.path.basename(path)}: {n} papers.\n\n"
                    "Tags, notes, highlights, collections and Claude conversations go back to that "
                    "day. Your PDF files are not touched, and the current state is saved first.",
                    parent=top):
                return
            if self._view in ("reader", "add"):
                self.open_home()                     # saves what is open there first
            self._link_again = True                  # stops this library's link search
            keep = backup.restore(self.lib, path)
        except (backup.BackupError, OSError) as e:
            messagebox.showwarning("Not restored", str(e), parent=top)
            return
        old, root = self.lib, self.lib.root
        app = open_library(top, root)
        self.destroy()
        old.close()
        app.status_var.set(f"Restored {os.path.basename(path)}. Before: {os.path.basename(keep)}")

    def open_home(self):
        if self._add_view is not None:
            self.close_add_view(go_back=False)
        self.side.select("home")
        if self._home_view is None:
            self._home_view = HomeView(self._mid, self)
        else:
            self._home_view.refresh()
        self._show_view("home")

    def open_notes(self):
        """Notes and highlights of all papers."""
        if self._add_view is not None:
            self.close_add_view(go_back=False)
        self.side.select("notes")
        if self._notes_view is None:
            self._notes_view = notesview.NotesView(self._mid, self)
        self._show_view("notes")
        self._notes_view.refresh()              # after leaving the reader saved an open note

    # ------------------------------------------------------------------
    def _build_style(self):
        top = self.winfo_toplevel()
        theme.apply(top)
        if not getattr(top, "_pl_hooked", False):    # once per window, not per library
            theme.enable_first_click(top)
            theme.enable_shortcuts_any_layout(top)
            top._pl_hooked = True
        self.P = theme.P

    def _build_header(self, parent):
        """Large title + count on the left, pill buttons on the right."""
        head = ttk.Frame(parent, padding=(24, 18, 18, 8))
        head.pack(side="top", fill="x")
        # Buttons are packed first so a narrow window clips the title, never the buttons.
        btns = ttk.Frame(head); btns.pack(side="right", anchor="n", pady=(6, 0))
        left = ttk.Frame(head); left.pack(side="left", fill="x", expand=True)
        self.view_title = tk.StringVar(value="All Papers")
        trow = ttk.Frame(left); trow.pack(anchor="w", fill="x")
        ttk.Label(trow, textvariable=self.view_title, style="H1.TLabel").pack(side="left")
        # shown only on a collection: rename / delete / export it
        self._col_btn = RoundButton(trow, "⋯", command=self._collection_button, padx=9,
                                    tooltip="Rename, delete or export this collection")
        self.count_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="")
        sub = ttk.Frame(left); sub.pack(anchor="w", fill="x")
        ttk.Label(sub, textvariable=self.count_var, style="Sub.TLabel").pack(side="left")
        ttk.Label(sub, textvariable=self.status_var, style="Sub.TLabel").pack(
            side="left", padx=(14, 0))

        # One text action, the rest compact icon pills with tooltips, so the row stays narrow
        # enough to never be clipped.
        for text, cmd, kind, tip in (
                ("＋ Add Paper", self.add_from_url, "accent", "Add papers from a link or PDF files"),
                ("↑ Export", self.export_papers, "plain",
                 "Export the selected papers to share them  (⌘E)"),
                ("↓ Import", self.import_papers, "plain",
                 "Import papers someone shared with you  (⇧⌘O)"),
                ("↻", self.rescan, "plain", "Rescan folders"),
                ("⬇", self.update_citations_all, "plain", "Update citations & metadata"),
                ("◨", lambda: self.toggle_detail(True), "plain", "Show / hide details  (⌘I)")):
            RoundButton(btns, text, command=cmd, kind=kind, tooltip=tip,
                        padx=12 if len(text) > 2 else 9).pack(side="left", padx=3)

    def _build_panes(self):
        P = self.P
        outer = ttk.Panedwindow(self, orient="horizontal")
        outer.pack(fill="both", expand=True)

        # --- left: search + sidebar (Apple Music style) ---
        left = ttk.Frame(outer, width=230, style="Side.TFrame")
        sbox = ttk.Frame(left, style="Side.TFrame", padding=(12, 14, 12, 4))
        sbox.pack(fill="x")
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._on_search())
        RoundButton(sbox, "◧", command=lambda: self.toggle_sidebar(True), bg=P["sidebar"],
                    padx=8, tooltip="Hide sidebar  (⌘B)").pack(side="right", padx=(8, 0))
        ent = ttk.Entry(sbox, textvariable=self.search_var, style="Search.TEntry", width=12)
        ent.pack(side="left", fill="x", expand=True)
        ent.bind("<Escape>", lambda e: self.search_var.set(""))
        self._search_entry = ent
        self._search_hint(ent)
        self.side = Sidebar(left, self._on_sidebar_pick, on_menu=self._sidebar_menu)
        self.side.pack(fill="both", expand=True)
        outer.add(left, weight=0)
        self._left, self._side_w = left, 230
        # with the sidebar hidden, a narrow strip keeps the button that brings it back
        self._rail = ttk.Frame(self, style="Side.TFrame", padding=(6, 14, 6, 0))
        RoundButton(self._rail, "◧", command=lambda: self.toggle_sidebar(True), bg=P["sidebar"],
                    padx=8, tooltip="Show sidebar  (⌘B)").pack()
        self._side_shown = tk.BooleanVar(value=self.lib.get_meta("side_shown", "1") == "1")

        # --- middle: header + paper table ---
        mid = ttk.Frame(outer)
        self._mid = mid
        self._discover_view = None
        self._add_view = None
        self._reader_view = None
        self._home_view = None
        self._sort_view = None
        self._next_view = None
        self._notes_view = None
        self._view = "library"
        self._add_return = "library"
        libview = ttk.Frame(mid); libview.pack(fill="both", expand=True)
        self._libview = libview
        self._build_header(libview)
        tbl = ttk.Frame(libview, padding=(16, 0, 0, 0)); tbl.pack(fill="both", expand=True)
        cols = ("fav", "loc", "title", "authors", "year", "cites", "page", "code",
                "category")
        self.tree = ttk.Treeview(tbl, columns=cols, show="tree headings", selectmode="extended",
                                 style="Papers.Treeview")
        # tree column: dots in the colors of the paper's collections
        self.tree.heading("#0", text="")
        self.tree.column("#0", width=0, minwidth=0, stretch=False)
        # modest base widths (columns stretch): a wide table must not squeeze the detail panel to
        # nothing in a small window
        headings = {"fav": ("★", 30), "loc": ("", 30), "title": ("TITLE", 260),
                    "authors": ("AUTHORS", 150),
                    "year": ("YEAR", 52), "cites": ("CITES", 58),
                    "page": ("PAGE", 46), "code": ("CODE", 48),
                    "category": ("CATEGORIES", 210)}
        self._sort_state = {}
        centred = ("year", "cites", "loc", "fav", "page", "code")
        for c, (label, w) in headings.items():
            self.tree.heading(c, text=label, anchor="center" if c in centred else "w",
                              command=lambda c=c: self._sort_by(c))
            anchor = "center" if c in centred else "w"
            self.tree.column(c, width=w, minwidth=26 if c in ("loc", "fav") else 40,
                             anchor=anchor,
                             stretch=(c in ("title", "authors")))
        vsb = ttk.Scrollbar(tbl, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscroll=vsb.set)
        theme.zebra(self.tree)
        self.tree.tag_configure("missing", foreground=P["faint"])
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<Configure>", lambda e: self.after_idle(self._fit_columns), add="+")
        self.tree.bind("<<TreeviewSelect>>", self._on_select, add="+")
        for seq in ("<Button-2>", "<Button-3>", "<Control-Button-1>"):  # right-click menu (Tk 9: Button-3)
            self.tree.bind(seq, self._tree_menu)
        for seq in ("<Command-BackSpace>", "<Delete>"):         # ⌘⌫ deletes
            self.tree.bind(seq, self._tree_delete_key)
        # several papers: ⌘-click adds or removes one, ⇧-click a range, ⌘A all (to export them)
        self.tree.bind("<Command-Button-1>", self._tree_toggle)
        for seq in ("<Command-a>", "<Command-A>"):
            self.tree.bind(seq, self._tree_select_all)
        # own double-click detection: lenient timing, same row (Tk's needs a fast, motionless pair
        # and missed slower trackpad double-clicks)
        self._last_row_press = (None, 0.0)
        self.tree.bind("<ButtonPress-1>", self._tree_press, add="+")
        self.tree.bind("<ButtonRelease-1>", self._tree_release, add="+")
        # drag papers onto a collection in the sidebar
        self._drag = None
        self.tree.bind("<B1-Motion>", self._tree_drag)
        self.tree.bind("<Motion>", lambda e: self.tree.configure(
            cursor="pointinghand" if self._link_at(e) else ""), add="+")
        outer.add(mid, weight=3)

        # --- right: detail (can be hidden with ⌘I / View menu) ---
        right = ttk.Frame(outer, width=340, style="Panel.TFrame")
        self._build_detail(right)
        self._outer, self._right = outer, right
        self._apply_sidebar_visibility()
        # Off by default; only the ◨ button / ⌘I / View menu turns it on.
        self._detail_shown = tk.BooleanVar(value=self.lib.get_meta("detail_shown", "0") == "1")
        if self._detail_shown.get():
            outer.add(right, weight=1)
        self.after(60, self._place_sashes)

    def _fit_columns(self):
        """When the table gets narrower, shrink title and authors, so that the columns on the right
        (links, category) stay in view."""
        t = self.tree
        widths = {c: t.column(c, "width") for c in t["columns"]}
        over = sum(widths.values()) + t.column("#0", "width") - t.winfo_width()
        if over <= 0 or t.winfo_width() < 50:
            return
        for c, least in (("authors", 90), ("title", 140), ("category", 90)):
            cut = min(over, max(0, widths[c] - least))
            if cut:
                t.column(c, width=widths[c] - cut)
                over -= cut

    def _search_hint(self, ent):
        """Grey 'Search' placeholder inside the sidebar search field."""
        hint = "Search"

        def show(_=None):
            if not self.search_var.get() and self.focus_get() is not ent:
                ent.configure(foreground=self.P["muted"])
                self._hinting = True
                self._hint_edit = True            # placeholder only: no reload
                ent.delete(0, "end"); ent.insert(0, hint)
                self._hint_edit = False

        def hide(_=None):
            if getattr(self, "_hinting", False):
                self._hinting = False
                self._hint_edit = True
                ent.delete(0, "end")
                self._hint_edit = False
                ent.configure(foreground=self.P["text"])

        ent.bind("<FocusIn>", hide)
        ent.bind("<FocusOut>", show)
        self.after(10, show)

    # Sections of the detail panel, in display order: (key, menu label).
    DETAIL_SECTIONS = [("title", "Title"), ("authors", "Authors"),
                       ("yearvenue", "Year / Venue"), ("doi", "DOI"),
                       ("links", "Project page / GitHub"), ("cats", "Categories"),
                       ("tags", "Tags"),
                       ("cites", "Citations"), ("notes", "Notes"),
                       ("related", "Related papers")]

    def _build_detail(self, parent):
        wrap = ttk.Frame(parent, padding=(20, 22, 20, 14), style="Panel.TFrame")
        wrap.pack(fill="both", expand=True)
        self._sections = {}

        # close button, always reachable whatever the window width
        bar = ttk.Frame(wrap, style="Panel.TFrame"); bar.pack(fill="x", pady=(0, 6))
        RoundButton(bar, "✕", command=lambda: self.toggle_detail(True), bg=self.P["panel"],
                    height=24, padx=8, font=theme.F["small"]).pack(side="right")
        ttk.Label(bar, text="DETAILS", style="Section.TLabel").pack(side="left")

        # hero: big title, authors, one-line facts (read-only)
        self.hero_title = ttk.Label(wrap, text="Select a paper", style="H2.TLabel",
                                    wraplength=300, justify="left")
        self.hero_title.pack(anchor="w", fill="x")
        self.hero_authors = ttk.Label(wrap, text="", style="PanelMuted.TLabel",
                                      wraplength=300, justify="left")
        self.hero_authors.pack(anchor="w", fill="x", pady=(6, 0))
        self.hero_meta = ttk.Label(wrap, text="", style="Panel.TLabel",
                                   foreground=self.P["accent"], font=theme.F["bold"])
        self.hero_meta.pack(anchor="w", pady=(8, 2))
        self.local_var = tk.StringVar()
        facts = ttk.Frame(wrap, style="Panel.TFrame"); facts.pack(fill="x", pady=(0, 12))
        self._link_bar = ttk.Frame(facts, style="Panel.TFrame")    # project page / GitHub
        self._link_bar.pack(side="right")
        ttk.Label(facts, textvariable=self.local_var, style="PanelMuted.TLabel",
                  font=theme.F["small"]).pack(side="left")
        wrap.bind("<Configure>", lambda e: [w.configure(wraplength=max(e.width - 40, 120))
                                            for w in (self.hero_title, self.hero_authors)])

        # editable fields: scroll when the window is too low for all of them
        area = ttk.Frame(wrap, style="Panel.TFrame")
        canvas = tk.Canvas(area, bg=self.P["panel"], highlightthickness=0, height=1,
                           yscrollincrement=1)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        fields = ttk.Frame(canvas, style="Panel.TFrame")
        inner = canvas.create_window(0, 0, anchor="nw", window=fields)

        def fit(_=None):
            canvas.itemconfigure(inner, width=canvas.winfo_width())
            need = fields.winfo_reqheight()
            canvas.configure(scrollregion=(0, 0, 1, max(need, canvas.winfo_height())))
            if need > canvas.winfo_height() > 1:
                sb.place(in_=area, relx=1.0, x=16, y=0, relheight=1, anchor="ne")  # in the margin
                sb.lift()
            else:
                sb.place_forget()
                canvas.yview_moveto(0)
        canvas.bind("<Configure>", fit)
        fields.bind("<Configure>", fit)

        def reveal(e):                           # Tab into a field below the fold
            w = e.widget
            top = w.winfo_rooty() - fields.winfo_rooty()
            first = canvas.canvasy(0)
            if top < first:
                canvas.yview_scroll(int(top - first) - 24, "units")
            elif top + w.winfo_height() > first + canvas.winfo_height():
                canvas.yview_scroll(int(top + w.winfo_height() - first
                                        - canvas.winfo_height()) + 8, "units")

        def section(key):
            f = ttk.Frame(fields, style="Panel.TFrame")
            self._sections[key] = f
            return f

        self.d_title = self._field(section("title"), "Title")
        self.d_authors = self._field(section("authors"), "Authors (comma-separated)")
        row = section("yearvenue")
        yv = ttk.Frame(row, style="Panel.TFrame"); yv.pack(fill="x")
        ycol = ttk.Frame(yv, style="Panel.TFrame"); ycol.pack(side="left")
        ttk.Label(ycol, text="YEAR", style="Section.TLabel").pack(anchor="w", pady=(0, 3))
        self.d_year = ttk.Entry(ycol, width=7); self.d_year.pack(anchor="w")
        vcol = ttk.Frame(yv, style="Panel.TFrame"); vcol.pack(side="left", fill="x",
                                                              expand=True, padx=(10, 0))
        ttk.Label(vcol, text="VENUE", style="Section.TLabel").pack(anchor="w", pady=(0, 3))
        self.d_venue = ttk.Entry(vcol); self.d_venue.pack(fill="x")
        self.d_doi = self._field(section("doi"), "DOI")
        box = section("links")
        self.d_links = {}                        # kind -> entry
        self._links_loaded = {"page": "", "code": ""}
        for kind, label in (("page", "Project page"), ("code", "GitHub / code")):
            self.d_links[kind] = self._field(box, label)
            if kind == "page":
                self.d_links[kind].pack(pady=(0, 12))
        box = section("cats")
        hdr = ttk.Frame(box, style="Panel.TFrame"); hdr.pack(fill="x")
        ttk.Label(hdr, text="CATEGORIES", style="Section.TLabel").pack(side="left")
        RoundButton(hdr, "Edit…", bg=self.P["panel"], height=24, padx=9, font=theme.F["small"],
                    command=lambda: self.current_id and CategoriesDialog(self, self.current_id)
                    ).pack(side="right")
        self.d_cats = ttk.Label(box, text="", style="Panel.TLabel", wraplength=280,
                                justify="left")
        self.d_cats.pack(anchor="w", fill="x")
        self.d_tags = self._field(section("tags"), "Tags (comma-separated)")

        # citations
        cite_row = section("cites")
        self.cite_var = tk.StringVar(value="Citations: —")
        ttk.Label(cite_row, textvariable=self.cite_var, style="Panel.TLabel").pack(side="left")
        RoundButton(cite_row, "↻ Fetch", command=self.fetch_one_citation, bg=self.P["panel"],
                    height=26, padx=10, font=theme.F["small"]).pack(side="right")

        notes = section("notes")
        ttk.Label(notes, text="NOTES", style="Section.TLabel").pack(anchor="w", pady=(0, 3))
        self.d_notes = tk.Text(notes, height=5, wrap="word", padx=8, pady=6)
        self.d_notes.pack(fill="x")

        # relations
        rel = section("related")
        rel_hdr = ttk.Frame(rel, style="Panel.TFrame"); rel_hdr.pack(fill="x", pady=(0, 3))
        ttk.Label(rel_hdr, text="RELATED PAPERS", style="Section.TLabel").pack(side="left")
        RoundButton(rel_hdr, "✦ Read next", bg=self.P["panel"], height=24, padx=9,
                    font=theme.F["small"],
                    command=lambda: self.current_id and self.open_next(self.current_id),
                    tooltip="Claude picks papers worth reading from this paper's references"
                    ).pack(side="right", padx=(4, 0))
        RoundButton(rel_hdr, "+ Link", command=self.add_relation_dialog, bg=self.P["panel"],
                    height=24, padx=9, font=theme.F["small"]).pack(side="right")
        self.rel_list = tk.Listbox(rel, height=4, activestyle="none")
        self.rel_list.pack(fill="x", pady=(0, 4))
        self.rel_list.bind("<Double-1>", self._open_related)
        relbtn = ttk.Frame(rel, style="Panel.TFrame"); relbtn.pack(fill="x")
        for text, cmd in (("Go to", self._goto_related), ("Unlink", self._unlink_related)):
            RoundButton(relbtn, text, command=cmd, bg=self.P["panel"], height=24, padx=10,
                        font=theme.F["small"]).pack(side="left", padx=(0, 4))

        # actions (always shown)
        act = ttk.Frame(wrap, style="Panel.TFrame"); act.pack(fill="x", side="bottom")
        RoundButton(act, "Read", command=self.open_current_pdf, kind="accent",
                    bg=self.P["panel"], tooltip="Open in the reader with Claude beside it"
                    ).pack(side="left")
        RoundButton(act, "Preview", command=self.open_current_external,
                    bg=self.P["panel"], tooltip="Open in Preview").pack(side="left", padx=(6, 0))
        RoundButton(act, "Save", command=self.save_current,
                    bg=self.P["panel"]).pack(side="left", padx=6)
        RoundButton(act, "★", command=lambda: self.current_id and
                    self.toggle_favorite(self.current_id), bg=self.P["panel"], padx=10,
                    tooltip="Add to / remove from Favorites").pack(side="left", padx=(0, 6))
        RoundButton(act, "Finder", command=self.reveal_current,
                    bg=self.P["panel"]).pack(side="left")
        RoundButton(act, "Delete", command=lambda: self.delete_paper(self.current_id),
                    bg=self.P["panel"], padx=10,
                    tooltip="Move the PDF to the Trash and remove it from the library"
                    ).pack(side="right")
        self.src_var = tk.StringVar(value="")
        ttk.Label(wrap, textvariable=self.src_var, style="PanelMuted.TLabel",
                  font=theme.F["small"]).pack(side="bottom", anchor="w", pady=(8, 8))
        area.pack(fill="both", expand=True)

        def wire(w):
            for c in w.winfo_children():
                wire(c)
            if isinstance(w, (tk.Text, ttk.Entry)):
                w.bind("<FocusIn>", reveal, add="+")
            if not isinstance(w, (tk.Text, tk.Listbox)):     # these scroll themselves
                theme.bind_scroll(w, lambda px: sb.winfo_manager() and
                                  canvas.yview_scroll(px, "units"))
        wire(fields)
        theme.bind_scroll(canvas, lambda px: sb.winfo_manager() and
                          canvas.yview_scroll(px, "units"))
        self._fields_canvas = canvas

        hidden = set(filter(None, (self.lib.get_meta("detail_hidden", "") or "").split(",")))
        self._section_vars = {k: tk.BooleanVar(value=k not in hidden)
                              for k, _ in self.DETAIL_SECTIONS}
        self._layout_sections()

    def _layout_sections(self):
        for key, _ in self.DETAIL_SECTIONS:
            self._sections[key].pack_forget()
        for key, _ in self.DETAIL_SECTIONS:
            if self._section_vars[key].get():
                self._sections[key].pack(fill="x", pady=(0, 12))

    def _toggle_section(self):
        self._layout_sections()
        hidden = [k for k, v in self._section_vars.items() if not v.get()]
        self.lib.set_meta("detail_hidden", ",".join(hidden))
        self.lib.conn.commit()

    def toggle_detail(self, *_):
        """Turn the right-hand detail panel on/off (◨ button, ⌘I, View menu)."""
        show = not self._detail_shown.get() if _ else self._detail_shown.get()
        self._detail_shown.set(show)
        self.lib.set_meta("detail_shown", "1" if show else "0")
        self.lib.conn.commit()
        self._apply_detail_visibility()

    def _apply_detail_visibility(self):
        visible = self._detail_shown.get() and self._view == "library"
        shown = str(self._right) in map(str, self._outer.panes())
        if visible and not shown:
            self._outer.add(self._right, weight=1)
            # give the panel a sensible width instead of whatever is left over
            self.after(60, self._place_sashes)
        elif not visible and shown:
            self._outer.forget(self._right)

    def toggle_sidebar(self, *_):
        """Turn the left sidebar on/off (◧ button, ⌘B, View menu)."""
        show = not self._side_shown.get() if _ else self._side_shown.get()
        self._side_shown.set(show)
        self.lib.set_meta("side_shown", "1" if show else "0")
        self.lib.conn.commit()
        self._apply_sidebar_visibility()

    def _apply_sidebar_visibility(self):
        o, show = self._outer, self._side_shown.get()
        shown = str(self._left) in map(str, o.panes())
        if show and not shown:
            self._rail.pack_forget()
            o.insert(0, self._left, weight=0)
            self.after(60, self._place_sashes)
        elif not show and shown:
            if o.winfo_ismapped():
                self._side_w = max(160, o.sashpos(0))      # come back at the same width
            o.forget(self._left)
            self._rail.pack(side="left", fill="y", before=o)

    def _place_sashes(self):
        """Sidebar ~230 px, detail panel ~340 px (less in a very small window)."""
        o = self._outer
        o.update_idletasks()
        total = o.winfo_width()
        panes = list(map(str, o.panes()))
        side = self._side_w if str(self._left) in panes else 0
        if side:
            o.sashpos(0, side)
        if str(self._right) in panes:
            o.sashpos(len(panes) - 2, max(total - min(360, int(total * 0.34)), side + 300))

    def _set_claude_lang(self):
        self.lib.set_meta("claude_lang", self._claude_lang.get())
        self.lib.conn.commit()
        rv = self._reader_view
        if rv is not None and rv.session is not None and not rv.session.busy:
            from . import claude_chat
            rv.session.system = claude_chat.system_prompt(self._claude_lang.get())
        self.status_var.set("Claude will answer in "
                            + {"Korean": "Korean", "English": "English",
                               "Auto": "the language of your question"}[self._claude_lang.get()])

    def _build_menu(self):
        top = self.winfo_toplevel()
        menubar = tk.Menu(top)
        file = tk.Menu(menubar, tearoff=0)
        file.add_command(label="Export Selected Papers…", command=self.export_papers,
                         accelerator="Cmd+E")
        file.add_command(label="Export All Papers in View…",
                         command=lambda: self.export_papers([p["id"] for p in self.papers]))
        file.add_command(label="Export BibTeX…", command=lambda: self.export_papers(fmt="bib"))
        file.add_separator()
        file.add_command(label="Import Papers…", command=self.import_papers,
                         accelerator="Cmd+Shift+O")
        file.add_separator()
        file.add_command(label="New Collection…", command=self.new_collection)
        file.add_command(label="Add Selected to Collection…", command=self.collect_selected,
                         accelerator="Cmd+K")
        file.add_command(label="Find Duplicates…", command=self.find_duplicates)
        file.add_separator()
        bak = tk.Menu(file, tearoff=0)
        bak.add_command(label="Back Up Now", command=self.backup_now)
        bak.add_command(label="Restore from Backup…", command=self.restore_backup)
        bak.add_command(label="Show Backups in Finder", command=lambda: open_path(backup.folder()))
        file.add_cascade(label="Library Backup", menu=bak)
        file.add_separator()
        file.add_command(label="Print…", command=self.print_current, accelerator="Cmd+P")
        menubar.add_cascade(label="File", menu=file)
        view = tk.Menu(menubar, tearoff=0)
        view.add_checkbutton(label="Sidebar", variable=self._side_shown,
                             command=self.toggle_sidebar, accelerator="Cmd+B")
        view.add_checkbutton(label="Detail panel", variable=self._detail_shown,
                             command=self.toggle_detail, accelerator="Cmd+I")
        view.add_command(label="Most-Referenced Works…", command=self.open_references)
        view.add_separator()
        for key, label in self.DETAIL_SECTIONS:
            view.add_checkbutton(label=label, variable=self._section_vars[key],
                                 command=self._toggle_section)
        menubar.add_cascade(label="View", menu=view)
        settings = tk.Menu(menubar, tearoff=0)
        settings.add_command(label="Change Papers Folder…", command=self.change_folder)
        settings.add_command(label="Sort Loose PDFs into Categories…", command=self.sort_loose)
        settings.add_command(label="Undo Last Sort…", command=self.undo_sort)
        settings.add_command(label="Category Descriptions…",
                             command=lambda: CategoryInfoDialog(self))
        settings.add_separator()
        settings.add_command(label="OpenAlex API key…", command=self.set_openalex_key)
        settings.add_separator()
        self._claude_on = tk.BooleanVar(value=claude_suggest.enabled())
        settings.add_checkbutton(label="Ask Claude for category suggestions",
                                 variable=self._claude_on, command=self._toggle_claude)
        settings.add_command(label="Claude API key (only without Claude Code)…",
                             command=self.set_claude_key)
        lang = tk.Menu(settings, tearoff=0)
        self._claude_lang = tk.StringVar(value=self.lib.get_meta("claude_lang", "Korean")
                                         or "Korean")
        for value, label in (("Korean", "한국어"), ("English", "English"),
                             ("Auto", "Same as my question")):
            lang.add_radiobutton(label=label, value=value, variable=self._claude_lang,
                                 command=self._set_claude_lang)
        settings.add_cascade(label="Claude answers in", menu=lang)
        menubar.add_cascade(label="Settings", menu=settings)
        top.config(menu=menubar)
        for seq in ("<Command-f>", "<Command-F>"):
            top.bind(seq, self._cmd_find)
        try:                                     # macOS app menu → About PaperLibrary
            top.createcommand("tkAboutDialog", lambda: messagebox.showinfo(
                "About PaperLibrary", f"PaperLibrary {__version__}\n\n"
                "A local paper library with Discover and Claude.\n\n"
                "Free software under the GNU AGPL-3.0. Source code:\n"
                "https://github.com/Kyu3224/PaperViewer", parent=top))
        except tk.TclError:
            pass
        for seq in ("<Command-i>", "<Command-I>", "<Control-i>"):
            top.bind_all(seq, lambda e: self.toggle_detail(e))
        for seq in ("<Command-b>", "<Command-B>"):
            top.bind_all(seq, lambda e: self.toggle_sidebar(e))
        for seq in ("<Command-k>", "<Command-K>"):
            top.bind_all(seq, lambda e: self.collect_selected())
        for seq in ("<Command-e>", "<Command-E>"):
            top.bind_all(seq, lambda e: self.export_papers())
        for seq in ("<Command-p>", "<Command-P>"):
            top.bind_all(seq, lambda e: self.print_current())
        top.bind_all("<Command-Shift-O>", lambda e: self.import_papers())
        top.bind_all("<Command-Shift-o>", lambda e: self.import_papers())
        # a .paperlib file opened from Finder; ones opened while the app was starting wait in
        # _pl_pending_open (see main)
        def open_docs(*paths):
            for path in paths:
                if str(path).lower().endswith(share.EXT):
                    self.after(300, lambda p=str(path): self.import_papers(p))
        try:
            top.createcommand("::tk::mac::OpenDocument", open_docs)
        except tk.TclError:
            pass
        open_docs(*getattr(top, "_pl_pending_open", ()))
        top._pl_pending_open = []

    def _field(self, parent, label):
        label = re.sub(r"\s*\(.*\)$", "", label).upper()      # "AUTHORS"
        ttk.Label(parent, text=label, style="Section.TLabel").pack(anchor="w", pady=(0, 3))
        e = ttk.Entry(parent)
        e.pack(fill="x")
        return e

    def _show_links(self, p, keep_typed=False):
        """Project page / GitHub: entries, and buttons under the title to open them."""
        for kind, e in self.d_links.items():
            url = (p and p[f"{kind}_url"]) or ""
            if not (keep_typed and e.get().strip() != self._links_loaded[kind]):
                self._set_entry(e, url)
            self._links_loaded[kind] = url
        for w in self._link_bar.winfo_children():
            w.destroy()
        if not p:
            return
        online = (p["links_src"] or "").split(",")
        for kind, text in (("page", "Page ↗"), ("code", "GitHub ↗")):
            url = p[f"{kind}_url"]
            if url:
                unsure = kind in online
                RoundButton(self._link_bar, text + (" ?" if unsure else ""), height=24, padx=9,
                            bg=self.P["panel"], font=theme.F["small"],
                            command=lambda u=url: links.open_url(u),
                            tooltip="From Hugging Face, may be unofficial" if unsure else
                            url if len(url) < 50 else url[:49] + "…"
                            ).pack(side="left", padx=(4, 0))

    def fill_links(self):
        """Find project pages and repositories in the background (new papers only)."""
        if getattr(self, "_linking", False):
            self._link_again = True              # papers were added meanwhile
            return
        self._linking, self._link_again = True, False
        q = queue.Queue()
        db_path, root = self.lib.db_path, self.lib.root

        def worker():
            try:
                wl = db.Library(db_path, root)
                try:
                    links.fill(wl, on_paper=q.put, stop=lambda: self._link_again)
                finally:
                    wl.close()
            except Exception:                    # a nicety: never bother the user with it
                pass
            q.put(None)

        def poll():
            if not self.winfo_exists():
                return
            try:
                while True:
                    pid = q.get_nowait()
                    if pid is None:
                        self._linking = False
                        if self._link_again:
                            self.fill_links()
                        return
                    self._links_found(pid)
            except queue.Empty:
                pass
            self.after(300, poll)

        threading.Thread(target=worker, daemon=True).start()
        self.after(300, poll)

    LINK_MARK = {"page": "↗", "code": "</>"}

    def _links_found(self, pid):
        p = self.lib.get_paper(pid)
        if not p:
            return
        for shown in self.papers:
            if shown["id"] == pid:
                shown.update({k: p[k] for k in ("page_url", "code_url", "links_src")})
        if self.tree.exists(str(pid)):
            for kind, mark in self.LINK_MARK.items():
                self.tree.set(str(pid), kind, mark if p[f"{kind}_url"] else "")
        if pid == self.current_id:
            self._show_links(p, keep_typed=True)

    def _link_at(self, e):
        """URL behind the PAGE / CODE cell under the pointer, or None."""
        row = self.tree.identify_row(e.y)
        if not row or self.tree.identify_region(e.x, e.y) != "cell":
            return None
        col = self.tree.column(self.tree.identify_column(e.x), "id")
        if col not in self.LINK_MARK or not self.tree.set(row, col):
            return None
        return next((p[f"{col}_url"] for p in self.papers if str(p["id"]) == row), None)

    # ------------------------------------------------------------------
    # sidebar
    def refresh_sidebar(self):
        stats = self.lib.stats()
        tab = self.lib.get_meta("side_tab", "cat") or "cat"
        sections = [("Library", [("home", "⌂", "Home", None),
                                 ("all", "♫", "All Papers", stats["papers"]),
                                 ("discover", "✦", "Discover", None),
                                 ("fav", "★", "Favorites", self.lib.favorite_count() or None)]),
                    ("Collections", [(f"col::{cid}", "▣", name, n or None, color)
                                     for cid, name, n, color in self.lib.collections()]
                     + [("newcol", "＋", "New Collection", None)]),
                    ("Notes", [("notes", "✎", "All Notes", notesview.count(self.lib) or None)]),
                    ("::tabs", [("cat", "Categories"), ("tag", "Tags"), ("auth", "Authors")],
                     tab)]
        if tab == "tag":
            tags = sorted(self.lib.all_tags(), key=lambda x: -x[1])
            sections.append(("Tags…", [(f"tag::{n}", "#", n.replace("Lab: ", ""), c)
                                      for n, c in tags] or [("none", "", "No tags yet", None)]))
        elif tab == "auth":
            authors = self.lib.all_authors(order="count")[:400]
            sections.append(("Authors…", [(f"auth::{n}", "●", n, c) for n, c in authors]))
        else:
            sections.append(("Categories", [(f"cat::{n}", "≡", n.replace("_", " "), c)
                                            for n, c in sorted(self.lib.categories(),
                                                               key=lambda x: -x[1])]))
        self.side.set_items(sections)
        if self.side.selected is None:
            self.side.select("all")

    def _set_filter(self, cat=ALL, tag=None, author=None, fav=False, col=None):
        self.cat_filter, self.tag_filter, self.author_filter = cat, tag, author
        self.fav_filter, self.col_filter = fav, col
        if col is not None:
            self._col_btn.pack(side="left", padx=(10, 0), pady=(4, 0))
        else:
            self._col_btn.pack_forget()
        if col is not None:
            self.view_title.set(self.lib.collection_name(col) or "Collection")
        elif fav:
            self.view_title.set("Favorites")
        elif cat != ALL:
            self.view_title.set(cat.replace("_", " "))
        elif tag:
            self.view_title.set(tag.replace("Lab: ", ""))
        elif author:
            self.view_title.set(author)
        else:
            self.view_title.set("All Papers")

    def _on_sidebar_pick(self, sel):
        if sel.startswith("tab::"):
            self.lib.set_meta("side_tab", sel[5:])
            self.lib.conn.commit()
            self.refresh_sidebar()
            return
        if sel == "none":
            return
        if sel == "home":
            self.open_home()
            return
        if sel == "discover":
            self.open_discover()
            return
        if sel == "notes":
            self.open_notes()
            return
        if sel == "add":
            self.add_from_url()
            return
        if sel == "newcol":
            self.side.select(self._last_lib_side)
            # after the button is up: a window opened while it is down loses the release
            self.after(250, self.new_collection)
            return
        if self._add_view is not None:
            self.close_add_view(go_back=False)
        self._last_lib_side = sel
        self._show_library_view()
        if sel == "all":
            self._set_filter()
        elif sel == "fav":
            self._set_filter(fav=True)
        elif sel.startswith("cat::"):
            self._set_filter(cat=sel[5:])
        elif sel.startswith("tag::"):
            self._set_filter(tag=sel[5:])
        elif sel.startswith("auth::"):
            self._set_filter(author=sel[6:])
        elif sel.startswith("col::"):
            self._set_filter(col=int(sel[5:]))
        else:
            return
        self.reload_list()

    # ------------------------------------------------------------------
    # paper list
    def reload_list(self, select_id=None):
        search = (None if getattr(self, "_hinting", False)
                  else self.search_var.get().strip() or None)
        self.papers = self.lib.list_papers(
            category=self.cat_filter, search=search, tag=self.tag_filter,
            author=self.author_filter, favorite=self.fav_filter, collection=self.col_filter)
        self._populate_tree()
        self.update_status()
        keep = select_id or self.current_id      # keep the paper being looked at
        if keep:
            self._select_in_tree(keep)
        elif self.current_id is not None and not self.tree.exists(str(self.current_id)):
            self._clear_detail()              # selection left the view

    def _dots_for(self, pid, colors):
        cs = colors.get(pid, [])[:4]
        return theme.dots_image(cs, master=self) if cs else ""

    def _dots_width(self, colors, ids):
        most = max((min(len(colors.get(i, [])), 4) for i in ids), default=0)
        return theme.DOT_LEFT + most * (theme.DOT + theme.DOT_GAP) + 6 if most else 0

    def _update_dots(self):
        """Redraw the collection dots of the rows shown (after a collection changed)."""
        colors = self.lib.collection_colors()
        rows = self.tree.get_children()
        for r in rows:
            self.tree.item(r, image=self._dots_for(int(r), colors))
        self.tree.column("#0", width=self._dots_width(colors, [int(r) for r in rows]))

    def _populate_tree(self):
        self.tree.delete(*self.tree.get_children())
        root = self.lib.root
        self._cloud_count = 0
        colors = self.lib.collection_colors()
        self.tree.column("#0", width=self._dots_width(colors, [p["id"] for p in self.papers]))
        for i, p in enumerate(self.papers):
            p["_loc"] = local_state(os.path.join(root, p["relpath"]))
            self._cloud_count += p["_loc"] == "cloud"
            authors = ", ".join(p["authors"][:3])
            if len(p["authors"]) > 3:
                authors += " et al."
            title = p["title"] or p["filename"]
            tags = ("odd" if i % 2 else "even",) + (("missing",) if p["missing"] else ())
            cites = p["citations"] if p["citations"] is not None else ""
            self.tree.insert("", "end", iid=str(p["id"]), image=self._dots_for(p["id"], colors),
                             values=("★" if p.get("favorite") else "☆",
                                     LOCAL_MARK[p["_loc"]], title, authors,
                                     p["year"] or "", cites,
                                     *(m if p[f"{k}_url"] else ""
                                       for k, m in self.LINK_MARK.items()),
                                     categories_text(p["categories"])),
                             tags=tags)

    def _sort_by(self, col):
        reverse = self._sort_state.get(col, False)
        self._sort_state = {col: not reverse}

        def key(p):
            if col == "fav":
                return -(p.get("favorite") or 0)
            if col == "loc":
                return p.get("_loc", "")
            if col == "title":
                return (p["title"] or p["filename"]).lower()
            if col == "authors":
                return (p["authors"][0].lower() if p["authors"] else "~")
            if col == "year":
                return p["year"] or 0
            if col in self.LINK_MARK:
                return not p[f"{col}_url"]           # papers with a link first
            if col == "cites":
                # Unknown citation counts sort to the bottom either direction.
                c = p["citations"]
                if c is None:
                    return -1 if reverse else float("inf")
                return c
            return [c.lower() for c in p["categories"]]

        self.papers.sort(key=key, reverse=reverse)
        self._populate_tree()
        if self.current_id:
            self._select_in_tree(self.current_id)

    def _select_in_tree(self, pid):
        iid = str(pid)
        if iid in self.tree.get_children():
            self.tree.selection_set(iid)
            self.tree.focus(iid)
            self.tree.see(iid)

    def _on_search(self):
        # showing/hiding the grey placeholder writes the variable too; that reloaded the table and
        # dropped the selection, so clicks on papers seemed to be ignored now and then
        if getattr(self, "_hint_edit", False):
            return
        self.reload_list()

    # ------------------------------------------------------------------
    # detail editor
    def _tree_toggle(self, e):
        row = self.tree.identify_row(e.y)
        if row:
            self.tree.selection_toggle(row)
            self.tree.focus(row)
        self._last_row_press = (None, 0.0)
        return "break"

    def _tree_select_all(self, _e=None):
        rows = self.tree.get_children()
        if rows:
            self.tree.selection_set(rows)
        return "break"

    def selected_ids(self):
        """The papers selected in the table, in table order."""
        return [int(r) for r in self.tree.selection()]

    def _tree_press(self, e):
        if e.state & 0x9:          # ⇧ / ⌘ held: Tk's own range / toggle selection
            self._last_row_press = (None, 0.0)
            return
        row = self.tree.identify_row(e.y)
        region = self.tree.identify_region(e.x, e.y)
        if row and region == "cell" and self.tree.identify_column(e.x) == "#1":
            self.toggle_favorite(int(row))           # ★ column: toggle, don't open
            self._last_row_press = (None, 0.0)
            return "break"
        url = self._link_at(e)
        if url:                                      # PAGE / CODE column: open in the browser
            links.open_url(url)
            self._last_row_press = (None, 0.0)
            return "break"
        now = time.monotonic()
        last_row, last_t = self._last_row_press
        if row and row == last_row and now - last_t < 0.7:
            self._last_row_press = (None, 0.0)
            if row not in self.tree.selection():
                self.tree.selection_set(row)
            self.tree.focus(row)
            # open on release: swapping the view while the button is still down hides the pressed
            # widget, the release is lost and Tk keeps thinking the button is held (later clicks go
            # astray)
            self._open_on_release = int(row)
            return
        self._last_row_press = (row, now)
        if not row or region != "cell":
            return
        sel = self.tree.selection()
        self._drag = {"x": e.x_root, "y": e.y_root, "on": False, "target": None,
                      "collapse": row if row in sel and len(sel) > 1 else None}
        if row not in sel:
            # select right on press, without waiting for the class binding
            self.tree.selection_set(row)
            self.tree.focus(row)
        elif len(sel) > 1:
            # one of several selected: keep them all, so they can be dragged together (a click
            # without a drag selects just this one, on release)
            self.tree.focus(row)
            return "break"

    def _tree_drag(self, e):
        d = self._drag
        if not d:
            return
        if not d["on"]:
            if abs(e.x_root - d["x"]) + abs(e.y_root - d["y"]) < 8:
                return "break"
            d["on"] = True
            n = len(self.tree.selection())
            top = self.winfo_toplevel()
            # a label inside the window, not a Toplevel: a new window would take the mouse
            d["ghost"] = tk.Label(top, text=f"▣  {n} paper{'s' * (n != 1)}", bg=self.P["accent"],
                                  fg=self.P["on_accent"], font=theme.F["small"], padx=10, pady=4)
            self.tree.configure(cursor="hand2")
        top = self.winfo_toplevel()
        d["ghost"].place(x=e.x_root - top.winfo_rootx() + 14, y=e.y_root - top.winfo_rooty() + 10)
        d["ghost"].lift()
        hit = self.side.item_at(e.x_root, e.y_root) if self._side_shown.get() else None
        d["target"] = hit if hit and (hit.startswith("col::") or hit == "newcol") else None
        self.side.set_drop(d["target"])
        self.status_var.set("Drop on a collection to add them" if not d["target"] else
                            "Release to add them")
        return "break"

    def _end_drag(self):
        d, self._drag = self._drag, None
        if d and d["on"]:
            d["ghost"].destroy()
            self.side.set_drop(None)
            self.tree.configure(cursor="")
            self.status_var.set("")
        return d

    def _tree_release(self, _e):
        d = self._end_drag()
        if d and d["on"]:
            ids = self.selected_ids()
            if d["target"] == "newcol":
                self.after(50, lambda: self.new_collection(ids))
            elif d["target"]:
                self.add_to_collection(int(d["target"][5:]), ids)
            return
        if d and d["collapse"] and self.tree.exists(d["collapse"]):
            self.tree.selection_set(d["collapse"])
        pid, self._open_on_release = getattr(self, "_open_on_release", None), None
        if pid is not None:
            self.after(10, lambda: self._open_row(pid))

    def toggle_favorite(self, pid, on=None):
        p = self.lib.get_paper(pid)
        if not p:
            return
        on = (not p.get("favorite")) if on is None else on
        self.lib.set_favorite(pid, on)
        if self.tree.exists(str(pid)):
            vals = list(self.tree.item(str(pid), "values"))
            vals[0] = "★" if on else "☆"
            self.tree.item(str(pid), values=vals)
        for q in self.papers:
            if q["id"] == pid:
                q["favorite"] = 1 if on else 0
        if self.fav_filter and not on and self._view == "library":
            self.reload_list()
        self.refresh_sidebar()
        self.status_var.set(("★ Added to" if on else "Removed from") + " Favorites: "
                            + (p["title"] or p["filename"])[:60])
        return on

    def _open_row(self, pid):
        if self.current_id != pid:
            self.load_detail(pid)
        self.open_current_pdf()

    def _on_select(self, _evt):
        # Coalesce rapid selection changes: load only the last row, once idle.
        if getattr(self, "_select_job", None):
            self.after_cancel(self._select_job)
        self._select_job = self.after(40, self._load_selected)

    def _load_selected(self):
        self._select_job = None
        sel = self.tree.selection()
        if not sel:
            return
        if len(sel) > 1:
            self.status_var.set(f"{len(sel)} selected  ·  right-click → Export to share them")
        focus = self.tree.focus()
        pid = int(focus if focus in sel else sel[0])
        if pid == self.current_id and len(sel) > 1:
            return
        self.load_detail(pid)
        self._apply_detail_visibility()
        p = next((x for x in self.papers if x["id"] == pid), None)
        if p:
            prefetch(os.path.join(self.lib.root, p["relpath"]))

    def _clear_detail(self):
        self.current_id = None
        self.hero_title.configure(text="Select a paper")
        self.hero_authors.configure(text="")
        self.hero_meta.configure(text="")
        self.local_var.set("")
        for e in (self.d_title, self.d_authors, self.d_year, self.d_venue, self.d_doi,
                  self.d_tags):
            self._set_entry(e, "")
        self.d_cats.configure(text="")
        self._show_links(None)
        self.d_notes.delete("1.0", "end")
        self.rel_list.delete(0, "end")
        self.cite_var.set("Citations: —")
        self.src_var.set("")

    def _show_local(self, pid, path, tries=0):
        """'On this Mac' / 'In iCloud only' in the detail panel and the ✓/☁ column; re-checked for
        a while since selecting starts a download."""
        if pid != self.current_id:
            return
        st = local_state(path)
        self.local_var.set(("✓ " if st == "local" else "☁ " if st == "cloud" else "⚠ ")
                           + LOCAL_TEXT[st])
        if self.tree.exists(str(pid)) and self.tree.set(str(pid), "loc") != LOCAL_MARK[st]:
            self.tree.set(str(pid), "loc", LOCAL_MARK[st])
        if st == "cloud" and tries < 40:
            self.after(1000, lambda: self._show_local(pid, path, tries + 1))

    def load_detail(self, pid):
        p = self.lib.get_paper(pid)
        if not p:
            return
        self.current_id = pid
        self._set_entry(self.d_title, p["title"] or "")
        self._set_entry(self.d_authors, ", ".join(p["authors"]))
        self._set_entry(self.d_year, p["year"] or "")
        self._set_entry(self.d_venue, p["venue"] or "")
        self._set_entry(self.d_doi, p["doi"] or "")
        self._set_entry(self.d_tags, ", ".join(p["tags"]))
        self.d_cats.configure(text=categories_text(p["categories"]))
        self.d_notes.delete("1.0", "end")
        self.d_notes.insert("1.0", p["notes"] or "")
        self.hero_title.configure(text=p["title"] or p["filename"])
        a = p["authors"]
        self.hero_authors.configure(
            text=", ".join(a[:6]) + (f"  +{len(a) - 6} more" if len(a) > 6 else ""))
        facts = [str(p["year"]) if p["year"] else None,
                 (p["venue"] or "")[:40] or None,
                 f"{p['citations']:,} citations" if p["citations"] is not None else None]
        self.hero_meta.configure(text="  ·  ".join(f for f in facts if f))
        self._show_local(pid, p["abspath"])
        src = p["meta_source"] or "?"
        miss = "  ⚠ file missing" if p["missing"] else ""
        self.src_var.set(f"{p['filename']}  ·  metadata: {src}{miss}")
        self._set_cite_label(p)
        self._show_links(p)
        self._load_relations(pid)

    def _set_cite_label(self, p):
        if p["citations"] is None:
            self.cite_var.set("Citations: — (not fetched)")
        else:
            extra = f" · {p['citations_src']}" if p["citations_src"] else ""
            self.cite_var.set(f"Citations: {p['citations']}{extra}")

    def _set_entry(self, entry, value):
        entry.delete(0, "end")
        entry.insert(0, str(value))

    def _load_relations(self, pid):
        self.rel_list.delete(0, "end")
        self._rel_rows = self.lib.get_relations(pid)
        for r in self._rel_rows:
            self.rel_list.insert("end", f"{r['direction']} [{r['kind']}] {r['other_label']}")

    def save_current(self):
        if not self.current_id:
            return
        year_raw = self.d_year.get().strip()
        try:
            year = int(year_raw) if year_raw else 0
        except ValueError:
            messagebox.showwarning("Invalid year", "Year must be a number.")
            return
        authors = [a.strip() for a in self.d_authors.get().split(",") if a.strip()]
        tags = [t.strip() for t in self.d_tags.get().split(",") if t.strip()]
        before = self.lib.get_paper(self.current_id)
        urls = {}                                # links the user changed
        for kind, e in self.d_links.items():
            raw = e.get().strip()
            if raw != self._links_loaded[kind]:
                urls[kind] = links.clean(raw)
                if raw and not urls[kind]:
                    messagebox.showwarning("Invalid link", f"Not a web address:\n{raw}")
                    e.focus_set()
                    return
        title = self.d_title.get().strip()
        # Hand-corrected title/authors are kept through online refreshes.
        lock = bool(before) and (title != (before["title"] or "")
                                 or authors != before["authors"])
        self.lib.update_paper(
            self.current_id,
            lock=lock,
            title=title,
            year=year,
            venue=self.d_venue.get().strip(),
            doi=self.d_doi.get().strip(),
            notes=self.d_notes.get("1.0", "end").strip(),
            authors=authors, tags=tags,
        )
        if urls and before:
            self.lib.set_links_by_hand(self.current_id,
                                       urls.get("page", before["page_url"]),
                                       urls.get("code", before["code_url"]))
            self.load_detail(self.current_id)
        self.refresh_sidebar()
        self.reload_list(select_id=self.current_id)
        self.status_var.set("Saved.")

    # ------------------------------------------------------------------
    # relations
    def add_relation_dialog(self):
        if not self.current_id:
            return
        RelationDialog(self, self.current_id)

    def _selected_rel(self):
        idx = self.rel_list.curselection()
        if not idx:
            return None
        return self._rel_rows[idx[0]]

    def _goto_related(self):
        r = self._selected_rel()
        if r:
            self.reload_list(select_id=r["other_id"])
            self.load_detail(r["other_id"])

    def _open_related(self, _evt):
        self._goto_related()

    def _unlink_related(self):
        r = self._selected_rel()
        if r:
            self.lib.remove_relation(r["rel_id"])
            self.lib.conn.commit()
            self._load_relations(self.current_id)
            self.update_status()

    # ------------------------------------------------------------------
    # pdf actions
    def open_current_pdf(self):
        """Open in the built-in reader (PDF + Claude panel)."""
        if self.current_id:
            self.open_reader(self.current_id)

    def open_reader(self, pid, mark_id=None):
        """`mark_id`: a highlight to start at."""
        p = self.lib.get_paper(pid)
        if not p or not os.path.exists(p["abspath"]):
            messagebox.showwarning("Not found", "The PDF file is missing on disk.")
            return
        if self._reader_view is not None:
            self._reader_view.destroy()
        else:
            self._reader_return = self._view if self._view != "reader" else "library"
        self._reader_view = ReaderView(self._mid, self, p, mark_id)
        self._show_view("reader")

    def open_next(self, pid):
        """Papers to read after this one, picked by Claude from its references."""
        p = self.lib.get_paper(pid)
        if not p or not os.path.exists(p["abspath"]):
            messagebox.showwarning("Not found", "The PDF file is missing on disk.")
            return
        back = self._view if self._view in ("home", "reader") else "library"
        if back == "reader":
            rv = self._reader_view
            if rv.session is not None and rv.session.busy:
                rv.note.config(text="Claude is still answering: wait, or press Stop first.")
                return
            before = self._reader_return          # where Back in the reader led
            back = ("reader", "library" if before == "next" else before)
        if self._next_view is not None:
            self._next_view.destroy()
        self._next_view = NextView(self._mid, self, p, back)
        self._show_view("next")

    def close_next_view(self):
        v, self._next_view = self._next_view, None
        if v is None:
            return
        if isinstance(v.back, tuple):
            self.open_reader(v.paper["id"])
            self._reader_return = v.back[1]
        if self._view != "reader":
            self.open_home() if v.back == "home" else self._show_view("library")
        v.destroy()

    def close_reader(self):
        if self._reader_view is None:
            return
        self._reader_view.destroy()
        self._reader_view = None
        back = getattr(self, "_reader_return", "library")
        if back == "home":
            self.open_home()
        elif back == "notes":
            self.open_notes()
        elif back == "discover" and self._discover_view is not None:
            self._show_view("discover")
        elif back == "add" and self._add_view is not None:
            self._show_view("add")
        elif back == "next" and self._next_view is not None:
            self._show_view("next")
        else:
            self._show_view("library")

    def _cmd_find(self, _e=None):
        if self._view == "reader" and self._reader_view is not None:
            self._reader_view.focus_find()
        elif self._view == "library":
            if not self._side_shown.get():       # the search field lives in the sidebar
                self.toggle_sidebar(True)
            self._search_entry.focus_set()
        elif self._view == "notes":
            self._notes_view.find_ent.focus_set()
        return "break"

    def print_current(self):
        """⌘P: the paper in the reader, else the one selected in the library."""
        if self._view == "reader" and self._reader_view is not None:
            self.print_paper(self._reader_view.pid)
        elif self._view == "library":
            sel = self.selected_ids()
            if len(sel) == 1:
                self.print_paper(sel[0])
            else:
                self.status_var.set("Select one paper to print.")

    def print_paper(self, pid):
        """Show the macOS print dialog for a paper."""
        if getattr(self, "_print_loading", False):
            return
        p = self.lib.get_paper(pid)
        if not p or not os.path.exists(p["abspath"]):
            messagebox.showwarning("Not found", "The PDF file is missing on disk.")
            return
        if not nativepdf.available(self):            # no PDFKit: print from the system viewer
            open_path(p["abspath"])
            return
        self._print_loading = True
        box = queue.Queue()

        def read():                                  # may have to come from iCloud first
            try:
                with open(p["abspath"], "rb") as f:
                    box.put((f.read(), None))
            except OSError as e:
                box.put((None, str(e)))

        def wait():
            if box.empty():
                self.after(80, wait)
                return
            self._print_loading = False
            data, error = box.get()
            if error is None:
                error = nativepdf.print_pdf(self, data, p["title"] or p["filename"])
            if error:
                messagebox.showwarning("Cannot print", error, parent=self.winfo_toplevel())
        threading.Thread(target=read, daemon=True).start()
        self.after(20, wait)

    def open_current_external(self):
        if not self.current_id:
            return
        p = self.lib.get_paper(self.current_id)
        if p and os.path.exists(p["abspath"]):
            try:
                if os.stat(p["abspath"]).st_flags & _SF_DATALESS:
                    self.status_var.set("Downloading from iCloud… the PDF opens when ready")
            except (OSError, AttributeError):
                pass
            open_path(p["abspath"])
        else:
            messagebox.showwarning("Not found", "The PDF file is missing on disk.")

    def delete_paper(self, pid=None):
        """Ask, move the PDF to the Trash (restorable), drop it from the library."""
        pid = pid or self.current_id
        p = self.lib.get_paper(pid) if pid else None
        if not p:
            return False
        title = p["title"] or p["filename"]
        if not messagebox.askyesno(
                "Delete paper",
                f"Delete “{title[:120]}”?\n\nThe PDF is moved to the Trash (Finder can put "
                "it back) and the paper, its notes, Claude chats and links are removed "
                "from the library.", icon="warning", default="no",
                parent=self.winfo_toplevel()):
            return False
        if not move_to_trash(p["abspath"]):
            messagebox.showerror("Delete paper", "Could not move the PDF to the Trash:\n"
                                 + p["abspath"], parent=self.winfo_toplevel())
            return False
        if self._reader_view is not None and self._reader_view.pid == pid:
            self.close_reader()
        nxt = None
        if self.tree.exists(str(pid)):
            nxt = self.tree.next(str(pid)) or self.tree.prev(str(pid))
            self.tree.delete(str(pid))
        self.papers = [q for q in self.papers if q["id"] != pid]
        self.lib.delete_paper(pid)
        if self.current_id == pid:
            self._clear_detail()
            if nxt and self._view == "library":
                self.tree.selection_set(nxt)
                self.tree.focus(nxt)
                self.tree.see(nxt)
        self.refresh_sidebar()
        self.update_status()
        if self._view == "home" and self._home_view is not None:
            self._home_view.refresh()
        self.status_var.set(f"Moved to Trash: {title[:70]}")
        return True

    def _tree_menu(self, e):
        row = self.tree.identify_row(e.y)
        if not row:
            return
        if row not in self.tree.selection():
            self.tree.selection_set(row)
            self.tree.focus(row)
            self.load_detail(int(row))
        sel = self.selected_ids()
        m = tk.Menu(self, tearoff=0)
        if len(sel) > 1:
            m.add_command(label=f"Export {len(sel)} Papers…",
                          command=lambda: self.export_papers(sel))
            m.add_command(label="Copy BibTeX", command=lambda: self.copy_bibtex(sel))
            self._collection_items(m, sel)
            m.add_command(label="Add All to Favorites",
                          command=lambda: [self.toggle_favorite(i, True) for i in sel])
            try:
                m.tk_popup(e.x_root, e.y_root)
            finally:
                m.grab_release()
            return
        pid = int(row)
        paper = self.lib.get_paper(pid) or {}
        fav = paper.get("favorite")
        m.add_command(label="Read", command=lambda: self._open_row(pid))
        m.add_command(label="✦ Read Next (from References)…", command=lambda: self.open_next(pid))
        m.add_command(label="Open in Preview", command=self.open_current_external)
        m.add_command(label="Print…", command=lambda: self.print_paper(pid))
        m.add_command(label="Show in Finder", command=self.reveal_current)
        for key, label in (("page_url", "Open Project Page"), ("code_url", "Open GitHub")):
            if paper.get(key):
                m.add_command(label=label, command=lambda u=paper[key]: links.open_url(u))
        m.add_command(label="Categories…", command=lambda: CategoriesDialog(self, pid))
        m.add_command(label="Edit Links…", command=lambda: LinksDialog(self, pid))
        m.add_command(label="Remove from Favorites" if fav else "Add to Favorites",
                      command=lambda: self.toggle_favorite(pid))
        self._collection_items(m, [pid])
        m.add_command(label="Copy BibTeX", command=lambda: self.copy_bibtex([pid]))
        m.add_command(label="Export…", command=lambda: self.export_papers([pid]))
        m.add_separator()
        m.add_command(label="Delete…", command=lambda: self.delete_paper(pid))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _tree_delete_key(self, _e=None):
        sel = self.tree.selection()
        if sel:
            self.delete_paper(int(sel[0]))
        return "break"

    # ---- sharing: export / import ----
    def export_papers(self, ids=None, fmt="share"):
        if self._view != "library" and ids is None:
            return
        ids = ids if ids is not None else self.selected_ids()
        col = self.col_filter if self._view == "library" else None
        if not ids and col is None:
            messagebox.showinfo("Export papers", "Select the papers to export first: ⌘-click "
                                "or ⇧-click several, ⌘A for all of them.",
                                parent=self.winfo_toplevel())
            return
        ExportDialog(self, ids, col, fmt)

    def copy_bibtex(self, ids):
        papers = [p for p in (self.lib.get_paper(i) for i in ids) if p]
        self.clipboard_clear()
        self.clipboard_append(bibtex.bibtex(papers))
        self.status_var.set(f"Copied BibTeX for {len(papers)} paper{'s' * (len(papers) != 1)}")

    def find_duplicates(self):
        DuplicatesDialog(self)

    # ---- collections ----
    def _collection_items(self, m, ids):
        m.add_command(label="Add to Collection…", command=lambda: CollectionPicker(self, ids))
        if self.col_filter is not None and self._view == "library":
            name = self.lib.collection_name(self.col_filter) or "collection"
            m.add_command(label=f"Remove from “{name[:40]}”",
                          command=lambda c=self.col_filter: self.remove_from_collection(c, ids))

    def collect_selected(self):
        ids = self.selected_ids() if self._view == "library" else []
        if not ids:
            messagebox.showinfo("Add to Collection", "Select papers first (⌘-click or ⇧-click "
                                "for several), then right-click → Add to Collection…  (⌘K).",
                                parent=self.winfo_toplevel())
            return
        CollectionPicker(self, ids)

    def new_collection(self, ids=None):
        NewCollectionDialog(self, ids)

    def _collection_made(self, cid, ids):
        if ids:
            self.add_to_collection(cid, ids)
        else:
            self.refresh_sidebar()
            self.side.select(f"col::{cid}", notify=True)

    def add_to_collection(self, cid, ids):
        self.lib.add_to_collection(cid, ids)
        self.refresh_sidebar()
        self._update_dots()
        self.status_var.set(f"Added {len(ids)} paper{'s' * (len(ids) != 1)} to "
                            f"“{self.lib.collection_name(cid)}”")

    def remove_from_collection(self, cid, ids):
        self.lib.remove_from_collection(cid, ids)
        self.refresh_sidebar()
        self.reload_list()
        self.status_var.set(f"Removed {len(ids)} from “{self.lib.collection_name(cid)}”")

    def _collection_button(self):
        if self.col_filter is None:
            return
        b = self._col_btn
        e = type("E", (), {"x_root": b.winfo_rootx(), "y_root": b.winfo_rooty() + b.winfo_height()})
        self._sidebar_menu(f"col::{self.col_filter}", e)

    def _sidebar_menu(self, iid, e):
        if not iid.startswith("col::"):
            return
        cid = int(iid[5:])
        m = tk.Menu(self, tearoff=0)
        m.add_command(label="Export Collection…",
                      command=lambda: (self.side.select(iid, notify=True),
                                       self.export_papers([])))
        m.add_command(label="Copy BibTeX",
                      command=lambda: self.copy_bibtex(
                          [p["id"] for p in self.lib.list_papers(collection=cid)]))
        m.add_separator()
        m.add_command(label="Color…", command=lambda: ColorPicker(self, cid))
        m.add_command(label="Rename…", command=lambda: self._rename_collection(cid))
        m.add_command(label="Delete Collection…", command=lambda: self._delete_collection(cid))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _rename_collection(self, cid):
        old = self.lib.collection_name(cid)
        name = simpledialog.askstring("Rename Collection", "New name:", initialvalue=old,
                                      parent=self.winfo_toplevel())
        if not name or name.strip() == old:
            return
        if not self.lib.rename_collection(cid, name):
            messagebox.showinfo("Rename Collection", f"There is already a collection “{name}”.",
                                parent=self.winfo_toplevel())
            return
        self.refresh_sidebar()
        if self.col_filter == cid:
            self.view_title.set(self.lib.collection_name(cid))

    def _delete_collection(self, cid):
        name = self.lib.collection_name(cid)
        if not messagebox.askyesno(
                "Delete Collection", f"Delete the collection “{name}”?\n\nOnly the list goes; "
                "the papers stay in your library.", parent=self.winfo_toplevel()):
            return
        self.lib.delete_collection(cid)
        if self.col_filter == cid:
            self.side.select("all", notify=True)
        self.refresh_sidebar()
        self._update_dots()

    def import_papers(self, path=None):
        from tkinter import filedialog
        if not path:
            path = filedialog.askopenfilename(
                title="Import papers", parent=self.winfo_toplevel(),
                filetypes=[("PaperLibrary export", "*" + share.EXT), ("All files", "*")])
        if path:
            ImportDialog(self, path)

    def reveal_current(self):
        if not self.current_id:
            return
        p = self.lib.get_paper(self.current_id)
        if p:
            folder = os.path.dirname(p["abspath"])
            open_path(folder if os.path.exists(folder) else self.lib.root)

    # ------------------------------------------------------------------
    def update_status(self):
        s = self.lib.stats()
        shown = len(self.papers)
        self.count_var.set(
            f"{shown} papers" + (f" of {s['papers']}" if shown != s["papers"] else "")
            + f"  ·  {s['authors']} authors"
            + (f"  ·  {s['missing']} missing" if s["missing"] else "")
            + (f"  ·  ☁ {self._cloud_count} in iCloud only"
               if getattr(self, "_cloud_count", 0) else ""))

    # ---- papers folder + sorting loose PDFs ----
    def change_folder(self):
        from tkinter import filedialog
        if getattr(self, "_scanning", False) or getattr(self, "_enriching", False):
            messagebox.showinfo("Busy", "Wait until the current scan or update has finished.")
            return
        old = self.lib.root
        new = filedialog.askdirectory(title="Choose your papers folder", initialdir=old,
                                      mustexist=True)
        if not new:
            return
        new = os.path.abspath(new)
        problem = folder_problem(new, old)
        if problem:
            messagebox.showwarning("Cannot use this folder", problem)
            return
        sort = ask_sort(new)
        if sort is None:
            return
        try:
            if self._view in ("reader", "add"):
                self.open_home()                     # saves the reading position, drops downloads
            config.set_library_root(new)
            settings = self.lib
            app = open_library(self.winfo_toplevel(), new, settings_from=settings)
        except Exception as e:
            config.set_library_root(old)
            messagebox.showerror("Could not open the folder", str(e))
            return
        self._link_again = True                      # stops this library's link search
        self.destroy()
        settings.close()
        app.after(300, lambda: app.first_look(sort))

    def first_look(self, sort):
        """Index a folder that was just chosen, then sort its loose PDFs if asked to."""
        def scanned(res):
            self.open_home()
            if sort:
                self.sort_loose(ask=False)
            else:
                self.status_var.set(f"{res['total']} papers in {self.lib.root}")
        self.rescan(on_done=scanned)

    def sort_loose(self, ask=True):
        if self._sort_view is not None:              # a plan is open: go back to it
            self._show_view("sort")
            return
        paths = organize.loose_pdfs(self.lib.root)
        if not paths:
            messagebox.showinfo("Nothing to sort", "Every PDF is already in a category folder.\n\n"
                                f"PDFs placed directly in\n{self.lib.root}\ncan be sorted here.")
            return
        if claude_suggest.backend() is None:
            messagebox.showinfo("Claude is needed", NEEDS_CLAUDE)
            return
        if ask and not messagebox.askokcancel("Sort loose PDFs?", SORT_TEXT.format(n=len(paths))):
            return
        if self._add_view is not None:
            self.close_add_view(go_back=False)
        self._sort_view = SortView(self._mid, self, paths)
        self._show_view("sort")

    def close_sort_view(self):
        if self._sort_view is not None:
            self._sort_view.destroy()
            self._sort_view = None
        self.open_home()

    def sorted_done(self, moved, problems):
        self.close_sort_view()

        def scanned(_res):
            self.side.select("all", notify=True)
            self.refresh_sidebar()
            text = (f"{moved} files moved into category folders.\n\n"
                    "Settings → Undo Last Sort puts them back. “⬇ Update citations” fills in "
                    "verified titles, authors and citation counts.")
            if problems:
                text += "\n\nNot moved:\n" + "\n".join(problems[:10])
            messagebox.showinfo("Sorted", text)
        self.rescan(on_done=scanned)

    def undo_sort(self):
        log = organize.last_sort(self.lib)
        if not log or not log["moves"]:
            messagebox.showinfo("Nothing to undo", "No sort to undo in this papers folder.")
            return
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(log["at"]))
        if not messagebox.askokcancel(
                "Undo the last sort?", f"Moves the {len(log['moves'])} files sorted on {when} back "
                f"to\n{self.lib.root}\n\nThey then no longer appear in the library until they are "
                "in a category folder again (their notes are kept if they return to the same one)."):
            return
        back, problems = organize.undo(self.lib)
        self.rescan(on_done=lambda _res: messagebox.showinfo(
            "Undone", f"{back} files moved back."
            + ("\n\nNot moved:\n" + "\n".join(problems[:10]) if problems else "")))

    def rescan(self, on_done=None):
        """Scan in a worker thread; marshal progress to Tk through a queue. on_done(result)
        replaces the summary dialog."""
        if getattr(self, "_scanning", False):
            return
        self._scanning = True

        win = tk.Toplevel(self)
        win.title("Rescanning…")
        win.geometry("420x110")
        ttk.Label(win, text="Scanning library for PDFs…").pack(pady=(14, 6))
        pb = ttk.Progressbar(win, length=380, mode="determinate")
        pb.pack(pady=4)
        lbl = ttk.Label(win, text="", style="Detail.TLabel")
        lbl.pack()
        win.transient(self.winfo_toplevel())
        win.grab_set()

        import queue
        q = queue.Queue()

        def worker():
            try:
                worklib = db.Library(self.lib.db_path, self.lib.root)
                res = scanner.scan(
                    worklib,
                    progress=lambda d, t, l: q.put(("progress", d, t, l)))
                worklib.close()
                q.put(("done", res))
            except Exception as e:  # surface scan failures to the UI
                q.put(("error", str(e)))

        def poll():
            try:
                while True:
                    msg = q.get_nowait()
                    if msg[0] == "progress":
                        _, done, total, label = msg
                        pb["maximum"] = max(total, 1)
                        pb["value"] = done
                        lbl.config(text=f"{done}/{total}  {label[:46]}")
                    elif msg[0] == "done":
                        self._finish_scan(win, msg[1], None, on_done)
                        return
                    elif msg[0] == "error":
                        self._finish_scan(win, None, msg[1])
                        return
            except queue.Empty:
                pass
            self.after(120, poll)

        threading.Thread(target=worker, daemon=True).start()
        self.after(120, poll)

    def _finish_scan(self, win, res, error, on_done=None):
        self._scanning = False
        try:
            win.grab_release()
            win.destroy()
        except tk.TclError:
            pass
        if error:
            messagebox.showerror("Scan failed", error)
            return
        self.refresh_sidebar()
        self.reload_list(select_id=self.current_id)
        self.fill_links()
        self.update_status()
        if on_done:
            on_done(res)
            return
        messagebox.showinfo(
            "Scan complete",
            f"Total {res['total']} PDFs\nAdded {res['added']} · "
            f"Updated {res['updated']} · Skipped {res['skipped']} · "
            f"Missing {res['missing']}")

    # ------------------------------------------------------------------
    # citations (online)
    def fetch_one_citation(self):
        """Fetch the citation count for the selected paper (network off-thread)."""
        if not self.current_id:
            return
        p = self.lib.get_paper(self.current_id)
        if not p:
            return
        pid = self.current_id
        title = _title_queries(p)
        self.cite_var.set("Citations: fetching…")

        def worker():
            try:
                res = enrich.lookup(title, p["year"], p["doi"], provider="openalex",
                                    accept=_pdf_check(p["abspath"]))
                self.after(0, lambda: self._apply_one_citation(pid, res, None))
            except enrich.NetworkError as e:
                msg = str(e)
                self.after(0, lambda: self._apply_one_citation(pid, None, msg))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_one_citation(self, pid, res, error):
        if error:
            self.cite_var.set("Citations: — (no internet)")
            messagebox.showwarning("Offline", f"Could not reach the web:\n{error}")
            return
        if not res:
            self.cite_var.set("Citations: — (no match found)")
            return
        self.lib.set_citations(pid, res["citations"], res["src"], time.time())
        self.lib.backfill(pid, year=res.get("year"), doi=res.get("doi"),
                          venue=res.get("venue"), ext_id=res.get("ext_id"))
        self.lib.apply_online(pid, res.get("title"), res.get("authors"), src=res["src"])
        self.lib.prune_orphan_authors()
        self.lib.conn.commit()
        self.refresh_sidebar()
        if pid == self.current_id:
            self.load_detail(pid)
        self.reload_list(select_id=self.current_id)

    def update_citations_all(self):
        """Batch-fetch citation counts for the whole library in a worker thread."""
        if getattr(self, "_scanning", False) or getattr(self, "_enriching", False):
            return
        refetch_all = messagebox.askyesno(
            "Update citations",
            "Fetch citation counts from the web (needs internet).\n\n"
            "Yes — re-fetch ALL papers (refresh existing counts)\n"
            "No  — only papers without a count yet")
        allp = self.lib.list_papers()
        targets = allp if refetch_all else [p for p in allp if p["citations"] is None]
        targets = [(p["id"], _title_queries(p), p["year"], p["doi"],
                    os.path.join(self.lib.root, p["relpath"])) for p in targets]
        if not targets:
            messagebox.showinfo("Up to date", "Every paper already has a citation count.")
            return

        self._enriching = True
        cancel = threading.Event()
        win = tk.Toplevel(self)
        win.title("Updating citations…")
        win.geometry("440x130")
        ttk.Label(win, text="Fetching citation counts from OpenAlex / Semantic Scholar…"
                  ).pack(pady=(12, 6))
        pb = ttk.Progressbar(win, length=400, mode="determinate")
        pb.pack(pady=4)
        lbl = ttk.Label(win, text="", style="Detail.TLabel"); lbl.pack()
        ttk.Button(win, text="Stop", command=cancel.set).pack(pady=4)
        win.transient(self.winfo_toplevel()); win.grab_set()
        win.protocol("WM_DELETE_WINDOW", cancel.set)

        q = queue.Queue()

        def worker():
            try:
                wl = db.Library(self.lib.db_path, self.lib.root)
            except Exception as e:
                q.put(("neterror", str(e))); return
            matched = 0
            for i, (pid, title, year, doi, abspath) in enumerate(targets, 1):
                if cancel.is_set():
                    break
                try:
                    res = enrich.lookup(title, year, doi, provider="openalex",
                                        accept=_pdf_check(abspath))
                except enrich.NetworkError as e:
                    wl.close()
                    q.put(("neterror", str(e)))
                    return
                if res:
                    wl.set_citations(pid, res["citations"], res["src"], time.time())
                    wl.backfill(pid, year=res.get("year"), doi=res.get("doi"),
                                venue=res.get("venue"), ext_id=res.get("ext_id"))
                    wl.apply_online(pid, res.get("title"), res.get("authors"),
                                    src=res["src"])
                    wl.conn.commit()
                    matched += 1
                q.put(("progress", i, len(targets), title[0], matched))
            wl.prune_orphan_authors()
            wl.conn.commit()
            wl.close()
            q.put(("done", matched, cancel.is_set()))

        def poll():
            try:
                while True:
                    msg = q.get_nowait()
                    if msg[0] == "progress":
                        _, done, total, title, matched = msg
                        pb["maximum"] = max(total, 1)
                        pb["value"] = done
                        lbl.config(text=f"{done}/{total}  ✓{matched}  {title[:40]}")
                    elif msg[0] == "done":
                        self._finish_enrich(win, matched=msg[1], stopped=msg[2],
                                            error=None, total=len(targets))
                        return
                    elif msg[0] == "neterror":
                        self._finish_enrich(win, matched=0, stopped=False,
                                            error=msg[1], total=len(targets))
                        return
            except queue.Empty:
                pass
            self.after(150, poll)

        threading.Thread(target=worker, daemon=True).start()
        self.after(150, poll)

    def _finish_enrich(self, win, matched, stopped, error, total):
        self._enriching = False
        try:
            win.grab_release(); win.destroy()
        except tk.TclError:
            pass
        self.refresh_sidebar()
        self.reload_list(select_id=self.current_id)
        if self.current_id:
            self.load_detail(self.current_id)
        if error:
            messagebox.showwarning(
                "Stopped — no internet",
                f"Could not reach the citation services:\n{error}\n\n"
                f"Matched {matched} before stopping.")
        elif stopped:
            messagebox.showinfo("Stopped", f"Stopped. Matched {matched} papers.")
        else:
            messagebox.showinfo(
                "Citations updated",
                f"Matched {matched} of {total} papers.\n"
                f"{total - matched} had no confident match.")

    # ------------------------------------------------------------------
    # references
    def open_references(self):
        if getattr(self, "_refs_win", None) and self._refs_win.winfo_exists():
            self._refs_win.lift()
            return
        self._refs_win = ReferencesWindow(self)

    # ---- download indicator, top right over whichever view is shown ----
    def _build_activity(self):
        P = self.P
        f = tk.Frame(self._mid, bg=P["panel"], highlightthickness=1,
                     highlightbackground=P["sep"], padx=12, pady=8)
        top = tk.Frame(f, bg=P["panel"]); top.pack(fill="x")
        tk.Label(top, text="⬇", bg=P["panel"], fg=P["accent"],
                 font=theme.F["bold"]).pack(side="left", padx=(0, 6))
        self._act_title = tk.Label(top, text="", bg=P["panel"], fg=P["text"],
                                   font=theme.F["bold"], anchor="w")
        self._act_title.pack(side="left", fill="x", expand=True)
        self._act_bar = ttk.Progressbar(f, length=260, mode="determinate", maximum=100)
        self._act_bar.pack(fill="x", pady=(6, 3))
        self._act_info = tk.Label(f, text="", bg=P["panel"], fg=P["muted"],
                                  font=theme.F["small"], anchor="w")
        self._act_info.pack(fill="x")
        self._act = f
        self._act_hide_job = None

    def activity_start(self, title):
        if not hasattr(self, "_act"):
            self._build_activity()
        if self._act_hide_job:
            self.after_cancel(self._act_hide_job)
            self._act_hide_job = None
        t = " ".join((title or "paper").split())
        self._act_title.configure(text=t if len(t) <= 46 else t[:45] + "…")
        self._act_bar.stop()
        self._act_bar.configure(mode="determinate", value=0)
        self._act_info.configure(text="Starting download…")
        self._act.place(relx=1.0, x=-18, y=62, anchor="ne")
        self._act.lift()

    def activity_bytes(self, got, total):
        if not hasattr(self, "_act"):
            return
        mb = got / 2**20
        if total:
            pct = min(100, got * 100 / total)
            self._act_bar.configure(mode="determinate", value=pct)
            self._act_info.configure(text=f"{pct:.0f}%  ·  {mb:.1f} / {total / 2**20:.1f} MB")
        else:                                    # size unknown: show bytes only
            if str(self._act_bar.cget("mode")) != "indeterminate":
                self._act_bar.configure(mode="indeterminate")
                self._act_bar.start(12)
            self._act_info.configure(text=f"{mb:.1f} MB downloaded")

    def activity_phase(self, text):
        if hasattr(self, "_act") and self._act.winfo_ismapped():
            self._act_bar.stop()
            self._act_bar.configure(mode="determinate", value=100)
            self._act_info.configure(text=text)

    def activity_done(self, text=None, delay=1800):
        if not hasattr(self, "_act"):
            return
        self._act_bar.stop()
        if text:
            self._act_info.configure(text=text)
        if self._act_hide_job:
            self.after_cancel(self._act_hide_job)
        self._act_hide_job = self.after(delay, self._act.place_forget)

    # ---- views in the middle area: library list / Discover / Add paper ----
    def _show_view(self, name):
        if name != "reader" and self._reader_view is not None:   # leaving the reader
            self._reader_view.destroy()
            self._reader_view = None
        views = {"library": self._libview, "discover": self._discover_view,
                 "add": self._add_view, "reader": self._reader_view,
                 "home": self._home_view, "sort": self._sort_view,
                 "next": self._next_view, "notes": self._notes_view}
        for n, v in views.items():
            if n != name and v is not None and v.winfo_manager():
                v.pack_forget()
        if not views[name].winfo_manager():
            views[name].pack(fill="both", expand=True)
        self._view = name
        self._apply_detail_visibility()     # detail panel only with the library

    def _show_library_view(self):
        if self._view != "library":
            self._show_view("library")

    def discover_dl(self, key, text):
        if key and self._discover_view is not None:
            self._discover_view.set_dl_status(key, text)

    def add_from_url(self, url=None, title=None, key=None, abstract=None):
        """Add a paper from a link, inside the main window (no extra window)."""
        self._open_add(lambda: AddPaperView(self._mid, self, url=url, title_hint=title, key=key,
                                            abstract_hint=abstract))

    def add_from_file(self):
        """Add PDFs from this Mac: drop them in, Claude fills in the rest."""
        self._open_add(lambda: AddFileView(self._mid, self))

    def _open_add(self, make):
        if self._add_view is not None:
            self._add_view.discard()
            self._add_view.destroy()
        else:
            self._add_return = self._view
        self._add_view = make()
        self._show_view("add")
        self.side.select("add")

    def close_add_view(self, go_back=True):
        if self._add_view is None:
            return
        self._add_view.discard()
        self._add_view.destroy()
        self._add_view = None
        if not go_back:
            return
        if self._add_return == "discover":
            self.open_discover()
        elif self._add_return == "next" and self._next_view is not None:
            self._next_view.refresh()
            self._show_view("next")
        else:
            self.side.select(self._last_lib_side)
            self._show_view("library")

    def open_discover(self):
        """Show Discover in the main window's middle area (no extra window)."""
        if self._add_view is not None:
            self.close_add_view(go_back=False)
        self.side.select("discover")
        if self._discover_view is None:
            self._discover_view = DiscoverView(self._mid, self)
        elif self._view != "discover":
            self._discover_view.reload()       # downloaded marks may have changed
        self._show_view("discover")

    def _toggle_claude(self):
        on = self._claude_on.get()
        claude_suggest.set_enabled(on)
        via = claude_suggest.backend()
        if on and via is None:
            self.status_var.set("Claude suggestions on, but Claude Code was not found and no "
                                "API key is set.")
        else:
            self.status_var.set("Claude category suggestions " + (
                f"on (via {'Claude Code' if via == 'code' else 'API key'})." if on else "off."))

    def set_claude_key(self):
        key = simpledialog.askstring(
            "Claude API key",
            "Used to suggest categories and lab tags when you add a paper.\n"
            "Sent to Anthropic per paper: its title, authors, abstract and first-page text,\n"
            "your category names and descriptions, lab tags and some titles you have.\n\n"
            "Get a key at platform.claude.com (Settings → API keys). The key is stored\n"
            "on this Mac in ~/Library/Application Support/PaperLibrary/config.json.\n"
            "Leave empty to remove.",
            initialvalue=claude_suggest.api_key(), parent=self, show="•")
        if key is None:
            return
        claude_suggest.set_api_key(key)
        self._claude_on.set(claude_suggest.enabled())
        self.status_var.set("Claude key saved — category suggestions on."
                            if key.strip() else "Claude key removed.")

    def set_openalex_key(self):
        cfg = config.load_config()
        key = simpledialog.askstring(
            "OpenAlex API key",
            "Optional. Without a key, OpenAlex requests share a small free daily\n"
            "budget per network (you may see 'daily limit reached').\n"
            "Get a free personal key at openalex.org/settings/api and paste it here.\n"
            "Leave empty to remove.",
            initialvalue=cfg.get("openalex_api_key", ""), parent=self)
        if key is None:
            return
        cfg["openalex_api_key"] = key.strip()
        if not cfg["openalex_api_key"]:
            cfg.pop("openalex_api_key")
        config.save_config(cfg)
        self.status_var.set("OpenAlex key saved." if key.strip() else "OpenAlex key removed.")

    def goto_paper(self, pid):
        """Bring a paper into view in the main window (used from other windows)."""
        self._set_filter()
        self.search_var.set("")
        # de-select sidebar filters visually
        if self._add_view is not None:
            self.close_add_view(go_back=False)
        self.side.select("all")
        self._last_lib_side = "all"
        self._show_library_view()
        self.reload_list(select_id=pid)
        self.load_detail(pid)
        self._apply_detail_visibility()
        self.winfo_toplevel().lift()


def categories_text(names):
    """'Locomotion · RL': the main category first."""
    return "  ·  ".join(n.replace("_", " ") for n in names)


class AlsoPicker(ttk.Frame):
    """Boxes for the further categories of a paper."""

    def __init__(self, parent, names, width=22):
        super().__init__(parent)
        self.vars = [tk.StringVar() for _ in range(MAX_ALSO)]
        self.boxes = [ttk.Combobox(self, textvariable=v, values=[""] + names, width=width)
                      for v in self.vars]
        for b in self.boxes:
            b.pack(side="left", padx=(0, 8))

    def set_names(self, names):
        for b in self.boxes:
            b.config(values=[""] + names)

    def set(self, names):
        for v, n in zip(self.vars, list(names) + [""] * MAX_ALSO):
            v.set(n)

    def get(self):
        return [v.get().strip() for v in self.vars if v.get().strip()]


class AddPaperView(ttk.Frame):
    """Paste a PDF link -> download, identify, suggest a folder -> confirm."""

    MODE = "url"
    SUBTITLE = ("Paste a link — the PDF is downloaded, identified and filed into a category "
                "you confirm.")

    def __init__(self, parent, app, url=None, title_hint=None, key=None, abstract_hint=None):
        super().__init__(parent)
        self.app = app
        self.pending = None
        self._prefill = url
        self._title_hint = title_hint
        self._key = key                    # Discover row (arXiv id) being added
        self._abstract_hint = abstract_hint
        self._last_saved = None            # id of the paper saved last in this view

        head = ttk.Frame(self, padding=(24, 18, 18, 14)); head.pack(fill="x")
        ttk.Label(head, text="Add Paper", style="H1.TLabel").pack(anchor="w")
        ttk.Label(head, text=self.SUBTITLE, style="Sub.TLabel").pack(anchor="w")
        modes = ttk.Frame(head); modes.pack(anchor="w", pady=(12, 0))
        for mode, text, cmd in (("url", "From URL", app.add_from_url),
                                ("file", "From File", app.add_from_file)):
            on = mode == self.MODE
            RoundButton(modes, text, command=None if on else cmd,
                        kind="accent" if on else "plain").pack(side="left", padx=(0, 6))

        frm = ttk.Frame(self, padding=(24, 0, 24, 12))
        frm.pack(fill="both", expand=True)
        self._build_source(frm)

        self.status = tk.StringVar(value="")
        ttk.Label(frm, textvariable=self.status, style="Sub.TLabel",
                  wraplength=640).grid(row=2, column=0, columnspan=3, sticky="w")

        # review fields (filled after fetch)
        self.title_var = tk.StringVar()
        self.cat_var = tk.StringVar()
        self.file_var = tk.StringVar()
        ttk.Label(frm, text="Title").grid(row=3, column=0, sticky="w", pady=(10, 0))
        ttk.Entry(frm, textvariable=self.title_var, width=70).grid(
            row=3, column=1, columnspan=2, sticky="we", pady=(10, 0))
        ttk.Label(frm, text="Authors").grid(row=4, column=0, sticky="nw", pady=(6, 0))
        self.auth_lbl = ttk.Label(frm, text="", style="Detail.TLabel", wraplength=500)
        self.auth_lbl.grid(row=4, column=1, columnspan=2, sticky="w", pady=(6, 0))

        ttk.Label(frm, text="Category").grid(row=5, column=0, sticky="w", pady=(10, 0))
        cats = app.lib.category_names()
        self.cat_box = ttk.Combobox(frm, textvariable=self.cat_var, values=cats, width=30)
        self.cat_box.grid(row=5, column=1, sticky="w", pady=(10, 0))
        ttk.Label(frm, text="(pick, or type a new folder name)", style="Detail.TLabel"
                  ).grid(row=5, column=2, sticky="w", pady=(10, 0))
        self.sugg_frame = ttk.Frame(frm)
        self.sugg_frame.grid(row=6, column=1, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Label(frm, text="Also in").grid(row=7, column=0, sticky="w", pady=(10, 0))
        self.also = AlsoPicker(frm, cats)
        self.also.grid(row=7, column=1, columnspan=2, sticky="w", pady=(10, 0))

        self.tags_var = tk.StringVar()
        ttk.Label(frm, text="Tags").grid(row=8, column=0, sticky="w", pady=(10, 0))
        ttk.Entry(frm, textvariable=self.tags_var, width=70).grid(
            row=8, column=1, columnspan=2, sticky="we", pady=(10, 0))

        ttk.Label(frm, text="File name").grid(row=9, column=0, sticky="w", pady=(10, 0))
        ttk.Entry(frm, textvariable=self.file_var, width=70).grid(
            row=9, column=1, columnspan=2, sticky="we", pady=(10, 0))

        btns = ttk.Frame(frm)
        btns.grid(row=10, column=0, columnspan=3, sticky="w", pady=(18, 0))
        self.save_btn = ttk.Button(btns, text="Save to library", command=self._save,
                                   state="disabled", style="Accent.TButton")
        self.save_btn.pack(side="left")
        self.close_btn = ttk.Button(btns, text="Cancel", command=self._cancel)
        self.close_btn.pack(side="left", padx=(8, 0))
        self.show_btn = ttk.Button(btns, text="Show in library",      # after the first save
                                   command=lambda: self.app.goto_paper(self._last_saved))
        self._btns = btns
        frm.columnconfigure(1, weight=1)

    def _build_source(self, frm):
        """Rows 0-1: where the paper comes from."""
        ttk.Label(frm, text="PDF LINK  (direct .pdf, arXiv abs/pdf, OpenReview forum)",
                  style="Section.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        self.url_var = tk.StringVar(value=self._prefill or self._clipboard_url())
        self.url_ent = url_ent = ttk.Entry(frm, textvariable=self.url_var, width=70)
        url_ent.grid(row=1, column=0, columnspan=2, sticky="we", pady=(2, 8))
        url_ent.bind("<Return>", lambda e: self._fetch())
        self.fetch_btn = ttk.Button(frm, text="Fetch", command=self._fetch)
        self.fetch_btn.grid(row=1, column=2, padx=(6, 0), pady=(2, 8))

        url_ent.focus_set()
        if self.url_var.get():
            url_ent.select_range(0, "end")
        if self._prefill:
            self.after(50, self._fetch)

    def _clipboard_url(self):
        try:
            text = self.clipboard_get().strip()
        except tk.TclError:
            return ""
        return text if re.match(r"^https?://\S+$", text) else ""

    def _fetch(self):
        url = self.url_var.get().strip()
        if not url or self.fetch_btn.instate(["disabled"]):    # Return while still fetching
            return
        if self.pending:                      # re-fetch: drop the old download
            importer.discard(self.pending)
            self.pending = None
        self.fetch_btn.config(state="disabled")
        self.save_btn.config(state="disabled")
        q = queue.Queue()
        app = self.app
        hint = self._title_hint or importer._url_filename(importer.normalize_url(url))
        app.activity_start(hint)
        self._claude_job = None
        if claude_suggest.enabled() and self._title_hint and self._abstract_hint:
            # Discover already knows title + abstract: ask Claude while downloading
            self._claude_job = self._start_claude(self._title_hint, self._abstract_hint)

        def worker():
            try:
                wl = db.Library(app.lib.db_path, app.lib.root)
                try:
                    last = [0.0]

                    def on_bytes(got, total):
                        now = time.time()
                        if now - last[0] > 0.1 or (total and got >= total):
                            last[0] = now
                            q.put(("bytes", (got, total)))
                    p = importer.fetch(url, wl, progress=lambda m: q.put(("msg", m)),
                                       bytes_progress=on_bytes,
                                       abstract_hint=self._abstract_hint)
                    p.claude = p.claude_error = None
                finally:
                    wl.close()
                q.put(("ok", p))
            except importer.ImportError_ as e:
                q.put(("err", str(e)))
            except Exception as e:            # unexpected: still tell the user
                q.put(("err", f"{type(e).__name__}: {e}"))

        def poll():
            key = self._key
            if not self.winfo_exists():          # cancelled: indicator goes away
                app.activity_done(delay=0)
                app.discover_dl(key, None)
                return
            try:
                while True:
                    kind, val = q.get_nowait()
                    if kind == "bytes":
                        app.activity_bytes(*val)
                        got, total = val
                        app.discover_dl(key, f"⬇ {got * 100 // total}%" if total
                                        else f"⬇ {got / 2**20:.1f} MB")
                    elif kind == "msg":
                        self.status.set(val)
                        if not val.startswith("Downloading"):
                            app.activity_phase(val)
                            app.discover_dl(key, "⬇ Reading…")
                    elif kind == "ok":
                        app.activity_done("✓ Downloaded — confirm the category to file it")
                        app.discover_dl(key, "⬇ Confirm")
                        self._show(val)
                        return
                    else:
                        app.activity_done("⚠ " + val, delay=4000)
                        app.discover_dl(key, "⚠ Failed")
                        self.status.set("⚠ " + val)
                        self.fetch_btn.config(state="normal")
                        return
            except queue.Empty:
                pass
            app.after(120, poll)

        threading.Thread(target=worker, daemon=True).start()
        app.after(120, poll)

    VERIFIED = importer.VERIFIED

    def _start_claude(self, title, abstract, page_text=None):
        """Ask Claude in a background thread."""
        job = {"done": threading.Event(), "result": None, "error": None}
        app = self.app

        def run():
            wl = db.Library(app.lib.db_path, app.lib.root)
            try:
                job["result"] = claude_suggest.suggest(wl, title, abstract, page_text)
            except claude_suggest.ClaudeUnavailable as e:
                job["error"] = str(e)
            except Exception as e:                # never block adding the paper
                job["error"] = f"{type(e).__name__}: {e}"
            finally:
                wl.close()
                job["done"].set()
        threading.Thread(target=run, daemon=True).start()
        return job

    def _typed_tags(self):
        return [t.strip() for t in self.tags_var.get().split(",") if t.strip()]

    def _find_labs(self, p):
        """Fill in where the paper comes from, unless the user typed tags meanwhile."""
        known = [t for t, _ in self.app.lib.all_tags()]
        box = queue.Queue()

        def run():
            try:
                box.put(labs.suggest(known, p.title, p.authors, p.first_page))
            except Exception:                     # tags are a bonus: never block adding the paper
                box.put([])

        def wait():
            if not self.winfo_exists() or self.pending is not p:
                return
            if box.empty():
                self.after(150, wait)
            elif not self._typed_tags():
                self.tags_var.set(", ".join(box.get()))
        threading.Thread(target=run, daemon=True).start()
        self.after(150, wait)

    def _await_claude(self, p, job):
        if not self.winfo_exists() or self.pending is not p:
            return
        if not job["done"].is_set():
            self.after(150, lambda: self._await_claude(p, job))
            return
        p.claude_waiting = False
        p.claude, p.claude_error = job["result"], job["error"]
        cl = p.claude
        meta = (cl or {}).get("metadata")
        if meta and p.meta_source not in self.VERIFIED:
            # online lookup found nothing: use what Claude read off the PDF
            if self.title_var.get() == (p.title or ""):
                self.title_var.set(meta["title"])
            if self.file_var.get() == p.filename:
                p.filename = importer.make_filename(meta["title"], p.filename)
                self.file_var.set(p.filename)
            p.title = meta["title"]
            p.authors = meta["authors"] or p.authors
            p.year = meta["year"] or p.year
            p.venue = meta["venue"] or p.venue
            p.doi = meta["doi"] or p.doi
            p.meta_source = "Claude (from the PDF)"
            self._show_meta(p)
        # take Claude's pick unless the user already chose something themselves
        if cl and cl.get("category") and self.cat_var.get() == (p.auto_category or ""):
            p.category = cl["category"]
            p.confident = True
            self.cat_var.set(p.category)
            p.auto_category = p.category
            if not self.also.get():
                self.also.set(cl.get("also") or [])
        self._render_suggestions(p)

    def _show_meta(self, p):
        """Authors, then year · venue · DOI on a second line."""
        a = p.authors or []
        more = [str(x) for x in (p.year, p.venue, p.doi and f"doi:{p.doi}") if x]
        self.auth_lbl.config(text=(", ".join(a[:8]) + (f" … (+{len(a) - 8})" if len(a) > 8 else "")
                                   or "—") + ("\n" + "  ·  ".join(more) if more else ""))

    def _show(self, p):
        if not self.winfo_exists():
            importer.discard(p)
            return
        self.pending = p
        if self.MODE == "url":
            self.fetch_btn.config(state="normal")
        self.title_var.set(p.title or "")
        self._show_meta(p)
        self.file_var.set(p.filename)
        p.claude_waiting = False
        if self.MODE == "url" and getattr(p, "claude", None) is None \
                and not getattr(p, "claude_error", None) and claude_suggest.enabled():
            # one call: category + (when the online lookup failed) metadata
            need_meta = p.meta_source not in self.VERIFIED and p.first_text
            job = getattr(self, "_claude_job", None)
            if job is None or need_meta:
                job = self._start_claude(p.title, p.abstract,
                                         p.first_text if need_meta else None)
            self._claude_job = None
            p.claude_waiting = True
            self.after(150, lambda: self._await_claude(p, job))
        cl = getattr(p, "claude", None)
        if cl and cl.get("category") and not p.reviewed:
            p.category = cl["category"]           # Claude's pick wins
            p.also = cl.get("also") or []
            p.confident = True
        p.auto_category = p.category
        self.cat_var.set(p.category)
        self.also.set(p.also)
        self.tags_var.set(", ".join(p.tags))
        if self.MODE == "url" and claude_suggest.enabled():
            self._find_labs(p)
        self._render_suggestions(p)
        self.save_btn.config(state="normal")

    def _render_suggestions(self, p):
        cl = getattr(p, "claude", None)
        for w in self.sugg_frame.winfo_children():
            w.destroy()
        if getattr(p, "claude_waiting", False):
            ttk.Button(self.sugg_frame, text="✦ Claude: thinking…", state="disabled"
                       ).pack(side="left", padx=(0, 8))
        elif cl and cl.get("category"):
            chips = []                             # recommended one first
            if cl.get("existing"):
                chips.append((cl["existing"], ""))
            if cl.get("new_name"):
                chips.append((cl["new_name"], "  (new)"))
            chips.sort(key=lambda c: c[0] != cl["category"])
            for name, tag in chips:
                ttk.Button(self.sugg_frame, text=f"✦ Claude: {name.replace('_', ' ')}{tag}",
                           style="Accent.TButton" if name == cl["category"] else "TButton",
                           command=lambda c=name: self.cat_var.set(c)
                           ).pack(side="left", padx=(0, 8))
        if p.suggestions:
            ttk.Label(self.sugg_frame, text="Suggested:" if p.confident else "Maybe:",
                      style="Sub.TLabel").pack(side="left")
            for cat, score in p.suggestions[:3]:
                ttk.Button(self.sugg_frame, text=f"{cat.replace('_', ' ')}  {score:.0%}",
                           command=lambda c=cat: self.cat_var.set(c)).pack(side="left", padx=2)
        ttk.Button(self.sugg_frame, text="＋ New category…",
                   command=self._new_category).pack(side="left", padx=(8, 2))
        if p.meta_source in self.VERIFIED:
            src = "verified online (" + p.meta_source + ")"
        elif p.meta_source.startswith("Claude"):
            src = "read from the PDF by Claude (no online match, so no citation count yet)"
        elif getattr(p, "claude_waiting", False):
            src = "from the PDF — no online match; Claude is reading the first page…"
        else:
            src = ("from the PDF only — online lookup found no confident match "
                   "(use ↻ Fetch later to retry)")
        msg = f"Metadata {src}."
        if cl and cl.get("category"):
            if cl.get("is_new"):
                pick = f"new category {cl['category']} (folder created on save)"
                if cl.get("existing"):
                    pick += f"; closest existing: {cl['existing']}"
            else:
                pick = cl["category"]
                if cl.get("new_name"):
                    pick += f"; or a new category {cl['new_name']}"
            if cl.get("also"):
                pick += f"; also {categories_text(cl['also'])}"
            msg += (f"\n✦ {cl.get('via', 'Claude')} ({cl.get('confidence', '?')} fit): "
                    f"{pick}. {cl.get('reason', '')}")
        elif getattr(p, "claude_error", None):
            msg += f"\n✦ Claude unavailable: {p.claude_error} Using the built-in suggestion."
        elif getattr(p, "claude_waiting", False):
            msg += "\n✦ Asking Claude for a category… (you can save without waiting)"
        if not p.confident and not getattr(p, "claude_waiting", False):
            msg += ("\n⚠ Not sure which category this belongs to — pick one above "
                    "(or ＋ New category) before saving.")
        if p.duplicate:
            msg += f"\n⚠ Looks like you already have this: {p.duplicate['relpath']}"
        self.status.set(msg)
        # keep the file name in step with title edits until the user edits it
        self._auto_name = p.filename
        if not getattr(self, "_traced", False):
            self.title_var.trace_add("write", lambda *_: self._title_changed())
            self._traced = True

    def _title_changed(self):
        if self.file_var.get() == self._auto_name:
            self._auto_name = importer.make_filename(self.title_var.get(), "paper.pdf")
            self.file_var.set(self._auto_name)

    def _new_category(self):
        self.cat_var.set("")
        self.cat_box.focus_set()
        self.status.set("Type a name for the new category (a new folder is created) "
                        "and press Save to library.")

    def _save(self):
        p = self.pending
        if not p:
            return
        if not self.cat_var.get().strip():
            self.status.set("⚠ Pick a category first — one of the suggestions, an "
                            "existing one from the list, or type a new name.")
            self.cat_box.focus_set()
            return
        p.title = self.title_var.get().strip() or p.title
        p.category = self.cat_var.get().strip()
        p.also = self.also.get()
        p.tags = self._typed_tags()
        p.filename = self.file_var.get().strip() or p.filename
        try:
            pid = importer.commit(p, self.app.lib)
        except importer.ImportError_ as e:
            messagebox.showwarning("Cannot save", str(e), parent=self)
            return
        except OSError as e:
            messagebox.showerror("Cannot save", f"Could not move the file:\n{e}", parent=self)
            return
        self._saved(pid, p)

    def _clear_form(self):
        self.pending = None
        for v in (self.title_var, self.cat_var, self.tags_var, self.file_var):
            v.set("")
        self.also.set([])
        self.auth_lbl.config(text="")
        for w in self.sugg_frame.winfo_children():
            w.destroy()
        self.save_btn.config(state="disabled")

    def _stay_open(self):
        """Something was saved: refresh the app around this view, which stays for the next paper."""
        app = self.app
        app.refresh_sidebar()
        app.reload_list()
        app.update_status()
        app.fill_links()
        names = app.lib.category_names()
        self.cat_box.config(values=names)
        self.also.set_names(names)
        self.close_btn.config(text="Done")
        if not self.show_btn.winfo_manager():
            self.show_btn.pack(side="left", padx=(8, 0))

    def _saved(self, pid, p):
        self.pending = None
        self._last_saved = pid
        to_next = self.app._add_return == "next" and self.app._next_view is not None
        if not self._prefill and not to_next:    # opened by the user: ready for the next link
            self._clear_form()
            self._stay_open()
            self.url_var.set("")
            self.url_ent.focus_set()
            self.status.set(f"✓ Added to {p.category}/: {p.title}\nPaste another link to add "
                            "one more, or press Done.")
            return
        self.app.close_add_view(go_back=to_next)
        self.app.refresh_sidebar()
        if to_next:                              # back to the list of suggestions
            self.app.reload_list()
        else:
            self.app.goto_paper(pid)
        self.app.update_status()
        self.app.status_var.set(f"Added to {p.category}/")
        self.app.fill_links()

    def discard(self):
        self.app.discover_dl(self._key, None)
        if self.pending:
            importer.discard(self.pending)
            self.pending = None

    def _cancel(self):
        self.app.close_add_view()


class AddFileView(AddPaperView):
    """Drop PDFs -> Claude reads, names and sorts each one -> confirm one by one or all at once."""

    MODE = "file"
    SUBTITLE = ("Drop PDFs — Claude fills in the metadata and picks a category. The files are "
                "copied; your originals stay where they are.")
    WORKERS = 2                     # papers identified at the same time
    ZONE_H = 120

    def __init__(self, parent, app):
        self.items = []             # dicts: path, state, msg, pending
        self.current = None         # the item shown in the form
        self._todo = queue.Queue()
        self._events = queue.Queue()
        self._lock = threading.Lock()
        self._closed = False
        self._running = 0
        self._drop = None
        super().__init__(parent, app)
        self.save_all_btn = ttk.Button(self._btns, text="Save all ready", command=self._save_all)
        self.cat_var.trace_add("write", lambda *_: self._cat_changed())
        self.after_idle(self._enable_drop)
        self.after(120, self._poll)

    # ---- drop zone + file list ----
    def _build_source(self, frm):
        P = theme.P
        self.zone = tk.Canvas(frm, height=self.ZONE_H, bg=P["bg"], highlightthickness=0,
                              cursor="hand2")
        self.zone.grid(row=0, column=0, columnspan=3, sticky="we", pady=(0, 8))
        self.zone.bind("<Configure>", lambda e: self._draw_zone())
        self.zone.bind("<ButtonRelease-1>", lambda e: self._browse())

        self.list_frame = ttk.Frame(frm)       # shown with the first file
        self.files = ttk.Treeview(self.list_frame, columns=("state", "title", "category"),
                                  show="headings", selectmode="browse", height=5)
        for c, label, w, stretch in (("state", "STATUS", 150, False), ("title", "PAPER", 360, True),
                                     ("category", "CATEGORY", 150, False)):
            self.files.heading(c, text=label, anchor="w")
            self.files.column(c, width=w, minwidth=60, anchor="w", stretch=stretch)
        sb = ttk.Scrollbar(self.list_frame, orient="vertical", command=self.files.yview)
        self.files.configure(yscrollcommand=sb.set)
        self.files.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.files.bind("<<TreeviewSelect>>", self._on_pick)

    def _draw_zone(self, hover=False):
        P, z = theme.P, self.zone
        z.delete("all")
        w, h = z.winfo_width(), z.winfo_height()
        z.create_rectangle(2, 2, w - 3, h - 3, dash=(6, 4), width=2,
                           outline=P["accent"] if hover else P["faint"],
                           fill=P["hover"] if hover else P["panel"])
        can_drop = self._drop is not None
        z.create_text(w / 2, h / 2 - 12, font=theme.F["bold"], fill=P["text"],
                      text="Release to add" if hover else
                      "Drop PDF files here" if can_drop else "Click to choose PDF files")
        z.create_text(w / 2, h / 2 + 12, font=theme.F["small"], fill=P["muted"],
                      text="or click to choose files — several at once is fine" if can_drop else
                      "Several at once is fine")

    def _enable_drop(self):
        if self.winfo_exists() and filedrop.available(self):
            self._drop = filedrop.FileDrop(self, self.add_files, self._draw_zone)
            self._draw_zone()

    def _browse(self):
        from tkinter import filedialog
        self.add_files(filedialog.askopenfilenames(
            parent=self, title="Choose PDF files", filetypes=[("PDF files", "*.pdf")]))

    def add_files(self, paths):
        have = {i["path"] for i in self.items if i["state"] not in ("error", "saved")}
        for path in paths or ():
            if path in have:
                continue
            have.add(path)
            item = {"path": path, "state": "working", "msg": "Waiting…", "pending": None}
            self.items.append(item)
            self.files.insert("", "end", iid=str(len(self.items) - 1))
            self._row(item)
            self._todo.put(item)
        if not self.items:
            return
        if not self.list_frame.winfo_manager():
            self.list_frame.grid(row=1, column=0, columnspan=3, sticky="we", pady=(0, 8))
            self.zone.config(height=64)      # leave room for the form in a 720 px window
        self.files.config(height=min(5, len(self.items)))
        if self.current is None or self.current["state"] in ("saved", "error"):
            self._pick_next()
        with self._lock:
            start = min(self.WORKERS - self._running, self._todo.qsize())
            self._running += max(0, start)
        for _ in range(start):
            threading.Thread(target=self._work, daemon=True).start()

    # ---- background: one paper after the other ----
    def _work(self):
        app, wl = self.app, None
        try:
            wl = db.Library(app.lib.db_path, app.lib.root)
            while True:
                with self._lock:             # decided together with add_files()
                    if self._closed or self._todo.empty():
                        return
                    item = self._todo.get_nowait()
                try:
                    p = importer.from_file(
                        item["path"], wl, ask_claude=claude_suggest.enabled(),
                        progress=lambda m, i=item: self._events.put((i, "msg", m)))
                except importer.ImportError_ as e:
                    self._events.put((item, "err", str(e)))
                except Exception as e:       # unexpected: still tell the user
                    self._events.put((item, "err", f"{type(e).__name__}: {e}"))
                else:
                    with self._lock:
                        if self._closed:
                            importer.discard(p)
                            return
                        item["pending"] = p
                    self._events.put((item, "ok", p))
        finally:
            if wl is not None:
                wl.close()
            with self._lock:
                self._running -= 1

    def _poll(self):
        if not self.winfo_exists():
            return
        self.after(120, self._poll)
        while True:
            try:
                item, kind, val = self._events.get_nowait()
            except queue.Empty:
                return
            if kind == "ok":
                item["state"] = "ready"
            else:
                item["msg"] = val
                if kind == "err":
                    item["state"] = "error"
            self._row(item)
            if item is self.current:
                self._load(item)
            elif kind == "ok" and (self.current is None or self.current["state"] != "ready"):
                self._pick(item)             # something to review: show it now
            self._update_save_all()

    # ---- list <-> form ----
    def _row(self, item):
        p = item["pending"]
        state = {"working": "… " + item["msg"], "error": "✕ " + item["msg"],
                 "saved": "✓ Saved"}.get(item["state"])
        if state is None:
            state = ("⚠ Already in library" if p.duplicate else
                     "✓ Ready" if p.category else "⚠ Pick a category")
        self.files.item(str(self.items.index(item)), values=(
            state, (p and p.title) or os.path.basename(item["path"]),
            p.category.replace("_", " ") if p else ""))

    def _pick(self, item):
        iid = str(self.items.index(item))
        self.files.selection_set(iid)
        self.files.see(iid)
        self._on_pick()                      # now, not when Tk delivers the event

    def _pick_next(self):
        for state in ("ready", "working", "error"):
            item = next((i for i in self.items if i["state"] == state), None)
            if item:
                self._pick(item)
                return

    def _on_pick(self, _evt=None):
        sel = self.files.selection()
        if not sel or self.items[int(sel[0])] is self.current:
            return
        self._stash()
        self.current = self.items[int(sel[0])]
        self._load(self.current)

    def _cat_changed(self):
        if self.pending:                     # keeps the list and "Save all" count in step
            self.pending.category = self.cat_var.get().strip()
            self._row(self.current)
            self._update_save_all()

    def _stash(self):
        """Keep what the user typed for the paper in the form."""
        p = self.pending
        if p:
            p.title = self.title_var.get().strip() or p.title
            p.category = self.cat_var.get().strip()
            p.also = self.also.get()
            p.tags = self._typed_tags()
            p.filename = self.file_var.get().strip() or p.filename
            p.reviewed = True
            self._row(self.current)
            self._update_save_all()

    def _load(self, item):
        if item["state"] == "ready":
            self._show(item["pending"])
            return
        self._clear_form()
        name = os.path.basename(item["path"])
        self.status.set({"error": "⚠ ", "saved": "✓ Saved: "}.get(item["state"], "")
                        + (name if item["state"] == "saved" else f"{name} — {item['msg']}"))

    # ---- saving ----
    def _ready(self):
        return [i for i in self.items if i["state"] == "ready" and i["pending"].category
                and not i["pending"].duplicate]

    def _update_save_all(self):
        n = len(self._ready())
        self.save_all_btn.config(text=f"Save all ready ({n})")
        if len(self.items) > 1 and not self.save_all_btn.winfo_manager():
            self.save_all_btn.pack(side="left", padx=(8, 0))
        self.save_all_btn.config(state="normal" if n else "disabled")

    def _saved(self, pid, p):
        item = next(i for i in self.items if i["pending"] is p)
        self._mark_saved(item, pid)
        self._after_save(f"Added to {p.category}/")

    def _mark_saved(self, item, pid):
        item["state"], self._last_saved = "saved", pid
        self._row(item)
        item["pending"] = None
        if item is self.current:
            self.pending = None

    def _save_all(self):
        self._stash()
        saved, problems = 0, []
        for item in self._ready():
            p = item["pending"]
            # the same paper may have been dropped twice
            p.duplicate = importer.find_duplicate(self.app.lib, p.title, p.doi)
            if p.duplicate:
                self._row(item)
                continue
            try:
                pid = importer.commit(p, self.app.lib)
            except (importer.ImportError_, OSError) as e:
                problems.append(f"{p.title}: {e}")
                continue
            self._mark_saved(item, pid)
            saved += 1
        if problems:
            messagebox.showwarning("Some papers were not saved", "\n".join(problems), parent=self)
        self._after_save(f"Added {saved} paper{'' if saved == 1 else 's'}")

    def _after_save(self, text):
        if self._last_saved:
            self._stay_open()
        self._update_save_all()
        if all(i["state"] == "saved" for i in self.items):
            self._clear_form()
            self.status.set(f"✓ {text}\nDrop more PDFs to add them, or press Done.")
            return
        if self.pending is None:
            self._pick_next()
        else:
            self._render_suggestions(self.pending)
        left = sum(i["state"] != "saved" for i in self.items)
        self.status.set(f"✓ {text} — {left} left\n" + self.status.get())

    def discard(self):
        with self._lock:
            self._closed = True
            left = [i["pending"] for i in self.items if i["pending"]]
        for p in left:
            importer.discard(p)
        self.pending = None
        if self._drop is not None:
            self._drop.close()
            self._drop = None


class DiscoverView(ttk.Frame):
    """Recent arXiv papers from followed people / groups, minus what you have."""

    PERIODS = [("3 months", 3), ("6 months", 6), ("12 months", 12), ("24 months", 24)]
    SORTS = [("Newest", "newest"), ("Closest to my library", "relevant")]
    SHOWS = ("All papers", "Not downloaded")

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.lib = app.lib
        P = theme.P
        discover.init(self.lib)
        self.rows = []

        # header, same look as the library view
        head = ttk.Frame(self, padding=(24, 18, 18, 8)); head.pack(fill="x")
        btns = ttk.Frame(head); btns.pack(side="right", anchor="n", pady=(6, 0))
        left = ttk.Frame(head); left.pack(side="left", fill="x", expand=True)
        self.heading = tk.StringVar(value="Discover")
        ttk.Label(left, textvariable=self.heading, style="H1.TLabel").pack(anchor="w")
        self.status = tk.StringVar()
        ttk.Label(left, textvariable=self.status, style="Sub.TLabel").pack(anchor="w")

        self.period = tk.StringVar(value=self.lib.get_meta("discover_period", "6 months"))
        ttk.Combobox(btns, textvariable=self.period, state="readonly", width=9,
                     values=[p for p, _ in self.PERIODS]).pack(side="left", padx=3)
        self.show = tk.StringVar(value=self.lib.get_meta("discover_show", "All papers"))
        shb = ttk.Combobox(btns, textvariable=self.show, state="readonly", width=15,
                           values=list(self.SHOWS))
        shb.pack(side="left", padx=3)
        shb.bind("<<ComboboxSelected>>", lambda e: (
            self.lib.set_meta("discover_show", self.show.get()), self.reload()))
        self.sort = tk.StringVar(value="Newest")
        sb = ttk.Combobox(btns, textvariable=self.sort, state="readonly", width=18,
                          values=[s for s, _ in self.SORTS])
        sb.pack(side="left", padx=3)
        sb.bind("<<ComboboxSelected>>", lambda e: self.reload())
        RoundButton(btns, "↻ Refresh", command=self.refresh,
                    tooltip="Fetch recent papers from arXiv").pack(side="left", padx=3)
        # shown only while the Following panel is collapsed
        self._show_follow_btn = RoundButton(btns, "☰ Following", command=self._toggle_follow_pane,
                                            tooltip="Show the Following list")

        pw = ttk.Panedwindow(self, orient="horizontal")
        pw.pack(fill="both", expand=True, padx=(16, 0))
        # left: follows
        left = ttk.Frame(pw, width=250)
        lh = ttk.Frame(left); lh.pack(fill="x", pady=(0, 4))
        ttk.Label(lh, text="FOLLOWING", style="Section.TLabel").pack(side="left")
        RoundButton(lh, "‹", command=self._toggle_follow_pane, height=22, padx=8,
                    font=theme.F["small"], tooltip="Collapse the Following list"
                    ).pack(side="right")
        # add someone: a name, or a Google Scholar profile link (no pop-up)
        addrow = ttk.Frame(left); addrow.pack(side="bottom", fill="x", pady=(6, 8))
        self.follow_var = tk.StringVar()
        fe = ttk.Entry(addrow, textvariable=self.follow_var)
        fe.pack(side="left", fill="x", expand=True)
        fe.bind("<Return>", lambda e: self._add_follow())
        RoundButton(addrow, "+ Add", command=self._add_follow, height=26, padx=10,
                    font=theme.F["small"], tooltip="Follow: a name or a Google Scholar link"
                    ).pack(side="left", padx=(6, 0))
        ttk.Label(left, text="Add: name or Google Scholar profile link\n"
                  "Double-click: follow / pause  ·  ✓ on  ○ paused  🎓 Scholar",
                  style="Sub.TLabel", font=theme.F["small"]).pack(side="bottom", fill="x")
        rb = ttk.Frame(left); rb.pack(side="bottom", fill="x", pady=(4, 2))
        RoundButton(rb, "Remove", command=self._remove_follow, height=24, padx=10,
                    font=theme.F["small"]).pack(side="left")
        RoundButton(rb, "Collapse all", command=lambda: self._expand_all(False), height=24,
                    padx=10, font=theme.F["small"]).pack(side="left", padx=4)
        RoundButton(rb, "Expand all", command=lambda: self._expand_all(True), height=24,
                    padx=10, font=theme.F["small"]).pack(side="left")
        self.ftree = ttk.Treeview(left, show="tree", selectmode="browse")
        self.ftree.pack(fill="both", expand=True)
        self.ftree.bind("<<TreeviewSelect>>", lambda e: self.reload())
        self.ftree.bind("<Double-1>", self._toggle_follow)
        self.ftree.bind("<<TreeviewOpen>>", lambda e: self.after_idle(self._save_open))
        self.ftree.bind("<<TreeviewClose>>", lambda e: self.after_idle(self._save_open))
        self._pw, self._left = pw, left
        pw.add(left, weight=0)
        # right: works
        right = ttk.Frame(pw, padding=(12, 0, 0, 0))
        cols = ("st", "title", "who", "date", "cat")
        # table on top, preview (title + main figure) below; draggable split
        vpw = ttk.Panedwindow(right, orient="vertical"); vpw.pack(fill="both", expand=True)
        tf = ttk.Frame(vpw)
        vpw.add(tf, weight=2)
        self.wtree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="browse")
        theme.zebra(self.wtree)
        for c, (label, w) in {"st": ("", 92), "title": ("TITLE", 360),
                              "who": ("FOLLOWED", 140), "date": ("DATE", 86),
                              "cat": ("ARXIV", 64)}.items():
            mid = c in ("date", "cat")
            self.wtree.heading(c, text=label, anchor="center" if mid else "w")
            self.wtree.column(c, width=w, minwidth=40, anchor="center" if mid else "w",
                              stretch=(c in ("title", "who")))
        self.wtree.tag_configure("owned", foreground=theme.P["muted"])
        self._dl = {}                              # arxiv_id -> "⬇ 42%" while downloading
        vsb = ttk.Scrollbar(tf, orient="vertical", command=self.wtree.yview)
        self.wtree.configure(yscroll=vsb.set)
        self.wtree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.wtree.bind("<<TreeviewSelect>>", self._on_work_soon, add="+")
        self.wtree.bind("<ButtonPress-1>", self._note_press, add="+")
        self.wtree.bind("<ButtonRelease-1>", self._note_release, add="+")
        self.wtree.bind("<Double-1>", self._double)
        # selected paper: title + authors, then its main figure (the abstract is only shown when no
        # figure can be found)
        P = theme.P
        card = ttk.Frame(vpw, padding=(4, 10, 12, 12))
        vpw.add(card, weight=3)
        wb = ttk.Frame(card); wb.pack(side="bottom", fill="x", pady=(8, 0))
        self._new_btns = [RoundButton(wb, "＋ Add to library", command=self._add_to_library,
                                      kind="accent"),
                          RoundButton(wb, "Open page", command=self._open_page)]
        self._own_btns = [RoundButton(wb, "Open PDF", command=self._open_owned, kind="accent"),
                          RoundButton(wb, "Show in library", command=self._show_owned),
                          RoundButton(wb, "Open page", command=self._open_page)]
        self._btn_mode = None
        self._set_buttons(False)
        self.fig_note = tk.StringVar()
        ttk.Label(wb, textvariable=self.fig_note, style="Sub.TLabel",
                  font=theme.F["small"]).pack(side="right")
        # Text, not wrapping labels: it wraps lazily and updates quickly
        self.card_text = tk.Text(card, wrap="word", height=3, bd=0, highlightthickness=0,
                                 padx=0, pady=0, bg=P["bg"], fg=P["text"], cursor="arrow",
                                 font=theme.F["body"], takefocus=0)
        self.card_text.tag_configure("title", font=theme.F["h2"], spacing3=3)
        self.card_text.tag_configure("authors", foreground=P["muted"])
        self.card_text.tag_configure("abstract", spacing1=8)
        self.card_text.pack(side="top", fill="x")
        self.fig_box = tk.Frame(card, bg=P["bg"])
        self.fig_box.pack(side="top", fill="both", expand=True, pady=(8, 0))
        self.fig_label = tk.Label(self.fig_box, bg=P["bg"], fg=P["muted"], bd=0,
                                  font=theme.F["body"])
        self.fig_label.place(relx=0.5, rely=0.5, anchor="center")
        self.fig_box.bind("<Configure>", self._fig_resized)
        self._fig = {"id": None, "path": None, "img": None, "size": None}
        self._fig_q = queue.Queue()
        self._fig_inflight = set()
        self._fig_job = self._fig_resize_job = None
        self._set_card("Select a paper", "", "")
        self.after(80, lambda: vpw.sashpos(0, int(vpw.winfo_height() * 0.42)))
        pw.add(right, weight=1)

        self.populate_follows()
        self.reload()
        if self.lib.get_meta("discover_follow_hidden") == "1":
            self.after(50, lambda: self._toggle_follow_pane(save=False))
        if self.lib.get_meta("discover_refreshed") is None:
            self.after(200, self.refresh)        # first open: fetch automatically
        else:
            ago = (time.time() - float(self.lib.get_meta("discover_refreshed"))) / 3600
            self.status.set(self.status.get() + f"  ·  updated {ago:.0f} h ago")

    # ---- follows panel ----
    def populate_follows(self):
        sel = self.ftree.selection()
        self.ftree.delete(*self.ftree.get_children())
        self.ftree.insert("", "end", iid="all", text="Everyone you follow", open=True)
        groups = {}
        opened = set(json.loads(self.lib.get_meta("discover_open_groups", "[]") or "[]"))
        counts = {}
        for f in discover.follows(self.lib):
            counts[f["grp"]] = counts.get(f["grp"], 0) + 1
        for f in discover.follows(self.lib):
            g = groups.get(f["grp"])
            if g is None:
                iid = f"g::{f['grp']}"
                g = groups[f["grp"]] = self.ftree.insert(
                    "", "end", iid=iid, text=f"{f['grp']}  ({counts[f['grp']]})",
                    open=iid in opened)                 # collapsed unless opened
            mark = "✓" if f["enabled"] else "○"
            gs = "  🎓" if f.get("scholar_id") else ""
            self.ftree.insert(g, "end", iid=f"f::{f['id']}", text=f"{mark} {f['name']}{gs}")
        sugg = discover.library_author_suggestions(self.lib)
        if sugg:
            g = self.ftree.insert("", "end", iid="sugg", text="Suggested from your library",
                                  open="sugg" in opened)
            for name, n in sugg:
                self.ftree.insert(g, "end", iid=f"s::{name}", text=f"+ {name} ({n} papers)")
        if sel and self.ftree.exists(sel[0]):
            self.ftree.selection_set(sel[0])

    def _selected_follow_ids(self):
        sel = self.ftree.selection()
        if not sel or sel[0] in ("all", "sugg") or sel[0].startswith("s::"):
            return None
        iid = sel[0]
        if iid.startswith("f::"):
            return [int(iid[3:])]
        if iid.startswith("g::"):
            return [int(c[3:]) for c in self.ftree.get_children(iid)]
        return None

    def _toggle_follow(self, _evt):
        sel = self.ftree.selection()
        if not sel:
            return
        iid = sel[0]
        if iid.startswith("s::"):
            discover.add_follow(self.lib, iid[3:], discover.LIBRARY_GROUP)
            self.status.set(f"Following {iid[3:]} — Refresh to fetch their papers.")
        elif iid.startswith("f::"):
            fid = int(iid[3:])
            f = next(x for x in discover.follows(self.lib) if x["id"] == fid)
            discover.set_enabled(self.lib, fid, not f["enabled"])
        self.populate_follows()
        self.reload()

    def _add_follow(self):
        text = self.follow_var.get().strip()
        if not text:
            self.status.set("Type a name or paste a Google Scholar profile link below "
                            "the Following list.")
            return
        if discover.scholar_id_from(text) is None:
            if "://" in text:
                self.status.set("⚠ Only Google Scholar profile links (…/citations?user=…) "
                                "or plain names can be followed.")
                return
            discover.add_follow(self.lib, text, "Custom")
            self._followed(text, "Custom")
            return
        self.status.set("Reading the Google Scholar profile…")
        q = queue.Queue()

        def work():
            try:
                q.put(("ok", discover.scholar_profile(text)))
            except discover.DiscoverError as e:
                q.put(("err", str(e)))
            except Exception as e:
                q.put(("err", f"{type(e).__name__}: {e}"))

        def poll():
            try:
                kind, val = q.get_nowait()
            except queue.Empty:
                if self.winfo_exists():
                    self.after(150, poll)
                return
            if kind == "err":
                self.status.set("⚠ " + val)
                return
            grp = discover.short_affiliation(val["affiliation"]) or "Google Scholar"
            discover.add_follow(self.lib, val["name"], grp, val["scholar_id"],
                                val["affiliation"])
            self._followed(val["name"], grp)
        threading.Thread(target=work, daemon=True).start()
        self.after(150, poll)

    def _followed(self, name, grp):
        self.follow_var.set("")
        row = self.lib.conn.execute("SELECT id, grp FROM discover_follow WHERE name=? "
                                    "COLLATE NOCASE", (name,)).fetchone()
        if row:                                  # open its group so it is visible
            opened = set(json.loads(self.lib.get_meta("discover_open_groups", "[]") or "[]"))
            opened.add(f"g::{row[1]}")
            self.lib.set_meta("discover_open_groups", json.dumps(sorted(opened)))
            self.lib.conn.commit()
        self.populate_follows()
        if row and self.ftree.exists(f"f::{row[0]}"):
            self.ftree.see(f"f::{row[0]}")
        self.status.set(f"Following {name} ({row[1] if row else grp}) — ↻ Refresh to "
                        f"fetch their papers.")

    def _save_open(self):
        opened = [i for i in self.ftree.get_children("") if self.ftree.item(i, "open")]
        self.lib.set_meta("discover_open_groups", json.dumps(opened))
        self.lib.conn.commit()

    def _expand_all(self, flag):
        for i in self.ftree.get_children(""):
            if self.ftree.get_children(i):
                self.ftree.item(i, open=flag)
        self._save_open()

    def _toggle_follow_pane(self, save=True):
        shown = str(self._left) in map(str, self._pw.panes())
        if shown:
            self._pw.forget(self._left)
            self._show_follow_btn.pack(side="left", padx=3)
        else:
            self._pw.insert(0, self._left, weight=0)
            self._show_follow_btn.pack_forget()
        if save:
            self.lib.set_meta("discover_follow_hidden", "1" if shown else "0")
            self.lib.conn.commit()

    def _remove_follow(self):
        ids = self._selected_follow_ids()
        sel = self.ftree.selection()
        if not ids or not sel or not sel[0].startswith("f::"):
            messagebox.showinfo("Remove", "Select a person first.", parent=self)
            return
        discover.remove_follow(self.lib, ids[0])
        self.populate_follows()
        self.reload()

    # ---- works ----
    def _status_text(self, r):
        if r["arxiv_id"] in self._dl:
            return self._dl[r["arxiv_id"]]
        if not r.get("owned"):
            return ""
        p = self.lib.get_paper(r["owned"])
        st = local_state(p["abspath"]) if p else "missing"
        return {"local": "✓ On Mac", "cloud": "☁ iCloud", "missing": "✓ In library"}[st]

    def reload(self):
        key = dict(self.SORTS).get(self.sort.get(), "newest")
        cur = self._current()
        keep = cur["arxiv_id"] if cur else None
        self.rows = discover.recommendations(self.lib, self._selected_follow_ids(), key,
                                             include_owned=self.show.get() == "All papers")
        names = {f["id"]: f["name"] for f in discover.follows(self.lib)}
        self.wtree.delete(*self.wtree.get_children())
        for i, r in enumerate(self.rows[:1000]):
            who = ", ".join(names[x] for x in r["followed"] if x in names)
            tags = ("odd" if i % 2 else "even",) + (("owned",) if r.get("owned") else ())
            self.wtree.insert("", "end", iid=str(i), tags=tags,
                              values=(self._status_text(r), r["title"], who,
                                      r["pub_date"] or "", r["category"] or ""))
            if r["arxiv_id"] == keep:
                self.wtree.selection_set(str(i))
                self.wtree.see(str(i))
        if self.rows or self.lib.get_meta("discover_refreshed"):
            owned = sum(1 for r in self.rows if r.get("owned"))
            self.status.set(f"{len(self.rows)} papers" +
                            (f"  ·  {owned} already in your library" if owned else ""))

    def set_dl_status(self, aid, text):
        """Download progress for a row ('⬇ 42%'); None clears it."""
        if text:
            self._dl[aid] = text
        else:
            self._dl.pop(aid, None)
        for i, r in enumerate(self.rows[:1000]):
            if r["arxiv_id"] == aid and self.wtree.exists(str(i)):
                self.wtree.set(str(i), "st", self._status_text(r))
                break

    def _set_buttons(self, owned):
        if self._btn_mode == owned:
            return
        self._btn_mode = owned
        for b in self._new_btns + self._own_btns:
            b.pack_forget()
        for i, b in enumerate(self._own_btns if owned else self._new_btns):
            b.pack(side="left", padx=(0 if i == 0 else 6, 0))

    def _open_owned(self):
        r = self._current()
        p = self.lib.get_paper(r["owned"]) if r and r.get("owned") else None
        if p:
            self.app.open_reader(p["id"])

    def _show_owned(self):
        r = self._current()
        if r and r.get("owned"):
            self.app.goto_paper(r["owned"])

    def _current(self):
        sel = self.wtree.selection()
        return self.rows[int(sel[0])] if sel else None

    def _set_card(self, title, authors, summary=""):
        t = self.card_text
        t.configure(state="normal")
        t.delete("1.0", "end")
        t.insert("end", title + "\n", "title")
        if authors:
            t.insert("end", authors, "authors")
        if summary:
            t.insert("end", "\n" + summary, "abstract")
        t.configure(state="disabled", height=12 if summary else 3)

    # ---- main figure preview ----
    def _show_figure(self, r):
        aid = r["arxiv_id"]
        self._fig.update(id=aid, path=None, img=None, size=None)
        self.fig_label.configure(image="", text="")
        c = figures.cached(aid)
        if c:
            self._fig["path"] = c
            self._render_fig()
            self.fig_note.set("")
        elif c == "":
            self._no_figure(r)
        else:
            self.fig_label.configure(text="Loading figure…")
            self.fig_note.set("")
            if self._fig_job:
                self.after_cancel(self._fig_job)
            # wait a moment so arrow-key scrolling doesn't hit arXiv per row
            self._fig_job = self.after(250, lambda: self._start_fig(r))
        self._prefetch_neighbours()

    def _start_fig(self, r, quiet=False):
        self._fig_job = None
        aid = r["arxiv_id"]
        if aid in self._fig_inflight or (not quiet and self._fig["id"] != aid):
            return
        self._fig_inflight.add(aid)
        q = self._fig_q

        def work():
            try:
                q.put((aid, figures.fetch(aid, r["pdf_url"])))
            except Exception:
                q.put((aid, ""))
        threading.Thread(target=work, daemon=True).start()
        if not getattr(self, "_fig_polling", False):
            self._fig_polling = True
            self.after(100, self._poll_fig)

    def _poll_fig(self):
        try:
            while True:
                aid, path = self._fig_q.get_nowait()
                self._fig_inflight.discard(aid)
                if aid == self._fig["id"]:
                    if path:
                        self._fig["path"] = path
                        self._render_fig()
                    else:
                        r = self._current()
                        if r and r["arxiv_id"] == aid:
                            self._no_figure(r)
        except queue.Empty:
            pass
        if self._fig_inflight and self.winfo_exists():
            self.after(100, self._poll_fig)
        else:
            self._fig_polling = False

    def _prefetch_neighbours(self):
        """Fetch the next two rows' figures in the background (one at a time)."""
        sel = self.wtree.selection()
        if not sel or self._fig_inflight:
            return
        i = int(sel[0])
        for j in (i + 1, i + 2):
            if j < len(self.rows) and figures.cached(self.rows[j]["arxiv_id"]) is None:
                self.after(600, lambda r=self.rows[j]: self._start_fig(r, quiet=True))
                return

    def _render_fig(self):
        path = self._fig["path"]
        w, h = self.fig_box.winfo_width(), self.fig_box.winfo_height()
        if not path or w < 40 or h < 40:
            return
        if self._fig["size"] == (w, h):
            return
        cache = self.__dict__.setdefault("_img_cache", {})
        try:
            img = cache.get((path, w, h))
            if img is None:
                img = tk.PhotoImage(data=figures.scaled_png_b64(path, w - 4, h - 4))
                cache[(path, w, h)] = img
                if len(cache) > 40:                 # small LRU-ish bound
                    cache.pop(next(iter(cache)))
        except Exception:
            self.fig_label.configure(image="", text="Could not show the figure")
            return
        self._fig.update(img=img, size=(w, h))      # keep a reference
        self.fig_label.configure(image=img, text="")

    def _fig_resized(self, _e):
        if self._fig_resize_job:
            self.after_cancel(self._fig_resize_job)
        self._fig_resize_job = self.after(120, self._render_fig)

    def _no_figure(self, r):
        self.fig_label.configure(image="", text="")
        self.fig_note.set("No figure found — showing the abstract")
        a = r["authors"] or ""
        summ = " ".join((r.get("summary") or "").split())
        self._set_card(r["title"], a[:250] + ("…" if len(a) > 250 else ""), summ[:1200])

    def _note_press(self, e):
        self._cur_press_row = self.wtree.identify_row(e.y)

    def _double(self, e):
        # open only when both clicks hit the same row: two quick clicks on different rows are two
        # selections, not a double-click (the 2nd press goes to <Double-1> only, so _cur_press_row
        # is the 1st)
        row = self.wtree.identify_row(e.y)
        if row and row == getattr(self, "_cur_press_row", None):
            self._open_after_release = True          # see _tree_release

    def _note_release(self, _e):
        if getattr(self, "_open_after_release", False):
            self._open_after_release = False
            self.after(10, self._open_page)

    def _on_work_soon(self, _evt):
        # coalesce rapid clicks / arrow keys: update the card once when idle
        if getattr(self, "_work_job", None):
            self.after_cancel(self._work_job)
        self._work_job = self.after_idle(lambda: self._on_work(None))

    def _on_work(self, _evt):
        self._work_job = None
        r = self._current()
        if r:
            a = r["authors"] or ""
            self._set_card(r["title"], a[:250] + ("…" if len(a) > 250 else ""))
            self._set_buttons(bool(r.get("owned")))
            self._show_figure(r)

    def _open_page(self):
        r = self._current()
        if r:
            import webbrowser
            webbrowser.open(r["abs_url"] or r["pdf_url"])

    def _add_to_library(self):
        r = self._current()
        if not r:
            return
        if r.get("owned"):
            self._show_owned()
            return
        self.app.add_from_url(r["pdf_url"] or r["abs_url"], title=r["title"],
                              key=r["arxiv_id"], abstract=r.get("summary"))

    def refresh(self):
        if getattr(self, "_busy", False):
            return
        self._busy = True
        months = dict(self.PERIODS).get(self.period.get(), 6)
        self.lib.set_meta("discover_period", self.period.get())
        self.lib.conn.commit()
        q = queue.Queue()
        app = self.app

        def worker():
            try:
                wl = db.Library(app.lib.db_path, app.lib.root)
                try:
                    discover.init(wl)
                    n = discover.refresh(wl, months, progress=lambda m: q.put(("msg", m)))
                finally:
                    wl.close()
                q.put(("ok", n))
            except discover.DiscoverError as e:
                q.put(("err", str(e)))
            except Exception as e:
                q.put(("err", f"{type(e).__name__}: {e}"))

        def poll():
            try:
                while True:
                    kind, val = q.get_nowait()
                    if kind == "msg":
                        self.status.set(val)
                    else:
                        self._busy = False
                        self.populate_follows()
                        self.reload()
                        if kind == "ok":
                            self.status.set(f"{len(self.rows)} papers not in your library"
                                            f"  ·  just updated ({val} fetched)")
                        else:
                            self.status.set("⚠ " + val)
                        return
            except queue.Empty:
                pass
            if self.winfo_exists():
                self.after(150, poll)

        threading.Thread(target=worker, daemon=True).start()
        self.after(150, poll)


class LinksDialog(tk.Toplevel):
    """Correct or add a paper's project page and GitHub links."""

    def __init__(self, app, pid):
        super().__init__(app)
        self.app, self.pid = app, pid
        p = app.lib.get_paper(pid)
        self.title("Links")
        self.transient(app.winfo_toplevel())
        frm = ttk.Frame(self, padding=16); frm.pack(fill="both", expand=True)
        self.vars = {}
        for row, (kind, label) in enumerate((("page", "Project page"), ("code", "GitHub"))):
            self.vars[kind] = tk.StringVar(value=p[f"{kind}_url"] or "")
            ttk.Label(frm, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ent = ttk.Entry(frm, textvariable=self.vars[kind], width=56)
            ent.grid(row=row, column=1, sticky="we", padx=(10, 0), pady=4)
            ent.bind("<Return>", lambda e: self._save())
            if row == 0:
                ent.focus_set()
        self.note = tk.StringVar(value="Leave empty to remove. Links you edit here are never "
                                       "changed automatically.")
        ttk.Label(frm, textvariable=self.note, style="Detail.TLabel").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(6, 10))
        btns = ttk.Frame(frm); btns.grid(row=3, column=0, columnspan=2, sticky="e")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="Save", command=self._save, style="Accent.TButton").pack(side="left")
        self.bind("<Escape>", lambda e: self.destroy())
        frm.columnconfigure(1, weight=1)

    def _save(self):
        urls = {k: links.clean(v.get()) for k, v in self.vars.items()}
        if any(v.get().strip() and not urls[k] for k, v in self.vars.items()):
            self.note.set("⚠ That is not a web address.")
            return
        self.app.lib.set_links_by_hand(self.pid, urls["page"], urls["code"])
        self.app._links_found(self.pid)
        self.destroy()


class CategoriesDialog(tk.Toplevel):
    """The main category (the folder of the PDF) and the further ones of a paper."""

    def __init__(self, app, pid):
        super().__init__(app)
        self.app, self.pid = app, pid
        p = app.lib.get_paper(pid)
        names = app.lib.category_names()
        self.title("Categories")
        self.transient(app.winfo_toplevel())
        frm = ttk.Frame(self, padding=16); frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=(p["title"] or p["filename"])[:90], style="Sub.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        self.main = tk.StringVar(value=p["category"])
        ttk.Label(frm, text="Main").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Combobox(frm, textvariable=self.main, values=names, width=30).grid(
            row=1, column=1, sticky="w", padx=(10, 0), pady=4)
        ttk.Label(frm, text="Also in").grid(row=2, column=0, sticky="w", pady=4)
        self.also = AlsoPicker(frm, names)
        self.also.set(p["also"])
        self.also.grid(row=2, column=1, sticky="w", padx=(10, 0), pady=4)
        self.note = tk.StringVar(value="Pick, or type a new name. Changing the main category moves "
                                       "the PDF to that folder; notes and tags stay.")
        ttk.Label(frm, textvariable=self.note, style="Detail.TLabel").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(6, 10))
        btns = ttk.Frame(frm); btns.grid(row=4, column=0, columnspan=2, sticky="e")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="Save", command=self._save, style="Accent.TButton").pack(side="left")
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self._save())

    def _save(self):
        app = self.app
        try:
            categories.set_categories(app.lib, self.pid, self.main.get(), self.also.get())
        except (importer.ImportError_, OSError) as e:
            self.note.set(f"⚠ {e}")
            return
        self.destroy()
        app.refresh_sidebar()
        app.reload_list(select_id=self.pid)
        if app.current_id == self.pid:
            app.load_detail(self.pid)
        app.status_var.set("Categories saved.")


class CategoryInfoDialog(tk.Toplevel):
    """What belongs in each category, one 'Name: description' per line; Claude files by it."""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("Category Descriptions")
        self.geometry("820x560")
        self.transient(app.winfo_toplevel())
        frm = ttk.Frame(self, padding=16); frm.pack(fill="both", expand=True)
        self.note = tk.StringVar(value="One category per line, as Name: what belongs there. Claude "
                                       "chooses categories for new papers by these descriptions.")
        ttk.Label(frm, textvariable=self.note, style="Detail.TLabel").pack(anchor="w", pady=(0, 8))
        btns = ttk.Frame(frm); btns.pack(side="bottom", anchor="e", pady=(10, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="Save", command=self._save, style="Accent.TButton").pack(side="left")
        self.text = tk.Text(frm, wrap="word", padx=8, pady=6, spacing3=6, undo=True)
        sb = ttk.Scrollbar(frm, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        info = app.lib.category_info()
        self.text.insert("1.0", "\n".join(f"{n}: {info.get(n, '')}"
                                          for n in app.lib.category_names()))
        self.bind("<Escape>", lambda e: self.destroy())

    def _save(self):
        info = {}
        for line in self.text.get("1.0", "end").splitlines():
            if not line.strip():
                continue
            name, colon, about = line.partition(":")
            try:
                name = importer.safe_category("_".join(name.split()))
            except importer.ImportError_:
                colon = ""
            if not colon:
                self.note.set(f"⚠ Not in the form Name: description — {line.strip()[:60]}")
                return
            if about.strip():
                info[name] = about.strip()
        self.app.lib.set_category_info(info)
        self.destroy()
        self.app.status_var.set("Category descriptions saved.")


class RelationDialog(tk.Toplevel):
    """Pick another paper and a relationship kind to link to the current one."""

    def __init__(self, app, src_id):
        super().__init__(app)
        self.app = app
        self.src_id = src_id
        self.title("Link to another paper")
        self.geometry("460x420")
        self.transient(app.winfo_toplevel())
        self.grab_set()

        ttk.Label(self, text="Relationship:").pack(anchor="w", padx=10, pady=(10, 0))
        self.kind = tk.StringVar(value=RELATION_KINDS[0])
        ttk.Combobox(self, textvariable=self.kind, values=RELATION_KINDS,
                     state="readonly").pack(fill="x", padx=10)

        ttk.Label(self, text="Find paper:").pack(anchor="w", padx=10, pady=(10, 0))
        self.q = tk.StringVar()
        self.q.trace_add("write", lambda *_: self._refilter())
        ttk.Entry(self, textvariable=self.q).pack(fill="x", padx=10)

        self.lb = tk.Listbox(self)
        self.lb.pack(fill="both", expand=True, padx=10, pady=8)
        self.lb.bind("<Double-1>", lambda e: self._do_link())

        btns = ttk.Frame(self); btns.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(btns, text="Link", command=self._do_link).pack(side="right")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right", padx=6)

        self._all = [p for p in app.lib.list_papers() if p["id"] != src_id]
        self._refilter()

    def _refilter(self):
        q = self.q.get().lower().strip()
        self._shown = [p for p in self._all
                       if not q or q in (p["title"] or p["filename"]).lower()
                       or any(q in a.lower() for a in p["authors"])]
        self.lb.delete(0, "end")
        for p in self._shown[:300]:
            self.lb.insert("end", (p["title"] or p["filename"])[:70])

    def _do_link(self):
        idx = self.lb.curselection()
        if not idx:
            return
        dst = self._shown[idx[0]]
        self.app.lib.add_relation(self.src_id, dst["id"], self.kind.get())
        self.app.lib.conn.commit()
        self.app._load_relations(self.src_id)
        self.app.update_status()
        self.destroy()


class ReferencesWindow(tk.Toplevel):
    """Aggregated view of the works your papers cite, ranked by how many of your papers cite each
    one."""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.lib = app.lib
        self.title("Most-referenced works")
        self.geometry("900x600")
        self.transient(app.winfo_toplevel())
        self._building = False
        self._rows = []

        # toolbar
        bar = ttk.Frame(self, padding=(8, 6)); bar.pack(fill="x")
        self.build_btn = ttk.Button(bar, text="⬇ Build / refresh index",
                                    command=self.build_index)
        self.build_btn.pack(side="left")
        ttk.Label(bar, text="  🔍").pack(side="left")
        self.q = tk.StringVar()
        self.q.trace_add("write", lambda *_: self.reload())
        ttk.Entry(bar, textvariable=self.q, width=30).pack(side="left", padx=4)
        self.info = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.info, style="Detail.TLabel").pack(side="right")

        # progress (only visible while building)
        self.prog_frame = ttk.Frame(self, padding=(8, 0))
        self.pb = ttk.Progressbar(self.prog_frame, length=400, mode="determinate")
        self.pb.pack(side="left", padx=(0, 8))
        self.prog_lbl = ttk.Label(self.prog_frame, text="", style="Detail.TLabel")
        self.prog_lbl.pack(side="left")
        self.stop_btn = ttk.Button(self.prog_frame, text="Stop")
        self.stop_btn.pack(side="right")

        # main split: table on top, citing-papers list below
        pan = ttk.Panedwindow(self, orient="vertical"); pan.pack(fill="both", expand=True)
        top = ttk.Frame(pan)
        cols = ("n", "title", "year", "authors", "cites", "inlib")
        self.tree = ttk.Treeview(top, columns=cols, show="headings", selectmode="browse")
        labels = {"n": ("Cited by", 70), "title": ("Reference", 360),
                  "year": ("Year", 55), "authors": ("Authors", 170),
                  "cites": ("Total cites", 80), "inlib": ("In lib", 50)}
        self._sort_state = {}
        for c, (lab, w) in labels.items():
            self.tree.heading(c, text=lab, command=lambda c=c: self._sort_by(c))
            anchor = "center" if c in ("n", "year", "cites", "inlib") else "w"
            self.tree.column(c, width=w, anchor=anchor,
                             stretch=(c in ("title", "authors")))
        vsb = ttk.Scrollbar(top, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscroll=vsb.set)
        self.tree.tag_configure("inlib", background="#eef7ee")
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        pan.add(top, weight=3)

        bot = ttk.Frame(pan)
        ttk.Label(bot, text="Cited by these papers in your library "
                  "(double-click to open):").pack(anchor="w", padx=4)
        self.citing = tk.Listbox(bot, height=6)
        self.citing.pack(fill="both", expand=True, padx=4, pady=4)
        self.citing.bind("<Double-1>", self._open_citing)
        pan.add(bot, weight=1)

        self.reload()

    # ------------------------------------------------------------------
    def reload(self):
        search = self.q.get().strip() or None
        self._rows = self.lib.top_references(limit=2000, search=search)
        in_lib = self.lib.library_oa_ids()
        for r in self._rows:
            r["_inlib"] = r["ext_id"] in in_lib
        self._populate()
        rs = self.lib.refs_stats()
        st = self.lib.stats()
        self.info.set(f"{rs['refs']} unique refs · from {rs['fetched']}/{st['papers']} "
                      f"papers indexed")

    def _populate(self):
        self.tree.delete(*self.tree.get_children())
        for r in self._rows:
            self.tree.insert(
                "", "end", iid=str(r["id"]),
                values=(r["n"], r["title"] or "(unresolved)", r["year"] or "",
                        r["authors"] or "", r["citations"] if r["citations"] is not None
                        else "", "★" if r["_inlib"] else ""),
                tags=("inlib",) if r["_inlib"] else ())

    def _sort_by(self, col):
        rev = self._sort_state.get(col, col in ("n", "cites"))  # counts default desc
        self._sort_state = {col: not rev}
        keymap = {
            "n": lambda r: r["n"],
            "title": lambda r: (r["title"] or "~").lower(),
            "year": lambda r: r["year"] or 0,
            "authors": lambda r: (r["authors"] or "~").lower(),
            "cites": lambda r: r["citations"] or 0,
            "inlib": lambda r: r["_inlib"],
        }
        self._rows.sort(key=keymap[col], reverse=rev)
        self._populate()

    def _on_select(self, _evt):
        sel = self.tree.selection()
        self.citing.delete(0, "end")
        if not sel:
            return
        self._citing_rows = self.lib.citing_papers(int(sel[0]))
        for p in self._citing_rows:
            self.citing.insert("end", f"{p['title'] or p['filename']}  ·  {p['category']}")

    def _open_citing(self, _evt):
        idx = self.citing.curselection()
        if idx and getattr(self, "_citing_rows", None):
            self.app.goto_paper(self._citing_rows[idx[0]]["id"])

    # ------------------------------------------------------------------
    def build_index(self):
        if self._building:
            return
        targets_all = self.lib.papers_for_refs(only_new=False)
        todo_new = self.lib.papers_for_refs(only_new=True)
        if not targets_all:
            messagebox.showinfo("No papers", "Scan your library first.", parent=self)
            return
        if todo_new and len(todo_new) < len(targets_all):
            refetch = messagebox.askyesno(
                "Build reference index",
                f"Fetch references from OpenAlex (needs internet).\n\n"
                f"Yes — re-fetch ALL {len(targets_all)} papers\n"
                f"No  — only the {len(todo_new)} not done yet",
                parent=self)
            targets = targets_all if refetch else todo_new
        else:
            if not messagebox.askyesno(
                    "Build reference index",
                    f"Fetch references for {len(targets_all)} papers from OpenAlex?\n"
                    "(Needs internet; takes a few minutes.)", parent=self):
                return
            targets = targets_all

        self._building = True
        self.build_btn.config(state="disabled")
        self.prog_frame.pack(fill="x", before=self.tree.master.master)
        cancel = threading.Event()
        self.stop_btn.config(command=cancel.set)
        q = queue.Queue()

        def worker():
            try:
                wl = db.Library(self.lib.db_path, self.lib.root)
            except Exception as e:
                q.put(("error", str(e))); return
            if len(targets) == len(targets_all):
                wl.clear_all_refs()
            seen_ids = set()
            n_papers = len(targets)
            for i, (pid, title, filename, year, doi) in enumerate(targets, 1):
                if cancel.is_set():
                    break
                try:
                    res = enrich.fetch_references(title or filename, year, doi)
                except enrich.NetworkError as e:
                    wl.close(); q.put(("error", str(e))); return
                wl.clear_paper_refs(pid)
                if res:
                    for rid_ext in res["referenced_ids"]:
                        ref_id = wl.upsert_ref(rid_ext)
                        wl.link_ref(pid, ref_id)
                        seen_ids.add(rid_ext)
                wl.set_refs_fetched(pid, time.time())
                wl.conn.commit()
                q.put(("p1", i, n_papers, title or filename))

            # resolve titles/metadata for references still missing details
            if not cancel.is_set():
                unresolved = [r["ext_id"] for r in wl.conn.execute(
                    "SELECT ext_id FROM refs WHERE title IS NULL").fetchall()]
                total = len(unresolved)
                for start in range(0, total, 50):
                    if cancel.is_set():
                        break
                    chunk = unresolved[start:start + 50]
                    try:
                        meta = enrich.resolve_works(chunk)
                    except enrich.NetworkError:
                        break  # keep what we have; titles can be resolved next run
                    for ext_id, m in meta.items():
                        wl.upsert_ref(ext_id, title=m["title"], year=m["year"],
                                      authors=m["authors"], citations=m["citations"],
                                      doi=m["doi"])
                    wl.conn.commit()
                    q.put(("p2", min(start + 50, total), total))
            stats = wl.refs_stats()
            wl.close()
            q.put(("done", stats, cancel.is_set()))

        def poll():
            try:
                while True:
                    msg = q.get_nowait()
                    if msg[0] == "p1":
                        _, done, total, label = msg
                        self.pb["maximum"] = max(total, 1); self.pb["value"] = done
                        self.prog_lbl.config(text=f"references: {done}/{total}  {label[:38]}")
                    elif msg[0] == "p2":
                        done, total = msg[1], msg[2]
                        self.pb["maximum"] = max(total, 1); self.pb["value"] = done
                        self.prog_lbl.config(text=f"resolving titles: {done}/{total}")
                    elif msg[0] == "done":
                        self._finish_build(msg[1], msg[2], None)
                        return
                    elif msg[0] == "error":
                        self._finish_build(None, False, msg[1])
                        return
            except queue.Empty:
                pass
            self.after(150, poll)

        threading.Thread(target=worker, daemon=True).start()
        self.after(150, poll)

    def _finish_build(self, stats, stopped, error):
        self._building = False
        self.build_btn.config(state="normal")
        self.prog_frame.pack_forget()
        self.reload()
        if error:
            messagebox.showwarning("Stopped — no internet",
                                   f"Could not reach OpenAlex:\n{error}", parent=self)
        elif stopped:
            messagebox.showinfo("Stopped",
                                f"Stopped. {stats['refs']} references indexed so far.",
                                parent=self)
        else:
            messagebox.showinfo(
                "Reference index built",
                f"{stats['refs']} unique references across "
                f"{stats['links']} citations from {stats['fetched']} papers.",
                parent=self)


SORT_TEXT = ("{n} PDFs are directly in this folder, not in a category folder, so they would not "
             "show up in the library.\n\nSort them? Claude reads each title and the first lines, "
             "suggests categories, and you review the plan before any file moves.")
NEEDS_CLAUDE = ("Sorting needs Claude: install Claude Code and sign in, or add a key in "
                "Settings → Claude API key.\n\nYou can also make category folders in Finder, move "
                "the PDFs there and press ↻ Rescan.")


def folder_problem(new, old):
    """Why `new` cannot become the papers folder, or None."""
    a, b = os.path.realpath(new), os.path.realpath(old)
    if a == b:
        return "That is already your papers folder."
    if a in ("/", "/Users", os.path.realpath(os.path.expanduser("~"))):
        return "Choose a folder made for papers, not your whole home folder or disk."
    if a.startswith(b + os.sep) and os.path.isdir(b):
        return f"It is inside your current papers folder:\n{old}"
    if not os.access(new, os.W_OK | os.R_OK):
        return "PaperLibrary may not read and write there."
    return None


def ask_sort(root):
    """Loose PDFs in a newly chosen folder: True = sort them, False = don't, None = cancel."""
    n = len(organize.loose_pdfs(root))
    if not n:
        return False
    if claude_suggest.backend() is None:
        messagebox.showinfo("PDFs without a category", f"{n} PDFs are in no category folder and "
                            f"will not show up.\n\n{NEEDS_CLAUDE}")
        return False
    return messagebox.askyesnocancel(
        "Sort these papers?", SORT_TEXT.format(n=n) + "\n\nYes: open the folder and sort.\n"
        "No: open the folder without sorting.")


# view settings that should not change with the papers folder
_SHARED = ("claude_lang", "detail_hidden", "detail_shown", "side_shown", "side_tab", "reader_chat",
           "reader_chat_w", "discover_seeded", "discover_show", "discover_period",
           "discover_follow_hidden", "discover_open_groups")


def open_library(win, root_dir, settings_from=None):
    """Show the library of `root_dir` in the window; a new one takes over settings and follows."""
    dbp = config.db_path(root_dir)
    fresh = not os.path.exists(dbp)
    lib = db.Library(dbp, root_dir)
    if fresh and settings_from is not None:
        for key in _SHARED:
            value = settings_from.get_meta(key)
            if value is not None:
                lib.set_meta(key, value)
        discover.init(settings_from)
        discover.init(lib)
        lib.conn.execute("DELETE FROM discover_follow")
        for f in discover.follows(settings_from):
            lib.conn.execute("INSERT OR IGNORE INTO discover_follow(name, grp, enabled, scholar_id, "
                             "affiliation) VALUES(?,?,?,?,?)",
                             (f["name"], f["grp"], f["enabled"], f["scholar_id"],
                              f["affiliation"]))
        lib.conn.commit()
    win.title(f"PaperLibrary — {root_dir}")
    win._pl_app = App(win, lib)
    return win._pl_app


def main():
    from tkinter import filedialog

    win = tk.Tk()
    win.withdraw()
    win._pl_pending_open = []          # .paperlib files Finder asks us to open before App exists
    try:
        win.createcommand("::tk::mac::OpenDocument",
                          lambda *paths: win._pl_pending_open.extend(paths))
    except tk.TclError:
        pass

    # The frozen .app can't assume where the papers live: ask on first run.
    root_dir = config.library_root()
    if not root_dir or not os.path.isdir(root_dir):
        messagebox.showinfo(
            "Choose your papers folder",
            "Select the folder with your papers: PDFs in category sub-folders, or just PDFs "
            "(Claude can sort them into categories).")
        root_dir = filedialog.askdirectory(title="Choose your papers folder")
        if not root_dir:
            win.destroy()
            return
        config.set_library_root(root_dir)

    win.deiconify()
    win.geometry("1180x720")
    app = open_library(win, root_dir)

    # First run with an empty DB: offer to sort loose PDFs, else to scan.
    if app.lib.stats()["papers"] == 0:
        if organize.loose_pdfs(root_dir):
            win.after(300, lambda: app.first_look(bool(ask_sort(root_dir))))
        else:
            win.after(300, lambda: app.rescan()
                      if messagebox.askyesno(
                          "Welcome to PaperLibrary",
                          f"No papers indexed yet.\n\nScan\n{root_dir}\nfor PDFs now?")
                      else None)

    win.protocol("WM_DELETE_WINDOW", lambda: (win._pl_app.lib.close(), win.destroy()))
    win.mainloop()


if __name__ == "__main__":
    main()
