"""Discover: recent arXiv papers from people and groups you follow.

* Follows live in the DB (`discover_follow`): a name (as it appears on
  papers), a group label and an on/off switch. A starter list of well-known
  robotics researchers is seeded on first use; "Suggested from your library"
  offers the authors you already read most.
* "Refresh" queries the arXiv API (free, no key, no daily quota): followed
  names are OR-ed together a few at a time, restricted to the chosen period
  and to robotics/ML categories (which also filters out namesakes in other
  fields). Results are cached in `discover_works`, so browsing is offline.
* Papers already in the library (same arXiv id or title) are hidden.
"""

import html
import json
import re
import ssl
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, timedelta

from . import enrich, importer

# (name as on arXiv, group)
DEFAULT_FOLLOWS = [
    ("Marco Hutter", "ETH RSL"),
    ("Jemin Hwangbo", "KAIST RAI"),
    ("Hae-Won Park", "KAIST DRCD"),
    ("Hyun Myung", "KAIST URL"),
    ("Sangbae Kim", "MIT"),
    ("Pulkit Agrawal", "MIT"),
    ("Russ Tedrake", "MIT"),
    ("Sergey Levine", "Berkeley / Physical Intelligence"),
    ("Pieter Abbeel", "Berkeley / Physical Intelligence"),
    ("Jitendra Malik", "Berkeley / Physical Intelligence"),
    ("Koushil Sreenath", "Berkeley / Physical Intelligence"),
    ("Chelsea Finn", "Stanford"),
    ("Shuran Song", "Stanford"),
    ("C. Karen Liu", "Stanford"),
    ("Deepak Pathak", "CMU"),
    ("Guanya Shi", "CMU"),
    ("Xue Bin Peng", "Character animation / motion"),
    ("Yuke Zhu", "NVIDIA GEAR"),
    ("Linxi Fan", "NVIDIA GEAR"),
    ("Xiaolong Wang", "UCSD"),
    ("Nicolas Heess", "Google DeepMind"),
    ("Farbod Farshidian", "RAI Institute"),
    ("Jan Peters", "TU Darmstadt"),
]
LIBRARY_GROUP = "From your library"

# Robotics / ML categories. Restricting to these keeps namesakes from physics,
# biology, ... out of the results.
CATEGORIES = ["cs.RO", "cs.LG", "cs.AI", "cs.CV", "cs.SY", "eess.SY", "cs.MA", "cs.GR"]

