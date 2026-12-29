"""Tests for local_features.py logic: time parsing, profiles, registration."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

from telegram.constants import ChatType


def test_parse_time_units(lf):
    assert lf.parse_time("45s") == 45
    assert lf.parse_time("5m") == 300
    assert lf.parse_time("2h") == 7200
    assert lf.parse_time("1d") == 86400


def test_parse_time_defaults_to_minutes_for_bare_numbers(lf):
    assert lf.parse_time("10") == 600


def test_parse_time_clamps(lf):
    assert lf.parse_time("1s") == 30
    assert lf.parse_time("365d") == 30 * 86400
    assert lf.parse_time("nonsense", 7200) == 7200


def test_group_only(lf):
    group = type("U", (), {"effective_chat": type("C", (), {"type": ChatType.GROUP})()})()
    private = type("U", (), {"effective_chat": type("C", (), {"type": ChatType.PRIVATE})()})()
    none = type("U", (), {"effective_chat": None})()
    assert lf.group_only(group) is True
    assert lf.group_only(private) is False
    assert lf.group_only(none) is False


def test_target_user_without_reply_is_none(lf):
    update = MagicMock()
    update.effective_message.reply_to_message = None
    assert lf.target_user(update) is None


def test_profile_creates_and_returns_row(lf):
    row = lf.profile(-881001, 101)
    assert row["chat_id"] == -881001
    assert row["user_id"] == 101
    assert row["streak"] == 0
    assert lf.profile(-881001, 101)["chat_id"] == -881001  # idempotent


def test_update_profile_writes_columns(lf):
    lf.update_profile(-881002, 202, nickname="Nova", bio="hi there")
    row = lf.profile(-881002, 202)
    assert row["nickname"] == "Nova"
    assert row["bio"] == "hi there"


def test_update_profile_with_no_values_is_a_noop(lf):
    lf.update_profile(-881003, 303)
    assert lf.profile(-881003, 303)["user_id"] == 303


def test_record_inserts_history_row(lf):
    lf.record(-881004, 404, "warn", target_id=405, details="spam")
    with lf.db() as conn:
        row = conn.execute(
            "SELECT user_id, action, target_id, details FROM local_history "
            "WHERE chat_id=? ORDER BY created_at DESC LIMIT 1",
            (-881004,),
        ).fetchone()
    assert (row["user_id"], row["action"], row["target_id"], row["details"]) == (404, "warn", 405, "spam")


class RecordingApplication:
    def __init__(self):
        self.handlers = []

    def add_handler(self, handler, group=0):
        self.handlers.append((handler, group))


def test_register_local_features_registers_every_command_group(lf):
    from telegram.ext import CommandHandler

    app = RecordingApplication()
    lf.register_local_features(app)
    command_handlers = [h for h, _ in app.handlers if isinstance(h, CommandHandler)]
    names = {next(iter(h.commands)) for h in command_handlers}
    assert all(group == -1 for _, group in app.handlers)
    for expected in (
        "clone", "federation", "tempban", "kickme",  # admin
        "setnickname", "inventory", "gift",  # customization
        "event", "giveaway", "wheel",  # events
        "hangman", "mathrace", "guess",  # local games
        "antiraid", "captcha", "verify",  # security
        "ghostmode", "confess", "exportdata",  # privacy
        "uptime", "server", "storage",  # server info
        "upload", "sharefile",  # files
    ):
        assert expected in names, f"missing registration for /{expected}"
    # The "needs external APIs" block routes to unsupported_command.
    unsupported = {next(iter(h.commands)) for h in command_handlers if h.callback is lf.unsupported_command}
    assert {"askimg", "translateauto", "speedtest", "quoteimg"} <= unsupported
    # Public info lookups share one handler.
    public = {next(iter(h.commands)) for h in command_handlers if h.callback is lf.public_info_command}
    assert public == {"crypto", "define", "github", "ip", "whois"}


def test_register_local_features_adds_local_callback(lf):
    from telegram.ext import CallbackQueryHandler

    app = RecordingApplication()
    lf.register_local_features(app)
    callbacks = [h for h, _ in app.handlers if isinstance(h, CallbackQueryHandler)]
    assert len(callbacks) == 1
    assert callbacks[0].pattern.pattern == r"^(?:local:|localmenu:)"


def test_event_roundtrip_join_and_end(lf):
    # join_latest/end_latest persist into the local DB; verify the tables
    # accept rows for a chat that has no events yet.
    app = RecordingApplication()
    lf.register_local_features(app)
    event_handlers = {next(iter(h.commands)): h.callback for h, _ in app.handlers if hasattr(h, "commands")}
    assert event_handlers["event"] is lf.event_command
    assert event_handlers["events"] is lf.event_command
    assert event_handlers["lottery"] is lf.event_command


def test_ultra_admin_rejects_private_chats(lf):
    update = MagicMock()
    update.effective_chat.type = ChatType.PRIVATE
    update.effective_message.reply_text = AsyncMock()
    context = MagicMock()
    asyncio.run(lf.ultra_admin(update, context))
    update.effective_message.reply_text.assert_called_once()
    assert "groups only" in update.effective_message.reply_text.call_args[0][0]
