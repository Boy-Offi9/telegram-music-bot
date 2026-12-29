"""SQLite schema and the queue/history/group/favorite persistence helpers."""
from __future__ import annotations

import sqlite3
import time
from typing import Any

from .config import DATABASE_LOCK, DATABASE_PATH, GROUP_CONTENT_CACHE, GROUP_FILTER_CACHE
from .models import Track


def init_database() -> None:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DATABASE_PATH) as database:
        database.execute("PRAGMA journal_mode=WAL")
        database.execute("PRAGMA synchronous=NORMAL")
        database.execute("PRAGMA busy_timeout=5000")
        database.executescript(
            """
            CREATE TABLE IF NOT EXISTS chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                played_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS group_settings (
                chat_id INTEGER PRIMARY KEY,
                antispam INTEGER NOT NULL DEFAULT 0,
                welcome INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS warnings (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS pending_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                duration INTEGER NOT NULL DEFAULT 0,
                requester TEXT NOT NULL DEFAULT '',
                position INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS favorites (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                duration INTEGER NOT NULL DEFAULT 0,
                saved_at REAL NOT NULL,
                PRIMARY KEY (chat_id, user_id, url)
            );
            CREATE TABLE IF NOT EXISTS group_content (
                chat_id INTEGER PRIMARY KEY,
                rules TEXT NOT NULL DEFAULT '',
                welcome_text TEXT NOT NULL DEFAULT '',
                photo_file_id TEXT NOT NULL DEFAULT '',
                locks TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS group_filters (
                chat_id INTEGER NOT NULL,
                word TEXT NOT NULL,
                PRIMARY KEY (chat_id, word)
            );
            CREATE TABLE IF NOT EXISTS notes (
                chat_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                PRIMARY KEY (chat_id, name)
            );
            CREATE TABLE IF NOT EXISTS economy (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                coins INTEGER NOT NULL DEFAULT 0,
                xp INTEGER NOT NULL DEFAULT 0,
                last_daily REAL NOT NULL DEFAULT 0,
                last_work REAL NOT NULL DEFAULT 0,
                messages INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            );
            """
        )
        columns = {row[1] for row in database.execute("PRAGMA table_info(group_content)")}
        if "welcome_text" not in columns:
            database.execute("ALTER TABLE group_content ADD COLUMN welcome_text TEXT NOT NULL DEFAULT ''")
        if "photo_file_id" not in columns:
            database.execute("ALTER TABLE group_content ADD COLUMN photo_file_id TEXT NOT NULL DEFAULT ''")
        if "locks" not in columns:
            database.execute("ALTER TABLE group_content ADD COLUMN locks TEXT NOT NULL DEFAULT ''")


def load_history(chat_id: int) -> list[str]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute(
            "SELECT title FROM chat_history WHERE chat_id = ? ORDER BY played_at DESC LIMIT 20",
            (chat_id,),
        ).fetchall()
    return [row[0] for row in rows]


def save_history(chat_id: int, title: str) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT INTO chat_history (chat_id, title, played_at) VALUES (?, ?, ?)", (chat_id, title, time.time()))


def load_group_data(chat_id: int) -> tuple[bool, bool, dict[int, int]]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        settings = database.execute("SELECT antispam, welcome FROM group_settings WHERE chat_id = ?", (chat_id,)).fetchone()
        rows = database.execute("SELECT user_id, count FROM warnings WHERE chat_id = ?", (chat_id,)).fetchall()
    return bool(settings[0]) if settings else False, bool(settings[1]) if settings else False, {row[0]: row[1] for row in rows}


def save_group_settings(chat_id: int, antispam: bool, welcome: bool) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute(
            "INSERT INTO group_settings (chat_id, antispam, welcome) VALUES (?, ?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET antispam=excluded.antispam, welcome=excluded.welcome",
            (chat_id, int(antispam), int(welcome)),
        )


def save_warning(chat_id: int, user_id: int, count: int) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute(
            "INSERT INTO warnings (chat_id, user_id, count) VALUES (?, ?, ?) "
            "ON CONFLICT(chat_id, user_id) DO UPDATE SET count=excluded.count",
            (chat_id, user_id, count),
        )


