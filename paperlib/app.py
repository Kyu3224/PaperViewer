"""Tkinter desktop UI for the paper library.

Layout:
  ┌───────────── toolbar (search · rescan · stats) ─────────────┐
  │ categories │            paper table              │  detail  │
  │   + tags   │  (title · authors · year · cat)     │  editor  │
  └─────────────────────────────────────────────────────────────┘

The UI is read/write for metadata, tags, notes and paper-to-paper relations,
but never modifies the PDF files themselves.
"""

import os
import platform
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

from . import db, scanner, config, enrich, importer, discover, theme
from .theme import RoundButton, Sidebar
from .db import RELATION_KINDS

ALL = "__ALL__"


def _title_queries(p):
    """Titles to search online: the stored one, then one from the file name
    (hand-written names are a good fallback when PDF extraction went wrong)."""
    from .metadata import filename_query
    return [t for t in (p["title"], filename_query(p["filename"])) if t]


def _pdf_check(abspath):
    """accept() for enrich.lookup: a candidate's authors must appear in the
    PDF, so a similar title from a different paper never sticks."""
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


def prefetch(path):
    """If iCloud has evicted this PDF ("Optimize Mac Storage"), start pulling
    it down in the background now, so "Open PDF" is instant a moment later."""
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
        self._last_lib_side = "all"

        self._build_style()
        self._build_panes()
        self._build_menu()
        self.refresh_sidebar()
        self.reload_list()
        self.update_status()

    # ------------------------------------------------------------------
    def _build_style(self):
        theme.apply(self.winfo_toplevel())
        theme.enable_first_click(self.winfo_toplevel())
        self.P = theme.P

    def _build_header(self, parent):
        """Large title + count on the left, pill buttons on the right."""
        P = self.P
        head = ttk.Frame(parent, padding=(24, 18, 18, 8))
        head.pack(side="top", fill="x")
        # Buttons are packed first: when the window gets narrow (e.g. the
        # detail panel is open) the title is clipped, never the buttons.
        btns = ttk.Frame(head); btns.pack(side="right", anchor="n", pady=(6, 0))
        left = ttk.Frame(head); left.pack(side="left", fill="x", expand=True)
        self.view_title = tk.StringVar(value="All Papers")
        ttk.Label(left, textvariable=self.view_title, style="H1.TLabel").pack(anchor="w")
        self.count_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="")
        sub = ttk.Frame(left); sub.pack(anchor="w", fill="x")
        ttk.Label(sub, textvariable=self.count_var, style="Sub.TLabel").pack(side="left")
        ttk.Label(sub, textvariable=self.status_var, style="Sub.TLabel").pack(
            side="left", padx=(14, 0))

        # One text action, the rest compact icon pills with tooltips, so the
        # row stays narrow enough to never be clipped.
        for text, cmd, kind, tip in (
                ("＋ Add Paper", self.add_from_url, "accent", "Add a paper from a PDF link"),
                ("✦", self.open_discover, "plain", "Discover new papers"),
                ("↻", self.rescan, "plain", "Rescan folders"),
                ("⬇", self.update_citations_all, "plain", "Update citations & metadata"),
                ("▤", self.open_references, "plain", "Most-referenced works"),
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
        ent = ttk.Entry(sbox, textvariable=self.search_var, style="Search.TEntry", width=12)
        ent.pack(fill="x")
        ent.bind("<Escape>", lambda e: self.search_var.set(""))
        self._search_entry = ent
        self._search_hint(ent)
        self.side = Sidebar(left, self._on_sidebar_pick)
        self.side.pack(fill="both", expand=True)
        outer.add(left, weight=0)

        # --- middle: header + paper table ---
        mid = ttk.Frame(outer)
        self._mid = mid
        self._discover_view = None
        self._add_view = None
        self._view = "library"
        self._add_return = "library"
        libview = ttk.Frame(mid); libview.pack(fill="both", expand=True)
        self._libview = libview
        self._build_header(libview)
        tbl = ttk.Frame(libview, padding=(16, 0, 0, 0)); tbl.pack(fill="both", expand=True)
        cols = ("title", "authors", "year", "cites", "category")
        self.tree = ttk.Treeview(tbl, columns=cols, show="headings", selectmode="browse")
        # modest base widths (columns stretch): a wide table must not squeeze
        # the detail panel to nothing in a small window
        headings = {"title": ("TITLE", 260), "authors": ("AUTHORS", 150),
                    "year": ("YEAR", 52), "cites": ("CITES", 58),
                    "category": ("CATEGORY", 110)}
        self._sort_state = {}
        for c, (label, w) in headings.items():
            self.tree.heading(c, text=label, anchor="center" if c in ("year", "cites") else "w",
                              command=lambda c=c: self._sort_by(c))
            anchor = "center" if c in ("year", "cites") else "w"
            self.tree.column(c, width=w, minwidth=40, anchor=anchor,
                             stretch=(c in ("title", "authors")))
        vsb = ttk.Scrollbar(tbl, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscroll=vsb.set)
        theme.zebra(self.tree)
        self.tree.tag_configure("missing", foreground=P["faint"])
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda e: self.open_current_pdf())
        outer.add(mid, weight=3)

        # --- right: detail (can be hidden with ⌘I / View menu) ---
        right = ttk.Frame(outer, width=340, style="Panel.TFrame")
        self._build_detail(right)
        self._outer, self._right = outer, right
        # Off by default; only the ◨ button / ⌘I / View menu turns it on.
        self._detail_shown = tk.BooleanVar(value=self.lib.get_meta("detail_shown", "0") == "1")
        if self._detail_shown.get():
            outer.add(right, weight=1)
        self.after(60, self._place_sashes)

    def _search_hint(self, ent):
        """Grey 'Search' placeholder inside the sidebar search field."""
        hint = "Search"

        def show(_=None):
            if not self.search_var.get() and self.focus_get() is not ent:
                ent.configure(foreground=self.P["muted"])
                self._hinting = True
                ent.delete(0, "end"); ent.insert(0, hint)

        def hide(_=None):
            if getattr(self, "_hinting", False):
                self._hinting = False
                ent.delete(0, "end")
                ent.configure(foreground=self.P["text"])

        ent.bind("<FocusIn>", hide)
        ent.bind("<FocusOut>", show)
        self.after(10, show)

    # Sections of the detail panel, in display order: (key, menu label).
    DETAIL_SECTIONS = [("title", "Title"), ("authors", "Authors"),
                       ("yearvenue", "Year / Venue"), ("doi", "DOI"), ("tags", "Tags"),
                       ("cites", "Citations"), ("notes", "Notes"),
                       ("related", "Related papers")]

    def _build_detail(self, parent):
        wrap = ttk.Frame(parent, padding=(20, 22, 20, 14), style="Panel.TFrame")
        wrap.pack(fill="both", expand=True)
        self._detail_wrap = wrap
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
        self.hero_meta.pack(anchor="w", pady=(8, 14))
        wrap.bind("<Configure>", lambda e: [w.configure(wraplength=max(e.width - 40, 120))
                                            for w in (self.hero_title, self.hero_authors)])

        def section(key):
            f = ttk.Frame(wrap, style="Panel.TFrame")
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
        RoundButton(act, "Open PDF", command=self.open_current_pdf, kind="accent",
                    bg=self.P["panel"]).pack(side="left")
        RoundButton(act, "Save", command=self.save_current,
                    bg=self.P["panel"]).pack(side="left", padx=6)
        RoundButton(act, "Finder", command=self.reveal_current,
                    bg=self.P["panel"]).pack(side="left")
        self.src_var = tk.StringVar(value="")
        ttk.Label(wrap, textvariable=self.src_var, style="PanelMuted.TLabel",
                  font=theme.F["small"]).pack(side="bottom", anchor="w", pady=(8, 8))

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
        """Turn the right-hand detail panel on/off (◨ button, ⌘I, View menu).
        Selecting a paper never opens it by itself."""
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

    def _place_sashes(self):
        """Sidebar ~230 px, detail panel ~340 px (less in a very small window)."""
        o = self._outer
        o.update_idletasks()
        total = o.winfo_width()
        o.sashpos(0, 230)
        if len(o.panes()) == 3:
            o.sashpos(1, max(total - min(360, int(total * 0.34)), 230 + 300))

    def _build_menu(self):
        top = self.winfo_toplevel()
        menubar = tk.Menu(top)
        view = tk.Menu(menubar, tearoff=0)
        view.add_checkbutton(label="Detail panel", variable=self._detail_shown,
                             command=self.toggle_detail, accelerator="Cmd+I")
        view.add_separator()
        for key, label in self.DETAIL_SECTIONS:
            view.add_checkbutton(label=label, variable=self._section_vars[key],
                                 command=self._toggle_section)
        menubar.add_cascade(label="View", menu=view)
        settings = tk.Menu(menubar, tearoff=0)
        settings.add_command(label="OpenAlex API key…", command=self.set_openalex_key)
        menubar.add_cascade(label="Settings", menu=settings)
        top.config(menu=menubar)
        for seq in ("<Command-i>", "<Command-I>", "<Control-i>"):
            top.bind_all(seq, lambda e: self.toggle_detail(e))

    def _field(self, parent, label):
        label = re.sub(r"\s*\(.*\)$", "", label).upper()      # "AUTHORS"
        ttk.Label(parent, text=label, style="Section.TLabel").pack(anchor="w", pady=(0, 3))
        e = ttk.Entry(parent)
        e.pack(fill="x")
        return e

    # ------------------------------------------------------------------
    # sidebar
    def refresh_sidebar(self):
        stats = self.lib.stats()
        sections = [("Library", [("all", "♫", "All Papers", stats["papers"]),
                                 ("discover", "✦", "Discover", None),
                                 ("add", "＋", "Add from URL", None)]),
                    ("Categories", [(f"cat::{n}", "≡", n.replace("_", " "), c)
                                    for n, c in self.lib.categories()])]
        tags = self.lib.all_tags()
        if tags:
            sections.append(("Tags", [(f"tag::{n}", "#", n.replace("Lab: ", ""), c)
                                      for n, c in tags]))
        authors = self.lib.all_authors(order="count")[:150]
        if authors:
            sections.append(("Authors…", [(f"auth::{n}", "●", n, c) for n, c in authors]))
        self.side.set_items(sections)
        if self.side.selected is None:
            self.side.select("all")

    def _set_filter(self, cat=ALL, tag=None, author=None):
        self.cat_filter, self.tag_filter, self.author_filter = cat, tag, author
        if cat != ALL:
            self.view_title.set(cat.replace("_", " "))
        elif tag:
            self.view_title.set(tag.replace("Lab: ", ""))
        elif author:
            self.view_title.set(author)
        else:
            self.view_title.set("All Papers")

    def _on_sidebar_pick(self, sel):
        if sel == "discover":
            self.open_discover()
            return
        if sel == "add":
            self.add_from_url()
            return
        if self._add_view is not None:
            self.close_add_view(go_back=False)
        self._last_lib_side = sel
        self._show_library_view()
        if sel == "all":
            self._set_filter()
        elif sel.startswith("cat::"):
            self._set_filter(cat=sel[5:])
        elif sel.startswith("tag::"):
            self._set_filter(tag=sel[5:])
        elif sel.startswith("auth::"):
            self._set_filter(author=sel[6:])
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
            author=self.author_filter)
        self._populate_tree()
        self.update_status()
        if select_id:
            self._select_in_tree(select_id)
        elif self.current_id is not None and not self.tree.exists(str(self.current_id)):
            self._clear_detail()              # selection left the view

    def _populate_tree(self):
        self.tree.delete(*self.tree.get_children())
        for i, p in enumerate(self.papers):
            authors = ", ".join(p["authors"][:3])
            if len(p["authors"]) > 3:
                authors += " et al."
            title = p["title"] or p["filename"]
            tags = ("odd" if i % 2 else "even",) + (("missing",) if p["missing"] else ())
            cites = p["citations"] if p["citations"] is not None else ""
            self.tree.insert("", "end", iid=str(p["id"]),
                             values=(title, authors, p["year"] or "", cites,
                                     p["category"]),
                             tags=tags)

    def _sort_by(self, col):
        reverse = self._sort_state.get(col, False)
        self._sort_state = {col: not reverse}

        def key(p):
            if col == "title":
                return (p["title"] or p["filename"]).lower()
            if col == "authors":
                return (p["authors"][0].lower() if p["authors"] else "~")
            if col == "year":
                return p["year"] or 0
            if col == "cites":
                # Unknown citation counts sort to the bottom either direction.
                c = p["citations"]
                if c is None:
                    return -1 if reverse else float("inf")
                return c
            return p["category"].lower()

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
        self.reload_list()

    # ------------------------------------------------------------------
    # detail editor
    def _on_select(self, _evt):
        # Coalesce rapid selection changes (arrow keys held down): only the
        # last row is loaded, once the UI is idle.
        if getattr(self, "_select_job", None):
            self.after_cancel(self._select_job)
        self._select_job = self.after(40, self._load_selected)

    def _load_selected(self):
        self._select_job = None
        sel = self.tree.selection()
        if not sel:
            return
        pid = int(sel[0])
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
        for e in (self.d_title, self.d_authors, self.d_year, self.d_venue, self.d_doi,
                  self.d_tags):
            self._set_entry(e, "")
        self.d_notes.delete("1.0", "end")
        self.rel_list.delete(0, "end")
        self.cite_var.set("Citations: —")
        self.src_var.set("")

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
        src = p["meta_source"] or "?"
        miss = "  ⚠ file missing" if p["missing"] else ""
        self.src_var.set(f"{p['filename']}  ·  metadata: {src}{miss}")
        self._set_cite_label(p)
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
            + (f"  ·  {s['missing']} missing" if s["missing"] else ""))

    def rescan(self):
        """Scan in a worker thread; marshal progress to Tk through a queue.

        A fresh DB connection is opened inside the worker because SQLite
        connections are bound to the thread that created them. The main
        connection only reads the results after the worker commits.
        """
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
                        self._finish_scan(win, msg[1], None)
                        return
                    elif msg[0] == "error":
                        self._finish_scan(win, None, msg[1])
                        return
            except queue.Empty:
                pass
            self.after(120, poll)

        threading.Thread(target=worker, daemon=True).start()
        self.after(120, poll)

    def _finish_scan(self, win, res, error):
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
                self.after(0, lambda: self._apply_one_citation(pid, None, str(e)))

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

    # ---- views in the middle area: library list / Discover / Add paper ----
    def _show_view(self, name):
        views = {"library": self._libview, "discover": self._discover_view,
                 "add": self._add_view}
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

    def add_from_url(self, url=None):
        """Add a paper from a link, inside the main window (no extra window)."""
        if self._add_view is not None:
            self._add_view.discard()
            self._add_view.destroy()
        else:
            self._add_return = self._view
        self._add_view = AddPaperView(self._mid, self, url=url)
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
        self._show_view("discover")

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


