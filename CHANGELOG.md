# Changelog

Versions follow [Semantic Versioning](https://semver.org): MAJOR.MINOR.PATCH.
The version lives in `paperlib/__init__.py` (`__version__`) and is stamped
into the app's Info.plist by `build_app.sh`.

## 1.6.0 — 2026-12-30

- **Highlights and notes** in the reader: select text and pick a color, or ✎ Note… to
  write something about it. Rest the pointer on a highlight to read its note, click it
  to edit; ✎ in the header lists all of them, and "Copy to notes" puts them into the
  paper's Notes. They are kept in the library database: the PDF file is not changed
  (and prints without them).
- **All Notes** in the sidebar, below Collections: the notes of every paper in one list,
  with search. Click one to open the paper at that place; "All highlights" also lists
  the ones without a note.
- **Automatic backup** of the library database, once a day, the last 14 kept. File →
  Library Backup: back up now, restore, or show the backups in Finder.
- **Print** a paper: ⌘P, File → Print…, right-click → Print…, or the Print button in
  the reader. Opens the macOS print dialog.
- **Add Paper stays open** after saving, so you can paste the next link or drop more
  PDFs right away. Press Done to go back, or "Show in library" to see the new paper.
  Papers added from Discover or Read Next still take you on as before.

## 1.5.1 — 2026-12-20

- PaperLibrary is now licensed under the **GNU AGPL-3.0** (see LICENSE), the license of
  PyMuPDF, which it is built on. About PaperLibrary links to the source code.

## 1.5.0 — 2026-12-20

- **Share papers**: select papers (⌘-click, ⇧-click, ⌘A) and press **↑ Export** next
  to Add Paper (or right-click → Export, ⌘E). They go into one `.paperlib` file with
  the PDFs, titles, authors, categories, tags and links; your notes only if you tick
  "Include my notes".
- **Import** with **↓ Import** (⇧⌘O) or by double-clicking a `.paperlib` file. Papers
  you already have (same DOI, nearly the same title, or the very same PDF) are listed
  but not ticked; new ones are copied into the category folder they had. Papers
  already in the library are never changed.
- **Collections**: lists of papers for a project, a talk or a reading list, apart
  from the folders. Make one with ＋ New Collection in the sidebar and pick its color;
  add papers by dragging them onto it, or right-click → Add to Collection… (⌘K).
  Each paper shows a dot in the color of every collection it is in. Right-click a
  collection (or ⋯ next to its title) to recolor, rename, delete or export it; an
  exported collection arrives as a collection on the other side.
- **BibTeX**: right-click → Copy BibTeX, or the BibTeX format in the Export window,
  for a .bib file. arXiv papers get their eprint number.
- **Find Duplicates** (File menu): papers in the library more than once (same DOI,
  nearly the same title, or an identical PDF). Keep This One copies the others' tags,
  notes, collections and links over and moves their PDFs to the Trash; Not
  Duplicates hides a group for good (a paper and its supplementary, say).
- **More project pages and GitHub links are found**: the whole paper is read, not
  just the first two pages, so links in footnotes, "Code availability" or at the end
  count when the text says they are the paper's own. Links printed with a space or
  hidden characters, behind words like "this site" or after "Page:" work too, and
  e-mail addresses are no longer taken for web pages. Papers without an arXiv number
  are looked up online by their exact title; the authors' own link replaces an
  unofficial one. Papers still missing a link are searched again once, and online
  every 30 days. Links you edited stay as they are.
- Most-referenced works moved to View → Most-Referenced Works…; Discover is on Home
  and in the sidebar.
- Right-click menus work again in the paper table and the sidebar, and selecting
  several papers no longer draws a black frame around one of them.

## 1.4.0 — 2026-12-16

- **Several categories per paper**: a main one (the folder the PDF is in) and up
  to two further ones. The sidebar lists a paper under each of them. Change them
  with right-click → Categories… or in Details; a new main category moves the
  PDF and keeps its notes, tags and links.
- The sidebar lists the categories and tags with the most papers first.
- **Better category suggestions**: describe what belongs in each category under
  Settings → Category Descriptions…; Claude files new papers by that, also looks
  at the most similar papers you have, and suggests further categories.
- **Where papers come from**: when you add a paper, Claude reads the affiliations
  and fills in a tag such as "Lab: ETH RSL"; you can change it before saving.
  Tags without a paper disappear.

## 1.3.0 — 2026-12-16

- **Change the papers folder**: Settings → Change Papers Folder…. Every folder
  has its own library, so notes, favorites and tags are back when you return to
  it; a folder that was moved or renamed keeps its library.
- **Sort loose PDFs**: when the chosen folder has PDFs outside any category
  folder, Claude can suggest categories and file them. You review and change the
  plan before any file moves. Also under Settings → Sort Loose PDFs into
  Categories…, with Settings → Undo Last Sort….
- **Read next**: Claude picks the references most worth reading from the paper
  you are in and says why. Every title is checked against the PDF's own
  reference list; add a pick to the library with one click. In the reader's
  Claude panel, in Details and in the right-click menu.
- Titles with words like "for" or "the" are found on arXiv again; the Send
  button no longer disappears when the Claude panel is narrow.

## 1.2.0 — 2026-12-16

- **Add from File**: drop PDFs (several at once) on Add Paper → From File, or
  click to choose them. Claude reads the first pages, fills in the metadata and
  picks a category; an online match wins where there is one. Review each paper
  or use "Save all ready". Files are copied, duplicates are flagged and left
  out of "Save all".
- **Add Paper**: one tile on Home, with From URL / From File inside; shows year,
  venue and DOI under the authors.
- **Project page and GitHub links**: PAGE and CODE columns in the paper list
  (click to open), buttons in the detail panel and the right-click menu. Read
  from each PDF's first two pages; arXiv papers still missing one are looked up
  on Hugging Face Papers (marked "?", may be unofficial). Type or correct them
  in Details (then Save) or with right-click → "Edit Links…".
- **Details** scrolls when the window is too low to show every field; title and
  authors give way so the link and category columns stay in view.
- **Hide the sidebar**: ◧ next to Search, ⌘B or View → Sidebar. The choice is
  remembered; ⌘F in the library brings it back.
- **Resize the Claude panel** in the reader: drag its left edge; the width is
  remembered, double-click resets it.

## 1.0.0 — 2026-12-16

First versioned release.

- **Home**: library size, continue reading where you left off (progress, last read, Claude
  questions), shortcuts to All Papers / Discover / Add from URL, recently added.
- **Sidebar**: Home / All Papers / Discover / Favorites, then Categories /
  Tags / Authors as tabs.
- **Favorites**: ★ column in the library (click to toggle), ★ in the reader
  and detail panel, Favorites list in the sidebar and on Home.
- **Delete papers**: Delete button, right-click menu or ⌘⌫ — asks first, then
  moves the PDF to the Trash (Finder can put it back).
- **App icon**: original red-pink icon (`assets/make_icon.py`).
- **Reader**: native macOS PDF view (PDFKit) — Retina-sharp, pinch to zoom,
  trackpad panning. Select text for Explain / Ask / Copy; "This page" and
  "This view" (what is on screen) send images to Claude; ⌘F search;
  conversations, position and zoom saved per paper; "Save to notes".
  Claude answers in Korean by default (Settings → Claude answers in).
- **Claude**: category suggestions (existing or new category) and metadata read
  from the PDF when online lookup fails; uses the installed Claude Code, or an
  API key.
- **Add Paper**: form appears as soon as metadata is in; rate-limit aware
  lookups with free arXiv / Crossref DOI finders.
- **Discover**: follow researchers (Google Scholar links), main-figure previews,
  owned / downloaded status.
- Built with Python 3.13 / Tk 9 (Tk 8.6.12 dropped clicks on macOS).
- Library table with local / iCloud status, detail panel, citations,
  references and relations.
