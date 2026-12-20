"""Find a paper's own project page and code repository.

PDFs also link to other people's repositories, publishers, labs and robots, so every candidate is
scored on where it stands, what the sentence around it says and whether it shares a name with the
title; weak ones are dropped (no link is better than a wrong one). Beyond the first two pages only a
sentence that says so ("our code is available at …") or the paper's own name counts."""
import os
import re
import time
import urllib.parse
import webbrowser

from . import enrich

try:
    import pymupdf as fitz
except ImportError:                     # older PyMuPDF
    try:
        import fitz
    except ImportError:
        fitz = None

_URL = re.compile(r"(?:https?://|www\.)[^\s<>()\[\]{}\"'“”,;]+"
                  r"|\b[\w-]+\.github\.io(?:/[^\s<>()\[\]{}\"'“”,;]*)?"
                  r"|\bgithub\.com/[^\s<>()\[\]{}\"'“”,;]+", re.I)
_CODE_HOST = re.compile(r"^(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org)$", re.I)
_PAGE_HOST = re.compile(r"(?:\.github\.io|\.gitlab\.io|\.netlify\.app|\.vercel\.app)$", re.I)
# never a project page: publishers, indexes, video and social sites, file hosts
_NOT_PAGE = re.compile(
    r"^repository\.|(?:^|\.)(?:doi\.org|arxiv\.org|openreview\.net|orcid\.org|creativecommons\.org|science\.org|"
    r"sciencemag\.org|sagepub\.com|nature\.com|springer\.com|springernature\.com|ieee\.org|acm\.org|"
    r"aaai\.org|jmlr\.org|mlr\.press|neurips\.cc|elsevier\.com|sciencedirect\.com|wiley\.com|"
    r"crossref\.org|crossmark\.org|semanticscholar\.org|researchgate\.net|wikipedia\.org|"
    r"youtu\.be|youtube\.com|vimeo\.com|bilibili\.com|reddit\.com|twitter\.com|x\.com|"
    r"linkedin\.com|facebook\.com|huggingface\.co|kaggle\.com|drive\.google\.com|dropbox\.com|"
    r"zenodo\.org|figshare\.com|pytorch\.org|tensorflow\.org|unitree\.com|anybotics\.com|"
    r"gymnasium\.farama\.org|mujoco\.org|developer\.nvidia\.com|overleaf\.com|adobe\.com)$", re.I)
_SAY_CODE = re.compile(r"\b(?:code|codebase|implementation|open[- ]?sourced?|repository|repo|"
                       r"github|source)\b", re.I)
_SAY_PAGE = re.compile(r"\b(?:page(?=\s*:)|project|website|web ?page|web ?site|homepage|videos?|demos?|"
                       r"supplementary|visuali[sz]ations?|blog)\b", re.I)
_SAY_OURS = re.compile(r"\b(?:our|we|this (?:paper|work)|available|released?|project|found at|"
                       r"see|visit|more (?:details|results|information))\b", re.I)
# what must precede a link on a later page: "Our code is available at", "source code: "
_THING = (r"(?:(?:source |open[- ]source )?codes?|codebase|source|implementations?|software|library|"
          r"repository|infrastructure|(?:other |supplementary )?materials?|videos?|project (?:web ?)?"
          r"(?:page|site)|web ?site|web ?page)")
_STATED = re.compile(
    rf"\b{_THING}\b.{{0,140}}?\b(?:(?:is|are|be|been|made|publicly|freely|openly)\s+(?:\w+\s+)?"
    rf"(?:available|released?|open[- ]?sourced|found|accessed|downloaded|at)|available|released at|"
    rf"open[- ]?sourced|made open[- ]?source)\b|\b(?:project|our|supplementary) (?:web ?)?(?:page|site)\b|"
    rf"\b(?:we|will) (?:\w+ )?(?:released?|open[- ]?sourced?|provided?|publish(?:ed)?)\b.{{0,60}}\b{_THING}\b", re.I)
_OURS = re.compile(r"\b(?:our|this (?:paper|work|article|study)|the paper|data and materials|"
                   r"(?:code|data) (?:availability|release)|project (?:web ?)?(?:page|site)|we (?:have )?(?:released?|open))\b",
                   re.I)
