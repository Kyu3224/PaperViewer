"""Best-effort metadata extraction from a PDF.

Strategy, in order of preference:
  1. Trust the embedded PDF /Title and /Author fields when they look real.
  2. Otherwise inspect the first page: the title is usually the run of text in
     the largest font near the top; authors are the line(s) just below it.
  3. Always fall back to a human-readable title derived from the filename.

Everything here is heuristic and meant to be corrected by hand in the app, so we
favour "usually right" over "clever but fragile".
"""

import os
import re

try:
    import fitz  # PyMuPDF
except Exception:  # pragma: no cover - handled by caller
    fitz = None

# Embedded titles that are noise rather than the paper's real title.
_BAD_TITLE_RE = re.compile(
    r"^(microsoft word|untitled|doc\d*|.*\.(dvi|tex|docx?|pdf|indd)$|"
    r"layout \d+|paper|main|manuscript|template|print)$",
    re.IGNORECASE,
)
_DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:a-z0-9]+", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")
_ARXIV_RE = re.compile(r"arxiv:\s*(\d{2})(\d{2})\.\d{4,5}", re.IGNORECASE)

# Words/patterns that signal a line is NOT part of the title.
_NON_TITLE = re.compile(
    r"(abstract|introduction|@|http|www\.|doi|arxiv|copyright|©|preprint|"
    r"proceedings|conference|journal|vol\.|volume|university|institute|"
    r"\bemail\b|corresponding author)",
    re.IGNORECASE,
)


def clean_filename_title(filename):
    """Turn 'MPO-Maximum a posteriori policy optimization.pdf' into a title."""
    stem = os.path.splitext(filename)[0]
    stem = stem.replace("_", " ").strip()
    stem = re.sub(r"\s+", " ", stem)
    return stem


def _looks_like_real_title(s):
    if not s:
        return False
    s = s.strip()
    if len(s) < 6 or len(s) > 300:
        return False
    if _BAD_TITLE_RE.match(s):
        return False
    # Needs at least a couple of words and some letters.
    if len(s.split()) < 2:
        return False
    letters = sum(c.isalpha() for c in s)
    return letters >= max(4, len(s) * 0.4)


def _split_authors(line):
    """Split an author line into individual names."""
    line = re.sub(r"\d+", "", line)                 # drop affiliation superscripts
    line = re.sub(r"[*†‡§¶∗⋆]", "", line)  # footnote marks
    line = re.sub(r"\s+and\s+", ", ", line, flags=re.IGNORECASE)
    line = line.replace(" & ", ", ").replace(";", ",")
    parts = [p.strip(" ,.\t") for p in line.split(",")]
    names = []
    for p in parts:
        if not p:
            continue
        words = p.split()
        # A plausible name: 2-4 words, mostly capitalised, no sentence-y length.
        if not (1 < len(words) <= 4):
            continue
        if _NON_TITLE.search(p):
            continue
        caps = sum(1 for w in words if w[:1].isupper())
        if caps >= max(2, len(words) - 1):
            names.append(p)
    return names[:12]


