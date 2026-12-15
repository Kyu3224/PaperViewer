"""Walk the library root, extract metadata, and sync it into the database.

The scan is non-destructive (it only reads PDFs) and incremental: a PDF whose
size and mtime are unchanged since the last scan is skipped, so re-scanning a
large library is fast.
"""

import os

from . import metadata

# Folders that are never treated as paper categories.
IGNORE_DIRS = {"PaperLibrary", ".git", "__pycache__", "build", "dist", ".venv"}


def _skip_dir(name):
    return (name in IGNORE_DIRS or name.startswith(".")
            or name.startswith("_app") or name.endswith(".app"))


def _iter_pdfs(root):
    for entry in sorted(os.listdir(root)):
        full = os.path.join(root, entry)
        if not os.path.isdir(full):
            continue
        if _skip_dir(entry):
            continue
        category = entry
        for dirpath, dirnames, filenames in os.walk(full):
            dirnames[:] = [d for d in dirnames if not _skip_dir(d)]
            for fn in sorted(filenames):
                if fn.lower().endswith(".pdf") and not fn.startswith("."):
                    yield category, os.path.join(dirpath, fn)


def scan(lib, progress=None, force=False):
    """Sync the library on disk into `lib` (a db.Library).

    `progress(done, total, label)` is called as work proceeds. Returns a summary
    dict with counts of added / updated / skipped / missing papers.
    """
    root = lib.root
    items = list(_iter_pdfs(root))
    total = len(items)
    added = updated = skipped = 0
    present = []

    # Existing on-disk fingerprints, to skip unchanged files.
    known = {}
    for r in lib.conn.execute(
        "SELECT relpath, file_mtime, file_size FROM papers"
    ).fetchall():
        known[r["relpath"]] = (r["file_mtime"], r["file_size"])

    for i, (category, path) in enumerate(items):
        relpath = os.path.relpath(path, root)
        filename = os.path.basename(path)
        present.append(relpath)
        if progress:
            progress(i, total, filename)

        try:
            st = os.stat(path)
            mtime, size = st.st_mtime, st.st_size
        except OSError:
            continue

        if not force and relpath in known:
            old_mtime, old_size = known[relpath]
            if old_size == size and old_mtime and abs(old_mtime - mtime) < 1:
                skipped += 1
                # Still clear any stale "missing" flag.
                lib.conn.execute(
                    "UPDATE papers SET missing=0, category=? WHERE relpath=?",
                    (category, relpath))
                continue

        fields, authors = metadata.extract(path)
        fields["file_mtime"] = mtime
        fields["file_size"] = size
        _, created = lib.upsert_paper(relpath, filename, category, fields, authors)
        if created:
            added += 1
        else:
            updated += 1

    missing = lib.mark_missing(present)
    lib.set_meta("last_scan_count", total)
    lib.conn.commit()
    if progress:
        progress(total, total, "done")

    return {"total": total, "added": added, "updated": updated,
            "skipped": skipped, "missing": missing}