# … unless it is about somebody else's work, or an entry of the reference list
_THEIRS = re.compile(r"\b(?:their|his|her|authors?['’]s?|official|original|adapted|modified|"
                     r"borrow(?:ed)?|based on|built (?:up)?on|taken from|provided by|baselines?|"
                     r"an implementation|re-?implementation|third[- ]party|following (?:the|prior|\[)|et al|accessed|"
                     r"codebase (?:of|which|from)|url)\b|\[online\]", re.I)
_REFS = re.compile(r"^\W*(?:\d+\.?\s*)?(?:r ?eferences(?: and notes)?|bibliography|"
                   r"literature cited)\s*$", re.I | re.M)
_INVISIBLE = re.compile("[\u200b\u200c\u200d\u2060\ufeff]")
MAX_PAGES = 60                                   # a book's links are not the book's own

# Raised when the search gets better: papers still missing a link are then searched again.
RULES = 2
RETRY = 30 * 86400                               # ask online again: code often follows the paper
SEARCH_GAP = 6.5                                 # s; Hugging Face allows 50 searches in 5 minutes
_STOP = set("""the and for with from via using learning robot robots robotic robotics deep neural
network networks model models policy policies control reinforcement based towards toward through
code project page github paper website view www com http https home index html site data training
motion language general large high fast real world time system systems""".split())


def clean(url):
    """A safe http(s) URL, or None."""
    url = _INVISIBLE.sub("", (url or "").replace("\u00ad", "")).strip().rstrip(".,;:'\"”’*")
    if not url:
        return None
    url = url.replace("\u02dc", "~").replace("\u223c", "~")      # TeX tildes
    if re.match(r"(?:mailto|tel|file|javascript|ftp|data|doi):", url, re.I):
        return None
    if "://" not in url:
        url = "https://" + url
    try:
        p = urllib.parse.urlparse(url)
    except ValueError:
        return None
    if p.scheme.lower() not in ("http", "https") or "." not in (p.hostname or ""):
        return None
    return url


def open_url(url):
    url = clean(url)
    if url:
        webbrowser.open(url)
    return bool(url)


def _repo(url):
    """'owner/repo' URL (a sub-folder link is kept), or None for an owner page."""
    p = urllib.parse.urlparse(url)
    parts = [x for x in p.path.split("/") if x]
    if not _CODE_HOST.match(p.netloc) or len(parts) < 2 or \
            parts[0] in ("topics", "orgs", "features", "sponsors"):
        return None
    parts[1] = re.sub(r"\.git$", "", parts[1])
    return f"https://{p.netloc.lower()}/" + "/".join(parts)


def _words(text):
    """Name-like words: 'DreamWaQ: …' and '…/view/dreamwaq' share one."""
    out = set()
    for w in re.findall(r"[A-Za-z][A-Za-z0-9]+", text or ""):
        if len(w) >= 3 and w.lower() not in _STOP:
            out.add(w.lower())
    return out


def _names_match(title, url):
    p = urllib.parse.urlparse(url)
    host = p.netloc.lower()
    path = p.path
    if _CODE_HOST.match(host):
        path = "/".join(path.split("/")[2:])         # the repository, not its owner
        host = ""
    where = re.sub(r"[^a-z0-9]", "", (host.split(".")[0] if _PAGE_HOST.search(host) else "")
                   + path.lower())
    words = _words(title)
    if any(w in where for w in words if len(w) >= 4):
        return True
    short = re.match(r"\s*([\w\-+.]{2,20})\s*:", title or "")    # "IRIS: …"
    if short and re.sub(r"[^a-z0-9]", "", short.group(1).lower()) in where:
        return True
    initials = "".join(w[0] for w in re.findall(r"[A-Za-z][\w]*", title or "")).lower()
    tokens = re.findall(r"[a-z]{3,}", (path if not host else host.split(".")[0] + path).lower())
    return any(t in initials for t in tokens if t not in _STOP)


