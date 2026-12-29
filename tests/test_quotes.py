"""Integrity tests for the QUOTES library and quote delivery handlers."""
import asyncio
import random
from unittest.mock import AsyncMock, MagicMock, patch


def test_quotes_library_has_at_least_100_entries(bot):
    assert len(bot.QUOTES) >= 100


def test_every_quote_is_a_text_author_pair(bot):
    for entry in bot.QUOTES:
        assert isinstance(entry, tuple) and len(entry) == 2
        text, author = entry
        assert isinstance(text, str) and text.strip()
        assert isinstance(author, str) and author.strip()


def test_no_duplicate_quote_texts(bot):
    texts = [text for text, _ in bot.QUOTES]
    assert len(texts) == len(set(texts))


def test_no_duplicate_authors_orphan_entries(bot):
    # Not every author must be unique, but every entry must name an author.
    assert all(author for _, author in bot.QUOTES)


def test_quote_command_renders_selected_quote(bot):
    update = MagicMock()
    update.effective_message.reply_text = AsyncMock()
    context = MagicMock()
    chosen = ("Be kind.", "Someone Wise")
    with patch.object(random, "choice", return_value=chosen):
        asyncio.run(bot.quote_command(update, context))
    text = update.effective_message.reply_text.call_args[0][0]
    assert "Be kind." in text
    assert "Someone Wise" in text
    assert update.effective_message.reply_text.call_args[1]["parse_mode"] == "HTML"


def test_quote_command_sends_one_of_the_real_quotes(bot):
    update = MagicMock()
    update.effective_message.reply_text = AsyncMock()
    context = MagicMock()
    asyncio.run(bot.quote_command(update, context))
    text = update.effective_message.reply_text.call_args[0][0]
    assert any(quote_text in text for quote_text, _ in bot.QUOTES)
