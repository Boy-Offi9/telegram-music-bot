"""Handler-level tests using mocked python-telegram-bot objects and a real
SQLite database. No network access, no bot token, no event loop beyond
asyncio.run per test."""
import asyncio
import random
from unittest.mock import AsyncMock, MagicMock, patch

from telegram import InlineKeyboardMarkup


def make_update(text, chat_id=-100777, user_id=1, full_name="Tester"):
    update = MagicMock()
    update.effective_chat.id = chat_id
    update.effective_chat.type = __import__("telegram").constants.ChatType.SUPERGROUP
    update.effective_user.id = user_id
    update.effective_user.full_name = full_name
    update.effective_message.text = text
    update.effective_message.reply_text = AsyncMock()
    update.message = update.effective_message  # some handlers use update.message directly
    return update


def make_context(args=None, chat_data=None):
    context = MagicMock()
    context.args = args or []
    context.chat_data = chat_data if chat_data is not None else {}
    return context


# --- fun commands -----------------------------------------------------------


def test_dice_command_uses_random_roll(bot):
    update = make_update("/dice")
    with patch.object(random, "randint", return_value=4):
        asyncio.run(bot.simple_fun_command(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    assert "4" in text and "rolled" in text
    assert update.effective_message.reply_text.call_args[1]["parse_mode"] == "HTML"


def test_flip_command_reports_heads_or_tails(bot):
    update = make_update("/flip")
    asyncio.run(bot.simple_fun_command(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    assert "Heads" in text or "Tails" in text


def test_truth_command_pulls_from_fun_answers(bot):
    update = make_update("/truth")
    asyncio.run(bot.simple_fun_command(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    assert any(question in text for question in bot.FUN_ANSWERS["truth"])


def test_riddle_command_wraps_answer_in_spoiler(bot):
    update = make_update("/riddle")
    asyncio.run(bot.simple_fun_command(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    question, answer = random.choice(bot.FUN_ANSWERS["riddle"])
    assert "<tg-spoiler>" in text


def test_meme_command_static_text(bot):
    update = make_update("/meme")
    asyncio.run(bot.simple_fun_command(update, make_context()))
    assert "30 songs" in update.effective_message.reply_text.call_args[0][0]


def test_eight_ball_command_returns_one_of_six_answers(bot):
    update = make_update("/8ball")
    asyncio.run(bot.eight_ball_command(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    assert text.startswith("🎱")


def test_slot_command_always_reports_a_result(bot):
    update = make_update("/slot")
    asyncio.run(bot.slot_command(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    assert text.startswith("🎰 |")


def test_blackjack_command_reports_player_and_dealer(bot):
    update = make_update("/blackjack")
    asyncio.run(bot.blackjack_command(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    assert "You:" in text and "Dealer:" in text


def test_rps_command_with_valid_choice(bot):
    update = make_update("/rps rock")
    asyncio.run(bot.rps_command(update, make_context(["rock"])))
    text = update.effective_message.reply_text.call_args[0][0]
    assert "You: rock" in text


def test_rps_command_invalid_choice_gets_random_one(bot):
    update = make_update("/rps banana")
    asyncio.run(bot.rps_command(update, make_context(["banana"])))
    text = update.effective_message.reply_text.call_args[0][0]
    assert any(f"You: {choice}" in text for choice in ("rock", "paper", "scissors"))


def test_horoscope_command_uses_sign_argument(bot):
    update = make_update("/horoscope leo")
    asyncio.run(bot.horoscope_command(update, make_context(["leo"])))
    assert "Leo:" in update.effective_message.reply_text.call_args[0][0]


def test_horoscope_command_without_args_uses_placeholder(bot):
    update = make_update("/horoscope")
    asyncio.run(bot.horoscope_command(update, make_context()))
    assert "Your sign:" in update.effective_message.reply_text.call_args[0][0]


# --- fonts ------------------------------------------------------------------


def test_font_command_valid_style(bot):
    update = make_update("/font bold hello")
    asyncio.run(bot.font_command(update, make_context(["bold", "hello"])))
    text = update.effective_message.reply_text.call_args[0][0]
    assert text != "hello" and len(text) == len("hello")


def test_font_command_invalid_style_shows_help(bot):
    update = make_update("/font fancy hello")
    asyncio.run(bot.font_command(update, make_context(["fancy", "hello"])))
    text = update.effective_message.reply_text.call_args[0][0]
    assert "Font styles" in text


def test_fonts_command_lists_styles(bot):
    update = make_update("/fonts")
    asyncio.run(bot.fonts_command(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    for style in ("bold", "italic", "mono", "bubble"):
        assert style in text


# --- version ----------------------------------------------------------------


def test_version_command_reports_bot_version(bot):
    update = make_update("/version")
    asyncio.run(bot.version_command(update, make_context()))
    assert bot.BOT_VERSION in update.effective_message.reply_text.call_args[0][0]


# --- shop and economy, backed by the real SQLite database -------------------


def test_shop_command_lists_all_items(bot):
    update = make_update("/shop", chat_id=-100880)
    asyncio.run(bot.shop_command(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    for item in bot.SHOP_ITEMS:
        assert item in text


def test_buy_command_unknown_item_prompts_choice(bot):
    update = make_update("/buy rocket", chat_id=-100880)
    asyncio.run(bot.buy_command(update, make_context(["rocket"])))
    text = update.effective_message.reply_text.call_args[0][0]
    assert "Choose: vip, lucky, or sticker" in text


def test_buy_command_without_funds_is_rejected(bot):
    chat_id, user_id = -100881, 50
    update = make_update("/buy vip", chat_id=chat_id, user_id=user_id)
    asyncio.run(bot.buy_command(update, make_context(["vip"])))
    assert "You need 500 coins" in update.effective_message.reply_text.call_args[0][0]
    coins = bot.economy_row(chat_id, user_id)[0]
    assert coins == 0


def test_buy_command_spends_coins_when_affordable(bot):
    chat_id, user_id = -100882, 60
    bot.add_economy(chat_id, user_id, coins=600)
    update = make_update("/buy lucky", chat_id=chat_id, user_id=user_id)
    asyncio.run(bot.buy_command(update, make_context(["lucky"])))
    text = update.effective_message.reply_text.call_args[0][0]
    assert "Purchased lucky" in text
    assert bot.economy_row(chat_id, user_id)[0] == 600 - bot.SHOP_ITEMS["lucky"]


def test_balance_command_reports_zero_for_new_user(bot):
    chat_id, user_id = -100883, 70
    update = make_update("/balance", chat_id=chat_id, user_id=user_id)
    asyncio.run(bot.balance_command(update, make_context()))
    assert "0" in update.effective_message.reply_text.call_args[0][0]


def test_level_command_uses_level_for_xp(bot):
    chat_id, user_id = -100884, 80
    bot.add_economy(chat_id, user_id, xp=25)
    update = make_update("/level", chat_id=chat_id, user_id=user_id)
    asyncio.run(bot.level_command(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    assert f"Level {bot.level_for_xp(25)}" in text


# --- trivia -----------------------------------------------------------------


def test_trivia_command_stores_answer_in_chat_data(bot):
    update = make_update("/trivia")
    context = make_context()
    asyncio.run(bot.trivia_command(update, context))
    assert context.chat_data["trivia_answer"] in (0, 1, 2)
    markup = update.effective_message.reply_text.call_args[1]["reply_markup"]
    assert isinstance(markup, InlineKeyboardMarkup)
    assert len(markup.inline_keyboard) == 3  # one button per row
    assert markup.inline_keyboard[0][0].callback_data == "trivia:0"


def test_button_callback_trivia_correct_answer(bot):
    update = MagicMock()
    query = MagicMock()
    query.data = "trivia:1"
    query.answer = AsyncMock()
    query.message.reply_text = AsyncMock()
    update.callback_query = query
    context = make_context()
    context.chat_data["trivia_answer"] = 1
    asyncio.run(bot.button_callback(update, context))
    assert "Correct answer!" in query.message.reply_text.call_args[0][0]


def test_button_callback_trivia_wrong_answer(bot):
    update = MagicMock()
    query = MagicMock()
    query.data = "trivia:2"
    query.answer = AsyncMock()
    query.message.reply_text = AsyncMock()
    update.callback_query = query
    context = make_context()
    context.chat_data["trivia_answer"] = 1
    asyncio.run(bot.button_callback(update, context))
    assert "Not quite" in query.message.reply_text.call_args[0][0]


def test_button_callback_category_sends_music_guide(bot):
    update = MagicMock()
    query = MagicMock()
    query.data = "category:music"
    query.answer = AsyncMock()
    query.message.reply_text = AsyncMock()
    update.callback_query = query
    asyncio.run(bot.button_callback(update, make_context()))
    text = query.message.reply_text.call_args[0][0]
    assert "/search" in text and "Music" in text and "<b>" in text


def test_button_callback_localmenu_is_delegated_not_handled(bot):
    # localmenu: callbacks belong to local_features.local_callback; the main
    # handler must answer the query but not send a fallback reply.
    update = MagicMock()
    query = MagicMock()
    query.data = "localmenu:profile"
    query.answer = AsyncMock()
    query.message.reply_text = AsyncMock()
    update.callback_query = query
    context = make_context()
    asyncio.run(bot.button_callback(update, context))
    query.answer.assert_called_once()
    query.message.reply_text.assert_not_called()


def test_button_callback_pick_queues_track(bot):
    chat_id = -100890
    bot.state_for(chat_id).queue.clear()
    track = bot.Track(title="Picked Song", url="https://youtu.be/pick")
    update = MagicMock()
    query = MagicMock()
    query.data = "pick:0"
    query.answer = AsyncMock()
    query.message.reply_text = AsyncMock()
    query.message.chat.id = chat_id
    query.from_user.full_name = "Tester"
    update.callback_query = query
    context = make_context(chat_data={"search_results": [track]})
    context.application = MagicMock()
    with patch.object(bot, "enqueue_track", return_value=1):
        asyncio.run(bot.button_callback(update, context))
    text = query.message.reply_text.call_args[0][0]
    assert "Added to the vibe queue" in text and "Picked Song" in text


def test_button_callback_pick_with_expired_results(bot):
    update = MagicMock()
    query = MagicMock()
    query.data = "pick:5"
    query.answer = AsyncMock()
    query.message.reply_text = AsyncMock()
    update.callback_query = query
    asyncio.run(bot.button_callback(update, make_context()))
    assert "expired" in query.message.reply_text.call_args[0][0]


# --- moderation with mocked Telegram calls ----------------------------------


def test_warn_command_requires_reply_target(bot):
    update = make_update("/warn", chat_id=-100900)
    update.effective_message.reply_to_message = None
    update.effective_chat.get_member = AsyncMock(return_value=MagicMock(status="administrator"))
    asyncio.run(bot.warn(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    assert "Reply to the member" in text


def test_warn_command_counts_warnings_and_persists_them(bot):
    chat_id, target_id = -100901, 123
    update = make_update("/warn", chat_id=chat_id)
    update.effective_chat.get_member = AsyncMock(return_value=MagicMock(status="administrator"))
    target = MagicMock()
    target.id = target_id
    target.mention_html.return_value = "@spammer"
    update.effective_message.reply_to_message.from_user = target
    context = make_context()
    with patch.object(bot, "save_warning") as save_warning:
        asyncio.run(bot.warn(update, context))
    assert "Warning 1/3" in update.effective_message.reply_text.call_args[0][0]
    save_warning.assert_called_once_with(chat_id, target_id, 1)


def test_warn_command_third_warning_mutes_for_ten_minutes(bot):
    chat_id, target_id = -100902, 124
    update = make_update("/warn", chat_id=chat_id)
    update.effective_chat.get_member = AsyncMock(return_value=MagicMock(status="administrator"))
    target = MagicMock()
    target.id = target_id
    target.mention_html.return_value = "@spammer"
    update.effective_message.reply_to_message.from_user = target
    context = make_context()
    with patch.object(bot, "save_warning"), patch.object(bot, "group_state_for") as state_factory:
        state = bot.GroupState(warnings={target_id: 2})
        state_factory.return_value = state
        update.effective_chat.restrict_member = AsyncMock()
        asyncio.run(bot.warn(update, context))
    update.effective_chat.restrict_member.assert_called_once()
    assert "muted for 10 minutes" in update.effective_message.reply_text.call_args[0][0]


def test_reject_plain_text_private_redirects_to_menu(bot):
    update = make_update("hello there")
    update.effective_chat.type = __import__("telegram").constants.ChatType.PRIVATE
    asyncio.run(bot.reject_plain_text(update, make_context()))
    text = update.effective_message.reply_text.call_args[0][0]
    assert "/search" in text


def test_reject_plain_text_ignores_commands(bot):
    update = make_update("/play some song")
    update.effective_chat.type = __import__("telegram").constants.ChatType.PRIVATE
    asyncio.run(bot.reject_plain_text(update, make_context()))
    update.effective_message.reply_text.assert_not_called()
