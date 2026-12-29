"""Regression tests for the queue-restore fix and HTML-escaped error notices.

Pytest port of the original standalone script; still runnable via
`python3 tests/test_restore_fix.py`.
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("BOT_TOKEN", "test:token")
if not os.environ.get("DATABASE_PATH"):
    os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".sqlite3")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot

bot.init_database()

CHAT = -100777


def test_restore_queue_roundtrip_in_order():
    track_a = bot.Track(title="Song One", url="https://youtu.be/aaa", duration=120, requester="7")
    track_b = bot.Track(title="Song Two", url="https://youtu.be/bbb", duration=130, requester="7")
    bot.save_queue(CHAT, [track_a, track_b])
    bot.state_for(CHAT).queue = []  # simulate a restart: in-memory queue lost
    restored = bot.restore_queue(CHAT)
    assert [t.title for t in restored] == ["Song One", "Song Two"]
    assert bot.state_for(CHAT).queue is restored and len(restored) == 2


def test_restore_queue_empty_table_returns_empty():
    bot.save_queue(CHAT, [])
    bot.state_for(CHAT).queue = []
    assert bot.restore_queue(CHAT) == []


def test_error_notice_escapes_exception_text():
    source = (Path(__file__).resolve().parent.parent / "bot.py").read_text(encoding="utf-8")
    assert "escape(str(exc))" in source
    assert 'f"💥 I couldn’t load that track. Try another one!\\n<i>{exc}</i>"' not in source


def test_escape_neutralizes_hostile_text():
    hostile = "<img src=x> & <b>boom</b>"
    assert bot.escape(hostile) == "&lt;img src=x&gt; &amp; &lt;b&gt;boom&lt;/b&gt;"


def test_save_queue_persists_between_restart_cycles():
    chat = -100778
    track = bot.Track(title="Persisted", url="https://youtu.be/p", duration=60, requester="1")
    bot.save_queue(chat, [track])
    # A brand-new ChatState simulates a fresh process reading from disk.
    bot.STATES.pop(chat, None)
    assert bot.state_for(chat).queue[0].title == "Persisted"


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
