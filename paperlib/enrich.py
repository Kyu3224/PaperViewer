"""Fetch citation counts (and backfill year/DOI/venue) from the open web.

Google Scholar has no public API and blocks scrapers, so we use two free,
key-less scholarly APIs instead:

  * OpenAlex            (cited_by_count)  -- primary; generous rate limits
  * Semantic Scholar    (citationCount)   -- fallback; Scholar-like numbers

A paper is matched by DOI when we have one, otherwise by a title search whose
top hit must clear a similarity threshold (and, if both years are known, sit
within a couple of years). No match -> we leave the citation count untouched
rather than guess. Everything uses only the Python standard library.
"""

import json
import re
import ssl
import urllib.parse
import urllib.request
from difflib import SequenceMatcher

# python.org macOS builds ship without a usable system CA bundle, so build the
# SSL context from certifi when it is available (falling back to the default).
try:
    import certifi
    _SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:  # pragma: no cover
    _SSL_CTX = ssl.create_default_context()

USER_AGENT = "PaperLibrary/1.0 (local research manager)"
TIMEOUT = 15
TITLE_SIM_THRESHOLD = 0.82
YEAR_TOLERANCE = 2


class NetworkError(Exception):
    """Raised when the internet is unreachable (vs. a paper simply not found)."""


def _norm(s):
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _similar(a, b):
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=_SSL_CTX) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        # 404 = not found (not a connectivity problem); others bubble up as status.
        return None, e.code
    except urllib.error.URLError as e:
        raise NetworkError(str(e.reason))
    except Exception as e:  # timeouts, malformed JSON, etc.
        raise NetworkError(str(e))


def _good_match(cand_title, cand_year, title, year):
    if _similar(cand_title, title) < TITLE_SIM_THRESHOLD:
        return False
    if year and cand_year and abs(int(cand_year) - int(year)) > YEAR_TOLERANCE:
        return False
    return True


# --------------------------------------------------------------------------
# OpenAlex
# --------------------------------------------------------------------------
_OA_BASE_SELECT = "id,title,publication_year,cited_by_count,doi,primary_location"


def _openalex_find(title, year, doi, select=_OA_BASE_SELECT, email=None):
    """Return the matched raw OpenAlex work (DOI-first, else verified title hit)."""
    mail = f"&mailto={urllib.parse.quote(email)}" if email else ""
    if doi:
        clean = doi.strip().lower().replace("https://doi.org/", "")
        url = (f"https://api.openalex.org/works/https://doi.org/"
               f"{urllib.parse.quote(clean)}?select={select}"
               + (f"&mailto={urllib.parse.quote(email)}" if email else ""))
        data, status = _get(url)
        if data:
            return data
    q = urllib.parse.quote(title[:300])
    url = (f"https://api.openalex.org/works?filter=title.search:{q}"
           f"&per-page=5&select={select}{mail}")
    data, status = _get(url)
    if not data or not data.get("results"):
        return None
    best, best_sim = None, 0.0
    for w in data["results"]:
        sim = _similar(w.get("title", ""), title)
        if sim > best_sim:
            best, best_sim = w, sim
    if best and _good_match(best.get("title"), best.get("publication_year"), title, year):
        return best
    return None


def _openalex(title, year, doi, email=None):
    w = _openalex_find(title, year, doi, email=email)
    return _openalex_pack(w) if w else None


def _openalex_pack(w):
    venue = None
    loc = w.get("primary_location") or {}
    src = loc.get("source") or {}
    if src.get("display_name"):
        venue = src["display_name"]
    doi = (w.get("doi") or "").replace("https://doi.org/", "") or None
    return {
        "citations": w.get("cited_by_count"),
        "src": "OpenAlex",
        "year": w.get("publication_year"),
        "doi": doi,
        "venue": venue,
        "ext_id": w.get("id"),
        "matched_title": w.get("title"),
    }


