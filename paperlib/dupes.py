"""Papers that are in the library more than once: same DOI, (nearly) the same title, or the same
PDF byte for byte."""

import json
import os
from difflib import SequenceMatcher

from . import enrich
from .share import file_hash

SIMILAR = 0.93          # title similarity counted as the same paper (as when adding papers)


def _pair(a, b):
    return f"{min(a, b)}-{max(a, b)}"


def ignored(lib):
    try:
        return set(json.loads(lib.get_meta("dupes_ignored") or "[]"))
    except ValueError:
        return set()


def ignore_group(lib, ids):
    """'Not duplicates': never show these papers together again."""
    keep = ignored(lib) | {_pair(a, b) for a in ids for b in ids if a < b}
    lib.set_meta("dupes_ignored", json.dumps(sorted(keep)))
    lib.conn.commit()


def find(lib, progress=None):
    """[[(paper, reason), ...], ...]: groups of papers that look like the same one."""
    rows = [dict(r) for r in lib.conn.execute(
        "SELECT id, title, doi, file_size, file_mtime, relpath FROM papers WHERE missing=0")]
    skip = ignored(lib)
    parent = {r["id"]: r["id"] for r in rows}
    why = {}

    def root(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def join(a, b, reason):
        if _pair(a, b) in skip:
            return
        ra, rb = root(a), root(b)
        if ra != rb:
            parent[rb] = ra
        why.setdefault(a, reason)
        why.setdefault(b, reason)

    by_doi, by_size = {}, {}
    for r in rows:
        doi = (r["doi"] or "").strip().lower()
        if doi:
            by_doi.setdefault(doi, []).append(r["id"])
        if r["file_size"]:
            by_size.setdefault(r["file_size"], []).append(r)
    for ids in by_doi.values():
        for b in ids[1:]:
            join(ids[0], b, "same DOI")

    norm = [(r["id"], enrich._norm(r["title"])) for r in rows if r["title"]]
    n = len(norm)
    for i, (a, ta) in enumerate(norm):
        if progress and i % 50 == 0:
            progress(i, n)
        if len(ta) < 8:
            continue
        sm = SequenceMatcher(None, ta)
        for b, tb in norm[i + 1:]:
            if ta == tb:
                join(a, b, "same title")
                continue
            if len(tb) < 8 or abs(len(ta) - len(tb)) > 0.15 * max(len(ta), len(tb)):
                continue
            sm.set_seq1(tb)
            if sm.real_quick_ratio() >= SIMILAR and sm.quick_ratio() >= SIMILAR \
                    and sm.ratio() >= SIMILAR:
                join(a, b, "nearly the same title")

    for same in by_size.values():
        if len(same) < 2:
            continue
        hashes = {}
        for r in same:
            try:
                digest = file_hash(os.path.join(lib.root, r["relpath"]), r["file_mtime"])
            except OSError:
                continue
            hashes.setdefault(digest, []).append(r["id"])
        for ids in hashes.values():
            for b in ids[1:]:
                join(ids[0], b, "identical PDF")

    groups = {}
    for r in rows:
        groups.setdefault(root(r["id"]), []).append(r["id"])
    out = []
    for ids in groups.values():
        if len(ids) > 1:
            out.append([(lib.get_paper(i), why.get(i, "")) for i in sorted(ids)])
    out.sort(key=lambda g: (g[0][0]["title"] or g[0][0]["filename"]).lower())
    return out
