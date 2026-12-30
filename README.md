# PaperLibrary

A lightweight, offline, Mendeley/Zotero-style manager for your folder of robotics
& machine-learning papers. It indexes the PDFs you already have organised in
category folders, extracts each paper's title/authors/year, and lets you browse,
search, tag, annotate, and **link papers to each other** — all in a single
desktop window.

**It never moves, renames, or modifies your PDF files.** Everything (metadata,
tags, notes, relations) lives in a separate SQLite database
(`PaperLibrary/library.db`), keyed by each file's path. Re-scanning is safe and
never overwrites edits you've made by hand.

## What it does

**Version 1.5.0** — see [CHANGELOG.md](CHANGELOG.md). The app opens on **Home**:
continue reading where you left off, or jump to All Papers, Discover or Add
Paper (from a URL or from files). The sidebar shows Categories / Tags / Authors as tabs.


- **Scans** every category folder under the library root and finds all PDFs.
- **Extracts metadata** per paper, best-effort and offline:
  - title — from the PDF's embedded title, else the largest-font text on page 1,
    else a cleaned-up version of the filename;
  - authors — from embedded metadata or the author line(s) under the title;
  - year, DOI, venue (arXiv detected), and an abstract snippet.
- **Sorts loose PDFs** — Settings → **Change Papers Folder…** (or **Sort Loose
  PDFs into Categories…**) offers to file PDFs that are in no category folder.
  Claude gets each title, file name and the abstract or first lines, and suggests
  folders; nothing moves until you approve the plan, and **Undo Last Sort…** puts
  the files back. Each papers folder keeps its own notes, favorites and tags.
- **Read next** — in the reader's Claude panel, Details or the right-click menu:
  Claude picks the 5–8 references most worth reading after this paper and says
  why. It gets the paper's text, its reference list and your library's titles;
  picks that are not in the PDF's reference list are dropped. **+ Add** finds the
  PDF on arXiv, or opens the paper's web page. Results are kept per paper.
- **Browse & sort** — pick a category, **author**, or tag (or "All") on the left;
  the paper table sorts alphabetically by title by default. Click any column
  header (Title, Authors, Year, **Cites**, Category) to sort by it.
- **Browse by author** — the sidebar lists every author (most prolific first);
  click one to see all of their papers.
- **Citation counts (online)** — "⬇ Update citations" fetches each paper's
  citation count from **OpenAlex** (with **Semantic Scholar** as a fallback),
  matching by DOI or title. Then sort the table by the **Cites** column. Each
  paper also has a "↻ Fetch" button to update just that one. Works whenever you
  have internet; it also backfills missing year/DOI/venue when confident.
