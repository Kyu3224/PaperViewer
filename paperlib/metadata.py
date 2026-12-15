"""Best-effort metadata extraction from a PDF.

Strategy, in order of preference:
  1. Trust the embedded PDF /Title and /Author fields when they look real.
  2. Otherwise inspect the first page: the title is usually the run of text in
     the largest font near the top; authors are the line(s) just below it.
  3. Always fall back to a human-readable title derived from the filename.

Everything here is heuristic and meant to be corrected by hand in the app, so we
favour "usually right" over "clever but fragile".
"""

import functools
import html
import os
import re
import unicodedata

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
_ARXIV_RE = re.compile(r"arxiv:\s*((\d{2})(\d{2})\.\d{4,5})", re.IGNORECASE)

# Words/patterns that signal a line is NOT part of the title.
_NON_TITLE = re.compile(
    r"(abstract|introduction|@|http|www\.|doi|arxiv|copyright|©|preprint|"
    r"proceedings|conference|journal|vol\.|volume|university|institute|"
    r"\bemail\b|corresponding author)",
    re.IGNORECASE,
)


# Lines that are boilerplate, never a title (IEEE notices, watermarks, ...).
_BOILERPLATE = re.compile(
    r"(accepted for publication|current or future media|personal use|"
    r"supplementary material|manuscript received|available online|"
    r"this paper has been|this article has been|permission|all rights reserved|"
    r"other works|ieee|creating new collective|reprinting|"
    r"\bpreprint\b|under review|workshop on|^\W*$)",
    re.IGNORECASE,
)

# Words that mark an affiliation / heading rather than a person's name.
_NOT_A_NAME = re.compile(
    r"\b(department|dept|university|universit|institute|school|college|"
    r"laborator|lab|labs|center|centre|group|team|research|faculty|"
    r"engineering|science|sciences|member|student|fellow|ieee|received|"
    r"available|online|collaboration|corporation|inc|ltd|google|deepmind|"
    r"openai|nvidia|meta|facebook|microsoft|amazon|robotics|intelligence|"
    r"learning|locomotion|control|dynamic|dynamics|policy|model|models|"
    r"network|networks|motion|motions|mapping|generalization|equal|"
    r"contribution|correspond|abstract|keywords|index terms|letters|"
    r"transactions|journal|automation|proceedings|professor|lecturer)\b",
    re.IGNORECASE,
)

_STOP = {"a", "an", "the", "of", "for", "and", "in", "on", "with", "to", "via",
         "by", "from", "using", "is", "are", "all", "you", "need", "at"}


def normalize_text(s):
    """Fix the usual PDF text damage: ligatures, detached accents, odd spaces."""
    if not s:
        return s
    s = html.unescape(re.sub(r"<[^>]+>", "", s))      # stray HTML (<i>, &amp;)
    # Detached spacing accents ("Universit´e" -> "Université").
    for mark, comb in (("\u00b4", "\u0301"), ("`", "\u0300"), ("\u00a8", "\u0308"),
                       ("\u02c6", "\u0302"), ("\u02dc", "\u0303")):
        s = re.sub(re.escape(mark) + r"\s?([A-Za-z])", lambda m: m.group(1) + comb, s)
    s = unicodedata.normalize("NFKC", s)               # ﬁ -> fi, full-width, ...
    s = unicodedata.normalize("NFC", s)
    s = s.replace("\ufffd", "")
    s = s.replace("``", "\u201c").replace("''", "\u201d")
    return re.sub(r"\s+", " ", s).strip()


def _is_garbage(s):
    """True for mis-decoded font junk like 'ÒyÖUZj+`r]ghed'."""
    if not s:
        return True
    letters = sum(c.isalpha() for c in s)
    odd = sum(1 for c in s if not (c.isalnum() or c in " -.,:;'’()&/?!–—+"))
    if odd > max(2, len(s) * 0.08):
        return True
    words = re.findall(r"[A-Za-z]+", s)
    if words:
        # real text has vowels; junk often has few, and mixed-case soup.
        vowelless = sum(1 for w in words if len(w) > 3 and not re.search(r"[aeiouyAEIOUY]", w))
        if vowelless > len(words) * 0.3:
            return True
        soup = sum(1 for w in words if len(w) > 3 and re.search(r"[a-z][A-Z]", w)
                   and not re.match(r"^[A-Z][a-z]+[A-Z]", w))
        if soup > len(words) * 0.3:
            return True
    return letters < len(s) * 0.5


def _sig_words(s):
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower())
            if w not in _STOP and len(w) > 1}


