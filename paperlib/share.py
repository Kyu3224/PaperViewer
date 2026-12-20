"""Share papers with someone else: export a selection to one .paperlib file (a zip with the PDFs and
a manifest.json of their metadata), and import such a file, skipping papers already in the
library."""

import datetime
import hashlib
import json
import os
import tempfile
import time
import zipfile
from types import SimpleNamespace

from . import __version__, enrich, importer

FORMAT = "paperlibrary-share"
VERSION = 1
EXT = ".paperlib"
MAX_PAPERS = 5000
MAX_MANIFEST = 50 * 1024 * 1024


class ShareError(Exception):
    pass


def _sha256(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


_hash_cache = {}       # (path, mtime) -> sha256 of library PDFs


def file_hash(path, mtime=None):
    """SHA-256 of a PDF in the library, remembered while its mtime stays the same."""
    key = (path, mtime)
    if key not in _hash_cache:
        _hash_cache[key] = _sha256(path)
    return _hash_cache[key]


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------
def export_papers(lib, ids, dest, include_notes=False, progress=None, cancel=None,
                  collection=None):
    """Write the papers `ids` with their PDFs to `dest`. Returns (exported, skipped titles).
    Papers whose PDF is missing are left out."""
    say = progress or (lambda *_: None)
    tmp = dest + ".part"
    entries, skipped, used = [], [], set()
    try:
        with zipfile.ZipFile(tmp, "w") as z:
            for i, pid in enumerate(ids, 1):
                if cancel is not None and cancel.is_set():
                    raise ShareError("Stopped.")
                p = lib.get_paper(pid)
                if not p:
                    continue
                label = p["title"] or p["filename"]
                say(i, len(ids), label)
                src = p["abspath"]
                if not os.path.isfile(src):
                    skipped.append(label)
                    continue
                name = p["filename"]
                stem, ext = os.path.splitext(name)
                n = 2
                while name.lower() in used:
                    name = f"{stem} ({n}){ext}"
                    n += 1
                used.add(name.lower())
                try:
                    z.write(src, "pdfs/" + name, compress_type=zipfile.ZIP_STORED)
                    digest = _sha256(src)
                except OSError:
                    skipped.append(label)
                    continue
                entries.append({
                    "title": p["title"], "authors": p["authors"], "year": p["year"],
                    "venue": p["venue"], "doi": p["doi"], "abstract": p["abstract"],
                    "category": p["category"], "also": p["also"], "tags": p["tags"],
                    "page_url": p.get("page_url"), "code_url": p.get("code_url"),
                    "citations": p.get("citations"), "citations_src": p.get("citations_src"),
                    "ext_id": p.get("ext_id"), "meta_source": p.get("meta_source"),
                    "notes": (p["notes"] or "") if include_notes else "",
                    "filename": p["filename"], "pdf": "pdfs/" + name,
                    "size": os.path.getsize(src), "sha256": digest})
            manifest = {"format": FORMAT, "version": VERSION, "app_version": __version__,
                        "exported_at": datetime.datetime.now().isoformat(timespec="seconds"),
                        "collection": collection, "papers": entries}
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1),
                       compress_type=zipfile.ZIP_DEFLATED)
        if not entries:
            raise ShareError("None of these papers has its PDF on this Mac.")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return len(entries), skipped


# --------------------------------------------------------------------------
# Import
# --------------------------------------------------------------------------
def read_package(path):
    """Open a .paperlib file and return (zipfile, list of entries, collection name or None). Each
    entry is the manifest's dict; unusable ones get `problem`."""
    try:
        z = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        raise ShareError("This is not a PaperLibrary export file.")
    try:
        info = z.getinfo("manifest.json")
        if info.file_size > MAX_MANIFEST:
            raise ShareError("The file list inside is too large.")
        manifest = json.loads(z.read(info).decode("utf-8"))
    except (KeyError, ValueError, UnicodeDecodeError):
        z.close()
        raise ShareError("This is not a PaperLibrary export file.")
    except ShareError:
        z.close()
        raise
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        z.close()
        raise ShareError("This is not a PaperLibrary export file.")
    if int(manifest.get("version") or 0) > VERSION:
        z.close()
        raise ShareError("This file comes from a newer PaperLibrary. Update the app to open it.")
    names = set(z.namelist())
    entries = []
    for e in (manifest.get("papers") or [])[:MAX_PAPERS]:
        if not isinstance(e, dict):
            continue
        e = _clean_entry(e)
        if not e["pdf"] or e["pdf"] not in names:
            e["problem"] = "PDF not in the file"
        entries.append(e)
    return z, entries, _text(manifest.get("collection"), 200)


def _text(v, limit=20000):
    return v.strip()[:limit] if isinstance(v, str) and v.strip() else None


def _list(v, limit=200):
    return [s.strip()[:300] for s in v if isinstance(s, str) and s.strip()][:limit] \
        if isinstance(v, list) else []


