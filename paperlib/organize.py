"""Sort PDFs that lie loose in the papers folder into category folders.

plan() only reads and asks Claude; nothing moves until apply() gets the plan the user approved.
The moves are written to the library before the first one, so undo() works even after a crash."""
import json
import os
import re
import time

from . import claude_suggest, importer, metadata

CHUNK = 60                              # papers Claude files per request
NAMES_MAX = 600                         # titles shown when choosing the folders

FOLDERS_SCHEMA = {
    "type": "object",
    "properties": {"folders": {"type": "array", "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "about": {"type": "string"}},
        "required": ["name", "about"], "additionalProperties": False}}},
    "required": ["folders"], "additionalProperties": False,
}
FOLDERS_SYSTEM = """You design the folder structure of one person's paper library. You get the \
folders that already exist (maybe none) and the titles of papers that are not filed yet.

Answer with the folders these papers should go into:
- Use an existing folder, with exactly its name, whenever it fits; add a new one only for a topic \
the existing folders do not cover.
- Group by research topic, as a researcher in the field would look for the papers. Aim for \
roughly one folder per 5-12 papers and avoid folders that would hold a single paper, unless it \
truly fits nowhere else. For a handful of papers, two or three folders are enough.
- New names: short English Title_Case words joined with underscores, e.g. "World_Model", "RL", \
"State_Estimation". No "Misc", "Other" or "Papers".
- "about": a few words on what belongs there."""

FILE_SYSTEM = """You file papers into the folders of one person's paper library. For every numbered \
paper give the folder it fits best, by its main topic. The text after the title is the beginning \
of the document and may be noisy; the file name can help. Use "" for a document that is clearly \
not a paper, book, thesis, report or lecture material (an invoice, a form, a ticket...)."""


def loose_pdfs(root):
    """PDFs directly in the papers folder, i.e. in no category."""
    try:
        with os.scandir(root) as it:
            return sorted((e.path for e in it if e.name.lower().endswith(".pdf")
                           and not e.name.startswith(".") and e.is_file(follow_symlinks=False)),
                          key=str.lower)
    except OSError:
        return []


def _read(path):
    """(title, abstract, beginning of the text)"""
    fields, _authors = metadata.extract(path)
    start = ""
    try:
        import fitz
        with fitz.open(path) as doc:
            start = " ".join((doc[0].get_text() if len(doc) else "").split())[:500]
    except Exception:
        pass
    return fields["title"] or os.path.basename(path), fields.get("abstract"), start


def plan(lib, paths, say=None, stop=None):
    """[{path, title, category, new, duplicate}]; category '' = leave where it is."""
    say, stop = say or (lambda *_: None), stop or (lambda: False)
    items = []
    for i, path in enumerate(paths):
        if stop():
            return []
        say(i, len(paths), f"Reading {os.path.basename(path)}")
        title, abstract, start = _read(path)
        dup = importer.find_duplicate(lib, title, None)
        items.append({"path": path, "title": title, "abstract": abstract, "start": start,
                      "category": "", "new": False, "duplicate": dup and dup["relpath"]})

    say(None, None, "Claude is choosing the folders…")
    outline, existing = claude_suggest._library_outline(lib)
    titles = "\n".join(f"- {it['title'][:200]}" for it in items[:NAMES_MAX])
    ans = claude_suggest.ask(
        f"<existing_folders>\n{outline or '(none yet)'}\n</existing_folders>\n\n"
        f"<papers>\n{titles}\n</papers>", FOLDERS_SCHEMA, FOLDERS_SYSTEM, timeout=300)
    on_disk = {e for e in os.listdir(lib.root) if os.path.isdir(os.path.join(lib.root, e))}
    known = {c.lower(): c for c in on_disk | existing}
    folders = {}                                     # lower-case name -> (name, about)
    for f in ans.get("folders") or []:
        try:
            name = importer.safe_category(re.sub(r"\s+", "_", f.get("name", "").strip()))
        except importer.ImportError_:
            continue
        name = known.get(name.lower(), name)         # the Mac's disk ignores case
        folders.setdefault(name.lower(), (name, f.get("about", "")))
    if not folders:
        raise claude_suggest.ClaudeUnavailable("Claude did not suggest any folders.")

    names = [n for n, _ in folders.values()]
    listing = "\n".join(f"- {n}: {about}" for n, about in folders.values())
    schema = {
        "type": "object",
        "properties": {"papers": {"type": "array", "items": {
            "type": "object",
            "properties": {"number": {"type": "integer"},
                           "folder": {"type": "string", "enum": names + [""]}},
            "required": ["number", "folder"], "additionalProperties": False}}},
        "required": ["papers"], "additionalProperties": False,
    }
    for at in range(0, len(items), CHUNK):
        if stop():
            return []
        part = items[at:at + CHUNK]
        say(at, len(items), "Claude is sorting the papers…")
        text = "\n\n".join(
            f"{n}. {it['title'][:200]}\n   file: {os.path.basename(it['path'])}\n"
            f"   {(it['abstract'] or it['start'])[:400]}" for n, it in enumerate(part, 1))
        ans = claude_suggest.ask(f"<folders>\n{listing}\n</folders>\n\n<papers>\n{text}\n</papers>",
                                 schema, FILE_SYSTEM, timeout=300)
        for a in ans.get("papers") or []:
            n, name = a.get("number"), a.get("folder")
            if isinstance(n, int) and 1 <= n <= len(part) and name in names:
                part[n - 1]["category"] = name
    for it in items:
        it["new"] = bool(it["category"]) and it["category"].lower() not in known
        if it["duplicate"]:                          # already filed: leave this copy alone
            it["category"] = ""
    return items