API = "https://export.arxiv.org/api/query"
PAUSE = 3.1            # arXiv asks for at most one request every 3 seconds
BATCH = 6              # names per query
PAGE = 200
_NS = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS discover_follow (
    id      INTEGER PRIMARY KEY,
    name    TEXT NOT NULL,
    grp     TEXT NOT NULL DEFAULT '',
    enabled INTEGER DEFAULT 1,
    UNIQUE(name, grp)
);
CREATE TABLE IF NOT EXISTS discover_works (
    arxiv_id  TEXT PRIMARY KEY,   -- e.g. 2503.14734 (no version)
    title     TEXT, authors TEXT, pub_date TEXT, category TEXT, summary TEXT,
    pdf_url   TEXT, abs_url TEXT,
    followed  TEXT,               -- JSON list of follow ids who authored it
    fetched_at REAL
);
"""


class DiscoverError(Exception):
    """User-facing failure (arXiv unreachable, rate-limited, ...)."""


def init(lib):
    lib.conn.executescript(SCHEMA)
    cols = {r[1] for r in lib.conn.execute("PRAGMA table_info(discover_follow)")}
    if "scholar_id" not in cols:
        lib.conn.execute("ALTER TABLE discover_follow ADD COLUMN scholar_id TEXT")
    if "affiliation" not in cols:
        lib.conn.execute("ALTER TABLE discover_follow ADD COLUMN affiliation TEXT")
    if lib.get_meta("discover_seeded") != "1":
        for name, grp in DEFAULT_FOLLOWS:
            lib.conn.execute("INSERT OR IGNORE INTO discover_follow(name, grp) VALUES (?,?)",
                             (name, grp))
        lib.set_meta("discover_seeded", "1")
    lib.conn.commit()


# --------------------------------------------------------------------------
# follows
# --------------------------------------------------------------------------
def follows(lib):
    return [dict(r) for r in lib.conn.execute(
        "SELECT * FROM discover_follow ORDER BY grp COLLATE NOCASE, name COLLATE NOCASE")]


def add_follow(lib, name, grp="Custom", scholar_id=None, affiliation=None):
    """Add (or, if the name is already followed, update) a person."""
    name = name.strip()
    grp = (grp or "").strip() or "Custom"
    row = lib.conn.execute("SELECT id FROM discover_follow WHERE name=? COLLATE NOCASE",
                           (name,)).fetchone()
    if row:
        lib.conn.execute("UPDATE discover_follow SET enabled=1, "
                         "scholar_id=COALESCE(?, scholar_id), "
                         "affiliation=COALESCE(?, affiliation) WHERE id=?",
                         (scholar_id, affiliation, row[0]))
    else:
        lib.conn.execute("INSERT INTO discover_follow(name, grp, scholar_id, affiliation) "
                         "VALUES (?,?,?,?)", (name, grp, scholar_id, affiliation))
    lib.conn.commit()


# --------------------------------------------------------------------------
# Google Scholar profile -> name + affiliation (one request, on user action)
# --------------------------------------------------------------------------
_SCHOLAR_ID = re.compile(r"^[\w-]{12}$")


def scholar_id_from(text):
    """'https://scholar.google.ca/citations?user=CyhIdmMAAAAJ&hl=ko' -> 'CyhIdmMAAAAJ'."""
    text = (text or "").strip()
    if _SCHOLAR_ID.match(text):
        return text
    try:
        u = urllib.parse.urlparse(text)
    except ValueError:
        return None
    if "scholar.google." not in (u.netloc or ""):
        return None
    uid = urllib.parse.parse_qs(u.query).get("user", [None])[0]
    return uid if uid and _SCHOLAR_ID.match(uid) else None


def _clean(fragment):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def short_affiliation(aff):
    """'Research Director, Inria - École Normale Supérieure' -> 'Inria - École
    Normale Supérieure' (drop a leading job title)."""
    if not aff:
        return ""
    parts = [p.strip() for p in aff.split(",") if p.strip()]
    role = re.compile(r"\b(professor|director|student|researcher|scientist|fellow|"
                      r"postdoc|lecturer|engineer|lead|head|chair|candidate|phd|"
                      r"assistant|associate|principal|senior|staff|founder|ceo|cto)\b", re.I)
    while len(parts) > 1 and role.search(parts[0]):
        parts.pop(0)
    return ", ".join(parts)[:60]


def scholar_profile(text):
    """Fetch a Google Scholar profile. Returns dict(name, affiliation,
    scholar_id, titles). Raises DiscoverError."""
    uid = scholar_id_from(text)
    if not uid:
        raise DiscoverError("That is not a Google Scholar profile link "
                            "(expected …/citations?user=…).")
    url = f"https://scholar.google.com/citations?user={uid}&hl=en"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 "
                      "(KHTML, like Gecko) Version/17.0 Safari/605.1.15",
        "Accept-Language": "en"})
    try:
        with urllib.request.urlopen(req, timeout=20, context=enrich._SSL_CTX) as r:
            page = r.read(4 * 2**20).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise DiscoverError(f"Google Scholar refused the request (HTTP {e.code}). "
                            "Try again later, or type the name instead.")
    except (urllib.error.URLError, OSError) as e:
        raise DiscoverError(f"Could not reach Google Scholar: {getattr(e, 'reason', e)}")
    m = re.search(r'id="gsc_prf_in"[^>]*>(.*?)</div>', page, re.S)
    if not m:
        raise DiscoverError("Google Scholar did not return the profile (it may be "
                            "asking for a CAPTCHA). Type the name instead.")
    aff = re.search(r'class="gsc_prf_il"[^>]*>(.*?)</div>', page, re.S)
    return {"name": _clean(m.group(1)),
            "affiliation": _clean(aff.group(1)) if aff else "",
            "scholar_id": uid,
            "titles": [_clean(t) for t in
                       re.findall(r'class="gsc_a_at"[^>]*>(.*?)</a>', page, re.S)]}