class AddPaperView(ttk.Frame):
    """Paste a PDF link -> download, identify, suggest a folder -> confirm.

    Network + PDF work runs in a worker thread with its own DB connection;
    the user confirms title / category / file name before anything is filed.
    """

    def __init__(self, parent, app, url=None):
        super().__init__(parent)
        self.app = app
        self.pending = None
        self._prefill = url

        head = ttk.Frame(self, padding=(24, 18, 18, 14)); head.pack(fill="x")
        ttk.Label(head, text="Add Paper", style="H1.TLabel").pack(anchor="w")
        ttk.Label(head, text="Paste a link — the PDF is downloaded, identified and filed "
                  "into a category you confirm.", style="Sub.TLabel").pack(anchor="w")

        frm = ttk.Frame(self, padding=(24, 0, 24, 12))
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="PDF LINK  (direct .pdf, arXiv abs/pdf, OpenReview forum)",
                  style="Section.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        self.url_var = tk.StringVar(value=self._prefill or self._clipboard_url())
        url_ent = ttk.Entry(frm, textvariable=self.url_var, width=70)
        url_ent.grid(row=1, column=0, columnspan=2, sticky="we", pady=(2, 8))
        url_ent.bind("<Return>", lambda e: self._fetch())
        self.fetch_btn = ttk.Button(frm, text="Fetch", command=self._fetch)
        self.fetch_btn.grid(row=1, column=2, padx=(6, 0), pady=(2, 8))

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
        cats = [c for c, _ in app.lib.categories()]
        self.cat_box = ttk.Combobox(frm, textvariable=self.cat_var, values=cats, width=30)
        self.cat_box.grid(row=5, column=1, sticky="w", pady=(10, 0))
        ttk.Label(frm, text="(pick, or type a new folder name)", style="Detail.TLabel"
                  ).grid(row=5, column=2, sticky="w", pady=(10, 0))
        self.sugg_frame = ttk.Frame(frm)
        self.sugg_frame.grid(row=6, column=1, columnspan=2, sticky="w", pady=(4, 0))

        ttk.Label(frm, text="File name").grid(row=7, column=0, sticky="w", pady=(10, 0))
        ttk.Entry(frm, textvariable=self.file_var, width=70).grid(
            row=7, column=1, columnspan=2, sticky="we", pady=(10, 0))

        btns = ttk.Frame(frm)
        btns.grid(row=8, column=0, columnspan=3, sticky="w", pady=(18, 0))
        self.save_btn = ttk.Button(btns, text="Save to library", command=self._save,
                                   state="disabled", style="Accent.TButton")
        self.save_btn.pack(side="left")
        ttk.Button(btns, text="Cancel", command=self._cancel).pack(side="left", padx=(8, 0))
        frm.columnconfigure(1, weight=1)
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
        if not url:
            return
        if self.pending:                      # re-fetch: drop the old download
            importer.discard(self.pending)
            self.pending = None
        self.fetch_btn.config(state="disabled")
        self.save_btn.config(state="disabled")
        q = queue.Queue()
        app = self.app

        def worker():
            try:
                wl = db.Library(app.lib.db_path, app.lib.root)
                try:
                    p = importer.fetch(url, wl, progress=lambda m: q.put(("msg", m)))
                finally:
                    wl.close()
                q.put(("ok", p))
            except importer.ImportError_ as e:
                q.put(("err", str(e)))
            except Exception as e:            # unexpected: still tell the user
                q.put(("err", f"{type(e).__name__}: {e}"))

        def poll():
            try:
                while True:
                    kind, val = q.get_nowait()
                    if kind == "msg":
                        self.status.set(val)
                    elif kind == "ok":
                        self._show(val)
                        return
                    else:
                        self.status.set("⚠ " + val)
                        self.fetch_btn.config(state="normal")
                        return
            except queue.Empty:
                pass
            if self.winfo_exists():
                self.after(120, poll)

        threading.Thread(target=worker, daemon=True).start()
        self.after(120, poll)

    def _show(self, p):
        if not self.winfo_exists():
            importer.discard(p)
            return
        self.pending = p
        self.fetch_btn.config(state="normal")
        self.title_var.set(p.title or "")
        a = p.authors or []
        self.auth_lbl.config(text=", ".join(a[:8]) + (f" … (+{len(a) - 8})" if len(a) > 8 else "")
                             or "—")
        self.cat_var.set(p.category)
        self.file_var.set(p.filename)
        for w in self.sugg_frame.winfo_children():
            w.destroy()
        if p.suggestions:
            ttk.Label(self.sugg_frame, text="Suggested:", style="Detail.TLabel").pack(side="left")
            for cat, score in p.suggestions[:3]:
                ttk.Button(self.sugg_frame, text=f"{cat} {score:.0%}",
                           command=lambda c=cat: self.cat_var.set(c)).pack(side="left", padx=2)
        src = ("verified online (" + p.meta_source + ")"
               if p.meta_source in ("OpenAlex", "Semantic Scholar")
               else "from the PDF only — online lookup found no confident match "
                    "(use ↻ Fetch later to retry)")
        msg = f"Metadata {src}."
        if p.duplicate:
            msg += f"\n⚠ Looks like you already have this: {p.duplicate['relpath']}"
        self.status.set(msg)
        self.save_btn.config(state="normal")
        # keep the file name in step with title edits until the user edits it
        self._auto_name = p.filename
        if not getattr(self, "_traced", False):
            self.title_var.trace_add("write", lambda *_: self._title_changed())
            self._traced = True

    def _title_changed(self):
        if self.file_var.get() == self._auto_name:
            self._auto_name = importer.make_filename(self.title_var.get(), "paper.pdf")
            self.file_var.set(self._auto_name)

    def _save(self):
        p = self.pending
        if not p:
            return
        p.title = self.title_var.get().strip() or p.title
        p.category = self.cat_var.get().strip()
        p.filename = self.file_var.get().strip() or p.filename
        try:
            pid = importer.commit(p, self.app.lib)
        except importer.ImportError_ as e:
            messagebox.showwarning("Cannot save", str(e), parent=self)
            return
        except OSError as e:
            messagebox.showerror("Cannot save", f"Could not move the file:\n{e}", parent=self)
            return
        self.pending = None
        self.app.close_add_view(go_back=False)
        self.app.refresh_sidebar()
        self.app.goto_paper(pid)
        self.app.update_status()
        self.app.status_var.set(f"Added to {p.category}/")

    def discard(self):
        if self.pending:
            importer.discard(self.pending)
            self.pending = None

    def _cancel(self):
        self.app.close_add_view()


