"""Regression tests for the queue-restore fix and HTML-escaped error notices.

Run: python3 tests/test_restore_fix.py
"""
import os
import sys
import tempfile
import pathlib

os.environ["BOT_TOKEN"] = "test:token"
os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".sqlite3")

import importlib.util
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


bot = load("bot", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bot.py"))
bot.init_database()

def check(name, condition):
    print(("PASS " if condition else "FAIL ") + name)
    if not condition:
        sys.exit(1)

CHAT = -100777

# 1. save -> restore roundtrip through the new restore_queue helper
track_a = bot.Track(title="Song One", url="https://youtu.be/aaa", duration=120, requester="7")
track_b = bot.Track(title="Song Two", url="https://youtu.be/bbb", duration=130, requester="7")
bot.save_queue(CHAT, [track_a, track_b])
bot.state_for(CHAT).queue = []  # simulate a restart: in-memory queue lost
restored = bot.restore_queue(CHAT)
check("restore: both tracks come back in order",
      [t.title for t in restored] == ["Song One", "Song Two"])
check("restore: in-memory queue now populated", bot.state_for(CHAT).queue is restored and len(restored) == 2)

# 2. restore on a chat with no saved rows returns empty and leaves state empty
bot.save_queue(CHAT, [])
bot.state_for(CHAT).queue = []
check("restore: empty table -> empty queue", bot.restore_queue(CHAT) == [])

# 3. the failure notice escapes HTML in the exception text (source check: raw f-string is gone)
source = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bot.py")).read()
check("error notice: exception is escaped before HTML send", "escape(str(exc))" in source
      and "f\"💥 I couldn’t load that track. Try another one!\\n<i>{exc}</i>\"" not in source)

# 4. escape() actually neutralizes a hostile exception message
hostile = "<img src=x> & <b>boom</b>"
check("escape: hostile text neutralized", bot.escape(hostile) == "&lt;img src=x&gt; &amp; &lt;b&gt;boom&lt;/b&gt;")

print("ALL PASS")