- **Most-referenced works** — View → Most-Referenced Works… builds an index of the works
  your papers *cite* (via OpenAlex's reference lists) and ranks them by **how
  many of your papers cite each one**. Identical references collapse into a
  single counted row, so you can see which papers your collection leans on most.
  Click a row to see exactly which of your papers cite it (and jump to them);
  references that are themselves in your library are flagged ★.
- **Search** across titles, authors, filenames, and venues as you type.
- **Edit metadata** in the right-hand panel and **Save** — your corrections stick
  across rescans.
- **Categories** — each paper has a main category (its folder) and up to two
  further ones (stored in the database only); the sidebar shows it under each.
  Right-click → **Categories…** changes them; a new main category moves the PDF
  and keeps its notes and tags. Settings → **Category Descriptions…** says what
  belongs in each category, which Claude files new papers by.
- **Tags** — add comma-separated tags; they appear as filters in the sidebar.
  New papers get a tag for the lab, university or company they come from
  ("Lab: ETH RSL"), which Claude reads off the first page.
- **Relations** — link any two papers with a typed relationship
  (`extends`, `cites`, `compares`, `supersedes`, …) and jump between them.
- **Open PDF** (double-click a row) or **reveal in Finder**. If iCloud has
  offloaded a PDF ("Optimize Mac Storage"), selecting the row starts pulling it
  down in the background so opening it is quick.
- **＋ Add from URL** — paste a PDF link (a direct `.pdf`, an arXiv `abs`/`pdf`
  page, an OpenReview forum link, or a bare arXiv id). PaperLibrary downloads
  it, checks it really is a PDF, reads title/authors (verified online when
  possible), and **suggests a category from your own library**: the paper is
  compared (TF-IDF) with everything you have already filed, and the folders of
  the most similar papers are offered as one-click choices. You confirm the
  title, folder (or type a new one) and file name before it is saved; possible
  duplicates are flagged.
- **⇣ Add from File** — drop one or more PDFs from Finder (or click to choose
  them). Each is identified in the background: Claude reads the first two pages
  for title, authors, year, venue and DOI and picks a category; a verified
  online record takes precedence and adds the citation count. Check each paper
  and save it, or press **Save all ready**. The files are *copied* into the
  library; the originals are left alone. Drag and drop needs
  `pyobjc-framework-Quartz`; without it, use the file chooser. Sent to Claude
  per paper: title, authors, abstract, the text of the first two pages, your
  category names and descriptions, lab tags and example titles (off when "Ask Claude…" is off in Settings).
- **✨ Discover** — recent papers from researchers and groups you follow
  (ETH RSL, KAIST, MIT, Berkeley, Stanford, CMU, NVIDIA GEAR, … seeded on first
  use; add or pause anyone, or follow the authors you read most from
  "Suggested from your library"). Uses the free arXiv API (no key, no quota),
  limited to robotics/ML categories, newest first or "closest to my library";
  papers you already have are hidden, and "＋ Add to library" files one in a
  click via the URL importer.
- **Settings → OpenAlex API key** (optional) — OpenAlex now gives key-less
  clients only a small shared daily budget; a free personal key avoids
  "daily limit" errors when updating citations.
- **Project page & GitHub** — the PAGE (↗) and CODE (`</>`) columns open a
  paper's own links in the browser; also in the detail panel and right-click
  menu. They are found in the background in the PDF: anywhere on the first two
  pages, further on where the text says the link is the paper's own ("our code
  is available at …"). For papers that still lack one, the arXiv id (or the
  title, when the PDF has no id) is sent to Hugging Face's public Papers API,
  again every 30 days; those results can be someone else's
  re-implementation and carry a "?" in the detail panel. Fix or add links in
  the detail panel (then Save) or with right-click → "Edit Links…"; edited links are never changed automatically.
- **Share papers** — select papers (⌘-click / ⇧-click / ⌘A) and press **↑ Export**
  next to Add Paper (or right-click → **Export N Papers…**, File → Export Selected Papers…, ⌘E) to write one
  `.paperlib` file with the PDFs and their metadata. The other person imports it
  with **↓ Import**, File → Import Papers… (⇧⌘O) or a double-click; papers they already have
  (same DOI, nearly the same title, or an identical PDF) are flagged and not ticked.
- **Collections** — sidebar → ＋ New Collection; drag selected papers onto a collection in
  the sidebar (or onto ＋ New Collection), or right-click → Add to Collection… (⌘K). A collection is a list apart from the folders (a project, a talk); right-click
  it (or ⋯ by its title) to recolor, rename, delete or export it. Papers show a dot in
  the color of each collection they are in. An exported collection arrives as a collection.
- **BibTeX** — right-click → Copy BibTeX, or the BibTeX format in the Export window.
- **Highlights** — in the reader, select text and pick a color or ✎ Note…; rest the
  pointer on a highlight to read its note, click it to edit, ✎ lists them all. Stored in the library database, never in
  the PDF; not included in printouts or `.paperlib` exports.
- **All Notes** — in the sidebar below Collections: notes on highlights and the papers' Notes,
  grouped by paper and searchable; click one to go there, Copy takes the list as text.
