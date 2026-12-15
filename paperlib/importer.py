"""Add a paper from a URL: download, identify, suggest a category, file it.

The flow is split so the UI can show a confirmation step in between:

    pending = fetch(url, lib)        # download + metadata + category ranking
    ...user reviews / edits pending.title, .category, .filename...
    pid = commit(pending, lib)       # move into <category>/<filename>, index it
    discard(pending)                 # or throw the download away

Category suggestions come from the library itself: the new paper's title and
abstract are compared (TF-IDF cosine) with every paper already filed, and the
categories of the most similar papers win. So suggestions follow however you
have organised your folders, with no fixed taxonomy. Standard library only.
"""

import math
import os
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from . import enrich, metadata

MAX_BYTES = 200 * 1024 * 1024     # refuse anything bigger than 200 MB
TIMEOUT = 60
_UA = "Mozilla/5.0 (Macintosh) PaperLibrary/1.0"   # some hosts reject bare UAs


class ImportError_(Exception):
    """A user-facing problem (bad URL, not a PDF, download failed, ...)."""


@dataclass
class Pending:
    url: str
    tmp_path: str
    title: str
    authors: list
    year: int = None
    venue: str = None
    doi: str = None
    abstract: str = None
    citations: int = None
    cite_src: str = None
    ext_id: str = None
    meta_source: str = ""
    suggestions: list = field(default_factory=list)   # [(category, score)]
    category: str = ""
    confident: bool = True       # False: suggestion is a guess, user must pick
    filename: str = ""
    duplicate: dict = None                              # existing paper, if any
    first_text: str = ""                                # page 1-2 text (for Claude)


# --------------------------------------------------------------------------
# URL handling + download
# --------------------------------------------------------------------------
def normalize_url(url):
    """Turn common landing-page links into direct PDF links."""
    url = url.strip().strip("<>\"'")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        if re.match(r"^\d{4}\.\d{4,5}(v\d+)?$", url):          # bare arXiv id
            return f"https://arxiv.org/pdf/{url}"
        raise ImportError_("Paste a link that starts with http:// or https://")
    p = urllib.parse.urlparse(url)
    host = p.netloc.lower()
    if host.endswith("arxiv.org"):
        m = re.match(r"^/(abs|pdf|html)/(.+?)(\.pdf)?/?$", p.path)
        if m:
            return f"https://arxiv.org/pdf/{m.group(2)}"
    if host.endswith("openreview.net") and p.path.startswith("/forum"):
        q = urllib.parse.parse_qs(p.query)
        if q.get("id"):
            return f"https://openreview.net/pdf?id={q['id'][0]}"
    return url


def _url_filename(url):
    name = os.path.basename(urllib.parse.urlparse(url).path) or "paper"
    name = urllib.parse.unquote(name)
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def download(url, progress=None):
    """Download `url` to a private temp dir. Returns the file path.

    Checks the bytes really are a PDF (servers love to return an HTML login or
    cookie page with status 200) and enforces MAX_BYTES.
    """
    url = normalize_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": _UA,
                                               "Accept": "application/pdf,*/*"})
    tmpdir = tempfile.mkdtemp(prefix="paperlib_")
    path = os.path.join(tmpdir, _url_filename(url))
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=enrich._SSL_CTX) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            if total and total > MAX_BYTES:
                raise ImportError_(f"File is too large ({total // 2**20} MB).")
            got = 0
            with open(path, "wb") as f:
                first = True
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    if first:
                        if not chunk.lstrip()[:5].startswith(b"%PDF"):
                            raise ImportError_(
                                "That link did not return a PDF (it may be a web page "
                                "or need a login). Use the direct .pdf link.")
                        first = False
                    got += len(chunk)
                    if got > MAX_BYTES:
                        raise ImportError_("File is too large (over 200 MB).")
                    f.write(chunk)
                    if progress:
                        progress(got, total)
            if got == 0:
                raise ImportError_("The server returned an empty file.")
    except ImportError_:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise
    except urllib.error.HTTPError as e:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise ImportError_(f"Download failed: HTTP {e.code}.")
    except (urllib.error.URLError, OSError, ValueError) as e:
        shutil.rmtree(tmpdir, ignore_errors=True)
        reason = getattr(e, "reason", e)
        raise ImportError_(f"Download failed: {reason}")
    return path


# --------------------------------------------------------------------------
# Category suggestion (TF-IDF nearest neighbours over the library)
# --------------------------------------------------------------------------
_STOP = set("""a an the of for and in on with to via by from using is are be as at
or we our this that these it its into over under than then can not no all you need
based towards toward through new learning approach method methods paper""".split())