def filename_query(filename):
    """Best guess at the real title from a hand-written file name.

    'MPO-Maximum a posteriori policy optimization.pdf' -> 'Maximum a posteriori
    policy optimization'; 'PPO.pdf' -> 'PPO'.
    """
    stem = clean_filename_title(filename)
    stem = re.sub(r"^\[[^\]]*\]\s*", "", stem)      # "[2008 Featherstone] ..."
    # "MPO-Maximum ..." has a short-name prefix; "On-manifold ..." is just a
    # hyphenated word (lower-case right after the dash), so leave it alone.
    m = re.match(r"^([A-Za-z0-9.]{1,12})\s?-\s?([^a-z].{11,})$", stem)
    if m and " " not in m.group(1):
        stem = m.group(2)
    return _expand_abbrev(stem.strip(" -"))


_ABBREV = [("MADRL", "Multi-Agent Deep Reinforcement Learning"),
           ("DMARL", "Deep Multi-Agent Reinforcement Learning"),
           ("MARL", "Multi-Agent Reinforcement Learning"),
           ("DRL", "Deep Reinforcement Learning"), ("RL", "Reinforcement Learning"),
           ("DNN", "Deep Neural Networks"), ("NN", "Neural Networks"),
           ("IL", "Imitation Learning"), ("LLMs?", "Large Language Models"),
           ("VLAs?", "Vision-Language-Action"), ("MA", "Multi-Agent"),
           ("RT", "Real-Time"), ("VIO", "Visual-Inertial Odometry")]


def _expand_abbrev(s):
    """'... Approximate RL' -> '... Approximate Reinforcement Learning' (only
    inside longer names; a bare 'PPO' or 'MARL' stays as it is)."""
    if len(s.split()) < 3:
        return s
    for ab, full in _ABBREV:
        s = re.sub(rf"(?<![A-Za-z]){ab}(?![A-Za-z])", full, s)
    return s


def title_agrees_with_filename(title, filename):
    """False when a descriptive file name clearly names a different paper.

    Short / acronym file names (PPO.pdf) carry no evidence, so they agree.
    """
    fw = _sig_words(clean_filename_title(filename))
    if len(fw) < 4:
        return True
    tw = _sig_words(title)
    # allow typo'd words in file names ("Locmotion") via 5-char prefixes
    tpre = {w[:5] for w in tw}
    hits = sum(1 for w in fw if w in tw or w[:5] in tpre)
    return hits / len(fw) >= 0.4


def _is_cover_page(text):
    return len(text) < 1500 and bool(re.search(
        r"(copyright notice|accepted for publication|personal use of this material)",
        text, re.IGNORECASE))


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
    if _BAD_TITLE_RE.match(s) or _BOILERPLATE.search(s) or _is_garbage(s):
        return False
    words = s.split()
    if sum(len(w) for w in words) / len(words) < 2.2:   # "W E I V"
        return False
    if re.search(r"(:|;|,|\b(for|of|and|with|the|a|to|in))$", s, re.IGNORECASE):
        return False                                     # cut off mid-line
    if re.match(r"[a-z]", s):
        return False                                     # sentence fragment
    # Needs at least a couple of words and some letters.
    if len(s.split()) < 2:
        return False
    letters = sum(c.isalpha() for c in s)
    return letters >= max(4, len(s) * 0.4)