def load_pending_queue(chat_id: int) -> list[Track]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute(
            "SELECT title, url, duration, requester FROM pending_queue WHERE chat_id = ? ORDER BY position",
            (chat_id,),
        ).fetchall()
    return [Track(title=row[0], url=row[1], duration=row[2], requester=row[3]) for row in rows]


def load_pending_chat_ids() -> list[int]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute("SELECT DISTINCT chat_id FROM pending_queue").fetchall()
    return [row[0] for row in rows]


def save_queue(chat_id: int, queue: list[Track]) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("DELETE FROM pending_queue WHERE chat_id = ?", (chat_id,))
        database.executemany(
            "INSERT INTO pending_queue (chat_id, title, url, duration, requester, position) VALUES (?, ?, ?, ?, ?, ?)",
            [(chat_id, track.title, track.url, track.duration, track.requester, position) for position, track in enumerate(queue)],
        )


def save_favorite(chat_id: int, user_id: int, track: Track) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute(
            "INSERT OR REPLACE INTO favorites (chat_id, user_id, title, url, duration, saved_at) VALUES (?, ?, ?, ?, ?, ?)",
            (chat_id, user_id, track.title, track.url, track.duration, time.time()),
        )


def load_favorites(chat_id: int, user_id: int) -> list[Track]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute(
            "SELECT title, url, duration FROM favorites WHERE chat_id = ? AND user_id = ? ORDER BY saved_at DESC",
            (chat_id, user_id),
        ).fetchall()
    return [Track(title=row[0], url=row[1], duration=row[2]) for row in rows]


def delete_favorite(chat_id: int, user_id: int, position: int) -> Track | None:
    favorites = load_favorites(chat_id, user_id)
    if position < 0 or position >= len(favorites):
        return None
    track = favorites[position]
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("DELETE FROM favorites WHERE chat_id = ? AND user_id = ? AND url = ?", (chat_id, user_id, track.url))
    return track


def group_content(chat_id: int) -> dict[str, Any]:
    cached = GROUP_CONTENT_CACHE.get(chat_id)
    if cached is not None:
        return {**cached, "locks": set(cached["locks"])}
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        row = database.execute(
            "SELECT rules, welcome_text, photo_file_id, locks FROM group_content WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
    if not row:
        content = {"rules": "", "welcome_text": "", "photo_file_id": "", "locks": set()}
    else:
        content = {
        "rules": row[0],
        "welcome_text": row[1],
        "photo_file_id": row[2],
        "locks": {item for item in row[3].split(",") if item},
        }
    GROUP_CONTENT_CACHE[chat_id] = {**content, "locks": set(content["locks"])}
    return content


def save_group_content(chat_id: int, **values: Any) -> None:
    current = group_content(chat_id)
    current.update(values)
    locks = current.get("locks", set())
    if isinstance(locks, set):
        locks = ",".join(sorted(locks))
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute(
            "INSERT INTO group_content (chat_id, rules, welcome_text, photo_file_id, locks) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET rules=excluded.rules, welcome_text=excluded.welcome_text, "
            "photo_file_id=excluded.photo_file_id, locks=excluded.locks",
            (chat_id, current.get("rules", ""), current.get("welcome_text", ""), current.get("photo_file_id", ""), locks),
        )
    GROUP_CONTENT_CACHE.pop(chat_id, None)


def group_filters(chat_id: int) -> list[str]:
    if chat_id in GROUP_FILTER_CACHE:
        return GROUP_FILTER_CACHE[chat_id]
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute("SELECT word FROM group_filters WHERE chat_id = ? ORDER BY word", (chat_id,)).fetchall()
    GROUP_FILTER_CACHE[chat_id] = [row[0] for row in rows]
    return GROUP_FILTER_CACHE[chat_id]


def save_filter(chat_id: int, word: str) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO group_filters (chat_id, word) VALUES (?, ?)", (chat_id, word.lower()))
    GROUP_FILTER_CACHE.pop(chat_id, None)


def delete_filter(chat_id: int, word: str) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("DELETE FROM group_filters WHERE chat_id = ? AND word = ?", (chat_id, word.lower()))
    GROUP_FILTER_CACHE.pop(chat_id, None)


