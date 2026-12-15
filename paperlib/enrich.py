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
import os
import re
import ssl
import threading
import time
import xml.etree.ElementTree as ET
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
TITLE_SIM_THRESHOLD = 0.88  # 0.82 let same-author sequels through
YEAR_TOLERANCE = 2


class NetworkError(Exception):
    """Raised when the internet is unreachable (vs. a paper simply not found)."""


def _norm(s):
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _similar(a, b):
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio()


_tl = threading.local()          # per-thread: retry_after of the last reply, deadline
_blocked = {}                    # host -> time until which it is rate-limited
_blocked_lock = threading.Lock()


def _host(url):
    return urllib.parse.urlsplit(url).netloc


def blocked_hosts():
    now = time.time()
    return {h: int(t - now) for h, t in _blocked.items() if t > now}


def _time_left():
    d = getattr(_tl, "deadline", None)
    return None if d is None else d - time.time()


def _get(url, retries=3):
    """GET JSON. Honours rate limits: a host that answered 429 with a long
    Retry-After (e.g. OpenAlex's daily budget) is skipped until then instead
    of being retried, and no back-off sleeps past the caller's deadline."""
    host = _host(url)
    if _blocked.get(host, 0) > time.time():
        return None, 429
    for attempt in range(retries + 1):
        left = _time_left()
        if left is not None and left <= 0.3:
            return None, 408                     # out of time: give up quietly
        _tl.retry_after = None
        data, status = _get_once(url)
        if status != 429:
            return data, status
        ra = _tl.retry_after
        wait = 1.5 * (2 ** attempt)
        if ra is not None and ra > 30:           # daily budget etc.: don't hammer
            with _blocked_lock:
                _blocked[host] = time.time() + ra
            return data, status
        if ra is not None:
            wait = max(wait, ra)
        left = _time_left()
        if attempt == retries or (left is not None and wait > left - 1):
            with _blocked_lock:                  # still limited: rest it a while
                _blocked[host] = time.time() + 120
            return data, status
        time.sleep(wait)
    return data, status


def openalex_key():
    """Optional personal OpenAlex API key (free at openalex.org/settings/api).
    Without one, requests share a small daily budget per IP address."""
    key = os.environ.get("PAPERLIB_OPENALEX_KEY")
    if key:
        return key.strip()
    try:
        from . import config
        return (config.load_config().get("openalex_api_key") or "").strip() or None
    except Exception:
        return None


def _with_key(url):
    key = openalex_key()
    if key and "api.openalex.org" in url and "api_key=" not in url:
        url += ("&" if "?" in url else "?") + "api_key=" + urllib.parse.quote(key)
    return url