def _plain(text):
    """Page text with its URLs in one piece: no invisible characters, no 'https:// github.com'."""
    text = _INVISIBLE.sub("", text.replace("\u00ad", ""))
    return re.sub(r"\b(https?:)\s*(//)\s*(?=[\w-]+\.)", r"\1\2", text, flags=re.I)


def _url_at(m, text):
    """The URL of an _URL match, completed when it was wrapped onto the next line."""
    raw = m.group(0)
    if raw[-1] in "-/_" or raw.endswith("github."):
        more = re.match(r"\s*\n\s*([\w\-./~]+)", text[m.end():m.end() + 120])
        if more:
            raw += more.group(1)
    return clean(raw)


def _whole(url, linked):
    """The PDF's own link is complete, its printed text may be cut by a line break."""
    bare = [re.sub(r"^https?://(www\.)?", "", x).lower().rstrip("/") for x in [url, *linked]]
    for same in (lambda x: x == bare[0], lambda x: x.startswith(bare[0]),
                 lambda x: bare[0][:22] in x):
        for x, link in zip(bare[1:], linked):
            if same(x):
                return link
    return url


def _candidates(doc, pages=2):
    """(url, page number, text around it, shown as a URL?)"""
    for n in range(min(pages, len(doc))):
        page = doc[n]
        tp = page.get_textpage()                 # parsed once, used for every link
        text = _plain(page.get_text(textpage=tp))
        linked = []
        for ln in page.get_links():
            url = clean(ln.get("uri"))
            if not url:
                continue
            r = ln["from"]
            shown = page.get_textbox(r, textpage=tp)
            around = page.get_textbox(fitz.Rect(r.x0 - 260, r.y0 - 13, r.x1 + 80, r.y1 + 2),
                                      textpage=tp)
            linked.append(url)
            visible = bool(re.search(r"https?:|www\.|\.(?:io|com|org|cc|ai)\b", shown))
            yield url, n, " ".join(around.split()), visible
        for m in _URL.finditer(text):
            end = m.end()
            url = _url_at(m, text)
            if not url:
                continue
            url = _whole(url, linked)
            if url:
                yield url, n, " ".join(text[max(0, m.start() - 140):end + 30].split()), True


def _short_name(title, url):
    """Is the paper's own name ('QTRAN: …', 'ORB-SLAM2: …') the name of the repository or page?"""
    m = re.match(r"\s*([\w\-+. ]{3,24}?)\s*:", title or "")
    name = re.sub(r"[^a-z0-9]", "", m.group(1).lower()) if m else ""
    p = urllib.parse.urlparse(url)
    last = [x for x in p.path.split("/") if x][-1:]
    slug = re.sub(r"[^a-z0-9]", "", last[0].lower()) if last else ""
    return (len(name) >= 4 and slug == name) or \
        (len(slug) >= 12 and slug in re.sub(r"[^a-z0-9]", "", (title or "").lower()))


def _footnote(text, at):
    """What the sentence with the footnote mark says, for a URL printed as footnote '4https://…'."""
    mark = re.search(r"(?:^|\n)\s*(\d{1,2})\s*$", text[max(0, at - 8):at])
    if not mark:
        return ""
    ref = re.search(rf"[a-z)\]][.,]?{mark.group(1)}(?![\d.]*\d)(?=[\s.,;)])", text[:at])
    return text[max(0, ref.start() - 259):ref.start() + 1] if ref else ""