- **Backups** — the library database (tags, notes, highlights, collections, Claude
  conversations; not the PDFs) is copied once a day to
  `~/Library/Application Support/PaperLibrary/backups/auto`, the last 14 are kept.
  File → Library Backup → Restore from Backup… goes back to one; the current state is saved first.
- **Print** — ⌘P, File → Print…, right-click → Print…, or Print in the reader opens the
  macOS print dialog for the paper.
- **Find Duplicates** — File → Find Duplicates… lists papers that are in the library
  twice (same DOI, near-identical title, identical PDF); keep one and the others' tags,
  notes, collections and links are merged into it, their PDFs go to the Trash.
- **Show/hide the sidebar** with ◧ (next to Search) or ⌘B; a narrow strip with
  the same button stays on the left to bring it back.
- **Show/hide the detail panel** with ◨ Details or ⌘I; the **View** menu also
  turns individual fields (Title, Authors, DOI, Notes, …) on or off. The choice
  is remembered.
- **Online metadata with verification** — "Update citations" / "↻ Fetch" also
  replace heuristic titles and authors with the OpenAlex / Semantic Scholar
  record, but only when that record's authors appear on the PDF's first page.
  Titles or authors you edit by hand are locked and never overwritten.

### A note on citation counts

Google Scholar has no public API and blocks scrapers, so PaperLibrary uses two
free, key-less scholarly databases instead: **OpenAlex** (`cited_by_count`,
queried first) and **Semantic Scholar** (`citationCount`, used as a fallback).
Counts come from these sources and will differ somewhat from Scholar's. A paper
is only updated when its DOI matches or its title matches a result closely
enough — otherwise its count is left blank rather than guessed.

The **Most-referenced** index uses OpenAlex's `referenced_works` (the list of
works each paper cites), deduplicated by OpenAlex id so identical references
across papers are counted together. OpenAlex's reference coverage is good for
published papers but partial for some preprints, so a few papers contribute no
references — the window shows how many of your papers were successfully indexed.

## Download the app

