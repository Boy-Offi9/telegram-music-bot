"""Concurrency regression tests for the economy fixes (real SQLite, real threads).

Run: python3 tests/test_economy_race.py  ->  prints PASS lines, exits nonzero on failure.
"""
import os
import sqlite3
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

os.environ["BOT_TOKEN"] = "test:token"
os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".sqlite3")

import importlib.util
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

spec = importlib.util.spec_from_file_location("bot", os.path.join(os.path.dirname(__file__), "..", "bot.py"))
bot = importlib.util.module_from_spec(spec)
sys.modules["bot"] = bot
spec.loader.exec_module(bot)

bot.init_database()
CHAT = -100123

def check(name, condition):
    print(("PASS " if condition else "FAIL ") + name)
    if not condition:
        sys.exit(1)

# 1. /daily double-claim: two racing claims, only one wins, coins = 100 not 200
with ThreadPoolExecutor(max_workers=2) as pool:
    results = list(pool.map(lambda _: bot.claim_cooldown(CHAT, 1, "last_daily", 86400, 100, 10), range(2)))
check("daily: exactly one of two racing claims wins", sorted(results) == [False, True])
coins = bot.economy_row(CHAT, 1)[0]
check("daily: balance is 100, not 200", coins == 100)

# 2. /work style different-user claims do not block each other
a = bot.claim_cooldown(CHAT, 2, "last_work", 3600, 50, 5)
b = bot.claim_cooldown(CHAT, 3, "last_work", 3600, 50, 5)
check("work: different users claim independently", a and b)

# 3. /pay double-spend: sender has 100, two racing transfers of 80 -> one succeeds
bot.add_economy(CHAT, 10, coins=100)
bot.add_economy(CHAT, 20)  # recipient row
with ThreadPoolExecutor(max_workers=2) as pool:
    moved = list(pool.map(lambda _: bot.transfer_coins(CHAT, 10, 20, 80), range(2)))
check("pay: only one of two racing 80-coin transfers succeeds", sorted(moved) == [False, True])
sender = bot.economy_row(CHAT, 10)[0]
recipient = bot.economy_row(CHAT, 20)[0]
check("pay: no coin creation or destruction (20 + 80 conserved)", sender == 20 and recipient == 80)

# 4. concurrent /pay against a 100-coin balance does not lose coins (old bug: both read 100, both wrote 20)
bot.add_economy(CHAT, 30, coins=100)
bot.add_economy(CHAT, 40)
with ThreadPoolExecutor(max_workers=4) as pool:
    moved = list(pool.map(lambda _: bot.transfer_coins(CHAT, 30, 40, 25), range(4)))
check("pay: 4 x 25 against 100 coins moves exactly 100", sum(moved) == 4)
check("pay: sender drained to exactly 0", bot.economy_row(CHAT, 30)[0] == 0)
check("pay: recipient got exactly 100", bot.economy_row(CHAT, 40)[0] == 100)

# 5. /buy double-spend: 250-coin item against 300 coins, two racing buys -> one wins
bot.add_economy(CHAT, 50, coins=300)
with ThreadPoolExecutor(max_workers=2) as pool:
    spent = list(pool.map(lambda _: bot.spend_coins(CHAT, 50, 250), range(2)))
check("buy: one of two racing 250-coin purchases succeeds", sorted(spent) == [False, True])
check("buy: balance 50, not 50 - 250 wrapped negative", bot.economy_row(CHAT, 50)[0] == 50)

# 6. lost-update on concurrent relative increments: 20 x +10 coins == +200
bot.add_economy(CHAT, 60)
with ThreadPoolExecutor(max_workers=20) as pool:
    list(pool.map(lambda _: bot.add_economy(CHAT, 60, coins=10, xp=1), range(20)))
coins, xp, *_ = bot.economy_row(CHAT, 60)
check("increments: 20 concurrent +10 writes all land (200)", coins == 200 and xp == 20)

# 7. add_activity uses relative increments now
bot.add_activity(CHAT, 60, 5)
check("add_activity: xp and messages both move", bot.economy_row(CHAT, 60)[1] == 25)

# 8. prune cache caps the dict
for i in range(5000):
    bot.USER_COMMAND_TIMESTAMPS[i] = time.monotonic()
bot._prune_cache(bot.USER_COMMAND_TIMESTAMPS)
check("prune: dict capped below 4096 after 5000 inserts", len(bot.USER_COMMAND_TIMESTAMPS) <= 4096)

print("ALL PASS")
