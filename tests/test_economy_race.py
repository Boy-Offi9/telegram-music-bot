"""Concurrency regression tests for the economy fixes (real SQLite, real threads).

Pytest port of the original standalone script; still runnable via
`python3 tests/test_economy_race.py`.
"""
import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("BOT_TOKEN", "test:token")
if not os.environ.get("DATABASE_PATH"):
    os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".sqlite3")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot


def fresh_chat(base):
    """Unique chat id per call so tests never share economy rows."""
    return -100123 - base * 1000 + threading.get_ident() % 997


def test_daily_double_claim_only_one_wins():
    bot.init_database()
    chat = fresh_chat(1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: bot.claim_cooldown(chat, 1, "last_daily", 86400, 100, 10), range(2)))
    assert sorted(results) == [False, True]
    assert bot.economy_row(chat, 1)[0] == 100


def test_work_style_claims_are_independent_per_user():
    bot.init_database()
    chat = fresh_chat(2)
    a = bot.claim_cooldown(chat, 2, "last_work", 3600, 50, 5)
    b = bot.claim_cooldown(chat, 3, "last_work", 3600, 50, 5)
    assert a and b


def test_pay_double_spend_cannot_overdraft():
    bot.init_database()
    chat = fresh_chat(3)
    bot.add_economy(chat, 10, coins=100)
    bot.add_economy(chat, 20)
    with ThreadPoolExecutor(max_workers=2) as pool:
        moved = list(pool.map(lambda _: bot.transfer_coins(chat, 10, 20, 80), range(2)))
    assert sorted(moved) == [False, True]
    sender = bot.economy_row(chat, 10)[0]
    recipient = bot.economy_row(chat, 20)[0]
    assert sender == 20
    assert recipient == 80


def test_transfer_refuses_insufficient_balance():
    bot.init_database()
    chat = fresh_chat(4)
    bot.add_economy(chat, 10, coins=10)
    bot.add_economy(chat, 20)
    assert bot.transfer_coins(chat, 10, 20, 500) is False
    assert bot.economy_row(chat, 10)[0] == 10


def test_spend_coins_is_atomic():
    bot.init_database()
    chat = fresh_chat(5)
    bot.add_economy(chat, 30, coins=100)
    with ThreadPoolExecutor(max_workers=2) as pool:
        spent = list(pool.map(lambda _: bot.spend_coins(chat, 30, 60), range(2)))
    assert sorted(spent) == [False, True]
    assert bot.economy_row(chat, 30)[0] == 40


def test_level_for_xp_progression():
    assert [bot.level_for_xp(xp) for xp in (0, 25, 100, 225)] == [1, 2, 3, 4]


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except AssertionError as exc:
                failures += 1
                print("FAIL", name, exc)
    sys.exit(1 if failures else 0)