def _extract_from_layout(page):
    """Use font sizes on the first page to find title + author candidates."""
    try:
        data = page.get_text("dict")
    except Exception:
        return None, []

    lines = []  # (max_font_size, y_top, text)
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            text = "".join(s.get("text", "") for s in spans).strip()
            if not text:
                continue
            size = max((s.get("size", 0) for s in spans), default=0)
            y = line.get("bbox", [0, 0, 0, 0])[1]
            lines.append((size, y, text))

    if not lines:
        return None, []

    # Title: the largest-font line(s) in the top portion of the page. We first
    # drop noise lines (arXiv watermarks, emails, affiliations) so a large
    # watermark can't outrank the real title.
    page_h = page.rect.height or 1000
    top_lines = [ln for ln in lines if ln[1] < page_h * 0.55]
    if not top_lines:
        top_lines = lines
    title_cands = [ln for ln in top_lines
                   if not _NON_TITLE.search(ln[2]) and not _BAD_TITLE_RE.match(ln[2])]
    if not title_cands:
        return None, []
    max_size = max(ln[0] for ln in title_cands)

    title_parts = []
    title_y = None
    for size, y, text in sorted(title_cands, key=lambda x: x[1]):
        if size >= max_size - 0.5:
            title_parts.append(text)
            title_y = y
        elif title_parts:
            break  # title block ended
    title = re.sub(r"\s+", " ", " ".join(title_parts)).strip()

    # Authors: accumulate name-like lines just below the title until we hit an
    # affiliation / email / abstract line (handles one-name-per-line layouts).
    authors = []
    if title_y is not None:
        below = sorted([ln for ln in lines if ln[1] > title_y + 0.5],
                       key=lambda x: x[1])[:12]
        for _, _, text in below:
            if _NON_TITLE.search(text):
                if authors or re.search(r"abstract", text, re.IGNORECASE):
                    break
                continue
            cand = _split_authors(text)
            if cand:
                authors.extend(cand)
            elif authors:
                break  # author block ended
        # De-dup while preserving order.
        seen = set()
        authors = [a for a in authors if not (a in seen or seen.add(a))][:15]
    return (title if _looks_like_real_title(title) else None), authors


def extract(path):
    """Return a (fields_dict, authors_list) pair for the PDF at `path`."""
    filename = os.path.basename(path)
    fields = {
        "title": None, "year": None, "venue": None, "doi": None,
        "abstract": None, "meta_source": "filename",
    }
    authors = []

    if fitz is None:
        fields["title"] = clean_filename_title(filename)
        return fields, authors

    try:
        doc = fitz.open(path)
    except Exception:
        fields["title"] = clean_filename_title(filename)
        fields["meta_source"] = "filename (unreadable pdf)"
        return fields, authors

    try:
        md = doc.metadata or {}
        emb_title = (md.get("title") or "").strip()
        emb_author = (md.get("author") or "").strip()

        first_text = ""
        layout_title, layout_authors = None, []
        if doc.page_count:
            page = doc.load_page(0)
            first_text = page.get_text("text") or ""
            layout_title, layout_authors = _extract_from_layout(page)

        # --- title ---
        if _looks_like_real_title(emb_title):
            fields["title"] = re.sub(r"\s+", " ", emb_title)
            fields["meta_source"] = "pdf metadata"
        elif layout_title:
            fields["title"] = layout_title
            fields["meta_source"] = "first-page layout"
        else:
            fields["title"] = clean_filename_title(filename)
            fields["meta_source"] = "filename"

        # --- authors ---
        if emb_author and 0 < len(emb_author) < 200 and not _NON_TITLE.search(emb_author):
            authors = _split_authors(emb_author) or layout_authors
        else:
            authors = layout_authors

        # --- doi / year from the first page text ---
        head = first_text[:3000]
        m = _DOI_RE.search(head)
        if m:
            fields["doi"] = m.group(0).rstrip(".")
        arxiv_m = _ARXIV_RE.search(first_text)  # watermark may be rotated/late
        if arxiv_m:
            fields["venue"] = fields["venue"] or "arXiv"
            # arXiv ids encode YYMM, e.g. 2312.00752 -> December 2023.
            fields["year"] = 2000 + int(arxiv_m.group(1))
        if not fields["year"]:
            years = [int(y) for y in _YEAR_RE.findall(head) if 1980 <= int(y) <= 2099]
            if years:
                fields["year"] = max(years)

        # --- abstract snippet ---
        am = re.search(r"abstract\b[\s:.\-—]*", first_text, re.IGNORECASE)
        if am:
            snippet = first_text[am.end():am.end() + 900].strip()
            snippet = re.sub(r"\s+", " ", snippet)
            if len(snippet) > 40:
                fields["abstract"] = snippet
    finally:
        doc.close()

    return fields, authors
