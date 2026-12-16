"""Find a paper's own project page and code repository.

PDFs also link to other people's repositories, publishers, labs and robots, so every candidate is
scored on where it stands, what the sentence around it says and whether it shares a name with the
title; weak ones are dropped (no link is better than a wrong one)."""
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
_SAY_PAGE = re.compile(r"\b(?:project|website|web ?page|web ?site|homepage|videos?|demos?|"
                       r"supplementary|visuali[sz]ations?|blog)\b", re.I)
_SAY_OURS = re.compile(r"\b(?:our|we|this (?:paper|work)|available|released?|project|found at|"
                       r"see|visit|more (?:details|results|information))\b", re.I)
_STOP = set("""the and for with from via using learning robot robots robotic robotics deep neural
network networks model models policy policies control reinforcement based towards toward through
code project page github paper website view www com http https home index html site data training
motion language general large high fast real world time system systems""".split())


def clean(url):
    """A safe http(s) URL, or None."""
    url = (url or "").strip().rstrip(".,;:'\"”’*")
    if not url:
        return None
    url = url.replace("\u02dc", "~").replace("\u223c", "~")      # TeX tildes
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


def _candidates(doc, pages=2):
    """(url, page number, text around it, shown as a URL?)"""
    for n in range(min(pages, len(doc))):
        page = doc[n]
        tp = page.get_textpage()                 # parsed once, used for every link
        text = page.get_text(textpage=tp)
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
            raw, end = m.group(0), m.end()
            if raw[-1] in "-/_" or raw.endswith("github."):        # wrapped onto the next line
                more = re.match(r"\s*\n\s*([\w\-./~]+)", text[end:end + 120])
                if more:
                    raw += more.group(1)
            url = clean(raw)
            if not url:
                continue
            # the PDF's own link is complete, its printed text may be cut by a line break
            stem = re.sub(r"^https?://(www\.)?", "", url).lower()[:22]
            url = next((x for x in linked if stem in x.lower()), url)
            if url:
                yield url, n, " ".join(text[max(0, m.start() - 140):end + 30].split()), True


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
        if score > best[kind][0]:
            best[kind] = (score, url)
    return tuple(best[k][1] if best[k][0] >= 3 else None for k in ("page", "code"))


def arxiv_id(doi, text=""):
    m = re.search(r"arxiv\.(\d{4}\.\d{4,5})", doi or "", re.I) or \
        re.search(r"arXiv:\s?(\d{4}\.\d{4,5})", text or "")
    return m and m.group(1)


def from_pdf(path, title, doi=None):
    """(page_url, code_url, arXiv id) read from the first two pages."""
    with fitz.open(path) as doc:
        page, code = rank(title, _candidates(doc))
        return page, code, arxiv_id(doi, doc[0].get_text() if len(doc) else "")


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
    arXiv papers still missing one) on Hugging Face. Links edited by hand are left alone."""
    stop = stop or (lambda: False)
    ask = []
    for p in lib.papers_for_links():
        if stop():
            return
        path = p["abspath"]
        try:
            if getattr(os.stat(path), "st_flags", 0) & 0x40000000:
                continue                         # iCloud only: another time, don't download
            page, code, arxiv = from_pdf(path, p["title"], p["doi"])
        except Exception:                        # missing or damaged file
            continue
        if not p["links_at"]:
            lib.set_links(p["id"], page, code)
            if on_paper and (page or code):
                on_paper(p["id"])
        else:
            page, code = p["page_url"], p["code_url"]
        if arxiv and not (page and code):
            ask.append((p["id"], page, code, arxiv))
        else:
            lib.set_links_online(p["id"])
        time.sleep(0.05)                         # leave the UI some air
    for pid, page, code, arxiv in ask:
        if stop():
            return
        try:
            hf_page, hf_code = online(arxiv)
        except enrich.NetworkError:
            return                               # offline or rate-limited: next launch
        src = [k for k, old, new in (("page", page, hf_page), ("code", code, hf_code))
               if new and not old]
        lib.set_links_online(pid, page or hf_page, code or hf_code, ",".join(src))
        if on_paper and src:
            on_paper(pid)