def _later(doc, title):
    """(page_url, code_url) stated further on: a footnote in the methods, 'Data availability'."""
    found = {"page": (0, None), "code": (0, None)}
    in_refs = False
    for n in range(min(len(doc), MAX_PAGES)):
        page = doc[n]
        tp = page.get_textpage()
        text = _plain(page.get_text(textpage=tp))
        refs = _REFS.search(text)
        refs_from = 0 if in_refs else refs.start() if refs else len(text)
        in_refs = in_refs or bool(refs)
        links = [(u, ln["from"]) for ln in page.get_links() for u in [clean(ln.get("uri"))] if u]
        linked = [u for u, _ in links]
        spots = []                               # (url, text before it, in the reference list?)
        for m in _URL.finditer(text):
            url = _url_at(m, text)
            if url:
                spots.append((_whole(url, linked), _footnote(text, m.start())
                              or text[max(0, m.start() - 260):m.start()], m.start() >= refs_from))
        if _STATED.search(" ".join(text.split())):
            seen = {u for u, *_ in spots}
            for url, box in links:               # "… at the following site": no URL in print
                if url not in seen:
                    near = fitz.Rect(box.x0 - 260, box.y0 - 13, box.x1, box.y1 + 2)
                    spots.append((url, _plain(page.get_textbox(near, textpage=tp)), True))
        for url, before, late in spots:
            before = " ".join(re.sub(r"-\s*\n\s*", "", before).split())
            before = re.sub(r"(?<![\w.])\d{1,2}(?=[A-Z][a-z])", "", before)     # "1Code": footnote
            # this sentence only; an earlier URL also starts a new one
            said = re.split(r"(?<=[a-z\d)\]][.!?]) (?=\W?[A-Z\d])|https?://\S+", before)[-1]
            stated = bool(_STATED.search(said)) and not _THEIRS.search(said)
            ours = stated and bool(_OURS.search(said) or _OURS.search(before[-200:]))
            named = not late and _short_name(title, url)
            if not (named or ours or (stated and not late)):
                continue
            host = urllib.parse.urlparse(url).netloc.lower().split(":")[0]
            score = (3 if named or _short_name(title, url) else 0) + (2 if ours else 0) + \
                (1 if stated else 0)
            if _CODE_HOST.match(host):
                url, kind = _repo(url), "code"
            else:
                hosted = bool(_PAGE_HOST.search(host)) or host == "sites.google.com"
                kind = "page"
                if _NOT_PAGE.search(host) or not (hosted or named):
                    continue
            if url and score > found[kind][0]:
                found[kind] = (score, url)
    return found["page"][1], found["code"][1]


def rank(title, cands):
    """Best (page_url, code_url) with a convincing score."""
    best = {"page": (0, None), "code": (0, None)}
    cands = list(cands)
    repos = {_repo(u).split("/")[4].lower() for u, *_ in cands if _repo(u)}
    for url, n, around, visible in cands:
        host = urllib.parse.urlparse(url).netloc.lower().split(":")[0]
        before = around.replace(url, " ")
        named = _names_match(title, url) or host.split(".")[0] in repos
        score = (1 if n == 0 else 0) + (3 if named else 0) + \
            (1 if _SAY_OURS.search(before) else 0)
        if _CODE_HOST.match(host):
            url, kind = _repo(url), "code"
            if not url:
                continue
            score += 2 if _SAY_CODE.search(re.sub(r"\S*github\.com\S*", " ", before)) else 0
        else:
            if _NOT_PAGE.search(host):
                continue
            kind = "page"
            path = urllib.parse.urlparse(url).path.strip("/")
            hosted = bool(_PAGE_HOST.search(host)) or host == "sites.google.com"
            score += 2 if _SAY_PAGE.search(before) else 0
            score += (1 if hosted else 0) + (1 if visible else 0)
            if not path and not hosted and not named:
                score -= 2                       # a lab's or company's front page
            bare = re.escape(re.sub(r"^https?://", "", url).rstrip("/"))
            if re.search(rf"\b(?:page|web ?site)\s*:\s*(?:https?://)?{bare}", around, re.I):
                score += 2                       # "Page: https://…"
        if score > best[kind][0]:
            best[kind] = (score, url)
    return tuple(best[k][1] if best[k][0] >= 3 else None for k in ("page", "code"))


def arxiv_id(doi, text=""):
    m = re.search(r"arxiv\.(\d{4}\.\d{4,5})", doi or "", re.I) or \
        re.search(r"arXiv:\s?(\d{4}\.\d{4,5})", text or "")
    return m and m.group(1)


def from_pdf(path, title, doi=None):
    """(page_url, code_url, arXiv id) read from the PDF."""
    with fitz.open(path) as doc:
        page, code = rank(title, _candidates(doc))
        if not (page and code):
            later = _later(doc, title)
            page, code = page or later[0], code or later[1]
        return page, code, arxiv_id(doi, doc[0].get_text() if len(doc) else "")