class DiscoverView(ttk.Frame):
    """Recent arXiv papers from followed people / groups, minus what you have.
    Shown inside the main window in place of the paper list."""

    PERIODS = [("3 months", 3), ("6 months", 6), ("12 months", 12), ("24 months", 24)]
    SORTS = [("Newest", "newest"), ("Closest to my library", "relevant")]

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
        self.sort = tk.StringVar(value="Newest")
        sb = ttk.Combobox(btns, textvariable=self.sort, state="readonly", width=18,
                          values=[s for s, _ in self.SORTS])
        sb.pack(side="left", padx=3)
        sb.bind("<<ComboboxSelected>>", lambda e: self.reload())
        RoundButton(btns, "↻ Refresh", command=self.refresh,
                    tooltip="Fetch recent papers from arXiv").pack(side="left", padx=3)

        pw = ttk.Panedwindow(self, orient="horizontal")
        pw.pack(fill="both", expand=True, padx=(16, 0))
        # left: follows
        left = ttk.Frame(pw, width=250)
        ttk.Label(left, text="FOLLOWING", style="Section.TLabel").pack(anchor="w", pady=(0, 4))
        self.ftree = ttk.Treeview(left, show="tree", selectmode="browse")
        self.ftree.pack(fill="both", expand=True)
        self.ftree.bind("<<TreeviewSelect>>", lambda e: self.reload())
        self.ftree.bind("<Double-1>", self._toggle_follow)
        fb = ttk.Frame(left); fb.pack(fill="x", pady=(6, 2))
        RoundButton(fb, "+ Follow", command=self._add_follow, height=26, padx=10,
                    font=theme.F["small"]).pack(side="left")
        RoundButton(fb, "Remove", command=self._remove_follow, height=26, padx=10,
                    font=theme.F["small"]).pack(side="left", padx=4)
        ttk.Label(left, text="Double-click: follow / pause\n✓ followed  ○ paused  + suggested",
                  style="Sub.TLabel", font=theme.F["small"]).pack(fill="x", pady=(2, 8))
        pw.add(left, weight=0)
        # right: works
        right = ttk.Frame(pw, padding=(12, 0, 0, 0))
        cols = ("title", "who", "date", "cat")
        tf = ttk.Frame(right); tf.pack(side="top", fill="both", expand=True)
        self.wtree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="browse")
        theme.zebra(self.wtree)
        for c, (label, w) in {"title": ("TITLE", 380), "who": ("FOLLOWED", 150),
                              "date": ("DATE", 86), "cat": ("ARXIV", 64)}.items():
            self.wtree.heading(c, text=label, anchor="center" if c in ("date", "cat") else "w")
            self.wtree.column(c, width=w, minwidth=40,
                              anchor="center" if c in ("date", "cat") else "w",
                              stretch=(c in ("title", "who")))
        vsb = ttk.Scrollbar(tf, orient="vertical", command=self.wtree.yview)
        self.wtree.configure(yscroll=vsb.set)
        self.wtree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.wtree.bind("<<TreeviewSelect>>", self._on_work_soon)
        self.wtree.bind("<ButtonPress-1>", self._note_press, add="+")
        self.wtree.bind("<Double-1>", self._double)
        # selected paper: title, authors, abstract, actions
        # fixed height: a different abstract length must not resize (and so
        # fully re-layout) the 300+ row table on every click
        card = ttk.Frame(right, padding=(4, 10, 12, 12), height=230)
        card.pack(fill="x")
        card.pack_propagate(False)
        # one read-only Text widget instead of three wrapping labels: Text
        # wraps lazily and updates far faster than re-measured labels
        P = theme.P
        self.card_text = tk.Text(card, wrap="word", height=6, bd=0, highlightthickness=0,
                                 padx=0, pady=0, bg=P["bg"], fg=P["text"], cursor="arrow",
                                 font=theme.F["body"], takefocus=0)
        self.card_text.tag_configure("title", font=theme.F["h2"], spacing3=4)
        self.card_text.tag_configure("authors", foreground=P["muted"], spacing3=8)
        self.card_text.pack(fill="both", expand=True)
        self._set_card("Select a paper", "", "")
        wb = ttk.Frame(card)
        wb.pack(anchor="w", side="bottom", fill="x", before=self.card_text, pady=(6, 0))
        RoundButton(wb, "＋ Add to library", command=self._add_to_library,
                    kind="accent").pack(side="left")
        RoundButton(wb, "Open page", command=self._open_page).pack(side="left", padx=6)
        pw.add(right, weight=1)

        self.populate_follows()
        self.reload()
        if self.lib.get_meta("discover_refreshed") is None:
            self.after(200, self.refresh)        # first open: fetch automatically
        else:
            ago = (time.time() - float(self.lib.get_meta("discover_refreshed"))) / 3600
            self.status.set(f"{len(self.rows)} papers not in your library  ·  "
                            f"updated {ago:.0f} h ago")

    # ---- follows panel ----
    def populate_follows(self):
        sel = self.ftree.selection()
        self.ftree.delete(*self.ftree.get_children())
        self.ftree.insert("", "end", iid="all", text="Everyone you follow", open=True)
        groups = {}
        for f in discover.follows(self.lib):
            g = groups.get(f["grp"])
            if g is None:
                g = groups[f["grp"]] = self.ftree.insert("", "end", iid=f"g::{f['grp']}",
                                                         text=f["grp"], open=True)
            mark = "✓" if f["enabled"] else "○"
            self.ftree.insert(g, "end", iid=f"f::{f['id']}", text=f"{mark} {f['name']}")
        sugg = discover.library_author_suggestions(self.lib)
        if sugg:
            g = self.ftree.insert("", "end", iid="sugg", text="Suggested from your library",
                                  open=False)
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
        name = simpledialog.askstring("Follow someone",
                                      "Researcher name (as on their papers):", parent=self)
        if not name or not name.strip():
            return
        grp = simpledialog.askstring("Group", "Group label (e.g. a lab name):",
                                     initialvalue="Custom", parent=self) or "Custom"
        discover.add_follow(self.lib, name, grp)
        self.populate_follows()
        self.status.set(f"Following {name.strip()} — Refresh to fetch their papers.")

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
    def reload(self):
        key = dict(self.SORTS).get(self.sort.get(), "newest")
        self.rows = discover.recommendations(self.lib, self._selected_follow_ids(), key)
        names = {f["id"]: f["name"] for f in discover.follows(self.lib)}
        self.wtree.delete(*self.wtree.get_children())
        for i, r in enumerate(self.rows[:1000]):
            who = ", ".join(names[x] for x in r["followed"] if x in names)
            self.wtree.insert("", "end", iid=str(i), tags=("odd" if i % 2 else "even",),
                              values=(r["title"], who, r["pub_date"] or "",
                                      r["category"] or ""))
        if self.rows or self.lib.get_meta("discover_refreshed"):
            self.status.set(f"{len(self.rows)} papers not in your library")

    def _current(self):
        sel = self.wtree.selection()
        return self.rows[int(sel[0])] if sel else None

    def _set_card(self, title, authors, summary):
        t = self.card_text
        t.configure(state="normal")
        t.delete("1.0", "end")
        t.insert("end", title + "\n", "title")
        if authors:
            t.insert("end", authors + "\n", "authors")
        t.insert("end", summary)
        t.configure(state="disabled")

    def _note_press(self, e):
        self._cur_press_row = self.wtree.identify_row(e.y)

    def _double(self, e):
        # open only when both clicks hit the same row: two quick clicks on
        # different rows are two selections, not a double-click
        # (the 2nd press goes to <Double-1> only, so _cur_press_row is the 1st)
        row = self.wtree.identify_row(e.y)
        if row and row == getattr(self, "_cur_press_row", None):
            self._open_page()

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
            summ = " ".join((r.get("summary") or "").split())
            self._set_card(r["title"], a[:250] + ("…" if len(a) > 250 else ""),
                           summ[:900] + ("…" if len(summ) > 900 else ""))

    def _open_page(self):
        r = self._current()
        if r:
            import webbrowser
            webbrowser.open(r["abs_url"] or r["pdf_url"])

    def _add_to_library(self):
        r = self._current()
        if not r:
            return
        self.app.add_from_url(r["pdf_url"] or r["abs_url"])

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
    """Aggregated view of the works your papers cite, ranked by how many of
    your papers cite each one. Build the index from OpenAlex on demand."""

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


