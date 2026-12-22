"""SQLite 저장소. 소규모 채팅용이라 연결 하나 + 잠금으로 충분합니다."""
from __future__ import annotations

import sqlite3
import threading
import time
from typing import Any

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rooms (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY,
    room_id    INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    nick       TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'text',   -- text | image | file
    body       TEXT NOT NULL DEFAULT '',
    file_key   TEXT,                           -- uploads/ 안의 저장 이름
    file_name  TEXT,                           -- 원래 파일 이름
    file_size  INTEGER,
    file_type  TEXT,
    deleted    INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_room ON messages(room_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_file ON messages(file_key) WHERE file_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    nick       TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
"""

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None


def now_ms() -> int:
    return int(time.time() * 1000)


def connect() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.executescript(SCHEMA)
            if conn.execute("SELECT COUNT(*) FROM rooms").fetchone()[0] == 0:
                conn.execute(
                    "INSERT INTO rooms(name, created_at) VALUES(?, ?)",
                    (config.DEFAULT_ROOM, now_ms()),
                )
            _conn = conn
        return _conn


def close() -> None:
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


def query(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with _lock:
        return connect().execute(sql, params).fetchall()


def query_one(sql: str, params: tuple = ()) -> sqlite3.Row | None:
    with _lock:
        return connect().execute(sql, params).fetchone()


def execute(sql: str, params: tuple = ()) -> sqlite3.Cursor:
    with _lock:
        return connect().execute(sql, params)


# ---------- settings ----------

def get_setting(key: str) -> str | None:
    row = query_one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else None


def set_setting(key: str, value: str) -> None:
    execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


# ---------- rooms ----------

def list_rooms() -> list[dict[str, Any]]:
    rows = query(
        """
        SELECT r.id, r.name, r.created_at,
               (SELECT MAX(id) FROM messages m WHERE m.room_id = r.id) AS last_id
        FROM rooms r ORDER BY r.id
        """
    )
    return [dict(r) for r in rows]


def get_room(room_id: int) -> sqlite3.Row | None:
    return query_one("SELECT id, name FROM rooms WHERE id=?", (room_id,))


def create_room(name: str) -> int:
    cur = execute("INSERT INTO rooms(name, created_at) VALUES(?, ?)", (name, now_ms()))
    return int(cur.lastrowid)


def delete_room(room_id: int) -> list[str]:
    """방을 지우고, 지워야 할 업로드 파일 이름 목록을 돌려줍니다."""
    with _lock:
        keys = [
            r["file_key"]
            for r in query(
                "SELECT file_key FROM messages WHERE room_id=? AND file_key IS NOT NULL", (room_id,)
            )
        ]
        execute("DELETE FROM rooms WHERE id=?", (room_id,))
        return keys


# ---------- messages ----------

MSG_COLS = "id, room_id, nick, kind, body, file_key, file_name, file_size, file_type, deleted, created_at"


def message_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["deleted"] = bool(d["deleted"])
    if d["deleted"]:
        d.update(body="", file_key=None, file_name=None, file_size=None, file_type=None)
    return d


def add_message(
    room_id: int,
    nick: str,
    body: str,
    kind: str = "text",
    file_key: str | None = None,
    file_name: str | None = None,
    file_size: int | None = None,
    file_type: str | None = None,
) -> dict[str, Any]:
    with _lock:
        cur = execute(
            "INSERT INTO messages(room_id, nick, kind, body, file_key, file_name, file_size, file_type, created_at)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (room_id, nick, kind, body, file_key, file_name, file_size, file_type, now_ms()),
        )
        row = query_one(f"SELECT {MSG_COLS} FROM messages WHERE id=?", (cur.lastrowid,))
    return message_to_dict(row)


def get_message(msg_id: int) -> sqlite3.Row | None:
    return query_one(f"SELECT {MSG_COLS} FROM messages WHERE id=?", (msg_id,))


def mark_deleted(msg_id: int) -> None:
    execute("UPDATE messages SET deleted=1, body='' WHERE id=?", (msg_id,))


def history(room_id: int, before: int | None, after: int | None, limit: int) -> list[dict[str, Any]]:
    if after is not None:
        rows = query(
            f"SELECT {MSG_COLS} FROM messages WHERE room_id=? AND id>? ORDER BY id ASC LIMIT ?",
            (room_id, after, limit),
        )
        return [message_to_dict(r) for r in rows]
    if before is not None:
        rows = query(
            f"SELECT {MSG_COLS} FROM messages WHERE room_id=? AND id<? ORDER BY id DESC LIMIT ?",
            (room_id, before, limit),
        )
    else:
        rows = query(
            f"SELECT {MSG_COLS} FROM messages WHERE room_id=? ORDER BY id DESC LIMIT ?",
            (room_id, limit),
        )
    return [message_to_dict(r) for r in reversed(rows)]


def file_meta(file_key: str) -> sqlite3.Row | None:
    return query_one(
        "SELECT file_name, file_type, deleted FROM messages WHERE file_key=?", (file_key,)
    )


# ---------- sessions ----------

def add_session(token_hash: str, nick: str, expires_at: int) -> None:
    execute(
        "INSERT INTO sessions(token_hash, nick, created_at, expires_at) VALUES(?, ?, ?, ?)",
        (token_hash, nick, now_ms(), expires_at),
    )


def get_session(token_hash: str) -> sqlite3.Row | None:
    return query_one(
        "SELECT token_hash, nick, expires_at FROM sessions WHERE token_hash=? AND expires_at>?",
        (token_hash, now_ms()),
    )


def touch_session(token_hash: str, expires_at: int) -> None:
    execute("UPDATE sessions SET expires_at=? WHERE token_hash=?", (expires_at, token_hash))


def set_session_nick(token_hash: str, nick: str) -> None:
    execute("UPDATE sessions SET nick=? WHERE token_hash=?", (nick, token_hash))


def delete_session(token_hash: str) -> None:
    execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))


def delete_all_sessions() -> int:
    return execute("DELETE FROM sessions").rowcount


def purge_expired_sessions() -> None:
    execute("DELETE FROM sessions WHERE expires_at<=?", (now_ms(),))
