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
from .reader import ReaderView
from .home import HomeView
from .trash import move_to_trash
from . import __version__
from .theme import RoundButton, Sidebar
from .db import RELATION_KINDS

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
        self._last_lib_side = "all"

        self._build_style()
        self._build_panes()
        self._build_menu()
        self.refresh_sidebar()
        self.reload_list()
        self.update_status()
        self.open_home()

    def open_home(self):
        if self._add_view is not None:
            self.close_add_view(go_back=False)
        self.side.select("home")
        if self._home_view is None:
            self._home_view = HomeView(self._mid, self)
        else:
            self._home_view.refresh()
        self._show_view("home")

    # ------------------------------------------------------------------
    def _build_style(self):
        theme.apply(self.winfo_toplevel())
        theme.enable_first_click(self.winfo_toplevel())
        theme.enable_shortcuts_any_layout(self.winfo_toplevel())
        self.P = theme.P

    def _build_header(self, parent):
        """Large title + count on the left, pill buttons on the right."""
        head = ttk.Frame(parent, padding=(24, 18, 18, 8))
        head.pack(side="top", fill="x")
        # Buttons are packed first so a narrow window clips the title, never the buttons.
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

        # One text action, the rest compact icon pills with tooltips, so the row stays narrow
        # enough to never be clipped.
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
        self._reader_view = None
        self._home_view = None
        self._view = "library"
        self._add_return = "library"
        libview = ttk.Frame(mid); libview.pack(fill="both", expand=True)
        self._libview = libview
        self._build_header(libview)
        tbl = ttk.Frame(libview, padding=(16, 0, 0, 0)); tbl.pack(fill="both", expand=True)
        cols = ("fav", "loc", "title", "authors", "year", "cites", "category")
        self.tree = ttk.Treeview(tbl, columns=cols, show="headings", selectmode="browse")
        # modest base widths (columns stretch): a wide table must not squeeze the detail panel to
        # nothing in a small window
        headings = {"fav": ("★", 30), "loc": ("", 30), "title": ("TITLE", 260),
                    "authors": ("AUTHORS", 150),
                    "year": ("YEAR", 52), "cites": ("CITES", 58),
                    "category": ("CATEGORY", 110)}
        self._sort_state = {}
        for c, (label, w) in headings.items():
            self.tree.heading(c, text=label,
                              anchor="center" if c in ("year", "cites", "loc", "fav") else "w",
                              command=lambda c=c: self._sort_by(c))
            anchor = "center" if c in ("year", "cites", "loc", "fav") else "w"
            self.tree.column(c, width=w, minwidth=26 if c in ("loc", "fav") else 40,
                             anchor=anchor,
                             stretch=(c in ("title", "authors")))
        vsb = ttk.Scrollbar(tbl, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscroll=vsb.set)
        theme.zebra(self.tree)
        self.tree.tag_configure("missing", foreground=P["faint"])
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select, add="+")
        for seq in ("<Button-2>", "<Control-Button-1>"):       # right-click menu
            self.tree.bind(seq, self._tree_menu)
        for seq in ("<Command-BackSpace>", "<Delete>"):         # ⌘⌫ deletes
            self.tree.bind(seq, self._tree_delete_key)
        # own double-click detection: lenient timing, same row (Tk's needs a fast, motionless pair
        # and missed slower trackpad double-clicks)
        self._last_row_press = (None, 0.0)
        self.tree.bind("<ButtonPress-1>", self._tree_press, add="+")
        self.tree.bind("<ButtonRelease-1>", self._tree_release, add="+")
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
                       ("yearvenue", "Year / Venue"), ("doi", "DOI"), ("tags", "Tags"),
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
        ttk.Label(wrap, textvariable=self.local_var, style="PanelMuted.TLabel",
                  font=theme.F["small"]).pack(anchor="w", pady=(0, 14))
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

    def _place_sashes(self):
        """Sidebar ~230 px, detail panel ~340 px (less in a very small window)."""
        o = self._outer
        o.update_idletasks()
        total = o.winfo_width()
        o.sashpos(0, 230)
        if len(o.panes()) == 3:
            o.sashpos(1, max(total - min(360, int(total * 0.34)), 230 + 300))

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
                "A local paper library with Discover and Claude.", parent=top))
        except tk.TclError:
            pass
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
        tab = self.lib.get_meta("side_tab", "cat") or "cat"
        sections = [("Library", [("home", "⌂", "Home", None),
                                 ("all", "♫", "All Papers", stats["papers"]),
                                 ("discover", "✦", "Discover", None),
                                 ("fav", "★", "Favorites", self.lib.favorite_count() or None)]),
                    ("::tabs", [("cat", "Categories"), ("tag", "Tags"), ("auth", "Authors")],
                     tab)]
        if tab == "tag":
            tags = self.lib.all_tags()
            sections.append(("Tags", [(f"tag::{n}", "#", n.replace("Lab: ", ""), c)
                                      for n, c in tags] or [("none", "", "No tags yet", None)]))
        elif tab == "auth":
            authors = self.lib.all_authors(order="count")[:400]
            sections.append(("Authors…", [(f"auth::{n}", "●", n, c) for n, c in authors]))
        else:
            sections.append(("Categories", [(f"cat::{n}", "≡", n.replace("_", " "), c)
                                            for n, c in self.lib.categories()]))
        self.side.set_items(sections)
        if self.side.selected is None:
            self.side.select("all")

    def _set_filter(self, cat=ALL, tag=None, author=None, fav=False):
        self.cat_filter, self.tag_filter, self.author_filter = cat, tag, author
        self.fav_filter = fav
        if fav:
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
        if sel == "add":
            self.add_from_url()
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
            author=self.author_filter, favorite=self.fav_filter)
        self._populate_tree()
        self.update_status()
        keep = select_id or self.current_id      # keep the paper being looked at
        if keep:
            self._select_in_tree(keep)
        elif self.current_id is not None and not self.tree.exists(str(self.current_id)):
            self._clear_detail()              # selection left the view

    def _populate_tree(self):
        self.tree.delete(*self.tree.get_children())
        root = self.lib.root
        self._cloud_count = 0
        for i, p in enumerate(self.papers):
            p["_loc"] = local_state(os.path.join(root, p["relpath"]))
            self._cloud_count += p["_loc"] == "cloud"
            authors = ", ".join(p["authors"][:3])
            if len(p["authors"]) > 3:
                authors += " et al."
            title = p["title"] or p["filename"]
            tags = ("odd" if i % 2 else "even",) + (("missing",) if p["missing"] else ())
            cites = p["citations"] if p["citations"] is not None else ""
            self.tree.insert("", "end", iid=str(p["id"]),
                             values=("★" if p.get("favorite") else "☆",
                                     LOCAL_MARK[p["_loc"]], title, authors,
                                     p["year"] or "", cites, p["category"]),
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
        # showing/hiding the grey placeholder writes the variable too; that reloaded the table and
        # dropped the selection, so clicks on papers seemed to be ignored now and then
        if getattr(self, "_hint_edit", False):
            return
        self.reload_list()

    # ------------------------------------------------------------------
    # detail editor
    def _tree_press(self, e):
        row = self.tree.identify_row(e.y)
        region = self.tree.identify_region(e.x, e.y)
        if row and region == "cell" and self.tree.identify_column(e.x) == "#1":
            self.toggle_favorite(int(row))           # ★ column: toggle, don't open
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
        if row and row not in self.tree.selection():
            # select right on press, without waiting for the class binding
            self.tree.selection_set(row)
            self.tree.focus(row)

    def _tree_release(self, _e):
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
        self.local_var.set("")
        for e in (self.d_title, self.d_authors, self.d_year, self.d_venue, self.d_doi,
                  self.d_tags):
            self._set_entry(e, "")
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
        """Open in the built-in reader (PDF + Claude panel)."""
        if self.current_id:
            self.open_reader(self.current_id)

    def open_reader(self, pid):
        p = self.lib.get_paper(pid)
        if not p or not os.path.exists(p["abspath"]):
            messagebox.showwarning("Not found", "The PDF file is missing on disk.")
            return
        if self._reader_view is not None:
            self._reader_view.destroy()
        else:
            self._reader_return = self._view if self._view != "reader" else "library"
        self._reader_view = ReaderView(self._mid, self, p)
        self._show_view("reader")

    def close_reader(self):
        if self._reader_view is None:
            return
        self._reader_view.destroy()
        self._reader_view = None
        back = getattr(self, "_reader_return", "library")
        if back == "home":
            self.open_home()
        elif back == "discover" and self._discover_view is not None:
            self._show_view("discover")
        elif back == "add" and self._add_view is not None:
            self._show_view("add")
        else:
            self._show_view("library")

    def _cmd_find(self, _e=None):
        if self._view == "reader" and self._reader_view is not None:
            self._reader_view.focus_find()
        elif self._view == "library":
            self._search_entry.focus_set()
        return "break"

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
        pid = int(row)
        fav = (self.lib.get_paper(pid) or {}).get("favorite")
        m = tk.Menu(self, tearoff=0)
        m.add_command(label="Read", command=lambda: self._open_row(pid))
        m.add_command(label="Open in Preview", command=self.open_current_external)
        m.add_command(label="Show in Finder", command=self.reveal_current)
        m.add_command(label="Remove from Favorites" if fav else "Add to Favorites",
                      command=lambda: self.toggle_favorite(pid))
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

    def rescan(self):
        """Scan in a worker thread; marshal progress to Tk through a queue."""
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
                 "home": self._home_view}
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
        if self._add_view is not None:
            self._add_view.discard()
            self._add_view.destroy()
        else:
            self._add_return = self._view
        self._add_view = AddPaperView(self._mid, self, url=url, title_hint=title, key=key,
                                      abstract_hint=abstract)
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
            "Used only to suggest a category when you add a paper.\n"
            "Sent to Anthropic per paper: its title and abstract, your category names\n"
            "and a few example titles from each category.\n\n"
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