def _split_authors(line):
    """Split an author line into individual names."""
    line = normalize_text(line)
    line = re.sub(r"\d+", "", line)                 # drop affiliation superscripts
    line = re.sub(r"[*†‡§¶∗⋆]", "", line)  # footnote marks
    line = re.sub(r"\s+and\s+", ", ", line, flags=re.IGNORECASE)
    line = line.replace(" & ", ", ").replace(";", ",")
    parts = [re.sub(r"(\s+[a-z])+$", "", p.strip(" ,.\t")) for p in line.split(",")]
    names = []
    for p in parts:
        if not p:
            continue
        words = p.split()
        # A plausible name: 2-4 words, mostly capitalised, no sentence-y length.
        if not (1 < len(words) <= 4):
            continue
        if _NON_TITLE.search(p) or _NOT_A_NAME.search(p) or _is_garbage(p):
            continue
        if any(len(w) > 18 for w in words):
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
            text = normalize_text("".join(s.get("text", "") for s in spans))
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
                   if not _NON_TITLE.search(ln[2]) and not _BAD_TITLE_RE.match(ln[2])
                   and not _BOILERPLATE.search(ln[2]) and not _is_garbage(ln[2])
                   and len(ln[2]) > 3]
    if not title_cands:
        return None, []
    max_size = max(ln[0] for ln in title_cands)

    # The title may wrap over several lines whose sizes differ slightly
    # (24.8pt then 23.9pt): start at the first largest-font line and keep
    # adding lines that are nearly as large and directly below it.
    ordered = sorted(title_cands, key=lambda x: x[1])
    title_parts = []
    title_y = None
    prev_size = None
    for size, y, text in ordered:
        if not title_parts:
            if size >= max_size - 0.5:
                title_parts.append(text)
                title_y, prev_size = y, size
            continue
        if size >= max_size * 0.85 and y - title_y < prev_size * 2.2:
            title_parts.append(text)
            title_y, prev_size = y, size
        elif y - title_y > 0.5:
            break  # title block ended
    if title_parts and re.search(r"[:\-–—]$", title_parts[-1]):
        # "Diffusion Policy:" + a smaller subtitle line right below it
        for size, y, text in ordered:
            if y > title_y + 0.5:
                if y - title_y < prev_size * 2.2 and size >= max_size * 0.6:
                    title_parts.append(text)
                break
    title = re.sub(r"\s+", " ", " ".join(title_parts)).strip()
    title = re.sub(r"\s+[a-z*†‡]$", "", title)          # trailing footnote mark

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
        emb_title = normalize_text(md.get("title") or "")
        emb_author = normalize_text(md.get("author") or "")

        first_text = ""
        layout_title, layout_authors = None, []
        if doc.page_count:
            page = doc.load_page(0)
            first_text = page.get_text("text") or ""
            if _is_cover_page(first_text) and doc.page_count > 1:
                # IEEE/arXiv notice sheet: the paper itself starts on page 2.
                page = doc.load_page(1)
                first_text = first_text + "\n" + (page.get_text("text") or "")
            layout_title, layout_authors = _extract_from_layout(page)

        # --- title ---
        # A misnamed file is still the paper on its pages: trust the embedded
        # title when the first page agrees with it, even if the name does not.
        emb_ok = _looks_like_real_title(emb_title) and (
            title_agrees_with_filename(emb_title, filename)
            or (layout_title and _sig_words(emb_title) and
                len(_sig_words(emb_title) & _sig_words(layout_title))
                >= 0.6 * len(_sig_words(emb_title))))
        layout_ok = bool(layout_title)
        if not emb_ok:
            emb_author = ""          # metadata block belongs to another paper
        if emb_ok:
            fields["title"] = emb_title
            fields["meta_source"] = "pdf metadata"
        elif layout_ok:
            fields["title"] = layout_title
            fields["meta_source"] = "first-page layout"
        else:
            fields["title"] = filename_query(filename)
            fields["meta_source"] = "filename"
            layout_authors = layout_authors if layout_title else []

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
            fields["year"] = 2000 + int(arxiv_m.group(2))
            if not fields["doi"]:
                # arXiv's DataCite DOI: lets the online lookup match exactly.
                fields["doi"] = f"10.48550/arXiv.{arxiv_m.group(1)}"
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


def _fold(s):
    s = unicodedata.normalize("NFKD", normalize_text(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z]+", " ", s.lower())


@functools.lru_cache(maxsize=16)
def _folded_pages(path, pages, mtime):
    try:
        with fitz.open(path) as doc:
            text = " ".join(doc.load_page(i).get_text("text")
                            for i in range(min(pages, doc.page_count)))
    except Exception:
        return None
    return " " + _fold(text) + " "


@functools.lru_cache(maxsize=16)
def _unreadable(path):
    try:
        with fitz.open(path) as doc:
            raw = doc.load_page(0).get_text("text")
    except Exception:
        return True
    words = re.findall(r"[A-Za-z]{3,}", raw)
    common = sum(1 for w in words if w.lower() in
                 {"the", "and", "for", "with", "that", "this", "from", "are", "we"})
    return len(raw) > 500 and common < 3


def _surname(name):
    parts = [p for p in _fold(name).split() if len(p) >= 2]
    return parts[-1] if parts else None


def authors_on_page(path, authors, pages=1):
    """Sanity check for an online match: are its authors on the PDF's first
    page (the title/author block, before any reference list)?

    Passes when the first author's surname is there, or at least two of the
    first five authors' surnames are. Group names ("... Team") are ignored.
    No author data or broken font encoding -> True (can't judge); a page with
    almost no text -> False, so only an exact title match can be accepted.
    """
    names = [a for a in (authors or []) if a and not _NOT_A_NAME.search(a)][:5]
    if not names or fitz is None or not path or not os.path.exists(path):
        return True
    hay = _folded_pages(path, pages, os.path.getmtime(path))
    if hay is not None and len(hay) < 1500 and re.search(
            r"(copyright notice|accepted for publication|personal use of this material)", hay):
        hay = _folded_pages(path, pages + 1, os.path.getmtime(path))   # cover sheet
    if hay is None or len(hay.strip()) < 200:
        # Title slide / image-only scan: nothing to check against, so only an
        # exact title match (handled by the caller) may be trusted.
        return False
    if _unreadable(path):
        return True          # broken font encoding: the text is not evidence
    found = [bool(sn) and f" {sn} " in hay for sn in map(_surname, names)]
    return found[0] or sum(found) >= 2
