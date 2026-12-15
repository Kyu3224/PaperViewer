# Changelog

Versions follow [Semantic Versioning](https://semver.org): MAJOR.MINOR.PATCH.
The version lives in `paperlib/__init__.py` (`__version__`) and is stamped
into the app's Info.plist by `build_app.sh`.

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