def _tokens(text):
    words = re.findall(r"[a-z][a-z0-9\-]+", (text or "").lower())
    out = []
    for w in words:
        w = w.strip("-")
        if len(w) < 3 or w in _STOP:
            continue
        if w.endswith("ies") and len(w) > 5:
            w = w[:-3] + "y"
        elif w.endswith("s") and not w.endswith("ss") and len(w) > 4:
            w = w[:-1]
        out.append(w)
    # bigrams carry a lot of signal here ("state estimation", "world model")
    return out + [f"{a}_{b}" for a, b in zip(out, out[1:])]


class _Index:
    """TF-IDF vectors of every filed paper (title weighted x2 + abstract)."""

    def __init__(self, lib, exclude_id=None):
        rows = lib.conn.execute(
            "SELECT id, category, title, abstract FROM papers WHERE missing=0").fetchall()
        tfs = [(r["category"], Counter(_tokens(f"{r['title']} {r['title']} {r['abstract'] or ''}")))
               for r in rows if r["id"] != exclude_id]
        df = Counter()
        for _, tf in tfs:
            df.update(tf.keys())
        self.n = len(tfs)
        self.idf = {t: math.log((self.n + 1) / (c + 1)) + 1 for t, c in df.items()}
        self.docs = [(cat, self.vec(tf)) for cat, tf in tfs]
        # one centroid per category (what the folder is "about" as a whole)
        acc = defaultdict(lambda: defaultdict(float))
        for cat, v in self.docs:
            for t, x in v.items():
                acc[cat][t] += x
        self.cents = {}
        for cat, v in acc.items():
            norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
            self.cents[cat] = {t: x / norm for t, x in v.items()}

    def vec(self, tf):
        default = math.log(self.n + 1) + 1
        v = {t: (1 + math.log(c)) * self.idf.get(t, default) for t, c in tf.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / norm for t, x in v.items()}

    def query(self, title, abstract=None):
        return self.vec(Counter(_tokens(f"{title} {title} {abstract or ''}")))

    def sims(self, title, abstract=None, q=None):
        q = q or self.query(title, abstract)
        out = [(sum(w * d.get(t, 0.0) for t, w in q.items()), cat) for cat, d in self.docs]
        out.sort(reverse=True)
        return out


# Leave-one-out on the library (250 papers): nearest papers alone 67 % top-1;
# blended with category centroids 71 %. The top score is well calibrated:
# >= 0.5 was right 92 % of the time, below that only ~50 %.
CONFIDENT = 0.5


def suggest_categories(lib, title, abstract=None, k=10, exclude_id=None):
    """Rank existing categories for a paper. Returns [(category, score 0..1)],
    scores summing to 1: half from the k most similar papers, half from how
    close the paper is to each category as a whole."""
    idx = _Index(lib, exclude_id)
    if not idx.docs:
        return []
    q = idx.query(title, abstract)
    score = defaultdict(float)
    near = idx.sims(title, q=q)[:k]
    tot = sum(s ** 3 for s, _ in near) or 1.0
    for s, cat in near:
        score[cat] += 0.5 * s ** 3 / tot
    cs = {cat: sum(w * c.get(t, 0.0) for t, w in q.items()) for cat, c in idx.cents.items()}
    tot = sum(max(v, 0) ** 3 for v in cs.values()) or 1.0
    for cat, v in cs.items():
        score[cat] += 0.5 * max(v, 0) ** 3 / tot
    return sorted(((c, v) for c, v in score.items() if v > 0.005), key=lambda x: -x[1])


def library_similarity(lib, titles, k=5):
    """How close each title is to what you already collect (mean of the top-k
    cosine similarities), for ranking recommendations."""
    idx = _Index(lib)
    if not idx.docs:
        return [0.0] * len(titles)
    out = []
    for t in titles:
        top = [s for s, _ in idx.sims(t)[:k]]
        out.append(sum(top) / len(top) if top else 0.0)
    return out


# --------------------------------------------------------------------------
# Naming + duplicate check
# --------------------------------------------------------------------------
def make_filename(title, fallback):
    """'MVSAnywhere: Zero-Shot Multi-View Stereo' -> 'MVSAnywhere-Zero-Shot
    Multi-View Stereo.pdf' (the 'Short-Long title' style used in the library)."""
    t = (title or "").strip() or os.path.splitext(fallback)[0]
    t = re.sub(r"\s*:\s*", "-", t, count=1)
    t = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", t)          # unsafe on macOS/Windows
    t = re.sub(r"\s+", " ", t).strip(" .-")
    if len(t) > 120:
        t = t[:120].rsplit(" ", 1)[0]
    return (t or "paper") + ".pdf"


def safe_category(name):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", (name or "").strip()).strip(" .")
    if not name or name.startswith(".") or name == "PaperLibrary":
        raise ImportError_("Pick a category (folder) name.")
    return name