# --------------------------------------------------------------------------
# Semantic Scholar
# --------------------------------------------------------------------------
def _semantic_scholar(title, year, doi):
    fields = "title,year,citationCount,venue,externalIds"
    if doi:
        clean = doi.strip().replace("https://doi.org/", "")
        data, status = _get(
            f"https://api.semanticscholar.org/graph/v1/paper/DOI:"
            f"{urllib.parse.quote(clean)}?fields={fields}")
        if data:
            return _s2_pack(data)
    q = urllib.parse.quote(title[:300])
    data, status = _get(
        f"https://api.semanticscholar.org/graph/v1/paper/search?query={q}"
        f"&fields={fields}&limit=5")
    if not data or not data.get("data"):
        return None
    best, best_sim = None, 0.0
    for w in data["data"]:
        sim = _similar(w.get("title", ""), title)
        if sim > best_sim:
            best, best_sim = w, sim
    if best and _good_match(best.get("title"), best.get("year"), title, year):
        return _s2_pack(best)
    return None


def _s2_pack(w):
    ext = w.get("externalIds") or {}
    return {
        "citations": w.get("citationCount"),
        "src": "Semantic Scholar",
        "year": w.get("year"),
        "doi": ext.get("DOI"),
        "venue": w.get("venue") or None,
        "ext_id": w.get("paperId") or (f"DOI:{ext.get('DOI')}" if ext.get("DOI") else None),
        "matched_title": w.get("title"),
    }


# --------------------------------------------------------------------------
def lookup(title, year=None, doi=None, provider="openalex", email=None):
    """Return a result dict (see _*_pack) or None if no confident match.

    Raises NetworkError if the internet is unreachable. `provider` chooses the
    primary source; the other is tried as a fallback when the first finds
    nothing.
    """
    title = (title or "").strip()
    if not title and not doi:
        return None
    order = ([_openalex, _semantic_scholar] if provider == "openalex"
             else [_semantic_scholar, _openalex])
    for fn in order:
        try:
            if fn is _openalex:
                res = _openalex(title, year, doi, email=email)
            else:
                res = _semantic_scholar(title, year, doi)
        except NetworkError:
            raise
        if res and res.get("citations") is not None:
            return res
    return None


# --------------------------------------------------------------------------
# References (which works a paper cites) — via OpenAlex referenced_works
# --------------------------------------------------------------------------
def fetch_references(title, year=None, doi=None, email=None):
    """Return {"oa_id", "matched_title", "referenced_ids": [...]} or None.

    referenced_ids are bare OpenAlex ids (e.g. "W2741809807"), which dedupe
    cleanly across papers. OpenAlex coverage is partial for some preprints, so
    an empty list is a valid (and common) outcome.
    """
    title = (title or "").strip()
    if not title and not doi:
        return None
    w = _openalex_find(title, year, doi,
                       select="id,title,referenced_works", email=email)
    if not w:
        return None
    refs = [r.rstrip("/").split("/")[-1] for r in (w.get("referenced_works") or [])]
    return {"oa_id": w.get("id"), "matched_title": w.get("title"),
            "referenced_ids": refs}


def resolve_works(ids, email=None):
    """Map OpenAlex ids -> metadata dicts, fetched in batches of 50.

    Returns {oa_id: {"title","year","authors","citations","doi","oa_id"}}.
    Unknown/invalid ids are simply absent from the result.
    """
    out = {}
    ids = [i for i in ids if i]
    mail = f"&mailto={urllib.parse.quote(email)}" if email else ""
    select = "id,title,publication_year,cited_by_count,doi,authorships"
    for start in range(0, len(ids), 50):
        chunk = ids[start:start + 50]
        flt = "|".join(chunk)
        url = (f"https://api.openalex.org/works?filter=openalex:{flt}"
               f"&per-page=50&select={select}{mail}")
        data, status = _get(url)
        if not data:
            continue
        for w in data.get("results", []):
            oa_id = (w.get("id") or "").rstrip("/").split("/")[-1]
            authors = [a["author"]["display_name"]
                       for a in (w.get("authorships") or [])[:8]
                       if a.get("author")]
            doi = (w.get("doi") or "").replace("https://doi.org/", "") or None
            out[oa_id] = {
                "oa_id": oa_id,
                "title": w.get("title"),
                "year": w.get("publication_year"),
                "authors": authors,
                "citations": w.get("cited_by_count"),
                "doi": doi,
            }
    return out