class AddPaperView(ttk.Frame):
    """Paste a PDF link -> download, identify, suggest a folder -> confirm."""

    def __init__(self, parent, app, url=None, title_hint=None, key=None, abstract_hint=None):
        super().__init__(parent)
        self.app = app
        self.pending = None
        self._prefill = url
        self._title_hint = title_hint
        self._key = key                    # Discover row (arXiv id) being added
        self._abstract_hint = abstract_hint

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

    VERIFIED = ("OpenAlex", "Semantic Scholar", "Crossref")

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
            a = p.authors or []
            self.auth_lbl.config(text=", ".join(a[:8]) + (f" … (+{len(a) - 8})"
                                                         if len(a) > 8 else "") or "—")
        # take Claude's pick unless the user already chose something themselves
        if cl and cl.get("category") and self.cat_var.get() == (p.auto_category or ""):
            p.category = cl["category"]
            p.confident = True
            self.cat_var.set(p.category)
            p.auto_category = p.category
        self._render_suggestions(p)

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
        self.file_var.set(p.filename)
        p.claude_waiting = False
        if getattr(p, "claude", None) is None and not getattr(p, "claude_error", None) \
                and claude_suggest.enabled():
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
        if cl and cl.get("category"):
            p.category = cl["category"]           # Claude's pick wins
            p.confident = True
        p.auto_category = p.category
        self.cat_var.set(p.category)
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
        self.app.discover_dl(self._key, None)
        if self.pending:
            importer.discard(self.pending)
            self.pending = None

    def _cancel(self):
        self.app.close_add_view()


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


def main():
    from tkinter import filedialog

    win = tk.Tk()
    win.withdraw()

    # The frozen .app can't assume where the papers live: ask on first run.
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
