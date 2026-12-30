"""Daily copies of the library database, and going back to one of them."""
import glob
import os
import re
import sqlite3
import threading
import time
from urllib.request import pathname2url

from . import config

KEEP = 14                       # days with a backup that are kept
CHECK_EVERY = 3600              # seconds: the app may stay open for days


class BackupError(Exception):
    """A user-facing reason why there is no backup / nothing was restored."""


def folder():
    path = os.path.join(config.support_dir(), "backups", "auto")
    os.makedirs(path, exist_ok=True)
    return path


def _stem(db_path):
    return os.path.splitext(os.path.basename(db_path))[0]


def existing(db_path):
    """Automatic backups of this database, newest first."""
    pat = re.compile(re.escape(_stem(db_path)) + r"-\d{4}-\d\d-\d\d\.db$")
    return sorted((f for f in glob.glob(os.path.join(glob.escape(folder()), "*.db"))
                   if pat.fullmatch(os.path.basename(f))), reverse=True)


def _open_ro(path):
    return sqlite3.connect(f"file:{pathname2url(os.path.abspath(path))}?mode=ro", uri=True)


def paper_count(path):
    """Number of papers in a healthy library database; BackupError for anything else."""
    try:
        con = _open_ro(path)
        try:
            ok = con.execute("PRAGMA integrity_check").fetchone()[0]
            n = con.execute("SELECT count(*) FROM papers").fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error as e:
        raise BackupError(f"Not a readable PaperLibrary database: {e}")
    if ok != "ok":
        raise BackupError(f"The database is damaged: {' '.join(ok.split())[:150]}")
    return n


def copy_db(db_path, dest):
    """Consistent copy of a database that may be in use; `dest` appears only once it is checked."""
    tmp = f"{dest}.{os.getpid()}.tmp"
    try:
        try:
            src = _open_ro(db_path)
            try:
                out = sqlite3.connect(tmp)
                try:
                    src.backup(out)
                finally:
                    out.close()
            finally:
                src.close()
        except sqlite3.Error as e:
            raise BackupError(f"Could not copy the database: {e}")
        n = paper_count(tmp)
        os.replace(tmp, dest)
        return n
    except OSError as e:
        raise BackupError(f"Could not write the backup: {e}")
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def run(db_path, force=False):
    """Make today's backup unless there is one (`force`: replace it). Returns its path or None.
    Old ones are removed only after a new one was made, and an emptied library is not backed up,
    so good backups are never pushed out by bad ones."""
    dest = os.path.join(folder(), f"{_stem(db_path)}-{time.strftime('%Y-%m-%d')}.db")
    if os.path.exists(dest) and not force:
        return None
    if paper_count(db_path) == 0:
        if force:
            raise BackupError("The library is empty.")
        return None
    copy_db(db_path, dest)
    for old in existing(db_path)[KEEP:]:
        try:
            os.remove(old)
        except OSError:
            pass
    return dest


def run_in_background(db_path, on_error):
    """`on_error(text)` is called from the thread."""
    def work():
        try:
            run(db_path)
        except Exception as e:
            on_error(str(e))
    threading.Thread(target=work, daemon=True).start()


def restore(lib, path):
    """Replace the content of the open library with a backup, in place. The current content is
    copied first; returns the path of that copy."""
    paper_count(path)
    keep = os.path.join(config.support_dir(), "backups",
                        f"{_stem(lib.db_path)}-before-restore-{time.strftime('%Y%m%d-%H%M%S')}.db")
    lib.conn.commit()
    copy_db(lib.db_path, keep)
    try:
        src = _open_ro(path)
        try:
            src.backup(lib.conn)
        finally:
            src.close()
    except sqlite3.Error as e:
        raise BackupError(f"Could not restore: {e}")
    return keep
