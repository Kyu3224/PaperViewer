"""Resolve where the library root and database live."""

import hashlib
import json
import os
import re
import sqlite3
import sys


def is_frozen():
    return getattr(sys, "frozen", False)


def support_dir():
    path = os.path.expanduser("~/Library/Application Support/PaperLibrary")
    os.makedirs(path, exist_ok=True)
    return path


def _config_file():
    return os.path.join(support_dir(), "config.json")


def load_config():
    try:
        with open(_config_file(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    with open(_config_file(), "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def set_library_root(path):
    """Make `path` the papers folder. Every folder has its own database, so notes, favorites and
    tags are back when an earlier folder is chosen again."""
    cfg = load_config()
    new = os.path.abspath(path)
    old = cfg.get("root") or (None if is_frozen() else _source_root())
    libs = cfg.setdefault("libraries", {})
    if old:
        libs.setdefault(old, DEFAULT)
    if new not in libs:
        if not libs:
            libs[new] = DEFAULT                  # first folder ever
        elif old and _same_papers(_db_file(libs[old]), new):
            libs[new] = libs[old]                # the folder was moved or renamed
        else:
            slug = re.sub(r"[^A-Za-z0-9]+", "-", os.path.basename(new)).strip("-") or "papers"
            libs[new] = os.path.join(
                "libraries", f"{slug}-{hashlib.sha1(new.encode()).hexdigest()[:8]}.db")
    cfg["root"] = new
    save_config(cfg)


DEFAULT = "library.db"


def _db_file(name):
    if name == DEFAULT:
        return _default_db()
    path = os.path.join(support_dir(), name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def _same_papers(db_file, root):
    """Are most papers of this database at the same place below `root`?"""
    try:
        con = sqlite3.connect(db_file)
        try:
            rel = [r[0] for r in con.execute("SELECT relpath FROM papers WHERE missing=0")]
        finally:
            con.close()
    except sqlite3.Error:
        return False
    return bool(rel) and sum(os.path.exists(os.path.join(root, p)) for p in rel) > len(rel) / 2


def _source_root():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # PaperLibrary/
    return os.path.dirname(here)  # parent = papers/


def library_root():
    """Return the papers folder, or None if the frozen app must still ask."""
    env = os.environ.get("PAPERLIB_ROOT")
    if env:
        return os.path.abspath(env)
    saved = load_config().get("root")
    if saved and os.path.isdir(saved):
        return saved
    if not is_frozen():
        return _source_root()
    return None  # frozen + no saved choice -> caller prompts for a folder


def db_path(root=None):
    """Database of a papers folder (default: the current one)."""
    env = os.environ.get("PAPERLIB_DB")
    if env:
        return os.path.abspath(env)
    return _db_file(load_config().get("libraries", {}).get(root or library_root(), DEFAULT))


def _default_db():
    if is_frozen():
        return os.path.join(support_dir(), "library.db")
    # Source run: keep the database next to the code.
    pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(pkg_parent, "library.db")
