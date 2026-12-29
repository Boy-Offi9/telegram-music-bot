"""Unit tests for bot.py pure helpers: no network, no Telegram API calls."""
import pytest

from telegram.constants import ChatType


def test_fmt_duration_zero_is_unknown(bot):
    assert bot.fmt_duration(0) == "unknown length"


def test_fmt_duration_formats_minutes_and_seconds(bot):
    assert bot.fmt_duration(65) == "1:05"
    assert bot.fmt_duration(600) == "10:00"
    assert bot.fmt_duration(3599) == "59:59"


def test_fmt_duration_ignores_negative(bot):
    # divmod of a negative just produces a negative minute count; the helper
    # never claims "unknown" for nonzero input.
    assert bot.fmt_duration(-1) != "unknown length"


def test_clean_title_replaces_illegal_characters(bot):
    assert bot.clean_title('a<b>c:"d/e\\f|g?h*i') == "a_b_c__d_e_f_g_h_i"


def test_clean_title_strips_and_truncates(bot):
    long = "x" * 300
    cleaned = bot.clean_title(f"  {long}  ")
    assert len(cleaned) == 120
    assert cleaned == "x" * 120


def test_clean_title_empty_falls_back_to_track(bot):
    assert bot.clean_title("") == "track"
    assert bot.clean_title("   ") == "track"


def test_track_dataclass_defaults(bot):
    track = bot.Track(title="Song", url="https://youtu.be/x")
    assert track.duration == 0
    assert track.requester == ""
    track2 = bot.Track(title="Song", url="https://youtu.be/x")
    assert track == track2  # dataclass equality


def test_parse_duration_units(bot):
    assert bot.parse_duration("45s") == 45
    assert bot.parse_duration("5m") == 300
    assert bot.parse_duration("2h") == 7200
    assert bot.parse_duration("1d") == 86400


def test_parse_duration_clamps_to_30_seconds_minimum(bot):
    assert bot.parse_duration("1s") == 30
    assert bot.parse_duration("0") == 30


def test_parse_duration_clamps_to_30_days_maximum(bot):
    assert bot.parse_duration("365d") == 30 * 86400


def test_parse_duration_bare_number_means_minutes(bot):
    assert bot.parse_duration("10") == 600


def test_parse_duration_garbage_returns_default(bot):
    assert bot.parse_duration("soon", 900) == 900
    assert bot.parse_duration("5x", 600) == 600


def test_level_for_xp_formula(bot):
    assert bot.level_for_xp(0) == 1
    assert bot.level_for_xp(24) == 1  # sqrt(24)//5 = 0
    assert bot.level_for_xp(25) == 2  # sqrt(25)//5 = 1
    assert bot.level_for_xp(100) == 3  # sqrt(100)//5 = 2


def test_level_for_xp_rejects_negative_xp(bot):
    # Negative XP is a programming error: sqrt of a negative raises TypeError.
    import pytest
    with pytest.raises(TypeError):
        bot.level_for_xp(-50)


def test_stylize_text_bold(bot):
    # Bold alphabet maps plain ASCII letters to Unicode bold equivalents.
    result = bot.stylize_text("bold", "abc")
    assert result != "abc"
    assert len(result) == 3


def test_stylize_text_unknown_style_raises(bot):
    with pytest.raises(KeyError):
        bot.stylize_text("sparkle", "hi")


def test_menu_keyboard_layout(bot):
    keyboard = bot.menu_keyboard()
    assert len(keyboard.inline_keyboard) == 5
    buttons = [b for row in keyboard.inline_keyboard for b in row]
    assert len(buttons) == 10
    callbacks = [b.callback_data for b in buttons]
    assert callbacks[0] == "category:music"
    assert callbacks[-1] == "help"
    assert all(b.callback_data for b in buttons)


def test_is_group_detects_group_and_supergroup(bot):
    assert bot.is_group(type("U", (), {"effective_chat": type("C", (), {"type": ChatType.SUPERGROUP})()})())
    assert bot.is_group(type("U", (), {"effective_chat": type("C", (), {"type": ChatType.GROUP})()})())
    assert not bot.is_group(type("U", (), {"effective_chat": type("C", (), {"type": ChatType.PRIVATE})()})())


def test_is_group_without_chat_is_false(bot):
    assert not bot.is_group(type("U", (), {"effective_chat": None})())


class FakeUser:
    def __init__(self, user_id, full_name="Tester"):
        self.id = user_id
        self.full_name = full_name


class FakeMessage:
    def __init__(self, text=None, reply_to=None):
        self.text = text
        self.reply_to_message = reply_to


class FakeUpdate:
    def __init__(self, chat_type=None, text=None, reply_to=None, user=None):
        self.effective_chat = type("C", (), {"type": chat_type})() if chat_type else None
        self.effective_message = FakeMessage(text, reply_to)
        self.effective_user = user or FakeUser(1)


def test_replied_user_returns_none_without_reply(bot):
    assert bot.replied_user(FakeUpdate(text="/warn")) is None


def test_replied_user_returns_reply_sender(bot):
    target = FakeUser(42, "Spammer")
    update = FakeUpdate(text="/warn", reply_to=type("M", (), {"from_user": target})())
    assert bot.replied_user(update) is target


def test_replied_member_mirrors_replied_user(bot):
    target = FakeUser(7)
    update = FakeUpdate(text="/roast", reply_to=type("M", (), {"from_user": target})())
    assert bot.replied_member(update) is target


def test_telegram_link_regex_matches_tme_links(bot):
    assert bot.TELEGRAM_LINK_RE.search("join https://t.me/mygroup now")
    assert bot.TELEGRAM_LINK_RE.search("t.me/+InviteHash")
    assert not bot.TELEGRAM_LINK_RE.search("no links here")
    # The regex has no boundary guards: an embedded t.me path matches too.
    assert bot.TELEGRAM_LINK_RE.search("see example.com/t.me/fake")


def test_cooldown_exempt_commands_are_a_set_with_expected_members(bot):
    assert isinstance(bot.COOLDOWN_EXEMPT_COMMANDS, set)
    for name in ("start", "search", "play", "quote", "trivia", "timer"):
        assert name in bot.COOLDOWN_EXEMPT_COMMANDS
    # Non-exempt commands actually pay the cooldown.
    for name in ("warn", "mute", "pay", "work"):
        assert name not in bot.COOLDOWN_EXEMPT_COMMANDS


def test_shop_items_catalog(bot):
    assert bot.SHOP_ITEMS == {"vip": 500, "lucky": 250, "sticker": 100}


def test_state_for_returns_persistent_chatstate(bot):
    state = bot.state_for(-990001)
    assert isinstance(state, bot.ChatState)
    assert state.queue == []
    assert state.current is None
    assert state.skip_requested is False
    assert bot.state_for(-990001) is state  # cached per chat


def test_group_state_for_defaults(bot):
    state = bot.group_state_for(-990002)
    assert state.antispam is False
    assert state.welcome is False
    assert state.warnings == {}
    assert state.recent_messages == {}
    assert bot.group_state_for(-990002) is state