def main():
    from tkinter import filedialog

    win = tk.Tk()
    win.withdraw()

    # The frozen .app may not know where the papers live yet (it can't assume its
    # own location, since a signed app can't sit in an iCloud-synced folder).
    root_dir = config.library_root()
    if not root_dir or not os.path.isdir(root_dir):
        messagebox.showinfo(
            "Choose your papers folder",
            "Select the folder that contains your category sub-folders of PDFs.")
        root_dir = filedialog.askdirectory(title="Choose your papers folder")
        if not root_dir:
            win.destroy()
            return
        config.set_library_root(root_dir)

    dbp = config.db_path()
    lib = db.Library(dbp, root_dir)

    win.deiconify()
    win.title(f"PaperLibrary — {root_dir}")
    win.geometry("1180x720")
    app = App(win, lib)

    # First run with an empty DB: offer to scan immediately.
    if lib.stats()["papers"] == 0:
        win.after(300, lambda: app.rescan()
                  if messagebox.askyesno(
                      "Welcome to PaperLibrary",
                      f"No papers indexed yet.\n\nScan\n{root_dir}\nfor PDFs now?")
                  else None)

    win.protocol("WM_DELETE_WINDOW", lambda: (lib.close(), win.destroy()))
    win.mainloop()


if __name__ == "__main__":
    main()
