"""SQLite storage for the paper library."""

import json
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS papers (
    id          INTEGER PRIMARY KEY,
    relpath     TEXT UNIQUE NOT NULL,   -- path relative to library root (identity)
    filename    TEXT NOT NULL,
    category    TEXT NOT NULL,          -- top-level folder name
    title       TEXT,
    year        INTEGER,
    venue       TEXT,
    doi         TEXT,
    abstract    TEXT,
    notes       TEXT DEFAULT '',
    rating      INTEGER DEFAULT 0,      -- 0..5 star rating
    meta_source TEXT,                   -- how title/authors were obtained
    file_mtime  REAL,
    file_size   INTEGER,
    added_at    REAL,
    missing     INTEGER DEFAULT 0       -- 1 if the file is no longer on disk
);

CREATE TABLE IF NOT EXISTS authors (
    id   INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_authors (
    paper_id  INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES authors(id) ON DELETE CASCADE,
    ord       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (paper_id, author_id)
);

CREATE TABLE IF NOT EXISTS tags (
    id   INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_tags (
    paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    tag_id   INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (paper_id, tag_id)
);

-- Further categories of a paper. papers.category (the folder the PDF is in) is the main one.
CREATE TABLE IF NOT EXISTS paper_categories (
    paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    name     TEXT NOT NULL COLLATE NOCASE,
    ord      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (paper_id, name)
);

-- What belongs in a category; Claude files papers by this.
CREATE TABLE IF NOT EXISTS category_info (
    name  TEXT PRIMARY KEY COLLATE NOCASE,
    about TEXT NOT NULL
);

-- Directed relationship between two papers (e.g. A "extends"/"cites" B).
CREATE TABLE IF NOT EXISTS relations (
    id     INTEGER PRIMARY KEY,
    src_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    dst_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    kind   TEXT NOT NULL DEFAULT 'related',
    UNIQUE (src_id, dst_id, kind)
);

-- External works that library papers cite, plus which paper cites which.
-- `ext_id` is a bare OpenAlex id (e.g. W2741809807) so identical references
-- across different papers collapse to one row and can be counted.
CREATE TABLE IF NOT EXISTS refs (
    id        INTEGER PRIMARY KEY,
    ext_id    TEXT UNIQUE NOT NULL,
    title     TEXT,
    year      INTEGER,
    authors   TEXT,
    citations INTEGER,
    doi       TEXT
);

CREATE TABLE IF NOT EXISTS paper_refs (
    paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    ref_id   INTEGER NOT NULL REFERENCES refs(id) ON DELETE CASCADE,
    PRIMARY KEY (paper_id, ref_id)
);

-- reader: where you were and the Claude conversation, per paper
CREATE TABLE IF NOT EXISTS reader_state (
    paper_id   INTEGER PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
    scroll     REAL,
    zoom       REAL,
    session_id TEXT,
    turns      TEXT,       -- JSON [[question, answer], ...]
    updated_at REAL
);

-- text marked in the reader; the PDF file itself is never changed
CREATE TABLE IF NOT EXISTS highlights (
    id         INTEGER PRIMARY KEY,
    paper_id   INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    page       INTEGER NOT NULL,       -- 0-based, where it starts
    rects      TEXT NOT NULL,          -- JSON [[page, x0, y0, x1, y1], ...] in PDF coordinates
    color      TEXT NOT NULL,
    text       TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_highlights_paper ON highlights(paper_id);

-- references Claude suggests reading after a paper
CREATE TABLE IF NOT EXISTS next_reads (
    paper_id INTEGER PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
    picks    TEXT NOT NULL,   -- JSON [{title, authors, year, arxiv_id, role, reason}, ...]
    at       REAL
);

-- Lists of papers you put together (a project, a talk), apart from the folders.
CREATE TABLE IF NOT EXISTS collections (
    id         INTEGER PRIMARY KEY,
    name       TEXT UNIQUE NOT NULL COLLATE NOCASE,
    created_at REAL
);

CREATE TABLE IF NOT EXISTS collection_papers (
    collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    paper_id      INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    added_at      REAL,
    PRIMARY KEY (collection_id, paper_id)
);

CREATE INDEX IF NOT EXISTS idx_papers_category ON papers(category);
CREATE INDEX IF NOT EXISTS idx_pa_author       ON paper_authors(author_id);
CREATE INDEX IF NOT EXISTS idx_pt_tag          ON paper_tags(tag_id);
CREATE INDEX IF NOT EXISTS idx_paperrefs_ref   ON paper_refs(ref_id);
"""

def _json_or(v, default):
    try:
        return json.loads(v) if v else default
    except ValueError:
        return default


MAX_ALSO = 2                            # further categories per paper, besides the main one
RELATION_KINDS = ["related", "extends", "cites", "cited-by", "compares", "supersedes"]


class Library:
    """Thin data-access wrapper around the SQLite database."""

    def __init__(self, db_path, root):
        self.db_path = db_path
        self.root = os.path.abspath(root)
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.set_meta("root", self.root)
        self.conn.commit()

    def _migrate(self):
        """Add columns introduced after the first release (citation support)."""
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(papers)")}
        for col, decl in (("citations", "INTEGER"),
                          ("citations_src", "TEXT"),
                          ("citations_at", "REAL"),
                          ("ext_id", "TEXT"),
                          ("refs_fetched", "REAL"),
                          # 1 once the user edits title/authors by hand: online metadata refreshes
                          # then leave those fields alone.
                          ("locked", "INTEGER DEFAULT 0"),
                          ("favorite", "INTEGER DEFAULT 0"),
                          ("page_url", "TEXT"), ("code_url", "TEXT"),
                          ("links_src", "TEXT"),       # 'page' / 'code' found online, not in the PDF
                          ("links_at", "REAL"),        # PDF searched
                          ("links_online_at", "REAL"),
                          # 1 once edited by hand: never filled in again
                          ("links_user", "INTEGER DEFAULT 0")):
            if col not in have:
                self.conn.execute(f"ALTER TABLE papers ADD COLUMN {col} {decl}")
        if "color" not in {r["name"] for r in self.conn.execute("PRAGMA table_info(collections)")}:
            self.conn.execute("ALTER TABLE collections ADD COLUMN color TEXT")
        from .theme import COLLECTION_COLORS
        blank = [r["id"] for r in self.conn.execute(
            "SELECT id FROM collections WHERE color IS NULL ORDER BY id")]
        for k, cid in enumerate(blank):          # made before collections had colors
            self.conn.execute("UPDATE collections SET color=? WHERE id=?",
                              (COLLECTION_COLORS[k % len(COLLECTION_COLORS)][1], cid))

    def close(self):
        self.conn.close()

    # ---- meta ----------------------------------------------------------
    def set_meta(self, key, value):
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    def get_next_reads(self, paper_id):
        r = self.conn.execute("SELECT picks, at FROM next_reads WHERE paper_id=?",
                              (paper_id,)).fetchone()
        picks = _json_or(r["picks"], []) if r else []
        return {"picks": picks, "at": r["at"] or 0} if picks else None

    def set_next_reads(self, paper_id, picks):
        self.conn.execute("INSERT OR REPLACE INTO next_reads(paper_id, picks, at) VALUES(?,?,?)",
                          (paper_id, json.dumps(picks, ensure_ascii=False), time.time()))
        self.conn.commit()

    def get_reader_state(self, paper_id):
        r = self.conn.execute("SELECT * FROM reader_state WHERE paper_id=?",
                              (paper_id,)).fetchone()
        if not r:
            return {"scroll": 0.0, "zoom": 1.0, "session_id": None, "turns": []}
        return {"scroll": r["scroll"] or 0.0, "zoom": r["zoom"] or 1.0,
                "session_id": r["session_id"], "turns": _json_or(r["turns"], [])}

    def set_reader_state(self, paper_id, scroll, zoom, session_id, turns):
        self.conn.execute(
            "INSERT INTO reader_state(paper_id, scroll, zoom, session_id, turns, updated_at)"
            " VALUES (?,?,?,?,?,?) ON CONFLICT(paper_id) DO UPDATE SET scroll=excluded.scroll,"
            " zoom=excluded.zoom, session_id=excluded.session_id, turns=excluded.turns,"
            " updated_at=excluded.updated_at",
            (paper_id, scroll, zoom, session_id, json.dumps(turns, ensure_ascii=False),
             time.time()))
        self.conn.commit()

    # ---- highlights ----------------------------------------------------
    def highlights(self, paper_id):
        """In reading order: by page, then in the order they were made."""
        return [{**dict(r), "rects": _json_or(r["rects"], [])} for r in self.conn.execute(
            "SELECT * FROM highlights WHERE paper_id=? ORDER BY page, id", (paper_id,))]

    def all_highlights(self, with_note_only=False):
        """Highlights of every paper, with its title; in reading order within a paper."""
        return [dict(r) for r in self.conn.execute(
            "SELECT h.id, h.paper_id, h.page, h.color, h.text, h.note, h.created_at, "
            "COALESCE(NULLIF(p.title,''), p.filename) AS title "
            "FROM highlights h JOIN papers p ON p.id = h.paper_id "
            + ("WHERE h.note <> '' " if with_note_only else "") + "ORDER BY h.paper_id, h.page, h.id")]

    def papers_with_notes(self):
        return self.conn.execute(
            "SELECT id, COALESCE(NULLIF(title,''), filename) AS title, notes, added_at "
            "FROM papers WHERE TRIM(COALESCE(notes,'')) <> ''").fetchall()

    def add_highlight(self, paper_id, rects, color, text, note=""):
        cur = self.conn.execute(
            "INSERT INTO highlights(paper_id, page, rects, color, text, note, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (paper_id, rects[0][0], json.dumps(rects), color, text, note, time.time()))
        self.conn.commit()
        return cur.lastrowid

    def update_highlight(self, highlight_id, color=None, note=None):
        self.conn.execute("UPDATE highlights SET color=COALESCE(?,color), note=COALESCE(?,note) "
                          "WHERE id=?", (color, note, highlight_id))
        self.conn.commit()

    def delete_highlight(self, highlight_id):
        self.conn.execute("DELETE FROM highlights WHERE id=?", (highlight_id,))
        self.conn.commit()

    def get_meta(self, key, default=None):
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    # ---- authors / tags name<->id -------------------------------------
    def _name_to_id(self, table, name):
        name = name.strip()
        if not name:
            return None
        cur = self.conn.execute(f"SELECT id FROM {table} WHERE name=?", (name,))
        row = cur.fetchone()
        if row:
            return row["id"]
        cur = self.conn.execute(f"INSERT INTO {table}(name) VALUES(?)", (name,))
        return cur.lastrowid

    # ---- paper upsert (used by scanner) -------------------------------
    def upsert_paper(self, relpath, filename, category, fields, authors=None):
        """Insert or update a paper found on disk."""
        row = self.conn.execute(
            "SELECT * FROM papers WHERE relpath=?", (relpath,)
        ).fetchone()
        now = time.time()
        if row is None:
            cur = self.conn.execute(
                """INSERT INTO papers
                   (relpath, filename, category, title, year, venue, doi, abstract,
                    meta_source, file_mtime, file_size, added_at, missing)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)""",
                (
                    relpath, filename, category,
                    fields.get("title"), fields.get("year"), fields.get("venue"),
                    fields.get("doi"), fields.get("abstract"),
                    fields.get("meta_source"), fields.get("file_mtime"),
                    fields.get("file_size"), now,
                ),
            )
            paper_id = cur.lastrowid
            if authors:
                self.set_authors(paper_id, authors)
            return paper_id, True

        paper_id = row["id"]
        # Refresh on-disk facts; keep user-visible metadata as-is once present.
        self.conn.execute(
            """UPDATE papers SET filename=?, category=?, file_mtime=?, file_size=?,
                                 missing=0 WHERE id=?""",
            (filename, category, fields.get("file_mtime"), fields.get("file_size"),
             paper_id),
        )
        # Backfill metadata only if currently empty.
        if not row["title"] and fields.get("title"):
            self.conn.execute("UPDATE papers SET title=?, meta_source=? WHERE id=?",
                              (fields.get("title"), fields.get("meta_source"), paper_id))
        for col in ("year", "venue", "doi", "abstract"):
            if not row[col] and fields.get(col):
                self.conn.execute(f"UPDATE papers SET {col}=? WHERE id=?",
                                  (fields.get(col), paper_id))
        if authors and not self.get_authors(paper_id):
            self.set_authors(paper_id, authors)
        return paper_id, False

    def mark_missing(self, present_relpaths):
        """Flag papers whose files were not seen in the latest scan."""
        rows = self.conn.execute("SELECT id, relpath FROM papers").fetchall()
        present = set(present_relpaths)
        missing = 0
        for r in rows:
            flag = 0 if r["relpath"] in present else 1
            self.conn.execute("UPDATE papers SET missing=? WHERE id=?", (flag, r["id"]))
            missing += flag
        return missing

    # ---- authors ------------------------------------------------------
    def set_authors(self, paper_id, names):
        self.conn.execute("DELETE FROM paper_authors WHERE paper_id=?", (paper_id,))
        for i, name in enumerate(names):
            aid = self._name_to_id("authors", name)
            if aid is not None:
                self.conn.execute(
                    "INSERT OR IGNORE INTO paper_authors(paper_id, author_id, ord) "
                    "VALUES(?,?,?)", (paper_id, aid, i),
                )

    def get_authors(self, paper_id):
        rows = self.conn.execute(
            """SELECT a.name FROM authors a JOIN paper_authors pa ON pa.author_id=a.id
               WHERE pa.paper_id=? ORDER BY pa.ord""", (paper_id,)).fetchall()
        return [r["name"] for r in rows]

    # ---- tags ---------------------------------------------------------
    def set_tags(self, paper_id, names):
        self.conn.execute("DELETE FROM paper_tags WHERE paper_id=?", (paper_id,))
        for name in names:
            tid = self._name_to_id("tags", name)
            if tid is not None:
                self.conn.execute(
                    "INSERT OR IGNORE INTO paper_tags(paper_id, tag_id) VALUES(?,?)",
                    (paper_id, tid))
        self.prune_unused_tags()

    def prune_unused_tags(self):
        self.conn.execute("DELETE FROM tags WHERE id NOT IN (SELECT tag_id FROM paper_tags)")

    def get_tags(self, paper_id):
        rows = self.conn.execute(
            """SELECT t.name FROM tags t JOIN paper_tags pt ON pt.tag_id=t.id
               WHERE pt.paper_id=? ORDER BY t.name""", (paper_id,)).fetchall()
        return [r["name"] for r in rows]

    # ---- categories ---------------------------------------------------
    def set_also(self, paper_id, names):
        """Set the further categories of a paper (at most MAX_ALSO, never its main one)."""
        row = self.conn.execute("SELECT category FROM papers WHERE id=?", (paper_id,)).fetchone()
        seen, keep = {row["category"].lower()} if row else set(), []
        for name in names:
            name = self.category_name(name)
            if name and name.lower() not in seen:
                seen.add(name.lower())
                keep.append(name)
        self.conn.execute("DELETE FROM paper_categories WHERE paper_id=?", (paper_id,))
        self.conn.executemany(
            "INSERT INTO paper_categories(paper_id, name, ord) VALUES(?,?,?)",
            [(paper_id, n, i) for i, n in enumerate(keep[:MAX_ALSO])])

    def get_also(self, paper_id):
        rows = self.conn.execute(
            """SELECT c.name FROM paper_categories c JOIN papers p ON p.id=c.paper_id
               WHERE c.paper_id=? AND c.name<>p.category ORDER BY c.ord""", (paper_id,)).fetchall()
        return [r["name"] for r in rows]

    def category_name(self, name):
        """`name` spelled like the existing category it equals, ignoring case and spaces."""
        name = "_".join((name or "").split())
        return next((c for c in self.category_names() if c.lower() == name.lower()), name)

    def category_names(self):
        """Every category in use or described, also the ones without a paper."""
        names = {}
        for n in [c for c, _ in self.categories()] + list(self.category_info()):
            names.setdefault(n.lower(), n)
        return sorted(names.values(), key=str.lower)

    def category_info(self):
        return {r["name"]: r["about"] for r in self.conn.execute(
            "SELECT name, about FROM category_info ORDER BY name")}

    def set_category_info(self, info):
        """Replace all descriptions with {name: about}."""
        self.conn.execute("DELETE FROM category_info")
        self.conn.executemany("INSERT OR REPLACE INTO category_info(name, about) VALUES(?,?)",
                              [(n, a) for n, a in info.items() if n and a])
        self.conn.commit()

    def all_tags(self):
        rows = self.conn.execute(
            """SELECT t.name, COUNT(pt.paper_id) n FROM tags t
               LEFT JOIN paper_tags pt ON pt.tag_id=t.id
               GROUP BY t.id ORDER BY t.name""").fetchall()
        return [(r["name"], r["n"]) for r in rows]

    def all_authors(self, order="count"):
        """Authors with their (non-missing) paper counts, for the browse view."""
        order_sql = "n DESC, a.name COLLATE NOCASE" if order == "count" \
            else "a.name COLLATE NOCASE"
        rows = self.conn.execute(
            f"""SELECT a.name, COUNT(p.id) n FROM authors a
                JOIN paper_authors pa ON pa.author_id=a.id
                JOIN papers p ON p.id=pa.paper_id AND p.missing=0
                GROUP BY a.id HAVING n > 0 ORDER BY {order_sql}""").fetchall()
        return [(r["name"], r["n"]) for r in rows]

    # ---- citations ----------------------------------------------------
    def set_citations(self, paper_id, count, src, when):
        self.conn.execute(
            "UPDATE papers SET citations=?, citations_src=?, citations_at=? WHERE id=?",
            (count, src, when, paper_id))

    def backfill(self, paper_id, year=None, doi=None, venue=None, ext_id=None):
        """Fill in metadata discovered online, without clobbering existing values."""
        row = self.conn.execute("SELECT year, doi, venue, ext_id FROM papers WHERE id=?",
                                (paper_id,)).fetchone()
        if year and not row["year"]:
            self.conn.execute("UPDATE papers SET year=? WHERE id=?", (year, paper_id))
        if doi and not row["doi"]:
            self.conn.execute("UPDATE papers SET doi=? WHERE id=?", (doi, paper_id))
        if venue and not row["venue"]:
            self.conn.execute("UPDATE papers SET venue=? WHERE id=?", (venue, paper_id))
        if ext_id:
            self.conn.execute("UPDATE papers SET ext_id=? WHERE id=?", (ext_id, paper_id))

    def apply_online(self, paper_id, title=None, authors=None, src="online"):
        """Replace heuristic title/authors with an online record's, unless the user has corrected
        this paper by hand."""
        row = self.conn.execute("SELECT title, locked FROM papers WHERE id=?",
                                (paper_id,)).fetchone()
        if not row or row["locked"]:
            return False
        changed = False
        if title and title != row["title"]:
            self.conn.execute("UPDATE papers SET title=? WHERE id=?", (title, paper_id))
            changed = True
        if authors and authors != self.get_authors(paper_id):
            self.set_authors(paper_id, authors)
            changed = True
        if title or authors:
            self.conn.execute("UPDATE papers SET meta_source=? WHERE id=?",
                              (src, paper_id))
        return changed

    def prune_orphan_authors(self):
        self.conn.execute("DELETE FROM authors WHERE id NOT IN "
                          "(SELECT author_id FROM paper_authors)")

    # ---- references (works our papers cite) ---------------------------
    def upsert_ref(self, ext_id, title=None, year=None, authors=None,
                   citations=None, doi=None):
        """Insert a referenced work (or fill in its metadata) and return its id."""
        row = self.conn.execute("SELECT id FROM refs WHERE ext_id=?", (ext_id,)).fetchone()
        auth_str = ", ".join(authors) if isinstance(authors, (list, tuple)) else authors
        if row is None:
            cur = self.conn.execute(
                "INSERT INTO refs(ext_id, title, year, authors, citations, doi) "
                "VALUES(?,?,?,?,?,?)", (ext_id, title, year, auth_str, citations, doi))
            return cur.lastrowid
        rid = row["id"]
        if title is not None:  # metadata-resolution pass: fill the details in
            self.conn.execute(
                "UPDATE refs SET title=?, year=?, authors=?, citations=?, doi=? WHERE id=?",
                (title, year, auth_str, citations, doi, rid))
        return rid

    def link_ref(self, paper_id, ref_id):
        self.conn.execute(
            "INSERT OR IGNORE INTO paper_refs(paper_id, ref_id) VALUES(?,?)",
            (paper_id, ref_id))

    def clear_paper_refs(self, paper_id):
        self.conn.execute("DELETE FROM paper_refs WHERE paper_id=?", (paper_id,))

    def clear_all_refs(self):
        self.conn.execute("DELETE FROM paper_refs")
        self.conn.execute("DELETE FROM refs")
        self.conn.execute("UPDATE papers SET refs_fetched=NULL")
        self.conn.commit()

    def set_refs_fetched(self, paper_id, when):
        self.conn.execute("UPDATE papers SET refs_fetched=? WHERE id=?", (when, paper_id))

    def papers_for_refs(self, only_new=True):
        """(id, title, filename, year, doi) for papers to fetch references for."""
        sql = "SELECT id, title, filename, year, doi FROM papers WHERE missing=0"
        if only_new:
            sql += " AND refs_fetched IS NULL"
        return [(r["id"], r["title"], r["filename"], r["year"], r["doi"])
                for r in self.conn.execute(sql).fetchall()]

    def library_oa_ids(self):
        """Bare OpenAlex ids of papers in the library (to flag in-library refs)."""
        ids = set()
        for r in self.conn.execute(
                "SELECT ext_id FROM papers WHERE ext_id LIKE '%openalex.org/%'"):
            ids.add(r["ext_id"].rstrip("/").split("/")[-1])
        return ids

    def top_references(self, limit=1000, search=None):
        """Referenced works ranked by how many library papers cite them."""
        sql = ["""SELECT r.id, r.ext_id, r.title, r.year, r.authors, r.citations,
                         r.doi, COUNT(pr.paper_id) AS n
                  FROM refs r JOIN paper_refs pr ON pr.ref_id=r.id"""]
        args = []
        if search:
            sql.append("WHERE r.title LIKE ? OR r.authors LIKE ?")
            like = f"%{search}%"
            args += [like, like]
        sql.append("GROUP BY r.id ORDER BY n DESC, (r.title IS NULL) ASC, "
                   "COALESCE(r.citations,0) DESC, r.title COLLATE NOCASE LIMIT ?")
        args.append(limit)
        rows = self.conn.execute(" ".join(sql), args).fetchall()
        return [dict(r) for r in rows]

    def citing_papers(self, ref_id):
        """Library papers that cite the given reference."""
        rows = self.conn.execute(
            """SELECT p.id, p.title, p.filename, p.category FROM papers p
               JOIN paper_refs pr ON pr.paper_id=p.id
               WHERE pr.ref_id=? ORDER BY p.title COLLATE NOCASE""", (ref_id,)).fetchall()
        return [dict(r) for r in rows]

    def refs_stats(self):
        c = self.conn.execute
        return {
            "refs": c("SELECT COUNT(*) n FROM refs").fetchone()["n"],
            "links": c("SELECT COUNT(*) n FROM paper_refs").fetchone()["n"],
            "fetched": c("SELECT COUNT(*) n FROM papers WHERE refs_fetched IS NOT NULL "
                         "AND missing=0").fetchone()["n"],
        }

    # ---- relations ----------------------------------------------------
    def add_relation(self, src_id, dst_id, kind="related"):
        if src_id == dst_id:
            return
        self.conn.execute(
            "INSERT OR IGNORE INTO relations(src_id, dst_id, kind) VALUES(?,?,?)",
            (src_id, dst_id, kind))

    def remove_relation(self, rel_id):
        self.conn.execute("DELETE FROM relations WHERE id=?", (rel_id,))

    def get_relations(self, paper_id):
        """Return relations touching this paper (both directions)."""
        rows = self.conn.execute(
            """SELECT r.id, r.kind, r.src_id, r.dst_id,
                      ps.title AS src_title, ps.filename AS src_file,
                      pd.title AS dst_title, pd.filename AS dst_file
               FROM relations r
               JOIN papers ps ON ps.id=r.src_id
               JOIN papers pd ON pd.id=r.dst_id
               WHERE r.src_id=? OR r.dst_id=?
               ORDER BY r.kind""", (paper_id, paper_id)).fetchall()
        out = []
        for r in rows:
            if r["src_id"] == paper_id:
                other_id, label = r["dst_id"], (r["dst_title"] or r["dst_file"])
                direction = "→"
            else:
                other_id, label = r["src_id"], (r["src_title"] or r["src_file"])
                direction = "←"
            out.append({"rel_id": r["id"], "kind": r["kind"], "direction": direction,
                        "other_id": other_id, "other_label": label})
        return out

    # ---- queries for the UI ------------------------------------------
    def categories(self):
        """[(name, papers)]; a paper counts in each of its categories."""
        rows = self.conn.execute(
            """SELECT category, COUNT(DISTINCT id) n FROM (
                   SELECT id, category FROM papers WHERE missing=0
                   UNION ALL
                   SELECT p.id, c.name FROM paper_categories c JOIN papers p ON p.id=c.paper_id
                   WHERE p.missing=0)
               GROUP BY category COLLATE NOCASE ORDER BY category COLLATE NOCASE"""
        ).fetchall()
        return [(r["category"], r["n"]) for r in rows]

    def list_papers(self, category=None, search=None, tag=None, author=None,
                    include_missing=False, favorite=False, collection=None):
        sql = ["SELECT * FROM papers WHERE 1=1"]
        args = []
        if collection is not None:
            sql.append("AND id IN (SELECT paper_id FROM collection_papers WHERE collection_id=?)")
            args.append(collection)
        if favorite:
            sql.append("AND favorite=1")
        if not include_missing:
            sql.append("AND missing=0")
        if category and category != "__ALL__":
            sql.append("AND (category=? OR id IN "
                       "(SELECT paper_id FROM paper_categories WHERE name=?))")
            args += [category, category]
        if author:
            sql.append("""AND id IN (SELECT pa.paper_id FROM paper_authors pa
                          JOIN authors a ON a.id=pa.author_id WHERE a.name=?)""")
            args.append(author)
        if tag:
            sql.append("""AND id IN (SELECT pt.paper_id FROM paper_tags pt
                          JOIN tags t ON t.id=pt.tag_id WHERE t.name=?)""")
            args.append(tag)
        if search:
            like = f"%{search}%"
            sql.append("""AND (title LIKE ? OR filename LIKE ? OR venue LIKE ?
                          OR id IN (SELECT pa.paper_id FROM paper_authors pa
                                    JOIN authors a ON a.id=pa.author_id
                                    WHERE a.name LIKE ?))""")
            args += [like, like, like, like]
        sql.append("ORDER BY COALESCE(NULLIF(title,''), filename) COLLATE NOCASE")
        rows = self.conn.execute(" ".join(sql), args).fetchall()
        return [self._row_to_paper(r) for r in rows]

    def delete_paper(self, paper_id):
        """Remove a paper; its authors/tags links, relations, references and reader state go with
        it (ON DELETE CASCADE)."""
        self.conn.execute("DELETE FROM papers WHERE id=?", (paper_id,))
        self.conn.execute("DELETE FROM authors WHERE id NOT IN "
                          "(SELECT DISTINCT author_id FROM paper_authors)")
        self.prune_unused_tags()
        self.conn.commit()

    # ---- collections ----------------------------------------------------
    def collections(self):
        """[(id, name, papers, color)], by name."""
        rows = self.conn.execute(
            """SELECT c.id, c.name, c.color, COUNT(p.id) n FROM collections c
               LEFT JOIN collection_papers cp ON cp.collection_id=c.id
               LEFT JOIN papers p ON p.id=cp.paper_id AND p.missing=0
               GROUP BY c.id ORDER BY c.name COLLATE NOCASE""").fetchall()
        return [(r["id"], r["name"], r["n"], r["color"]) for r in rows]

    def next_color(self):
        """The collection color used least so far (the first of those)."""
        from .theme import COLLECTION_COLORS
        used = [r["color"] for r in self.conn.execute("SELECT color FROM collections")]
        return min((h for _n, h in COLLECTION_COLORS), key=used.count)

    def collection_id(self, name, create=True, color=None):
        name = " ".join((name or "").split())[:200]
        if not name:
            return None
        r = self.conn.execute("SELECT id FROM collections WHERE name=?", (name,)).fetchone()
        if r or not create:
            return r["id"] if r else None
        color = color or self.next_color()
        cur = self.conn.execute("INSERT INTO collections(name, created_at, color) VALUES(?,?,?)",
                                (name, time.time(), color))
        self.conn.commit()
        return cur.lastrowid

    def set_collection_color(self, cid, color):
        self.conn.execute("UPDATE collections SET color=? WHERE id=?", (color, cid))
        self.conn.commit()

    def collection_colors(self):
        """{paper_id: [color, ...]}: the colors of the collections each paper is in."""
        out = {}
        for r in self.conn.execute(
                """SELECT cp.paper_id, c.color FROM collection_papers cp
                   JOIN collections c ON c.id=cp.collection_id
                   ORDER BY c.name COLLATE NOCASE"""):
            out.setdefault(r["paper_id"], []).append(r["color"] or "#8B8D98")
        return out

    def collection_name(self, cid):
        r = self.conn.execute("SELECT name FROM collections WHERE id=?", (cid,)).fetchone()
        return r["name"] if r else None

    def rename_collection(self, cid, name):
        """False when another collection already has that name."""
        name = " ".join((name or "").split())[:200]
        other = self.collection_id(name, create=False)
        if not name or (other and other != cid):
            return False
        self.conn.execute("UPDATE collections SET name=? WHERE id=?", (name, cid))
        self.conn.commit()
        return True

    def delete_collection(self, cid):
        self.conn.execute("DELETE FROM collections WHERE id=?", (cid,))
        self.conn.commit()

    def add_to_collection(self, cid, paper_ids):
        now = time.time()
        self.conn.executemany(
            "INSERT OR IGNORE INTO collection_papers(collection_id, paper_id, added_at) "
            "VALUES(?,?,?)", [(cid, pid, now) for pid in paper_ids])
        self.conn.commit()

    def remove_from_collection(self, cid, paper_ids):
        self.conn.executemany("DELETE FROM collection_papers WHERE collection_id=? AND paper_id=?",
                              [(cid, pid) for pid in paper_ids])
        self.conn.commit()

    def paper_collections(self, paper_id):
        return [r["collection_id"] for r in self.conn.execute(
            "SELECT collection_id FROM collection_papers WHERE paper_id=?", (paper_id,))]

    def merge_papers(self, keep_id, other_id):
        """Before `other_id` (a duplicate) is removed: give `keep_id` its tags, notes, further
        categories, favorite, rating, links, collections, highlights and relations, where `keep_id` lacks them."""
        keep, other = self.get_paper(keep_id), self.get_paper(other_id)
        if not keep or not other:
            return
        self.set_tags(keep_id, keep["tags"] + [t for t in other["tags"] if t not in keep["tags"]])
        notes_k, notes_o = (keep["notes"] or "").strip(), (other["notes"] or "").strip()
        if notes_o and notes_o not in notes_k:
            notes = notes_k + ("\n\n" if notes_k else "") + notes_o
            self.conn.execute("UPDATE papers SET notes=? WHERE id=?", (notes, keep_id))
        also = keep["also"] + [c for c in [other["category"]] + other["also"]
                               if c.lower() != keep["category"].lower()]
        self.set_also(keep_id, also)
        self.conn.execute(
            "UPDATE papers SET favorite=MAX(COALESCE(favorite,0),?), "
            "rating=MAX(COALESCE(rating,0),?), page_url=COALESCE(page_url,?), "
            "code_url=COALESCE(code_url,?), doi=COALESCE(NULLIF(doi,''),?), "
            "year=COALESCE(year,?), venue=COALESCE(NULLIF(venue,''),?) WHERE id=?",
            (other["favorite"] or 0, other["rating"] or 0, other["page_url"], other["code_url"],
             other["doi"], other["year"], other["venue"], keep_id))
        self.conn.execute(
            "INSERT OR IGNORE INTO collection_papers(collection_id, paper_id, added_at) "
            "SELECT collection_id, ?, added_at FROM collection_papers WHERE paper_id=?",
            (keep_id, other_id))
        # another version of the PDF: the text and notes move over, the positions would be wrong
        same = keep["file_size"] and keep["file_size"] == other["file_size"]
        self.conn.execute("UPDATE highlights SET paper_id=?" + ("" if same else ", rects='[]'")
                          + " WHERE paper_id=?", (keep_id, other_id))
        for col, oth in (("src_id", "dst_id"), ("dst_id", "src_id")):
            self.conn.execute(
                f"INSERT OR IGNORE INTO relations(src_id, dst_id, kind) "
                f"SELECT {'?, dst_id' if col == 'src_id' else 'src_id, ?'}, kind FROM relations "
                f"WHERE {col}=? AND {oth}<>?", (keep_id, other_id, keep_id))
        self.conn.commit()

    def set_favorite(self, paper_id, on):
        self.conn.execute("UPDATE papers SET favorite=? WHERE id=?", (1 if on else 0, paper_id))
        self.conn.commit()

    # ---- project page / code links --------------------------------------
    def papers_for_links(self):
        rows = self.conn.execute(
            "SELECT * FROM papers WHERE missing=0 AND COALESCE(links_user,0)=0 "
            "AND (links_at IS NULL OR links_online_at IS NULL) ORDER BY added_at DESC").fetchall()
        return [self._row_to_paper(r) for r in rows]

    def links_look_again(self, rules, retry):
        """Papers still missing a link: search the PDF again once after the search got better
        (`rules` went up), and ask online again every `retry` seconds."""
        missing = ("COALESCE(links_user,0)=0 AND (page_url IS NULL OR code_url IS NULL "
                   "OR COALESCE(links_src,'')<>'')")
        if int(self.get_meta("links_rules") or 1) < rules:
            self.conn.execute("UPDATE papers SET links_at=NULL, links_online_at=NULL WHERE " + missing)
            self.set_meta("links_rules", rules)
        self.conn.execute("UPDATE papers SET links_online_at=NULL WHERE links_online_at<? "
                          "AND (page_url IS NULL OR code_url IS NULL) AND " + missing,
                          (time.time() - retry,))
        self.conn.commit()

    def set_links(self, paper_id, page, code, src=""):
        self.conn.execute("UPDATE papers SET page_url=?, code_url=?, links_src=?, links_at=? "
                          "WHERE id=? AND COALESCE(links_user,0)=0",
                          (page, code, src, time.time(), paper_id))
        self.conn.commit()

    def set_links_online(self, paper_id, page=None, code=None, src=""):
        self.conn.execute("UPDATE papers SET page_url=COALESCE(?, page_url), "
                          "code_url=COALESCE(?, code_url), links_src=?, links_online_at=? "
                          "WHERE id=? AND COALESCE(links_user,0)=0",
                          (page, code, src, time.time(), paper_id))
        self.conn.commit()

    def set_links_by_hand(self, paper_id, page, code):
        self.conn.execute("UPDATE papers SET page_url=?, code_url=?, links_src='', links_user=1 "
                          "WHERE id=?", (page or None, code or None, paper_id))
        self.conn.commit()

    def favorite_count(self):
        return self.conn.execute(
            "SELECT COUNT(*) FROM papers WHERE favorite=1 AND missing=0").fetchone()[0]

    def get_paper(self, paper_id):
        r = self.conn.execute("SELECT * FROM papers WHERE id=?", (paper_id,)).fetchone()
        return self._row_to_paper(r) if r else None

    def _row_to_paper(self, r):
        p = dict(r)
        p["authors"] = self.get_authors(r["id"])
        p["tags"] = self.get_tags(r["id"])
        p["also"] = self.get_also(r["id"])
        p["categories"] = [r["category"]] + p["also"]
        p["abspath"] = os.path.join(self.root, r["relpath"])
        return p

    def update_paper(self, paper_id, title=None, year=None, venue=None, doi=None,
                     abstract=None, notes=None, rating=None, authors=None, tags=None,
                     lock=False):
        sets, args = [], []
        if lock:
            sets.append("locked=1")
        for col, val in (("title", title), ("venue", venue), ("doi", doi),
                         ("abstract", abstract), ("notes", notes)):
            if val is not None:
                sets.append(f"{col}=?")
                args.append(val)
        if year is not None:
            sets.append("year=?")
            args.append(year if year else None)
        if rating is not None:
            sets.append("rating=?")
            args.append(rating)
        if sets:
            args.append(paper_id)
            self.conn.execute(f"UPDATE papers SET {', '.join(sets)} WHERE id=?", args)
        if authors is not None:
            self.set_authors(paper_id, authors)
            self.prune_orphan_authors()
        if tags is not None:
            self.set_tags(paper_id, tags)
        self.conn.commit()

    def stats(self):
        c = self.conn.execute
        return {
            "papers": c("SELECT COUNT(*) n FROM papers WHERE missing=0").fetchone()["n"],
            "missing": c("SELECT COUNT(*) n FROM papers WHERE missing=1").fetchone()["n"],
            "authors": c("SELECT COUNT(*) n FROM authors").fetchone()["n"],
            "categories": len(self.categories()),
            "relations": c("SELECT COUNT(*) n FROM relations").fetchone()["n"],
        }