def _get_once(url):
    url = _with_key(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    try:
        left = _time_left()
        timeout = TIMEOUT if left is None else max(1.5, min(TIMEOUT, left))
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        # 404 = not found (not a connectivity problem); others bubble up as status.
        if e.code == 429:
            try:
                _tl.retry_after = float(e.headers.get("Retry-After"))
            except (TypeError, ValueError):
                _tl.retry_after = None
        return None, e.code
    except urllib.error.URLError as e:
        raise NetworkError(str(e.reason))
    except Exception as e:  # timeouts, malformed JSON, etc.
        raise NetworkError(str(e))


def _queries(title):
    """`title` may be one string or several alternatives (e.g. the extracted
    title plus one derived from the file name); try each, de-duplicated."""
    if isinstance(title, (list, tuple)):
        items = title
    else:
        items = [title]
    seen, out = set(), []
    for t in items:
        t = (t or "").strip()
        if not re.search(r"[A-Za-z]{3,}", t):    # 'p026', '2401.01234': not a title
            continue
        if len(t) >= 2 and _norm(t) not in seen:
            seen.add(_norm(t))
            out.append(t)
    return out


def _raw_authors(w):
    if w.get("authorships") is not None:
        return [a["author"]["display_name"] for a in w["authorships"]
                if a.get("author") and a["author"].get("display_name")]
    return [a["name"] for a in (w.get("authors") or []) if a.get("name")]


def _pick(results, query, year, year_key, accept=None):
    """Best verified hit for `query` among API results, or None.

    `accept(authors)` is an extra caller check (e.g. "these authors appear in
    the PDF"); rejected candidates are skipped so a lower-ranked hit can win."""
    acronym = re.fullmatch(r"[A-Za-z0-9.\-π]{2,12}", query.strip())
    if accept:
        # An identical, reasonably long title is evidence enough on its own
        # (papers whose author list sits at the end, e.g. "NVIDIA" on page 1).
        results = [w for w in results
                   if (len(query) >= 25 and _norm(w.get("title")) == _norm(query))
                   or accept(_raw_authors(w))]
    best, best_sim = None, 0.0
    for w in results:
        t = w.get("title") or ""
        if acronym and re.match(re.escape(query.strip()) + r"\s*[:\-–—]", t, re.IGNORECASE):
            return w        # "DisCoRL" -> "DisCoRL: Continual RL via ..."
        sim = _similar(t, query)
        if sim > best_sim:
            best, best_sim = w, sim
    if (not acronym and best
            and _good_match(best.get("title"), best.get(year_key), query, year)):
        return best
    return None


def _plausible(cand_title, title):
    """Guard for DOI hits: a DOI scraped from page 1 may belong to a cited
    paper, so the record's title must resemble at least one of our titles."""
    qs = [q for q in _queries(title) if len(q.split()) >= 4]   # short names: no evidence
    if not qs:
        return True
    cw = set(_norm(cand_title).split())
    for q in qs:
        if _similar(cand_title, q) >= 0.6:
            return True
        qw = {w for w in _norm(q).split() if len(w) > 3}
        if qw and len(qw & cw) / len(qw) >= 0.5:
            return True
    return False


def _search_safe(q):
    # OpenAlex filter syntax treats , | : specially inside filter values.
    return re.sub(r"[,|:]+", " ", q)


def _clean_title(t):
    if not t:
        return t
    t = re.sub(r"<[^>]+>", "", t)
    t = _strip_latex(t)
    t = re.sub(r"\s+", " ", t).strip()
    letters = [c for c in t if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) > len(letters) * 0.8:
        t = _smart_title(t)
    return t


def _strip_latex(t):
    """'$\\pi_{0.5}$: a VLA ...' -> 'π0.5: a VLA ...' (inline math in titles)."""
    if "$" not in t and "\\" not in t:
        return t
    t = t.replace("\\pi", "π").replace("\\alpha", "α").replace("\\beta", "β")
    t = re.sub(r"[_^]\{([^}]*)\}", r"\1", t)        # x_{0.5} -> x0.5
    t = re.sub(r"[_^](\w)", r"\1", t)
    t = re.sub(r"\\(mathrm|text|textbf|mathbf|emph)\{([^}]*)\}", r"\2", t)
    return t.replace("$", "")


def _smart_title(t):
    """'DENOISING DIFFUSION IMPLICIT MODELS' -> 'Denoising Diffusion Implicit Models'."""
    small = {"a", "an", "the", "of", "for", "and", "in", "on", "with", "to", "via",
             "by", "from", "is", "are", "at", "or", "as"}
    words = t.lower().split(" ")
    out = []
    for i, w in enumerate(words):
        if i and w in small:
            out.append(w)
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out)


def _good_match(cand_title, cand_year, title, year):
    if _similar(cand_title, title) < TITLE_SIM_THRESHOLD:
        return False
    if year and cand_year and abs(int(cand_year) - int(year)) > YEAR_TOLERANCE:
        return False
    return True


# --------------------------------------------------------------------------
# OpenAlex
# --------------------------------------------------------------------------
_OA_BASE_SELECT = ("id,title,publication_year,cited_by_count,doi,primary_location,"
                   "authorships")