def remove_follow(lib, fid):
    lib.conn.execute("DELETE FROM discover_follow WHERE id=?", (fid,))
    lib.conn.commit()


def set_enabled(lib, fid, on):
    lib.conn.execute("UPDATE discover_follow SET enabled=? WHERE id=?", (1 if on else 0, fid))
    lib.conn.commit()


def library_author_suggestions(lib, limit=12):
    """Most frequent authors in your own library that you don't follow yet."""
    followed = {_name_key(f["name"]) for f in follows(lib)}
    out = []
    for name, n in lib.all_authors(order="count"):
        if n < 2:
            break
        if _name_key(name) not in followed and not re.search(
                r"(team|collaboration|intelligence|nvidia)", name, re.IGNORECASE):
            out.append((name, n))
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------
# arXiv
# --------------------------------------------------------------------------
def _name_key(s):
    """'Hae-Won Park' / 'Hae Won Park' / 'Haewon Park' -> comparable key
    (first-name letters joined + last name)."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    parts = re.findall(r"[a-z]+", s)
    if not parts:
        return ""
    return "".join(parts[:-1]) + " " + parts[-1]


def _query(names, since, until):
    who = " OR ".join(f'au:"{n}"' for n in names)
    cats = " OR ".join(f"cat:{c}" for c in CATEGORIES)
    when = f"submittedDate:[{since:%Y%m%d}0000 TO {until:%Y%m%d}2359]"
    return f"({who}) AND ({cats}) AND {when}"


def _fetch(query, start):
    url = (f"{API}?search_query={urllib.parse.quote(query)}&start={start}"
           f"&max_results={PAGE}&sortBy=submittedDate&sortOrder=descending")
    req = urllib.request.Request(url, headers={"User-Agent": enrich.USER_AGENT})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60, context=enrich._SSL_CTX) as r:
                return ET.fromstring(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < 2:
                time.sleep(PAUSE * (attempt + 2))
                continue
            raise DiscoverError(f"arXiv returned HTTP {e.code}. Try again in a minute.")
        except (urllib.error.URLError, OSError, ssl.SSLError) as e:
            raise DiscoverError(f"Could not reach arXiv: {getattr(e, 'reason', e)}")
        except ET.ParseError:
            raise DiscoverError("arXiv sent an unreadable response. Try again later.")
    raise DiscoverError("arXiv is busy. Try again in a minute.")


def _parse(entry):
    raw_id = entry.findtext("a:id", "", _NS)                 # http://arxiv.org/abs/2503.1v2
    arxiv_id = re.sub(r"v\d+$", "", raw_id.rsplit("/abs/", 1)[-1])
    title = re.sub(r"\s+", " ", entry.findtext("a:title", "", _NS)).strip()
    authors = [re.sub(r"\s+", " ", a.findtext("a:name", "", _NS)).strip()
               for a in entry.findall("a:author", _NS)]
    pdf = None
    for link in entry.findall("a:link", _NS):
        if link.get("title") == "pdf" or link.get("type") == "application/pdf":
            pdf = link.get("href")
    pdf = (pdf or f"https://arxiv.org/pdf/{arxiv_id}").replace("http://", "https://")
    cat = entry.find("arxiv:primary_category", _NS)
    return {
        "arxiv_id": arxiv_id,
        "title": enrich._clean_title(title),
        "authors": authors,
        "pub_date": (entry.findtext("a:published", "", _NS) or "")[:10],
        "category": cat.get("term") if cat is not None else "",
        "summary": re.sub(r"\s+", " ", entry.findtext("a:summary", "", _NS)).strip(),
        "pdf_url": pdf,
        "abs_url": f"https://arxiv.org/abs/{arxiv_id}",
    }


def refresh(lib, months=6, progress=None):
    """Fetch recent papers of every enabled follow into the cache.
    Returns the number of papers cached. Raises DiscoverError."""
    say = progress or (lambda *_: None)
    active = [f for f in follows(lib) if f["enabled"]]
    if not active:
        lib.conn.execute("DELETE FROM discover_works")
        lib.conn.commit()
        return 0
    by_key = {}
    for f in active:
        by_key.setdefault(_name_key(f["name"]), []).append(f["id"])
    until = date.today()
    since = until - timedelta(days=int(months * 30.5))
    found = {}
    batches = [active[i:i + BATCH] for i in range(0, len(active), BATCH)]
    for bi, batch in enumerate(batches, 1):
        start = 0
        while True:
            say(f"Asking arXiv… ({bi}/{len(batches)}) "
                + ", ".join(f["name"] for f in batch[:3]) + ("…" if len(batch) > 3 else ""))
            root = _fetch(_query([f["name"] for f in batch], since, until), start)
            entries = root.findall("a:entry", _NS)
            for e in entries:
                w = _parse(e)
                if not w["title"] or w["arxiv_id"].startswith("api/errors"):
                    continue
                ids = sorted({fid for a in w["authors"] for fid in by_key.get(_name_key(a), [])})
                if not ids:
                    continue          # matched a name variant we can't attribute
                if w["arxiv_id"] in found:
                    found[w["arxiv_id"]]["followed"] = sorted(
                        set(found[w["arxiv_id"]]["followed"]) | set(ids))
                else:
                    w["followed"] = ids
                    found[w["arxiv_id"]] = w
            total = int(root.findtext("{http://a9.com/-/spec/opensearch/1.1/}totalResults")
                        or 0)
            start += PAGE
            time.sleep(PAUSE)
            if not entries or start >= min(total, 1000):
                break
    lib.conn.execute("DELETE FROM discover_works")
    now = time.time()
    for w in found.values():
        lib.conn.execute(
            "INSERT OR REPLACE INTO discover_works VALUES (?,?,?,?,?,?,?,?,?,?)",
            (w["arxiv_id"], w["title"], ", ".join(w["authors"]), w["pub_date"],
             w["category"], w["summary"], w["pdf_url"], w["abs_url"],
             json.dumps(w["followed"]), now))
    lib.set_meta("discover_refreshed", str(now))
    lib.conn.commit()
    return len(found)


# --------------------------------------------------------------------------
# recommendations
# --------------------------------------------------------------------------
def recommendations(lib, follow_ids=None, sort="newest", include_owned=False):
    """Cached papers, optionally limited to some follows. Papers already in
    the library are left out, or with include_owned kept and marked
    r["owned"] = paper id. sort: newest | relevant."""
    have_arxiv = {}
    for pid, doi in lib.conn.execute("SELECT id, doi FROM papers WHERE doi LIKE '%arxiv%'"):
        m = re.search(r"arxiv\.(\d{4}\.\d{4,5})", doi or "", re.IGNORECASE)
        if m:
            have_arxiv[m.group(1)] = pid
    have_title = {enrich._norm(t): pid for pid, t in
                  lib.conn.execute("SELECT id, title FROM papers")}
    want = set(follow_ids) if follow_ids is not None else None
    rows = []
    for r in lib.conn.execute("SELECT * FROM discover_works"):
        r = dict(r)
        r["followed"] = json.loads(r["followed"] or "[]")
        if want is not None and not want.intersection(r["followed"]):
            continue
        owned = have_arxiv.get(r["arxiv_id"]) or have_title.get(enrich._norm(r["title"]))
        if owned and not include_owned:
            continue
        r["owned"] = owned
        rows.append(r)
    if sort == "relevant":
        scores = importer.library_similarity(
            lib, [f"{r['title']} {(r['summary'] or '')[:400]}" for r in rows])
        for r, s in zip(rows, scores):
            r["relevance"] = s
        rows.sort(key=lambda r: r["relevance"], reverse=True)
    else:
        rows.sort(key=lambda r: r["pub_date"] or "", reverse=True)
    return rows
