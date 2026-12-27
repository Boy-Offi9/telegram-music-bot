"""Economy operations. All writes are atomic relative increments or guarded
single-statement claims, so concurrent commands cannot lose each other's writes."""
from __future__ import annotations

import sqlite3
import time
from typing import Any

from .config import DATABASE_LOCK, DATABASE_PATH


def economy_row(chat_id: int, user_id: int) -> tuple[int, int, float, float, int]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        return database.execute(
            "SELECT coins, xp, last_daily, last_work, messages FROM economy WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        ).fetchone()


def update_economy(chat_id: int, user_id: int, **values: Any) -> None:
    if not values:
        return
    assignments = ", ".join(f"{key} = ?" for key in values)
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        database.execute(
            f"UPDATE economy SET {assignments} WHERE chat_id = ? AND user_id = ?",
            (*values.values(), chat_id, user_id),
        )


def add_activity(chat_id: int, user_id: int, amount: int = 1) -> None:
    # Relative increments only: a read-modify-write here loses concurrent
    # message counts because every handler calls this at once in busy groups.
    add_economy(chat_id, user_id, xp=amount, messages=1)


def add_economy(chat_id: int, user_id: int, coins: int = 0, xp: int = 0, messages: int = 0) -> None:
    """Atomic relative increments. Concurrent commands cannot lose each other's writes."""
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        database.execute(
            "UPDATE economy SET coins = coins + ?, xp = xp + ?, messages = messages + ? WHERE chat_id = ? AND user_id = ?",
            (coins, xp, messages, chat_id, user_id),
        )


def claim_cooldown(chat_id: int, user_id: int, column: str, cooldown_seconds: int, coins: int, xp: int) -> bool:
    """Atomically claim a cooldown-gated reward. True when this call won the claim.

    The guard lives in the UPDATE's WHERE clause, so two racing claims can never
    both pass: the second sees the first's timestamp already applied.
    """
    now = time.time()
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        cursor = database.execute(
            f"UPDATE economy SET coins = coins + ?, xp = xp + ?, {column} = ? "
            f"WHERE chat_id = ? AND user_id = ? AND {column} <= ?",
            (coins, xp, now, chat_id, user_id, now - cooldown_seconds),
        )
        return cursor.rowcount > 0


def spend_coins(chat_id: int, user_id: int, amount: int) -> bool:
    """Atomically debit when (and only when) the balance covers it."""
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        cursor = database.execute(
            "UPDATE economy SET coins = coins - ? WHERE chat_id = ? AND user_id = ? AND coins >= ?",
            (amount, chat_id, user_id, amount),
        )
        return cursor.rowcount > 0


def transfer_coins(chat_id: int, sender_id: int, recipient_id: int, amount: int) -> bool:
    """Debit and credit in ONE connection (one transaction). Insufficient funds = no partial move."""
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, sender_id))
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, recipient_id))
        cursor = database.execute(
            "UPDATE economy SET coins = coins - ? WHERE chat_id = ? AND user_id = ? AND coins >= ?",
            (amount, chat_id, sender_id, amount),
        )
        if cursor.rowcount == 0:
            return False
        database.execute(
            "UPDATE economy SET coins = coins + ? WHERE chat_id = ? AND user_id = ?",
            (amount, chat_id, recipient_id),
        )
    return True


def level_for_xp(xp: int) -> int:
    return max(1, int(xp ** 0.5) // 5 + 1)
