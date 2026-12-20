"""BibTeX entries for papers in the library, for citing them in LaTeX."""

import re
import unicodedata

_CONF = re.compile(r"conference|proceedings|symposium|workshop|neural information processing|"
                   r"science and systems|learning representations|robot learning|\b(iros|icra|"
                   r"cvpr|iccv|eccv|neurips|nips|icml|iclr|corl|rss|aaai|ijcai)\b", re.I)
_REPO = re.compile(r"repository|research data|zenodo|figshare|research collection", re.I)
_ARXIV_DOI = re.compile(r"10\.48550/arxiv\.(\d{4}\.\d{4,5})", re.I)
_ARXIV_FILE = re.compile(r"(?<!\d)(\d{4}\.\d{4,5})(v\d+)?(?!\d)")
_STOP = {"a", "an", "the", "on", "of", "for", "to", "in", "and", "with", "towards", "toward"}


def _ascii(s):
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()


def _esc(s):
    s = re.sub(r"\s+", " ", (s or "").replace("{", "").replace("}", "")).strip()
    return re.sub(r"([&%$#_])", r"\\\1", s)


def _venue(v):
    v = (v or "").split("/")[0].strip()            # "Proceedings - X/Proceedings" -> "Proceedings - X"
    return re.sub(r"^Proceedings\s*-\s*", "Proceedings of the ", v)


def arxiv_id(p):
    m = _ARXIV_DOI.search(p.get("doi") or "")
    if m:
        return m.group(1)
    if (p.get("venue") or "").lower() == "arxiv":
        m = _ARXIV_FILE.search(p.get("filename") or "")
        if m:
            return m.group(1)
    return None


def cite_key(p):
    authors = p.get("authors") or []
    last = _ascii(authors[0].split()[-1]) if authors and authors[0].split() else "anon"
    last = re.sub(r"[^a-z]", "", last.lower()) or "anon"
    words = [w for w in re.findall(r"[a-z0-9]+", _ascii(p.get("title") or "").lower())
             if w not in _STOP]
    return f"{last}{p.get('year') or ''}{words[0] if words else ''}"


def entry(p, key):
    title = p.get("title") or p.get("filename") or ""
    venue = _venue(p.get("venue"))
    arx = arxiv_id(p)
    doi = p.get("doi") or ""
    if arx and (not venue or venue.lower() == "arxiv"):
        kind, venue_field = "misc", None
    elif _REPO.search(venue):
        kind, venue_field = "misc", "howpublished"
    elif _CONF.search(venue):
        kind, venue_field = "inproceedings", "booktitle"
    elif venue and venue.lower() != "arxiv":
        kind, venue_field = "article", "journal"
    else:
        kind, venue_field = "misc", None
    fields = [("title", "{" + _esc(title) + "}"),
              ("author", " and ".join(_esc(a) for a in p.get("authors") or []))]
    if venue_field:
        fields.append((venue_field, _esc(venue)))
    if p.get("year"):
        fields.append(("year", str(p["year"])))
    if doi and not _ARXIV_DOI.search(doi):
        fields.append(("doi", _esc(doi)))
    if arx:
        fields += [("eprint", arx), ("archivePrefix", "arXiv")]
        if kind == "misc":
            fields.append(("url", f"https://arxiv.org/abs/{arx}"))
    elif p.get("page_url") and kind == "misc":
        fields.append(("url", p["page_url"]))
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields if v)
    return f"@{kind}{{{key},\n{body}\n}}"


def bibtex(papers):
    """One .bib text for `papers`, with unique cite keys (a, b, … appended when two clash)."""
    used, out = set(), []
    for p in papers:
        base = key = cite_key(p)
        n = 0
        while key in used:
            key = base + "abcdefghijklmnopqrstuvwxyz"[n % 26] * (n // 26 + 1)
            n += 1
        used.add(key)
        out.append(entry(p, key))
    return "\n\n".join(out) + "\n"
