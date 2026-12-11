"""
database.py
-----------
Local SQLite storage for every document that gets opened and OCR'd.

Why SQLite specifically: it ships built into Python's standard library
(`sqlite3`), so there is nothing extra to `pip install` and nothing that can
fail to build like pygame/librosa sometimes do — it just works everywhere
Python runs, with zero setup.

What gets stored per document:
  - filename / original filepath
  - a SHA-256 hash of the file's bytes (used to detect "this is the same
    file being re-opened" so we don't create duplicate rows, and so we can
    skip re-running OCR entirely on a repeat open)
  - the extracted text itself
  - word count + timestamp

This means: open a PDF once (OCR runs), close the app, come back tomorrow,
open the same PDF again -> the text loads instantly from the database
instead of re-running OCR/DSP from scratch.
"""

import datetime
import hashlib
import os
import sqlite3

from .config import DATA_DIR

DB_PATH = os.path.join(DATA_DIR, "documents.db")


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Creates the documents table if it doesn't already exist. Safe to
    call every time the app starts."""
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = _get_conn()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename       TEXT NOT NULL,
            filepath       TEXT NOT NULL,
            file_hash      TEXT UNIQUE NOT NULL,
            file_type      TEXT,
            extracted_text TEXT,
            word_count     INTEGER,
            created_at     TEXT,
            updated_at     TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT
        )
        """
    )
    conn.commit()
    conn.close()


def _hash_file(path: str) -> str:
    """SHA-256 of the file's raw bytes — used as a stable fingerprint so
    the same physical document is recognized even if it gets renamed or
    moved to a different folder."""
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            hasher.update(block)
    return hasher.hexdigest()


def save_document(filename: str, filepath: str, text: str, file_type: str) -> dict:
    """
    Inserts a new document record, or — if this exact file's content was
    already stored before — updates the existing record's text/timestamp
    instead of creating a duplicate row.
    Returns the resulting row as a dict.
    """
    file_hash = _hash_file(filepath)
    word_count = len(text.split())
    now = datetime.datetime.now().isoformat(timespec="seconds")

    conn = _get_conn()
    try:
        conn.execute(
            """INSERT INTO documents
               (filename, filepath, file_hash, file_type, extracted_text,
                word_count, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (filename, filepath, file_hash, file_type, text, word_count, now, now),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        # Same file content already exists -> update in place, don't duplicate.
        conn.execute(
            """UPDATE documents
               SET filename=?, filepath=?, extracted_text=?, word_count=?, updated_at=?
               WHERE file_hash=?""",
            (filename, filepath, text, word_count, now, file_hash),
        )
        conn.commit()

    row = conn.execute(
        "SELECT * FROM documents WHERE file_hash = ?", (file_hash,)
    ).fetchone()
    conn.close()
    return dict(row)


def find_by_hash(filepath: str):
    """Check whether this exact file's content is already stored — used to
    skip OCR entirely on a repeat open of the same document."""
    if not os.path.exists(filepath):
        return None
    file_hash = _hash_file(filepath)
    conn = _get_conn()
    row = conn.execute(
        "SELECT * FROM documents WHERE file_hash = ?", (file_hash,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_all_documents():
    conn = _get_conn()
    rows = conn.execute(
        """SELECT id, filename, filepath, file_type, word_count, created_at, updated_at
           FROM documents ORDER BY updated_at DESC"""
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_document(doc_id: int):
    conn = _get_conn()
    row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def delete_document(doc_id: int):
    conn = _get_conn()
    conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    conn.commit()
    conn.close()


def search_documents(query: str):
    """Simple substring search across filename and extracted text."""
    like = f"%{query}%"
    conn = _get_conn()
    rows = conn.execute(
        """SELECT id, filename, filepath, file_type, word_count, created_at, updated_at
           FROM documents
           WHERE filename LIKE ? OR extracted_text LIKE ?
           ORDER BY updated_at DESC""",
        (like, like),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_setting(key: str, default=None):
    """Small key-value store for app preferences — currently used to
    remember the last-used phone camera URL so the user doesn't have to
    retype it every time."""
    conn = _get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(key: str, value: str):
    conn = _get_conn()
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
    conn.close()