def _free(dest, taken):
    stem, ext = os.path.splitext(dest)
    i = 2
    while os.path.lexists(dest) or dest.lower() in taken:
        dest = f"{stem} ({i}){ext}"
        i += 1
    return dest


def apply(lib, moves):
    """Move [(path, category)] into <root>/<category>/. Returns (moved, [problem, …])."""
    root, todo, taken = lib.root, [], set()
    for path, category in moves:
        category = importer.safe_category(category)
        dest = _free(os.path.join(root, category, os.path.basename(path)), taken)
        taken.add(dest.lower())
        todo.append((os.path.relpath(path, root), os.path.relpath(dest, root)))
    new_dirs = sorted({os.path.dirname(d) for _, d in todo
                       if not os.path.isdir(os.path.join(root, os.path.dirname(d)))})
    lib.set_meta("last_sort", json.dumps({"at": time.time(), "moves": todo, "dirs": new_dirs}))
    lib.conn.commit()
    moved, problems = 0, []
    for src, dst in todo:
        try:
            os.makedirs(os.path.dirname(os.path.join(root, dst)), exist_ok=True)
            os.rename(os.path.join(root, src), os.path.join(root, dst))
            moved += 1
        except OSError as e:
            problems.append(f"{src}: {e.strerror or e}")
    return moved, problems


def last_sort(lib):
    try:
        return json.loads(lib.get_meta("last_sort") or "null")
    except ValueError:
        return None


def undo(lib):
    """Put the files of the last sort back. Returns (restored, [problem, …])."""
    log = last_sort(lib) or {"moves": [], "dirs": []}
    back, problems, left = 0, [], []
    for src, dst in log["moves"]:
        a, b = os.path.join(lib.root, src), os.path.join(lib.root, dst)
        if not os.path.lexists(b):
            continue                                 # never moved, or moved on by the user
        if os.path.lexists(a):
            problems.append(f"{src}: a file with that name is there again")
            left.append((src, dst))
            continue
        try:
            os.rename(b, a)
            back += 1
        except OSError as e:
            problems.append(f"{dst}: {e.strerror or e}")
            left.append((src, dst))
    for d in log["dirs"]:
        path = os.path.join(lib.root, d)
        try:                                         # only folders the sort made, only if empty
            if set(os.listdir(path)) <= {".DS_Store"}:
                if os.path.exists(os.path.join(path, ".DS_Store")):
                    os.remove(os.path.join(path, ".DS_Store"))
                os.rmdir(path)
        except OSError:
            pass
    lib.set_meta("last_sort", json.dumps({**log, "moves": left}) if left else "")
    lib.conn.commit()
    return back, problems