def _arxiv_by_title(title):
    """arXiv id of the paper with exactly this title (published PDFs don't print theirs)."""
    if len(enrich._norm(title)) < 25:            # short titles are not unique
        return None
    q = urllib.parse.urlencode({"q": title, "limit": 3})
    data, status = enrich._get(f"https://huggingface.co/api/papers/search?{q}", retries=0)
    if status not in (None, 404):
        raise enrich.NetworkError(f"HTTP {status}")
    for hit in data if isinstance(data, list) else []:
        p = hit.get("paper") or hit
        if p.get("id") and enrich._norm(p.get("title")) == enrich._norm(title):
            return p["id"]
    return None


def online(arxiv):
    """(page_url, code_url) that Hugging Face Papers lists for an arXiv paper; raises
    enrich.NetworkError when there was no proper answer (ask again another time)."""
    data, status = enrich._get(f"https://huggingface.co/api/papers/{arxiv}", retries=0)
    if status not in (None, 404):
        raise enrich.NetworkError(f"HTTP {status}")
    if not isinstance(data, dict):
        return None, None
    page, code = clean(data.get("projectPage")), clean(data.get("githubRepo"))
    if page and _CODE_HOST.match(urllib.parse.urlparse(page).netloc):
        page, code = None, code or page
    return page, code and _repo(code)


def fill(lib, on_paper=None, stop=None):
    """Look for links of every paper not looked at yet: first in the PDFs on this Mac, then (for
    papers still missing one) on Hugging Face. Links edited by hand are left alone."""
    stop = stop or (lambda: False)
    lib.links_look_again(RULES, RETRY)
    ask = []
    for p in lib.papers_for_links():
        if stop():
            return
        path = p["abspath"]
        try:
            if getattr(os.stat(path), "st_flags", 0) & 0x40000000:
                continue                         # iCloud only: another time, don't download
            if p["links_at"]:                    # only the online part is left
                page, code = p["page_url"], p["code_url"]
                with fitz.open(path) as doc:
                    arxiv = arxiv_id(p["doi"], doc[0].get_text() if len(doc) else "")
            else:
                page, code, arxiv = from_pdf(path, p["title"], p["doi"])
        except Exception:                        # missing or damaged file
            continue
        src = []
        if not p["links_at"]:
            # the PDF's own link replaces one found online; keep those it does not have
            online_had = (p["links_src"] or "").split(",")
            if not page and p["page_url"]:
                page = p["page_url"]
                src += ["page"] if "page" in online_had else []
            if not code and p["code_url"]:
                code = p["code_url"]
                src += ["code"] if "code" in online_had else []
            lib.set_links(p["id"], page, code, ",".join(src))
            if on_paper and (page, code) != (p["page_url"], p["code_url"]):
                on_paper(p["id"])
        else:
            src = [k for k in (p["links_src"] or "").split(",") if k]
        if page and code:
            lib.set_links_online(p["id"], src=",".join(src))
        else:
            ask.append((p["id"], page, code, arxiv, p["title"], src))
        time.sleep(0.05)                         # leave the UI some air
    ask.sort(key=lambda a: not a[3])             # known arXiv ids first: not held up by searches
    failed, next_search = 0, 0
    for pid, page, code, arxiv, title, src in ask:
        if stop():
            return
        if not arxiv:
            while time.time() < next_search:
                if stop():
                    return
                time.sleep(0.3)
            next_search = time.time() + SEARCH_GAP
        try:
            arxiv = arxiv or _arxiv_by_title(title)
            hf_page, hf_code = online(arxiv) if arxiv else (None, None)
        except enrich.NetworkError:
            failed += 1
            if failed == 3:
                return                           # offline or rate-limited: next launch
            continue
        failed = 0
        new = [k for k, old, got in (("page", page, hf_page), ("code", code, hf_code))
               if got and not old]
        lib.set_links_online(pid, page or hf_page, code or hf_code, ",".join(src + new))
        if on_paper and new:
            on_paper(pid)