def _openalex_find(title, year, doi, select=_OA_BASE_SELECT, email=None, accept=None):
    """Return the matched raw OpenAlex work (DOI-first, else verified title hit)."""
    mail = f"&mailto={urllib.parse.quote(email)}" if email else ""
    if doi:
        clean = doi.strip().lower().replace("https://doi.org/", "")
        url = (f"https://api.openalex.org/works/https://doi.org/"
               f"{urllib.parse.quote(clean)}?select={select}"
               + (f"&mailto={urllib.parse.quote(email)}" if email else ""))
        data, status = _get(url)
        if (data and _plausible(data.get("title"), title)
                and (not accept or accept(_raw_authors(data)))):
            return data
    for query in _queries(title):
        q = urllib.parse.quote(_search_safe(query)[:300])
        if not q:
            continue
        # title.search needs every word to match (strict); search= ranks by
        # relevance and tolerates "Estimation" vs "Estimator" style drift.
        for url in (f"https://api.openalex.org/works?filter=title.search:{q}"
                    f"&per-page=5&select={select}{mail}",
                    f"https://api.openalex.org/works?search={q}"
                    f"&per-page=8&select={select}{mail}"):
            data, status = _get(url)
            if not data or not data.get("results"):
                continue
            best = _pick(data["results"], query, year, "publication_year", accept)
            if best:
                return best
    return None


def _openalex(title, year, doi, email=None, accept=None):
    w = _openalex_find(title, year, doi, email=email, accept=accept)
    return _openalex_pack(w) if w else None


def _openalex_pack(w):
    venue = None
    loc = w.get("primary_location") or {}
    src = loc.get("source") or {}
    if src.get("display_name"):
        venue = src["display_name"]
    doi = (w.get("doi") or "").replace("https://doi.org/", "") or None
    authors = [a["author"]["display_name"] for a in (w.get("authorships") or [])
               if a.get("author") and a["author"].get("display_name")]
    return {
        "title": _clean_title(w.get("title")),
        "authors": authors,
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
def _semantic_scholar(title, year, doi, accept=None):
    fields = "title,year,citationCount,venue,externalIds,authors"
    if doi:
        clean = doi.strip().replace("https://doi.org/", "")
        data, status = _get(
            f"https://api.semanticscholar.org/graph/v1/paper/DOI:"
            f"{urllib.parse.quote(clean)}?fields={fields}")
        if (data and _plausible(data.get("title"), title)
                and (not accept or accept(_raw_authors(data)))):
            return _s2_pack(data)
    for query in _queries(title):
        q = urllib.parse.quote(query[:300])
        data, status = _get(
            f"https://api.semanticscholar.org/graph/v1/paper/search?query={q}"
            f"&fields={fields}&limit=5")
        if not data or not data.get("data"):
            continue
        best = _pick(data["data"], query, year, "year", accept)
        if best:
            return _s2_pack(best)
    return None


def _s2_pack(w):
    ext = w.get("externalIds") or {}
    return {
        "title": _clean_title(w.get("title")),
        "authors": [a["name"] for a in (w.get("authors") or []) if a.get("name")],
        "citations": w.get("citationCount"),
        "src": "Semantic Scholar",
        "year": w.get("year"),
        "doi": ext.get("DOI"),
        "venue": w.get("venue") or None,
        "ext_id": w.get("paperId") or (f"DOI:{ext.get('DOI')}" if ext.get("DOI") else None),
        "matched_title": w.get("title"),
    }


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# Free title -> DOI finders (no daily budget): arXiv and Crossref. A DOI makes
# the OpenAlex lookup a single free request instead of a paid title search.
# --------------------------------------------------------------------------
_ATOM = "{http://www.w3.org/2005/Atom}"


def _arxiv_find(title, year, accept=None):
    for query in _queries(title):
        words = re.findall(r"[A-Za-z0-9]+", query)[:20]
        if len(words) < 2:
            continue
        q = urllib.parse.quote(" AND ".join(f"ti:{w}" for w in words))
        url = f"https://export.arxiv.org/api/query?search_query={q}&max_results=5"
        if _blocked.get(_host(url), 0) > time.time():
            return None
        left = _time_left()
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=max(1.5, min(8, left or 8)),
                                        context=_SSL_CTX) as resp:
                root = ET.fromstring(resp.read())
        except urllib.error.HTTPError as e:
            if e.code in (429, 503):
                _blocked[_host(url)] = time.time() + 120
            return None
        except urllib.error.URLError as e:
            raise NetworkError(str(e.reason))
        except Exception:
            return None
        cands = []
        for e in root.findall(_ATOM + "entry"):
            aid = (e.findtext(_ATOM + "id") or "").rsplit("/abs/", 1)[-1]
            aid = re.sub(r"v\d+$", "", aid)
            cands.append({"title": re.sub(r"\s+", " ", e.findtext(_ATOM + "title") or ""),
                          "year": int((e.findtext(_ATOM + "published") or "0")[:4] or 0) or None,
                          "authors": [{"name": a.findtext(_ATOM + "name")}
                                      for a in e.findall(_ATOM + "author")],
                          "id": aid})
        best = _pick(cands, query, None, "year", accept)   # preprint year may differ
        if best and best["id"]:
            return f"10.48550/arXiv.{best['id']}"
    return None


