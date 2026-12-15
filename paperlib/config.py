"""Resolve where the library root and database live.

Two run modes:

* From source (run.command / `python -m paperlib`): the library root is the
  parent of the PaperLibrary folder (your Research/papers directory) and the
  database sits in PaperLibrary/library.db — convenient and self-contained.

* As a frozen .app: the bundle may live anywhere (e.g. /Applications, because a
  code-signed app cannot stay inside an iCloud-synced folder), so the papers
  folder is chosen on first launch and remembered. The database and that choice
  live in ~/Library/Application Support/PaperLibrary, away from iCloud.

Both can be overridden with the PAPERLIB_ROOT / PAPERLIB_DB environment vars.
"""

import json
import os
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
    cfg = load_config()
    cfg["root"] = os.path.abspath(path)
    save_config(cfg)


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


def db_path():
    env = os.environ.get("PAPERLIB_DB")
    if env:
        return os.path.abspath(env)
    if is_frozen():
        return os.path.join(support_dir(), "library.db")
    # Source run: keep the database next to the code.
    pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(pkg_parent, "library.db")
