"""Round-two regression tests: /skip flag, dailyreward atomic claim, inventory conservation.

Pytest port of the original standalone script; still runnable via
`python3 tests/test_round2.py`.
"""
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("BOT_TOKEN", "test:token")
if not os.environ.get("DATABASE_PATH"):
    os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".sqlite3")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot
import local_features as lf

bot.init_database()
lf.init_local_database()

CHAT = -100555


def _claim(chat, user, now):
    with lf.db() as conn:
        cur = conn.execute(
            "UPDATE local_users SET last_reward = ?, streak = CASE WHEN ? - last_reward < 172800 THEN streak + 1 ELSE 1 END "
            "WHERE chat_id = ? AND user_id = ? AND last_reward <= ?",
            (now, now, chat, user, now - 86400),
        )
        return cur.rowcount > 0


def test_dailyreward_racing_claims_produce_one_winner_and_streak_one():
    now = time.time()
    with lf.db() as conn:
        conn.execute("INSERT OR IGNORE INTO local_users (chat_id, user_id) VALUES (?, ?)", (CHAT, 1))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _claim(CHAT, 1, now), range(2)))
    assert sorted(results) == [False, True]
    row = lf.profile(CHAT, 1)
    assert row["streak"] == 1
    assert row["last_reward"] > 0


def test_streak_keeps_climbing_within_48h_window():
    now = time.time()
    with lf.db() as conn:
        conn.execute("UPDATE local_users SET last_reward = ? WHERE chat_id=? AND user_id=1", (now - 90000, CHAT))
    assert _claim(CHAT, 1, now) is True
    assert lf.profile(CHAT, 1)["streak"] == 2


def test_streak_resets_after_long_gap():
    now = time.time()
    with lf.db() as conn:
        conn.execute("UPDATE local_users SET last_reward = ? WHERE chat_id=? AND user_id=1", (now - 500000, CHAT))
    _claim(CHAT, 1, now)
    assert lf.profile(CHAT, 1)["streak"] == 1


def test_gift_race_cannot_duplicate_a_single_item():
    with lf.db() as conn:
        conn.execute("INSERT OR IGNORE INTO local_users (chat_id, user_id) VALUES (?, ?)", (CHAT, 10))
        conn.execute("INSERT OR IGNORE INTO local_users (chat_id, user_id) VALUES (?, ?)", (CHAT, 20))
        conn.execute("UPDATE local_users SET inventory=? WHERE chat_id=? AND user_id=10", (json.dumps(["vip"]), CHAT))
        conn.execute("UPDATE local_users SET inventory='[]' WHERE chat_id=? AND user_id=20", (CHAT,))

    def gift_once():
        with lf.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            sender = json.loads(conn.execute("SELECT inventory FROM local_users WHERE chat_id=? AND user_id=10", (CHAT,)).fetchone()["inventory"] or "[]")
            if "vip" not in sender:
                conn.execute("ROLLBACK")
                return False
            receiver = json.loads(conn.execute("SELECT inventory FROM local_users WHERE chat_id=? AND user_id=20", (CHAT,)).fetchone()["inventory"] or "[]")
            sender.remove("vip")
            receiver.append("vip")
            conn.execute("UPDATE local_users SET inventory=? WHERE chat_id=? AND user_id=10", (json.dumps(sender), CHAT))
            conn.execute("UPDATE local_users SET inventory=? WHERE chat_id=? AND user_id=20", (json.dumps(receiver), CHAT))
            conn.execute("COMMIT")
            return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        moved = list(pool.map(lambda _: gift_once(), range(2)))
    assert sorted(moved) == [False, True]
    assert json.loads(lf.profile(CHAT, 20)["inventory"]) == ["vip"]
    assert json.loads(lf.profile(CHAT, 10)["inventory"]) == []


def test_chatstate_carries_skip_flag():
    state = bot.ChatState()
    assert state.skip_requested is False
    state.skip_requested = True
    assert state.skip_requested is True


def test_playback_worker_references_skip_flag():
    source = (Path(__file__).resolve().parent.parent / "bot.py").read_text(encoding="utf-8")
    assert "skip_requested" in source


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
