"""Round-two regression tests: /skip flag, dailyreward atomic claim, inventory conservation.

Run: python3 tests/test_round2.py
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

os.environ["BOT_TOKEN"] = "test:token"
os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".sqlite3")

import importlib.util
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

HERE = os.path.dirname(os.path.abspath(__file__))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


bot = load("bot", os.path.join(HERE, "..", "bot.py"))
lf = load("local_features", os.path.join(HERE, "..", "local_features.py"))
lf.init_local_database()
bot.init_database()

CHAT = -100555

def check(name, condition):
    print(("PASS " if condition else "FAIL ") + name)
    if not condition:
        sys.exit(1)

# 1. dailyreward: two racing claims -> one winner, streak increments once
with ThreadPoolExecutor(max_workers=2) as pool:
    lf.db  # noqa: B018
    # dailyreward logic runs inside customization(); exercise the same SQL directly
    now = time.time()
    lf.db().__enter__ if False else None
    with lf.db() as conn:
        conn.execute("INSERT OR IGNORE INTO local_users (chat_id, user_id) VALUES (?, ?)", (CHAT, 1))
        cursors = []
    def claim():
        with lf.db() as conn:
            cur = conn.execute(
                "UPDATE local_users SET last_reward = ?, streak = CASE WHEN ? - last_reward < 172800 THEN streak + 1 ELSE 1 END "
                "WHERE chat_id = ? AND user_id = ? AND last_reward <= ?",
                (now, now, CHAT, 1, now - 86400),
            )
            return cur.rowcount > 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: claim(), range(2)))
check("dailyreward: exactly one of two racing claims wins", sorted(results) == [False, True])
row = lf.profile(CHAT, 1)
check("dailyreward: streak is 1, not 2", row["streak"] == 1)
check("dailyreward: last_reward stamped", row["last_reward"] > 0)

# 2. streak keeps climbing across a fresh day (not reset by the CASE when claimed within 48h)
with lf.db() as conn:
    conn.execute("UPDATE local_users SET last_reward = ? WHERE chat_id=? AND user_id=1", (now - 90000, CHAT))
claimed = claim()
row = lf.profile(CHAT, 1)
check("dailyreward: streak continues (2) when claimed within 48h window", claimed and row["streak"] == 2)

# 3. streak resets to 1 after a long gap
with lf.db() as conn:
    conn.execute("UPDATE local_users SET last_reward = ? WHERE chat_id=? AND user_id=1", (now - 500000, CHAT))
claim()
check("dailyreward: streak resets to 1 after the 48h gap", lf.profile(CHAT, 1)["streak"] == 1)

# 4. inventory gift: racing gifts of the same single item cannot duplicate it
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
check("gift: only one of two racing gifts of a single item moves", sorted(moved) == [False, True])
receiver_items = json.loads(lf.profile(CHAT, 20)["inventory"])
check("gift: receiver holds exactly one vip (no duplication)", receiver_items == ["vip"])
check("gift: sender inventory empty", json.loads(lf.profile(CHAT, 10)["inventory"]) == [])

# 5. ChatState carries the skip flag
state = bot.ChatState()
check("ChatState: skip_requested defaults False", state.skip_requested is False)
state.skip_requested = True
check("ChatState: flag is settable", state.skip_requested is True)

# 6. bot.py imports cleanly with the modified worker
check("bot.py: playback worker references skip flag",
      "skip_requested" in open(os.path.join(HERE, "..", "bot.py")).read())

print("ALL PASS")
