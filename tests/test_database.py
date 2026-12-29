"""Tests for the SQLite persistence layer in heavenly/db.py as used by bot.py:
queues, favorites, group settings, warnings and filters. Real temp database."""
import time

import pytest

from telegram.constants import ChatType


@pytest.fixture(autouse=True)
def isolated_chat(bot):
    """Yield unique chat ids per test so rows never collide."""
    counter = {"n": 0}

    def next_chat():
        counter["n"] += 1
        return -200000 - counter["n"] * 100

    return next_chat


def test_queue_save_and_load_roundtrip(bot, isolated_chat):
    chat = isolated_chat()
    tracks = [
        bot.Track(title=f"Track {i}", url=f"https://youtu.be/{i}", duration=100 + i, requester="1")
        for i in range(3)
    ]
    bot.save_queue(chat, tracks)
    loaded = bot.load_pending_queue(chat)
    assert [t.title for t in loaded] == ["Track 0", "Track 1", "Track 2"]
    assert [t.duration for t in loaded] == [100, 101, 102]


def test_queue_overwrite_replaces_old_rows(bot, isolated_chat):
    chat = isolated_chat()
    bot.save_queue(chat, [bot.Track(title="A", url="u", requester="1")])
    bot.save_queue(chat, [bot.Track(title="B", url="u", requester="1")])
    assert [t.title for t in bot.load_pending_queue(chat)] == ["B"]


def test_favorites_are_scoped_per_user(bot, isolated_chat):
    chat = isolated_chat()
    mine = bot.Track(title="Mine", url="u1", requester="9")
    bot.save_favorite(chat, 9, mine)
    bot.save_favorite(chat, 10, bot.Track(title="Theirs", url="u2", requester="10"))
    favorites = bot.load_favorites(chat, 9)
    assert [t.title for t in favorites] == ["Mine"]


def test_delete_favorite_removes_by_position_and_returns_it(bot, isolated_chat):
    chat = isolated_chat()
    for i in range(3):
        bot.save_favorite(chat, 9, bot.Track(title=f"Fav {i}", url=f"u{i}", requester="9"))
        time.sleep(0.02)  # favorites are ordered by saved_at
    removed = bot.delete_favorite(chat, 9, 1)
    assert removed.title == "Fav 1"
    assert [t.title for t in bot.load_favorites(chat, 9)] == ["Fav 2", "Fav 0"]  # newest first


def test_delete_favorite_out_of_range_returns_none(bot, isolated_chat):
    chat = isolated_chat()
    assert bot.delete_favorite(chat, 9, 5) is None


def test_group_settings_roundtrip(bot, isolated_chat):
    chat = isolated_chat()
    bot.save_group_settings(chat, antispam=True, welcome=True)
    antispam, welcome, warnings = bot.load_group_data(chat)
    assert antispam is True and welcome is True and warnings == {}


def test_warnings_roundtrip(bot, isolated_chat):
    chat = isolated_chat()
    bot.save_warning(chat, 55, 1)
    bot.save_warning(chat, 55, 2)
    bot.save_warning(chat, 56, 1)
    _, _, warnings = bot.load_group_data(chat)
    assert warnings[55] == 2
    assert warnings[56] == 1


def test_db_group_content_works_without_patches(bot, isolated_chat):
    # Regression: heavenly/db.py referenced GROUP_CONTENT_CACHE / GROUP_FILTER_CACHE
    # without importing them from heavenly.config, so db.group_content() and
    # db.group_filters() raised NameError when called directly. The imports are
    # fixed now; these call the db module bare, no monkeypatching.
    import heavenly.db as db

    chat = isolated_chat()
    db.save_group_content(chat, rules="Be nice.", welcome_text="hi!")
    content = db.group_content(chat)
    assert content["rules"] == "Be nice."
    assert content["welcome_text"] == "hi!"
    assert db.group_filters(chat) == []


def test_group_content_roundtrip(bot, isolated_chat):
    chat = isolated_chat()
    bot.save_group_content(chat, rules="Be nice.", welcome_text="hi!")
    content = bot.group_content(chat)
    assert content.get("rules") == "Be nice."
    assert content.get("welcome_text") == "hi!"


def test_filters_roundtrip(bot, isolated_chat):
    chat = isolated_chat()
    bot.save_filter(chat, "spamword")
    bot.save_filter(chat, "scam")
    assert bot.group_filters(chat) == ["scam", "spamword"]  # alphabetical
    bot.delete_filter(chat, "spamword")
    assert bot.group_filters(chat) == ["scam"]


def test_history_roundtrip(bot, isolated_chat):
    chat = isolated_chat()
    bot.save_history(chat, "First")
    bot.save_history(chat, "Second")
    # Most recent first, capped at 20 entries.
    assert bot.load_history(chat) == ["Second", "First"]


def test_history_capped_at_20(bot, isolated_chat):
    chat = isolated_chat()
    for i in range(30):
        bot.save_history(chat, f"T{i}")
    loaded = bot.load_history(chat)
    assert len(loaded) == 20
    assert loaded[0] == "T29"


def test_state_for_seeds_queue_from_database(bot, isolated_chat):
    chat = isolated_chat()
    bot.save_queue(chat, [bot.Track(title="Seeded", url="u", requester="1")])
    bot.STATES.pop(chat, None)
    assert [t.title for t in bot.state_for(chat).queue] == ["Seeded"]
