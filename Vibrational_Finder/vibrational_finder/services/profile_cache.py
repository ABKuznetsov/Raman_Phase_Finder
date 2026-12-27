"""Rebuildable, local cache of interpolated library rows. No experiment data."""
from contextlib import closing
from hashlib import sha256
import sqlite3

import numpy as np

from vibrational_finder.core.cache import app_cache_dir


def _open():
    return sqlite3.connect(app_cache_dir() / "library-profiles-v1.sqlite", timeout=.05)


def read_profiles(keys, width):
    """Cache misses, busy databases and damaged rows fall back to the archive."""
    found = {}
    if not keys:
        return found
    try:
        with closing(_open()) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            marks = ",".join("?" for _ in keys)
            query = f"SELECT id, digest, data FROM profiles WHERE id IN ({marks}) AND length(data) IN (0, ?)"
            for key, digest, data in db.execute(query, (*keys, width * 8)):
                if isinstance(data, bytes) and sha256(key + data).digest() == digest:
                    found[key] = np.frombuffer(data, dtype="<f8") if data else None
    except (OSError, sqlite3.Error):
        pass
    return found


def save_profiles(entries):
    if not entries:
        return
    try:
        with closing(_open()) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("CREATE TABLE IF NOT EXISTS profiles(id BLOB UNIQUE, digest BLOB, data BLOB)")
            page = db.execute("PRAGMA page_size").fetchone()[0]
            limit = (192 << 20) // page
            db.execute(f"PRAGMA max_page_count={limit}")
            used = db.execute("PRAGMA page_count").fetchone()[0] - db.execute("PRAGMA freelist_count").fetchone()[0]
            if used > limit * .88:
                db.execute("DELETE FROM profiles WHERE rowid IN (SELECT rowid FROM profiles ORDER BY rowid LIMIT 2048)")
            db.executemany("INSERT OR REPLACE INTO profiles VALUES(?,?,?)",
                           ((key, sha256(key + data).digest(), data) for key, data in entries))
    except (OSError, sqlite3.Error):
        pass  # The source archive remains authoritative, even on a full disk.