def find_duplicate(lib, title, doi):
    if doi:
        r = lib.conn.execute("SELECT id, title, relpath FROM papers WHERE lower(doi)=lower(?)",
                             (doi,)).fetchone()
        if r:
            return dict(r)
    if title:
        nt = enrich._norm(title)
        for r in lib.conn.execute("SELECT id, title, relpath FROM papers WHERE missing=0"):
            if r["title"] and enrich._similar(r["title"], title) >= 0.93 or \
                    enrich._norm(r["title"]) == nt:
                return dict(r)
    return None


# --------------------------------------------------------------------------
# Public flow
# --------------------------------------------------------------------------
def fetch(url, lib, progress=None, online=True, bytes_progress=None, abstract_hint=None):
    """Download + identify + rank categories. Network errors in the online
    metadata step are not fatal (the PDF's own metadata is used).
    bytes_progress(got, total) is called while downloading (total 0 = unknown)."""
    say = progress or (lambda *_: None)
    say("Downloading…")

    def on_bytes(got, tot):
        say(f"Downloading… {got // 1024} KB" + (f" / {tot // 1024} KB" if tot else ""))
        if bytes_progress:
            bytes_progress(got, tot)
    path = download(url, progress=on_bytes)
    try:
        say("Reading PDF…")
        fields, authors = metadata.extract(path)
        p = Pending(url=normalize_url(url), tmp_path=path,
                    title=fields["title"], authors=authors, year=fields.get("year"),
                    venue=fields.get("venue"), doi=fields.get("doi"),
                    abstract=fields.get("abstract"), meta_source=fields["meta_source"])
        try:
            import fitz
            with fitz.open(path) as doc:
                p.first_text = "\n".join(doc[i].get_text() for i in range(min(2, len(doc))))[:6000]
        except Exception:
            pass
        if online:
            say("Looking up metadata online…")
            try:
                hit = enrich.lookup(
                    [p.title, metadata.filename_query(os.path.basename(path))],
                    p.year, p.doi,
                    accept=lambda a: metadata.authors_on_page(path, a),
                    deadline=12)
            except enrich.NetworkError:
                hit = None
            if hit:
                p.title = hit.get("title") or p.title
                p.authors = hit.get("authors") or p.authors
                p.year = hit.get("year") or p.year
                p.venue = hit.get("venue") or p.venue
                p.doi = hit.get("doi") or p.doi
                p.citations, p.cite_src = hit.get("citations"), hit.get("src")
                p.ext_id = hit.get("ext_id")
                p.meta_source = hit["src"]
        say("Choosing a category…")
        if abstract_hint and len(abstract_hint) > len(p.abstract or ""):
            p.abstract = abstract_hint            # e.g. the arXiv abstract from Discover
        p.suggestions = suggest_categories(lib, p.title, p.abstract)
        top = p.suggestions[0] if p.suggestions else None
        p.confident = bool(top and top[1] >= CONFIDENT)
        p.category = top[0] if p.confident else ""   # unsure: let the user decide
        p.filename = make_filename(p.title, os.path.basename(path))
        p.duplicate = find_duplicate(lib, p.title, p.doi)
        return p
    except Exception:
        discard_path(path)
        raise


def commit(p, lib):
    """Move the download to <root>/<category>/<filename> and index it.
    Returns the new paper id."""
    category = safe_category(p.category)
    filename = make_filename(os.path.splitext(p.filename)[0], p.filename)
    folder = os.path.join(lib.root, category)
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, filename)
    stem, ext = os.path.splitext(dest)
    i = 2
    while os.path.exists(dest):                       # never overwrite a file
        dest = f"{stem} ({i}){ext}"
        i += 1
    shutil.move(p.tmp_path, dest)
    discard_path(p.tmp_path)
    relpath = os.path.relpath(dest, lib.root)
    st = os.stat(dest)
    fields = {"title": p.title, "year": p.year, "venue": p.venue, "doi": p.doi,
              "abstract": p.abstract, "meta_source": p.meta_source,
              "file_mtime": st.st_mtime, "file_size": st.st_size}
    pid, _ = lib.upsert_paper(relpath, os.path.basename(dest), category, fields, p.authors)
    if p.citations is not None:
        lib.set_citations(pid, p.citations, p.cite_src, time.time())
    if p.ext_id:
        lib.backfill(pid, ext_id=p.ext_id)
    lib.conn.commit()
    return pid


def discard(p):
    discard_path(p.tmp_path)


def discard_path(path):
    d = os.path.dirname(path or "")
    if os.path.basename(d).startswith("paperlib_"):
        shutil.rmtree(d, ignore_errors=True)
