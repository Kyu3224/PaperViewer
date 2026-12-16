"""Change the categories of a paper: the main one (= its folder) and the further ones."""
import os

from . import importer


def move_paper(lib, paper_id, category):
    """Make `category` the main one: move the PDF to that folder. The paper keeps its notes, tags,
    links and chats, since its row stays the same. Returns the new relpath."""
    category = lib.category_name(importer.safe_category(category))
    p = lib.get_paper(paper_id)
    if p["category"] == category:
        return p["relpath"]
    os.makedirs(os.path.join(lib.root, category), exist_ok=True)
    stem, ext = os.path.splitext(os.path.join(lib.root, category, p["filename"]))
    dest, i = stem + ext, 2
    while os.path.lexists(dest) or lib.conn.execute(
            "SELECT 1 FROM papers WHERE relpath=?", (os.path.relpath(dest, lib.root),)).fetchone():
        dest = f"{stem} ({i}){ext}"
        i += 1
    rel = os.path.relpath(dest, lib.root)
    os.rename(p["abspath"], dest)
    try:
        lib.conn.execute("UPDATE papers SET relpath=?, filename=?, category=?, missing=0 WHERE id=?",
                         (rel, os.path.basename(dest), category, paper_id))
        lib.set_also(paper_id, p["also"])        # the new main one may have been among them
        lib.conn.commit()
    except Exception:
        lib.conn.rollback()
        os.rename(dest, p["abspath"])
        raise
    return rel


def set_categories(lib, paper_id, main, also):
    move_paper(lib, paper_id, main)
    lib.set_also(paper_id, [importer.safe_category(c) for c in also if c.strip()])
    lib.conn.commit()