Get `PaperLibrary-<version>-macOS-arm64.dmg` from
[Releases](https://github.com/Kyu3224/PaperViewer/releases/latest), open it and
drag PaperLibrary to Applications. No Python needed. Apple Silicon Macs only;
the release notes give the minimum macOS version.

The app is not notarized by Apple, so macOS blocks it the first time: open it
once, then **System Settings → Privacy & Security → Open Anyway**. On first
launch it asks for your papers folder (one sub-folder per category, or just
PDFs for Claude to sort).

## Run it (from source — easiest)

```bash
cd PaperLibrary
./run.command        # or double-click run.command in Finder
```

The first launch creates a virtual environment, installs PyMuPDF, and offers to
scan your papers. The library root is auto-detected as the parent of the
`PaperLibrary/` folder (i.e. your `Research/papers` directory).

You can also run it as a module:

```bash
.venv/bin/python -m paperlib
```

## Build a standalone .app (optional)

```bash
cd PaperLibrary
./build_app.sh
```

This produces a self-contained bundle (Python + PyMuPDF + certifi included) that
needs no install, and copies it to **`~/Applications/PaperLibrary.app`**. Open it
from there. On first launch it asks you to pick your papers folder and remembers
the choice, so the app works wherever it lives.

> **Why ~/Applications and not the papers folder?** This `Research/papers`
> directory is on an iCloud-synced location (Desktop). macOS continuously
> re-attaches Finder metadata to files there, which invalidates an app's code
> signature — a signed `.app` simply cannot stay inside an iCloud-synced folder.
> So the build signs the app in a temp directory and installs it to
> `~/Applications` (not synced), where the signature stays valid and it
> double-clicks cleanly. The app stores its database in
> `~/Library/Application Support/PaperLibrary/` for the same reason.
>
> The app is ad-hoc signed (no paid Developer ID). Because you built it locally
> it has no download-quarantine flag and opens normally; if macOS ever balks,
> right-click → Open once.

### Publish a release

```bash
./release.sh            # build release/PaperLibrary-<version>-macOS-<arch>.dmg
./release.sh --upload   # ...and publish it on GitHub Releases
```

Bump `__version__`, add a CHANGELOG section, commit, tag `v<version>` and push
the tag first. `--upload` needs the [GitHub CLI](https://cli.github.com)
(`brew install gh`, then `gh auth login`) and refuses to publish if the app's
source differs from the tag.

**Tip:** if you don't need a packaged app, just use `run.command` — it runs from
source directly inside this folder with no signing constraints at all.

## Configuration

| Env var          | Meaning                                             |
| ---------------- | --------------------------------------------------- |
| `PAPERLIB_ROOT`  | Folder of category sub-folders to index             |
| `PAPERLIB_DB`    | Path to the SQLite database file                    |

## Project layout

```
PaperLibrary/
├── paperlib/
│   ├── db.py         # SQLite schema + data access
│   ├── metadata.py   # PDF title/author/year extraction (heuristic)
│   ├── scanner.py    # incremental, non-destructive folder sync
│   ├── enrich.py     # online citation lookup (OpenAlex / Semantic Scholar)
│   ├── labs.py       # tags for the lab / institution a paper comes from
│   ├── categories.py # change the main and further categories of a paper
│   ├── importer.py   # add from URL / file: identify, suggest a category, file it
│   ├── filedrop.py   # Finder drag and drop (AppKit)
│   ├── links.py      # project page / GitHub links (PDF, Hugging Face Papers)
│   ├── app.py        # tkinter GUI
│   └── config.py     # root / db path resolution
├── launcher.py       # entry point (source + PyInstaller)
├── run.command       # double-click launcher
├── build_app.sh      # PyInstaller packaging
└── requirements.txt
```

## Notes on extraction quality

Metadata extraction is heuristic and offline, so it gets most papers right but
not all — especially scanned PDFs or unusual title pages. The "metadata: …" line
under each paper tells you where the data came from (`pdf metadata`,
`first-page layout`, or `filename`). Anything wrong is one click away from being
fixed in the editor, and your fix is preserved on future scans.

### Claude category suggestions (optional)

If Claude Code is installed (`claude` on this Mac), the app asks it headlessly
(`claude -p`, no tools, no session saved) under the account Claude Code is
signed in with: no API key needed. Otherwise set Settings → **Claude API key**.
Toggle with Settings → **Ask Claude for category suggestions**. Claude picks an
existing category or proposes a new one, with a one-line reason; the built-in
suggestion is used if Claude is unavailable. Sent per paper: its title, authors,
abstract and first-page text, your category names and descriptions, your lab
tags, and titles of papers you have (a few per category and the most similar).

### Reader with Claude

Double-click a paper (or **Read**) to open it in the built-in reader: the PDF
on the left, a Claude panel on the right (✦ Claude toggles it, drag its left
edge to resize, double-click the edge to reset; **Preview**
still opens the system viewer). Ask anything, or use Summarize /
Contributions / Limitations / This page. Uses Claude Code if installed
(sessions live in `~/Library/Application Support/PaperLibrary/claude-chat`),
else the API key. Sent: the paper's extracted text and your questions.
On macOS the PDF is shown with PDFKit (needs `pyobjc-framework-Quartz`):
Retina-sharp, pinch to zoom, trackpad panning. Select text for Copy / Explain /
Ask…, or zoom into a figure and press "This view" to send it as an image; ⌘F
searches the paper. Without PyObjC a built-in renderer is used instead. Conversations, scroll position
and zoom are saved per paper; "Save to notes" keeps an answer in the paper's
Notes.

## License

PaperLibrary is free software under the
[GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0). You may use, study,
change and share it; if you distribute it, or a changed version, or let people use
a changed version over a network, its source code must be available to them under
the same license.

The app is built on [PyMuPDF](https://pymupdf.readthedocs.io), itself under the
AGPL-3.0. Other bundled libraries: anthropic (Apache-2.0), certifi (MPL-2.0),
PyObjC (MIT).