def _clean_entry(e):
    """Only the fields we know, with the types we expect: the file comes from someone else."""
    try:
        year = int(e.get("year")) if e.get("year") else None
    except (TypeError, ValueError):
        year = None
    try:
        cites = int(e.get("citations")) if e.get("citations") is not None else None
    except (TypeError, ValueError):
        cites = None
    try:
        size = int(e.get("size")) if e.get("size") else None
    except (TypeError, ValueError):
        size = None
    url = lambda v: v if isinstance(v, str) and v.startswith(("http://", "https://")) else None
    return {"title": _text(e.get("title"), 1000), "authors": _list(e.get("authors")),
            "year": year, "venue": _text(e.get("venue"), 500), "doi": _text(e.get("doi"), 300),
            "abstract": _text(e.get("abstract")), "category": _text(e.get("category"), 200),
            "also": _list(e.get("also"), 5), "tags": _list(e.get("tags"), 50),
            "page_url": url(e.get("page_url")), "code_url": url(e.get("code_url")),
            "citations": cites, "citations_src": _text(e.get("citations_src"), 100),
            "ext_id": _text(e.get("ext_id"), 300), "meta_source": _text(e.get("meta_source"), 100),
            "notes": _text(e.get("notes"), 200000) or "",
            "filename": _text(e.get("filename"), 300) or "paper.pdf",
            "pdf": _text(e.get("pdf"), 500), "size": size,
            "sha256": _text(e.get("sha256"), 64), "problem": None, "duplicate": None}


def find_duplicate(lib, e):
    """The paper in the library that `e` already is: same DOI, (nearly) the same title, or the same
    PDF file byte for byte."""
    dup = importer.find_duplicate(lib, e["title"], e["doi"])
    if dup:
        return dup
    if e["size"] and e["sha256"]:
        for r in lib.conn.execute("SELECT id, title, relpath, file_mtime FROM papers "
                                  "WHERE file_size=? AND missing=0", (e["size"],)):
            try:
                same = file_hash(os.path.join(lib.root, r["relpath"]), r["file_mtime"]) \
                    == e["sha256"]
            except OSError:
                continue
            if same:
                return {"id": r["id"], "title": r["title"], "relpath": r["relpath"]}
    return None


def check_duplicates(lib, entries):
    """Mark each entry's `duplicate`: a paper already in the library, or an earlier entry of the
    same file."""
    seen_doi, seen_title, seen_hash = {}, {}, {}
    for i, e in enumerate(entries):
        if e["problem"]:
            continue
        e["duplicate"] = find_duplicate(lib, e)
        if e["duplicate"]:
            continue
        doi = (e["doi"] or "").lower()
        nt = enrich._norm(e["title"] or "")
        j = seen_doi.get(doi) if doi else None
        if j is None and nt:
            j = seen_title.get(nt)
        if j is None and e["sha256"]:
            j = seen_hash.get(e["sha256"])
        if j is not None:
            e["duplicate"] = {"id": None, "title": entries[j]["title"],
                              "relpath": "twice in this file"}
            continue
        if doi:
            seen_doi[doi] = i
        if nt:
            seen_title[nt] = i
        if e["sha256"]:
            seen_hash[e["sha256"]] = i
    return entries


def import_entry(lib, z, e, fallback_category="Imported"):
    """Copy one entry's PDF into the library and index it with its metadata. Returns the new id."""
    info = z.getinfo(e["pdf"])
    if info.file_size > importer.MAX_BYTES:
        raise ShareError("PDF is too large (over 200 MB).")
    tmpdir = tempfile.mkdtemp(prefix="paperlib_")
    path = os.path.join(tmpdir, "paper.pdf")
    try:
        with z.open(info) as src, open(path, "wb") as out:
            head = src.read(1024)
            if b"%PDF" not in head:
                raise ShareError("Not a PDF.")
            out.write(head)
            while True:
                b = src.read(1 << 20)
                if not b:
                    break
                out.write(b)
    except BaseException:
        importer.discard_path(path)
        raise
    try:
        category = importer.safe_category(e["category"] or fallback_category)
    except importer.ImportError_:
        category = fallback_category
    also = []
    for c in e["also"]:
        try:
            also.append(importer.safe_category(c))
        except importer.ImportError_:
            pass
    p = SimpleNamespace(
        tmp_path=path, category=category, also=also,
        filename=os.path.basename(e["filename"]) or "paper.pdf",
        title=e["title"], authors=e["authors"], year=e["year"], venue=e["venue"],
        doi=e["doi"], abstract=e["abstract"],
        meta_source=e["meta_source"] or "shared", tags=e["tags"],
        citations=e["citations"], cite_src=e["citations_src"], ext_id=e["ext_id"])
    try:
        pid = importer.commit(p, lib)
    except BaseException:
        importer.discard_path(path)
        raise
    if e["page_url"] or e["code_url"]:      # still looked up online when one is missing
        lib.set_links(pid, e["page_url"], e["code_url"])
    if e["notes"]:
        lib.update_paper(pid, notes=e["notes"])
    return pid


def default_filename(n):
    return f"Papers-{n}-{time.strftime('%Y%m%d')}{EXT}"
