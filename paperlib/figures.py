"""Main figure of an arXiv paper, for the Discover preview.

1. arXiv's HTML rendering (arxiv.org/html/<id>): the first real <figure> image
   — on most papers that is the teaser / overview figure.
2. Fallback: download the PDF and cut out the largest figure on its first
   pages (an embedded picture, or a cluster of vector drawings).

Results are cached as PNG in ~/Library/Application Support/PaperLibrary/figures
(kept out of iCloud). Images are decoded and scaled with PyMuPDF, so no
imaging library is needed and Tk gets plain PNG data.
"""
from __future__ import annotations

import base64
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request

from . import config, enrich, importer

try:
    import fitz  # PyMuPDF
except Exception:  # pragma: no cover
    fitz = None

TIMEOUT = 20
_UA = importer._UA
_NONE = b"none"                      # cache marker: no figure could be found


def cache_dir():
    d = os.path.join(config.support_dir(), "figures")
    os.makedirs(d, exist_ok=True)
    return d


def _cache_path(arxiv_id):
    return os.path.join(cache_dir(), re.sub(r"[^\w.-]", "_", arxiv_id) + ".png")


def cached(arxiv_id):
    """Path of the cached PNG, '' if known to have none, None if not tried."""
    p = _cache_path(arxiv_id)
    if not os.path.exists(p):
        return None
    with open(p, "rb") as f:
        head = f.read(len(_NONE))
    return "" if head == _NONE else p


def _get(url, accept="*/*", limit=30 * 2**20):
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=enrich._SSL_CTX) as r:
        data = r.read(limit + 1)
        if len(data) > limit:
            raise ValueError("too large")
        return data, r.geturl()


# ---- 1. arXiv HTML ---------------------------------------------------------
_FIG = re.compile(r"<figure\b[^>]*>(.*?)</figure>", re.S | re.I)
_IMG = re.compile(r"<img\b([^>]*)>", re.I)
_ATTR = re.compile(r'(\w[\w-]*)\s*=\s*"([^"]*)"')


def _html_figure(arxiv_id):
    try:
        page, final = _get(f"https://arxiv.org/html/{arxiv_id}", "text/html")
    except (urllib.error.URLError, OSError, ValueError):
        return None
    text = page.decode("utf-8", "replace")
    if "ltx_document" not in text:              # no HTML version for this paper
        return None
    base = final        # src is relative to the page URL as served (with or without "/")
    for fig in _FIG.findall(text):
        for attrs in _IMG.findall(fig):
            a = dict(_ATTR.findall(attrs))
            src = a.get("src")
            if not src or src.startswith("data:"):
                continue
            try:                                # skip icons / tiny inline images
                if int(float(a.get("width", "999"))) < 150:
                    continue
            except ValueError:
                pass
            try:
                data, _ = _get(urllib.parse.urljoin(base, src), "image/*")
            except (urllib.error.URLError, OSError, ValueError):
                continue
            png = _to_png(data, src.rsplit(".", 1)[-1].lower())
            if png:
                return png
    return None


# ---- 2. PDF fallback -------------------------------------------------------
def _pdf_figure(pdf_url):
    if fitz is None or not pdf_url:
        return None
    try:
        path = importer.download(pdf_url)
    except importer.ImportError_:
        return None
    try:
        with fitz.open(path) as doc:
            best = None                         # (area, page_no, rect)
            for pno in range(min(3, len(doc))):
                page = doc[pno]
                pa = page.rect.width * page.rect.height
                # pictures first: a figure is often a grid of several images,
                # so merge images that (nearly) touch into one block
                groups = _merge([fitz.Rect(i["bbox"]) & page.rect
                                 for i in page.get_image_info()], gap=14)
                cands = [g for g in groups if _figure_like(g, page.rect)]
                if not cands:                   # vector figure: drawing clusters
                    try:
                        cands = [r for r in (fitz.Rect(c) & page.rect
                                             for c in page.cluster_drawings())
                                 if _figure_like(r, page.rect)
                                 and not _mostly_text(page, r)]
                    except Exception:
                        cands = []
                for r in cands:
                    area = r.width * r.height
                    if best is None or area > best[0]:
                        best = (area, pno, r)
                if best and best[1] == pno and best[0] > 0.15 * pa:
                    break                       # a large figure on an early page
            if not best:
                return None
            _, pno, r = best
            r = fitz.Rect(r.x0 - 4, r.y0 - 4, r.x1 + 4, r.y1 + 4) & doc[pno].rect
            pix = doc[pno].get_pixmap(matrix=fitz.Matrix(3, 3), clip=r, alpha=False)
            return pix.tobytes("png")
    except Exception:
        return None
    finally:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)


def _merge(rects, gap):
    rects = [r for r in rects if r.width > 20 and r.height > 20]
    merged = True
    while merged:
        merged = False
        out = []
        for r in rects:
            for i, o in enumerate(out):
                if (fitz.Rect(o.x0 - gap, o.y0 - gap, o.x1 + gap, o.y1 + gap)
                        .intersects(r)):
                    out[i] = o | r
                    merged = True
                    break
            else:
                out.append(fitz.Rect(r))
        rects = out
    return rects


def _figure_like(r, page_rect):
    pa = page_rect.width * page_rect.height
    area = r.width * r.height
    return (0.05 * pa < area < 0.85 * pa and r.width > page_rect.width * 0.3
            and r.height > 60)


def _mostly_text(page, r):
    """Drawing clusters around tables/headers: lots of words inside."""
    words = page.get_text("words", clip=r)
    return len(words) > 120


def _to_png(data, ext):
    if fitz is None:
        return data if data[:8] == b"\x89PNG\r\n\x1a\n" else None
    ext = {"jpg": "jpeg", "svg": "svg", "gif": "gif", "png": "png",
           "jpeg": "jpeg", "webp": "webp"}.get(ext, "png")
    try:
        with fitz.open(stream=data, filetype=ext) as doc:
            page = doc[0]
            if page.rect.width < 150 or page.rect.height < 60:
                return None
            z = 2 if ext == "svg" else 1        # vector: render sharper
            return page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False).tobytes("png")
    except Exception:
        return None


def fetch(arxiv_id, pdf_url):
    """Find, cache and return the PNG path of the main figure ('' if none).
    Network; call from a worker thread."""
    c = cached(arxiv_id)
    if c is not None:
        return c
    png = _html_figure(arxiv_id) or _pdf_figure(pdf_url)
    path = _cache_path(arxiv_id)
    with open(path + ".tmp", "wb") as f:
        f.write(png or _NONE)
    os.replace(path + ".tmp", path)
    return path if png else ""


def scaled_png_b64(path, max_w, max_h):
    """PNG (base64, for tk.PhotoImage(data=...)) scaled to fit max_w x max_h."""
    with fitz.open(path) as doc:
        page = doc[0]
        w, h = page.rect.width, page.rect.height
        z = min(max_w / w, max_h / h, 2.0)
        pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
        return base64.b64encode(pix.tobytes("png"))