def _crossref_find(title, year, accept=None):
    for query in _queries(title):
        if len(query.split()) < 3:
            continue
        url = ("https://api.crossref.org/works?rows=5&select=DOI,title,author,issued,"
               "is-referenced-by-count,container-title&query.bibliographic="
               + urllib.parse.quote(query[:300]))
        data, status = _get(url, retries=0)
        items = ((data or {}).get("message") or {}).get("items") or []
        cands = []
        for it in items:
            t = (it.get("title") or [""])[0]
            yr = ((it.get("issued") or {}).get("date-parts") or [[None]])[0][0]
            names = [f"{a.get('given', '')} {a.get('family', '')}".strip()
                     for a in it.get("author") or []]
            cands.append({"title": t, "year": yr, "authors": [{"name": n} for n in names if n],
                          "doi": it.get("DOI"), "cites": it.get("is-referenced-by-count"),
                          "venue": (it.get("container-title") or [None])[0]})
        best = _pick(cands, query, year, "year", accept)
        if best and best.get("doi"):
            return best
    return None


def _crossref_pack(c):
    return {"title": _clean_title(c["title"]), "authors": [a["name"] for a in c["authors"]],
            "citations": c.get("cites"), "src": "Crossref", "year": c.get("year"),
            "doi": c["doi"], "venue": c.get("venue"), "ext_id": f"DOI:{c['doi']}",
            "matched_title": c["title"]}


def lookup(title, year=None, doi=None, provider="openalex", email=None, accept=None,
           deadline=None):
    """deadline: seconds the whole lookup may take (interactive use); without
    one, rate limits are waited out as before (background refreshes)."""
    _tl.deadline = time.time() + deadline if deadline else None
    try:
        return _lookup(title, year, doi, provider, email, accept)
    finally:
        _tl.deadline = None


def _lookup(title, year=None, doi=None, provider="openalex", email=None, accept=None):
    """Return a result dict (see _*_pack) or None if no confident match.

    `title` may be a string or a list of alternative titles to try in order.

    Raises NetworkError if the internet is unreachable. `provider` chooses the
    primary source; the other is tried as a fallback when the first finds
    nothing.
    """
    if not _queries(title) and not doi:
        return None
    xref = None
    if not doi:
        # free DOI first: arXiv preprints, then Crossref (journals, conferences)
        doi = _arxiv_find(title, year, accept)
        if not doi:
            xref = _crossref_find(title, year, accept)
            doi = xref and xref["doi"]
    order = ([_openalex, _semantic_scholar] if provider == "openalex"
             else [_semantic_scholar, _openalex])
    for fn in order:
        try:
            if fn is _openalex:
                res = _openalex(title, year, doi, email=email, accept=accept)
            else:
                res = _semantic_scholar(title, year, doi, accept=accept)
        except NetworkError:
            raise
        if res and res.get("citations") is not None:
            return res
        if _time_left() is not None and _time_left() <= 0.3:
            break
    return _crossref_pack(xref) if xref else None


# --------------------------------------------------------------------------
# References (which works a paper cites) — via OpenAlex referenced_works
# --------------------------------------------------------------------------
def fetch_references(title, year=None, doi=None, email=None):
    """Return {"oa_id", "matched_title", "referenced_ids": [...]} or None.

    referenced_ids are bare OpenAlex ids (e.g. "W2741809807"), which dedupe
    cleanly across papers. OpenAlex coverage is partial for some preprints, so
    an empty list is a valid (and common) outcome.
    """
    if not _queries(title) and not doi:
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
