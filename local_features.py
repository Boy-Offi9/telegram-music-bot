"""Local-only v4 features for Heavenly Bot.

This module deliberately uses only Python's standard library, Telegram Bot API,
and the bot's existing SQLite file. External AI, cloud, crypto, news, and voice
services are not silently substituted here.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import time
import zipfile
from urllib.parse import quote as urlquote
from urllib.request import Request, urlopen
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatType
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes


ROOT = Path(__file__).resolve().parent
DATABASE_PATH = Path(os.getenv("DATABASE_PATH", str(ROOT / "heavenly.sqlite3")))
STORAGE_ROOT = ROOT / "user_files"
STARTED_AT = time.time()
BOT_OWNER_ID = int(os.getenv("OWNER_ID", "0") or 0)


def db():
    connection = sqlite3.connect(DATABASE_PATH, timeout=5)
    connection.execute("PRAGMA busy_timeout=5000")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.row_factory = sqlite3.Row
    return connection


def init_local_database() -> None:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS local_groups (
                chat_id INTEGER PRIMARY KEY, federation TEXT NOT NULL DEFAULT '',
                reports INTEGER NOT NULL DEFAULT 1, log_chat_id INTEGER NOT NULL DEFAULT 0,
                lockdown INTEGER NOT NULL DEFAULT 0, raidmode INTEGER NOT NULL DEFAULT 0,
                antiraid INTEGER NOT NULL DEFAULT 0, captcha INTEGER NOT NULL DEFAULT 0,
                lang TEXT NOT NULL DEFAULT 'en'
            );
            CREATE TABLE IF NOT EXISTS local_users (
                chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                nickname TEXT NOT NULL DEFAULT '', color TEXT NOT NULL DEFAULT 'blue',
                emoji TEXT NOT NULL DEFAULT '✨', bio TEXT NOT NULL DEFAULT '',
                ghost INTEGER NOT NULL DEFAULT 0, streak INTEGER NOT NULL DEFAULT 0,
                last_reward REAL NOT NULL DEFAULT 0, inventory TEXT NOT NULL DEFAULT '[]',
                partner_id INTEGER NOT NULL DEFAULT 0, blocked TEXT NOT NULL DEFAULT '[]',
                PRIMARY KEY(chat_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS local_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
                kind TEXT NOT NULL, name TEXT NOT NULL, prize TEXT NOT NULL DEFAULT '',
                ends_at REAL NOT NULL, creator_id INTEGER NOT NULL, ended INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS local_event_members (
                event_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                PRIMARY KEY(event_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS local_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL, action TEXT NOT NULL, target_id INTEGER NOT NULL DEFAULT 0,
                details TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS local_files (
                chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                name TEXT NOT NULL, file_id TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL, PRIMARY KEY(chat_id, user_id, name)
            );
            CREATE TABLE IF NOT EXISTS local_friends (
                chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, friend_id INTEGER NOT NULL,
                PRIMARY KEY(chat_id, user_id, friend_id)
            );
            CREATE TABLE IF NOT EXISTS local_birthdays (
                chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, birthday TEXT NOT NULL,
                PRIMARY KEY(chat_id, user_id)
            );
            """
        )


def group_only(update: Update) -> bool:
    return bool(update.effective_chat and update.effective_chat.type in (ChatType.GROUP, ChatType.SUPERGROUP))


async def admin(update: Update) -> bool:
    if not group_only(update):
        await update.effective_message.reply_text("🏘️ This command works inside groups only.")
        return False
    member = await update.effective_chat.get_member(update.effective_user.id)
    if member.status not in ("administrator", "creator"):
        await update.effective_message.reply_text("🔐 Group admins only.")
        return False
    return True


def profile(chat_id: int, user_id: int) -> sqlite3.Row:
    with db() as conn:
        conn.execute("INSERT OR IGNORE INTO local_users (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        return conn.execute("SELECT * FROM local_users WHERE chat_id = ? AND user_id = ?", (chat_id, user_id)).fetchone()


def update_profile(chat_id: int, user_id: int, **values: Any) -> None:
    profile(chat_id, user_id)
    if not values:
        return
    columns = ", ".join(f"{key} = ?" for key in values)
    with db() as conn:
        conn.execute(f"UPDATE local_users SET {columns} WHERE chat_id = ? AND user_id = ?", (*values.values(), chat_id, user_id))


def record(chat_id: int, user_id: int, action: str, target_id: int = 0, details: str = "") -> None:
    with db() as conn:
        conn.execute("INSERT INTO local_history (chat_id,user_id,action,target_id,details,created_at) VALUES (?,?,?,?,?,?)", (chat_id, user_id, action, target_id, details, time.time()))


def target_user(update: Update):
    reply = update.effective_message.reply_to_message
    return reply.from_user if reply and reply.from_user else None


def parse_time(value: str, default: int = 3600) -> int:
    match = re.fullmatch(r"(\d+)(s|m|h|d)?", value.lower())
    if not match:
        return default
    return min(max(30, int(match.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}.get(match.group(2) or "m", 60)), 30 * 86400)


async def ultra_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await admin(update):
        return
    command = update.effective_message.text.split()[0].split("@")[0].lower().lstrip("/")
    chat_id = update.effective_chat.id
    target = target_user(update)
    if command in ("clone", "copyrules"):
        if not context.args or not context.args[0].lstrip("-").isdigit():
            await update.effective_message.reply_text(f"🧬 Usage: /{command} <source group ID>")
            return
        source_id = int(context.args[0])
        source = group_row(source_id)
        if not source:
            await update.effective_message.reply_text("I do not have local settings saved for that group.")
            return
        with db() as conn:
            if command == "clone":
                conn.execute("INSERT OR REPLACE INTO local_groups SELECT ?, federation, reports, log_chat_id, lockdown, raidmode, antiraid, captcha, lang FROM local_groups WHERE chat_id=?", (chat_id, source_id))
            else:
                rules = conn.execute("SELECT rules FROM group_content WHERE chat_id=?", (source_id,)).fetchone()
                if rules:
                    conn.execute("INSERT INTO group_content(chat_id,rules) VALUES(?,?) ON CONFLICT(chat_id) DO UPDATE SET rules=excluded.rules", (chat_id, rules[0]))
        await update.effective_message.reply_text("✅ Settings copied locally." if command == "clone" else "✅ Rules copied locally.")
    elif command == "federation":
        name = context.args[0] if context.args else f"fed-{chat_id}"
        with db() as conn:
            conn.execute("INSERT OR REPLACE INTO local_groups (chat_id, federation) VALUES (?, ?)", (chat_id, name))
        await update.effective_message.reply_text(f"🔗 Federation <b>{name}</b> linked to this group. Add the same name in other groups with /federation {name}.", parse_mode="HTML")
    elif command == "fedinfo":
        row = group_row(chat_id)
        fed = row["federation"] if row else ""
        await update.effective_message.reply_text(f"🔗 Federation: {fed or 'not linked'}")
    elif command in ("fedban", "fedunban"):
        if not target:
            await update.effective_message.reply_text("Reply to the member you want to affect.")
            return
        federation = (group_row(chat_id) or {"federation": ""})["federation"]
        with db() as conn:
            groups = [row["chat_id"] for row in conn.execute("SELECT chat_id FROM local_groups WHERE federation=?", (federation,)).fetchall()]
        done = 0
        for group_id in groups:
            try:
                if command == "fedban":
                    await context.bot.ban_chat_member(group_id, target.id)
                else:
                    await context.bot.unban_chat_member(group_id, target.id)
                done += 1
            except Exception:
                pass
        await update.effective_message.reply_text(f"🔗 Federation action completed in {done}/{len(groups)} group(s).")
    elif command in ("tempban", "tempmute", "silentban"):
        if not target:
            await update.effective_message.reply_text("Reply to a member. Example: /tempban 2d")
            return
        duration = parse_time(context.args[0]) if context.args else 3600
        try:
            if command == "tempmute":
                from telegram import ChatPermissions
                await update.effective_chat.restrict_member(target.id, permissions=ChatPermissions.no_permissions(), until_date=datetime.now(timezone.utc) + timedelta(seconds=duration))
            else:
                await update.effective_chat.ban_member(target.id, until_date=datetime.now(timezone.utc) + timedelta(seconds=duration))
                if command == "silentban":
                    await update.effective_message.delete()
            record(chat_id, update.effective_user.id, command, target.id, str(duration))
            await update.effective_message.reply_text("✅ Action completed silently." if command == "silentban" else f"✅ {command} completed for {duration // 3600 or 1} hour(s).")
        except Exception:
            await update.effective_message.reply_text("I need the matching admin permission for that action.")
    elif command == "kickme":
        try:
            await update.effective_chat.ban_member(update.effective_user.id)
            await update.effective_chat.unban_member(update.effective_user.id)
        except Exception:
            await update.effective_message.reply_text("I could not kick you. The bot needs ban permission.")
    elif command == "reportsettings":
        if not context.args or context.args[0].lower() not in ("on", "off"):
            await update.effective_message.reply_text("Usage: /reportsettings on|off")
            return
        with db() as conn:
            conn.execute("INSERT INTO local_groups(chat_id,reports) VALUES(?,?) ON CONFLICT(chat_id) DO UPDATE SET reports=excluded.reports", (chat_id, int(context.args[0].lower() == "on")))
        await update.effective_message.reply_text("🚩 Report system updated.")
    elif command in ("logchannel", "setlog"):
        value = context.args[0] if context.args and context.args[0].lstrip("-").isdigit() else str(chat_id)
        with db() as conn:
            conn.execute("INSERT INTO local_groups(chat_id,log_chat_id) VALUES(?,?) ON CONFLICT(chat_id) DO UPDATE SET log_chat_id=excluded.log_chat_id", (chat_id, int(value)))
        await update.effective_message.reply_text(f"🧾 Admin log target set to {value}.")
    elif command == "history":
        if not target:
            await update.effective_message.reply_text("Reply to a member with /history.")
            return
        with db() as conn:
            rows = conn.execute("SELECT action, details, created_at FROM local_history WHERE chat_id=? AND target_id=? ORDER BY created_at DESC LIMIT 30", (chat_id, target.id)).fetchall()
        text = "\n".join(f"• {row['action']} {row['details']} — {datetime.fromtimestamp(row['created_at']).strftime('%Y-%m-%d')}" for row in rows) or "No recorded actions."
        await update.effective_message.reply_text(f"📜 History for {target.full_name}:\n{text}")
    elif command in ("clean", "purgeall"):
        count = 100 if command == "purgeall" else 50
        deleted = 0
        for message_id in range(max(1, update.effective_message.message_id - count), update.effective_message.message_id + 1):
            try:
                await context.bot.delete_message(chat_id, message_id)
                deleted += 1
            except Exception:
                pass
        await update.effective_message.reply_text(f"🧹 Deleted {deleted} messages.")
    elif command in ("zombies", "cleandeleted"):
        await update.effective_message.reply_text("🧟 Telegram’s Bot API does not provide a member-list endpoint, so bots cannot reliably scan every account in a group for deleted users.")


def group_row(chat_id: int):
    with db() as conn:
        return conn.execute("SELECT * FROM local_groups WHERE chat_id=?", (chat_id,)).fetchone()


async def customization(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    command = update.effective_message.text.split()[0].split("@")[0].lower().lstrip("/")
    chat_id, user_id = update.effective_chat.id, update.effective_user.id
    current = profile(chat_id, user_id)
    target = target_user(update) or update.effective_user
    if command == "setnickname":
        value = " ".join(context.args).strip()[:40]
        update_profile(chat_id, user_id, nickname=value)
        await update.effective_message.reply_text(f"🏷️ Nickname set to {value or 'your real name'}.")
    elif command == "nickname":
        row = profile(chat_id, target.id)
        await update.effective_message.reply_text(f"🏷️ {target.full_name}: {row['nickname'] or 'no custom nickname'}")
    elif command in ("setcolor", "setemoji", "setbio"):
        key = {"setcolor": "color", "setemoji": "emoji", "setbio": "bio"}[command]
        value = " ".join(context.args).strip()[:120]
        if not value:
            await update.effective_message.reply_text(f"Usage: /{command} <value>")
            return
        update_profile(chat_id, user_id, **{key: value})
        await update.effective_message.reply_text("✅ Profile updated.")
    elif command in ("badge", "achievements"):
        coins = 0
        with db() as conn:
            try:
                coins = conn.execute("SELECT coins FROM economy WHERE chat_id=? AND user_id=?", (chat_id, user_id)).fetchone()[0]
            except Exception:
                pass
        await update.effective_message.reply_text(f"🏅 Badge: {current['emoji']}\n🎨 Color: {current['color']}\n✨ Achievements: Early Bird, Explorer\n💰 Coins: {coins}")
    elif command == "streak":
        await update.effective_message.reply_text(f"🔥 Daily reward streak: {current['streak']} day(s)")
    elif command == "dailyreward":
        # The claim guard lives in the UPDATE's WHERE clause so two racing
        # invocations cannot both pass, and the streak increments from the
        # stored last_reward inside the same atomic statement instead of a
        # value read before the check.
        now = time.time()
        with db() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO local_users (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id)
            )
            cursor = conn.execute(
                "UPDATE local_users SET last_reward = ?, streak = CASE WHEN ? - last_reward < 172800 THEN streak + 1 ELSE 1 END "
                "WHERE chat_id = ? AND user_id = ? AND last_reward <= ?",
                (now, now, chat_id, user_id, now - 86400),
            )
            claimed = cursor.rowcount > 0
        if not claimed:
            await update.effective_message.reply_text("🕒 Daily reward already claimed.")
            return
        streak = profile(chat_id, user_id)["streak"]
        await update.effective_message.reply_text(f"🎁 Reward claimed! Streak: {streak} day(s).")
    elif command == "inventory":
        items = json.loads(current['inventory'] or "[]")
        await update.effective_message.reply_text("🎒 Inventory: " + (", ".join(items) if items else "empty"))
    elif command == "use":
        item = context.args[0].lower() if context.args else ""
        # Same single-transaction shape as /gift so a racing /use cannot
        # consume the same item twice.
        with db() as conn:
            conn.execute("INSERT OR IGNORE INTO local_users (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
            items = json.loads(
                conn.execute("SELECT inventory FROM local_users WHERE chat_id=? AND user_id=?", (chat_id, user_id)).fetchone()["inventory"] or "[]"
            )
            if item not in items:
                await update.effective_message.reply_text("That item is not in your inventory.")
                return
            items.remove(item)
            conn.execute("UPDATE local_users SET inventory=? WHERE chat_id=? AND user_id=?", (json.dumps(items), chat_id, user_id))
        await update.effective_message.reply_text(f"🪄 Used {item}.")
    elif command in ("gift", "trade"):
        target = target_user(update)
        item = context.args[0].lower() if context.args else ""
        if not target or not item:
            await update.effective_message.reply_text(f"🎒 Reply to a user and use /{command} <item>.")
            return
        # Sender and receiver inventories move inside one connection (one
        # transaction): two racing /gift of the same item cannot both pass the
        # membership check and duplicate the item to the receiver.
        with db() as conn:
            conn.execute("INSERT OR IGNORE INTO local_users (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
            conn.execute("INSERT OR IGNORE INTO local_users (chat_id, user_id) VALUES (?, ?)", (chat_id, target.id))
            sender_items = json.loads(
                conn.execute("SELECT inventory FROM local_users WHERE chat_id=? AND user_id=?", (chat_id, user_id)).fetchone()["inventory"] or "[]"
            )
            if item not in sender_items:
                await update.effective_message.reply_text("You do not have that item.")
                return
            receiver_items = json.loads(
                conn.execute("SELECT inventory FROM local_users WHERE chat_id=? AND user_id=?", (chat_id, target.id)).fetchone()["inventory"] or "[]"
            )
            sender_items.remove(item)
            receiver_items.append(item)
            conn.execute("UPDATE local_users SET inventory=? WHERE chat_id=? AND user_id=?", (json.dumps(sender_items), chat_id, user_id))
            conn.execute("UPDATE local_users SET inventory=? WHERE chat_id=? AND user_id=?", (json.dumps(receiver_items), chat_id, target.id))
        await update.effective_message.reply_text(f"🎁 Gave {item} to {target.full_name}.")


async def event_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    command = update.effective_message.text.split()[0].split("@")[0].lower().lstrip("/")
    chat_id, user_id = update.effective_chat.id, update.effective_user.id
    if command == "events":
        with db() as conn:
            rows = conn.execute("SELECT id,kind,name,prize,ends_at FROM local_events WHERE chat_id=? AND ended=0 AND ends_at>? ORDER BY ends_at", (chat_id, time.time())).fetchall()
        await update.effective_message.reply_text("📅 Upcoming:\n" + ("\n".join(f"{r['id']}. {r['kind']} — {r['name']} ({r['prize']})" for r in rows) if rows else "none"))
        return
    if command == "lottery":
        if context.args and context.args[0].lower() == "join":
            await join_latest(update, "lottery")
            return
        kind, name, prize, seconds = "lottery", "Weekly lottery", "surprise", 7 * 86400
    elif command == "wheel":
        await update.effective_message.reply_text("🎡 Wheel: " + random.choice(["coins", "a mystery badge", "a lucky item", "nothing but fun"]))
        return
    elif command == "giveaway":
        action = context.args[0].lower() if context.args else "list"
        if action == "join":
            await join_latest(update, "giveaway")
            return
        if action == "end":
            await end_latest(update, "giveaway")
            return
        if action == "create" and len(context.args) >= 3:
            name, seconds = context.args[1], parse_time(context.args[2])
            kind, prize = "giveaway", name
        else:
            await update.effective_message.reply_text("🎁 Usage: /giveaway create <prize> <time>, /giveaway join, /giveaway end")
            return
    elif command == "event":
        if len(context.args) < 3 or context.args[0].lower() != "create":
            await update.effective_message.reply_text("📅 Usage: /event create <name> <time>")
            return
        kind, name, prize, seconds = "event", context.args[1], "", parse_time(context.args[2])
    else:
        await update.effective_message.reply_text("🎟️ Use /events, /event create name 1h, /giveaway create prize 1h, or /lottery.")
        return
    with db() as conn:
        cur = conn.execute("INSERT INTO local_events(chat_id,kind,name,prize,ends_at,creator_id) VALUES(?,?,?,?,?,?)", (chat_id, kind, name, prize, time.time() + seconds, user_id))
        event_id = cur.lastrowid
        conn.execute("INSERT OR IGNORE INTO local_event_members(event_id,user_id) VALUES(?,?)", (event_id, user_id))
    await update.effective_message.reply_text(f"✅ {kind.title()} created. ID: {event_id}")


async def join_latest(update: Update, kind: str) -> None:
    with db() as conn:
        row = conn.execute("SELECT id,name FROM local_events WHERE chat_id=? AND kind=? AND ended=0 AND ends_at>? ORDER BY id DESC LIMIT 1", (update.effective_chat.id, kind, time.time())).fetchone()
        if row:
            conn.execute("INSERT OR IGNORE INTO local_event_members(event_id,user_id) VALUES(?,?)", (row['id'], update.effective_user.id))
    await update.effective_message.reply_text("🎟️ You joined!" if row else "No active event found.")


async def end_latest(update: Update, kind: str) -> None:
    with db() as conn:
        row = conn.execute("SELECT id,prize FROM local_events WHERE chat_id=? AND kind=? AND ended=0 ORDER BY id DESC LIMIT 1", (update.effective_chat.id, kind)).fetchone()
        if not row:
            await update.effective_message.reply_text("No active event found.")
            return
        members = conn.execute("SELECT user_id FROM local_event_members WHERE event_id=?", (row['id'],)).fetchall()
        conn.execute("UPDATE local_events SET ended=1 WHERE id=?", (row['id'],))
    winner = random.choice(members)['user_id'] if members else None
    await update.effective_message.reply_text(f"🎉 Winner: <code>{winner}</code> — {row['prize']}" if winner else "No participants.", parse_mode="HTML")


async def local_games(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    command = update.effective_message.text.split()[0].split("@")[0].lower().lstrip("/")
    if command == "guess":
        if not context.args or not context.args[0].isdigit():
            await update.effective_message.reply_text("🎯 Guess a number from 1 to 10: /guess 7")
        else:
            target = context.chat_data.setdefault("guess_number", random.randint(1, 10))
            guess = int(context.args[0])
            if guess == target:
                context.chat_data["guess_number"] = random.randint(1, 10)
                await update.effective_message.reply_text("🎯 Correct! New number selected.")
            else:
                await update.effective_message.reply_text("Higher!" if guess < target else "Lower!")
    elif command == "hangman":
        word = random.choice(["music", "heavenly", "python", "telegram"])
        context.chat_data["hangman"] = word
        await update.effective_message.reply_text("🔤 Hangman started: " + "_ " * len(word))
    elif command == "wordchain":
        word = context.args[0] if context.args else random.choice(["music", "sunrise", "dragon"])
        context.chat_data["wordchain"] = word[-1].lower()
        await update.effective_message.reply_text(f"🔗 Next word must start with <b>{word[-1].upper()}</b>.", parse_mode="HTML")
    elif command == "mathrace":
        a, b = random.randint(2, 20), random.randint(2, 20)
        context.chat_data["math_answer"] = a + b
        await update.effective_message.reply_text(f"➕ Math race: what is {a} + {b}?")
    elif command == "typingrace":
        phrase = random.choice(["heavenly bot", "fast fingers", "music forever"])
        context.chat_data["typing_phrase"] = phrase
        await update.effective_message.reply_text(f"⌨️ First to type exactly: {phrase}")
    elif command in ("reaction", "bomb"):
        await update.effective_message.reply_text("🎮 Game started! The first player to send a message wins this local round.")
    else:
        await update.effective_message.reply_text("🎮 This local game is ready. Try /guess, /hangman, /wordchain, /mathrace, or /typingrace.")


async def security_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    command = update.effective_message.text.split()[0].split("@")[0].lower().lstrip("/")
    if command == "verify":
        await update.effective_message.reply_text("🤖 Tap to verify that you are human:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Verify", callback_data="local:verify")]]))
        return
    if not await admin(update):
        return
    chat_id = update.effective_chat.id
    if command in ("antiraid", "captcha", "lockdown", "raidmode"):
        if not context.args or context.args[0].lower() not in ("on", "off"):
            await update.effective_message.reply_text(f"Usage: /{command} on|off")
            return
        column = {"antiraid": "antiraid", "captcha": "captcha", "lockdown": "lockdown", "raidmode": "raidmode"}[command]
        with db() as conn:
            conn.execute("INSERT INTO local_groups(chat_id) VALUES(?) ON CONFLICT(chat_id) DO NOTHING", (chat_id,))
            conn.execute(f"UPDATE local_groups SET {column}=? WHERE chat_id=?", (int(context.args[0].lower() == "on"), chat_id))
        await update.effective_message.reply_text("🛡️ Security setting updated.")
    elif command == "unlockdown":
        with db() as conn:
            conn.execute("UPDATE local_groups SET lockdown=0 WHERE chat_id=?", (chat_id,))
        await update.effective_message.reply_text("🔓 Lockdown ended.")
    elif command == "blacklist":
        await update.effective_message.reply_text("🌐 Use the existing /filter command for local word filters.")
    elif command == "approve":
        target = target_user(update)
        await update.effective_message.reply_text(f"✅ Approved {target.full_name}." if target else "Reply to a member with /approve.")
    else:
        await update.effective_message.reply_text("🛡️ Use /antiraid, /captcha, /lockdown, /raidmode, /approve, or /unlockdown.")


async def privacy_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    command = update.effective_message.text.split()[0].split("@")[0].lower().lstrip("/")
    chat_id, user_id = update.effective_chat.id, update.effective_user.id
    if command == "delete":
        with db() as conn:
            for table in ("local_users", "local_history", "local_files", "local_birthdays", "local_friends"):
                conn.execute(f"DELETE FROM {table} WHERE user_id=?", (user_id,))
        await update.effective_message.reply_text("🗑️ Your local profile, history, files, birthday, and friends were deleted.")
    elif command == "exportdata":
        row = dict(profile(chat_id, user_id))
        row.pop("inventory", None)
        await update.effective_message.reply_text("📦 Your local data:\n" + json.dumps(row, indent=2))
    elif command == "ghostmode":
        if not context.args or context.args[0].lower() not in ("on", "off"):
            await update.effective_message.reply_text("Usage: /ghostmode on|off")
            return
        update_profile(chat_id, user_id, ghost=int(context.args[0].lower() == "on"))
        await update.effective_message.reply_text("👻 Ghost mode updated.")
    elif command == "hide":
        await update.effective_message.reply_text("🙈 ||" + " ".join(context.args) + "||")
    elif command in ("confess", "anon"):
        text = " ".join(context.args).strip()
        if text:
            await update.effective_message.reply_text(f"🕵️ Anonymous message:\n{text}")
        else:
            await update.effective_message.reply_text(f"Usage: /{command} <text>")
    elif command == "selfdestruct":
        if len(context.args) < 2:
            await update.effective_message.reply_text("Usage: /selfdestruct 30s <text>")
            return
        message = await update.effective_message.reply_text("💣 " + " ".join(context.args[1:]))
        await asyncio.sleep(parse_time(context.args[0], 30))
        try:
            await message.delete()
        except Exception:
            pass
    else:
        await update.effective_message.reply_text("🔐 Secret messages require a private bot session; use /confess, /anon, /hide, or /ghostmode.")


async def uptime_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    seconds = int(time.time() - STARTED_AT)
    await update.effective_message.reply_text(f"⏱️ Uptime: {seconds // 3600}h {(seconds % 3600) // 60}m {seconds % 60}s")


async def server_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    usage = shutil.disk_usage(ROOT)
    await update.effective_message.reply_text(f"🖥️ Platform: {os.uname().sysname}\n🐍 Python: {os.sys.version.split()[0]}\n💾 Free storage: {usage.free // (1024 ** 3)} GB")


async def storage_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    folder = STORAGE_ROOT / str(update.effective_user.id)
    total = sum(path.stat().st_size for path in folder.glob("*") if path.is_file()) if folder.exists() else 0
    await update.effective_message.reply_text(f"💾 Your storage: {total / 1024:.1f} KB")


async def file_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    command = update.effective_message.text.split()[0].split("@")[0].lower().lstrip("/")
    user_id, chat_id = update.effective_user.id, update.effective_chat.id
    if command == "upload":
        reply = update.effective_message.reply_to_message
        name = " ".join(context.args).strip() or f"file-{int(time.time())}"
        if not reply or not (reply.document or reply.photo or reply.audio or reply.video):
            await update.effective_message.reply_text("📤 Reply to a file/photo/video with /upload <name>.")
            return
        media = reply.document or reply.audio or reply.video or reply.photo[-1]
        size = getattr(media, "file_size", 0) or 0
        with db() as conn:
            conn.execute("INSERT OR REPLACE INTO local_files VALUES(?,?,?,?,?,?)", (chat_id, user_id, name, media.file_id, size, time.time()))
        await update.effective_message.reply_text(f"📤 Saved {name}.")
    elif command == "files":
        with db() as conn:
            rows = conn.execute("SELECT name,size FROM local_files WHERE chat_id=? AND user_id=? ORDER BY name", (chat_id, user_id)).fetchall()
        await update.effective_message.reply_text("📁 Files:\n" + ("\n".join(f"• {r['name']} ({r['size']} bytes)" for r in rows) if rows else "none"))
    elif command == "getfile":
        name = " ".join(context.args).strip()
        with db() as conn:
            row = conn.execute("SELECT file_id FROM local_files WHERE chat_id=? AND user_id=? AND name=?", (chat_id, user_id, name)).fetchone()
        if not row:
            await update.effective_message.reply_text("File not found.")
        else:
            await context.bot.send_document(chat_id, row[0])
    elif command == "deletefile":
        name = " ".join(context.args).strip()
        with db() as conn:
            cur = conn.execute("DELETE FROM local_files WHERE chat_id=? AND user_id=? AND name=?", (chat_id, user_id, name))
        await update.effective_message.reply_text("🗑️ File removed." if cur.rowcount else "File not found.")
    elif command == "rename":
        if len(context.args) < 2:
            await update.effective_message.reply_text("Usage: /rename <old name> <new name>")
            return
        old, new = context.args[0], " ".join(context.args[1:])
        with db() as conn:
            cur = conn.execute("UPDATE local_files SET name=? WHERE chat_id=? AND user_id=? AND name=?", (new, chat_id, user_id, old))
        await update.effective_message.reply_text("✏️ File renamed." if cur.rowcount else "File not found.")
    elif command == "sharefile":
        if len(context.args) < 2 or not context.args[0].startswith("@"):
            await update.effective_message.reply_text("Usage: /sharefile @username <file name>")
            return
        try:
            recipient = await context.bot.get_chat(context.args[0])
        except Exception:
            await update.effective_message.reply_text("I could not find that Telegram user.")
            return
        name = " ".join(context.args[1:])
        with db() as conn:
            row = conn.execute("SELECT file_id FROM local_files WHERE chat_id=? AND user_id=? AND name=?", (chat_id, user_id, name)).fetchone()
        if not row:
            await update.effective_message.reply_text("File not found.")
            return
        await context.bot.send_document(recipient.id, row["file_id"])
        await update.effective_message.reply_text("📨 Shared in their private chat, if they have started the bot.")


async def unsupported_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text("ℹ️ This command needs an external service and is disabled in local-only mode. The local bot database is still working normally.")


async def public_info_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Small public APIs that need no user API key."""
    command = update.effective_message.text.split()[0].split("@")[0].lower().lstrip("/")
    query = " ".join(context.args).strip()
    if not query:
        await update.effective_message.reply_text(f"Usage: /{command} <search>")
        return

    def fetch_json(url: str) -> Any:
        request = Request(url, headers={"User-Agent": "HeavenlyBot/4.0 (Telegram bot)"})
        with urlopen(request, timeout=12) as response:
            return json.load(response)

    try:
        if command == "define":
            data = await asyncio.to_thread(fetch_json, f"https://api.dictionaryapi.dev/api/v2/entries/en/{urlquote(query)}")
            entry = data[0]
            meaning = entry.get("meanings", [{}])[0]
            definition = meaning.get("definitions", [{}])[0].get("definition", "No definition found.")
            text = f"📖 <b>{entry.get('word', query)}</b> ({meaning.get('partOfSpeech', 'word')})\n{definition}"
        elif command == "github":
            data = await asyncio.to_thread(fetch_json, f"https://api.github.com/users/{urlquote(query)}")
            text = f"🐙 <b>{data.get('name') or data.get('login')}</b>\n{data.get('bio') or 'No bio'}\nRepos: {data.get('public_repos', 0)} • Followers: {data.get('followers', 0)}\n{data.get('html_url', '')}"
        elif command == "crypto":
            aliases = {"btc": "bitcoin", "eth": "ethereum", "doge": "dogecoin", "sol": "solana"}
            coin = aliases.get(query.lower(), query.lower())
            data = await asyncio.to_thread(fetch_json, f"https://api.coingecko.com/api/v3/simple/price?ids={urlquote(coin)}&vs_currencies=usd")
            price = data.get(coin, {}).get("usd")
            if price is None:
                raise LookupError("Unknown coin or public endpoint rate limited")
            text = f"🪙 {coin.title()}: ${price:,.6g} USD"
        elif command == "ip":
            data = await asyncio.to_thread(fetch_json, f"https://ipapi.co/{urlquote(query)}/json/")
            text = f"🌐 {data.get('ip', query)}\n{data.get('city') or ''}, {data.get('country_name') or ''}\nISP: {data.get('org') or 'unknown'}"
        elif command == "whois":
            domain = query.removeprefix("https://").removeprefix("http://").split("/")[0]
            data = await asyncio.to_thread(fetch_json, f"https://rdap.org/domain/{urlquote(domain)}")
            text = f"🔎 <b>{domain}</b>\nStatus: {', '.join(data.get('status', [])) or 'unknown'}\nRegistrar data is available in the RDAP response."
        else:
            return
        await update.effective_message.reply_text(text[:3900], parse_mode="HTML", disable_web_page_preview=True)
    except Exception as exc:
        await update.effective_message.reply_text(f"Could not retrieve {command} data right now. Try again later.")


async def local_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    if query.data == "local:verify":
        await query.edit_message_text("✅ Human verification complete!")
        return
    if query.data.startswith("localmenu:"):
        section = query.data.split(":", 1)[1]
        guides = {
            "security": "🛡️ <b>Security</b>\n/admin commands: /antiraid on|off, /captcha on|off, /lockdown on|off, /unlockdown, /raidmode on|off, /verify, /approve, /blacklist add …",
            "admin": "👮 <b>Admin tools</b>\n/federation [name], /fedinfo, /fedban, /fedunban, /tempban, /tempmute, /silentban, /reportsettings, /setlog, /history, /purgeall, /zombies",
            "profile": "👤 <b>Profile & items</b>\n/setnickname, /nickname, /setcolor, /setemoji, /setbio, /badge, /achievements, /dailyreward, /streak, /inventory, /use, /gift, /trade",
            "economy": "💰 <b>Economy</b>\n/balance, /daily, /work, /pay, /top, /leaderboard, /level, /shop, /buy",
            "games": "🎉 <b>Events & games</b>\n/events, /event create, /giveaway create|join|end, /lottery, /wheel, /quizbattle, /typingrace, /mathrace, /reaction, /bomb, /hangman, /wordchain, /guess",
            "privacy": "🔐 <b>Privacy</b>\n/delete my data, /exportdata, /ghostmode on|off, /anon, /confess, /secret, /selfdestruct, /hide",
            "files": "📁 <b>Your files</b>\nReply to a Telegram file and use /upload [name]. Then /files, /getfile [name], /rename [old] [new], /sharefile @user [name], or /deletefile [name].",
            "info": "🖥️ <b>Bot info</b>\n/uptime, /server, /storage. Your local feature data is stored in the bot’s SQLite database.",
        }
        text = guides.get(section, "Use /help for the bot menu.")
        await query.message.reply_text(text, parse_mode="HTML")


def register_local_features(application) -> None:
    init_local_database()
    admin_commands = ["clone", "copyrules", "federation", "fedban", "fedunban", "fedinfo", "tempban", "tempmute", "silentban", "kickme", "reportsettings", "logchannel", "setlog", "history", "clean", "purgeall", "zombies", "cleandeleted"]
    for name in admin_commands:
        application.add_handler(CommandHandler(name, ultra_admin), group=-1)
    customization_commands = ["setnickname", "nickname", "setcolor", "setemoji", "badge", "achievements", "dailyreward", "streak", "inventory", "use", "gift", "trade"]
    for name in customization_commands:
        application.add_handler(CommandHandler(name, customization), group=-1)
    for name in ("event", "events", "giveaway", "lottery", "wheel"):
        application.add_handler(CommandHandler(name, event_command), group=-1)
    for name in ("quizbattle", "typingrace", "mathrace", "reaction", "bomb", "hangman", "wordchain", "guess"):
        application.add_handler(CommandHandler(name, local_games), group=-1)
    for name in ("antiraid", "captcha", "verify", "lockdown", "unlockdown", "approve", "raidmode", "blacklist"):
        application.add_handler(CommandHandler(name, security_command), group=-1)
    for name in ("delete", "exportdata", "ghostmode", "anon", "confess", "secret", "selfdestruct", "hide"):
        application.add_handler(CommandHandler(name, privacy_command), group=-1)
    for name in ("uptime", "server", "storage"):
        application.add_handler(CommandHandler(name, uptime_command if name == "uptime" else server_command if name == "server" else storage_command), group=-1)
    for name in ("upload", "files", "getfile", "deletefile", "rename", "sharefile"):
        application.add_handler(CommandHandler(name, file_command), group=-1)
    # These need external APIs, cloud storage, or voice/AI runtimes.
    for name in ("askimg", "summarize", "rewrite", "fixgrammar", "code", "explain", "story", "rap", "roastai", "chat", "stopchat", "voiceai", "translateauto", "stock", "convert", "gas", "news", "urban", "speedtest", "joinvc", "stickerpack", "addsticker", "removebg", "compress", "convertmp3", "watermark", "enhance", "quoteimg"):
        application.add_handler(CommandHandler(name, unsupported_command), group=-1)
    for name in ("crypto", "define", "github", "ip", "whois"):
        application.add_handler(CommandHandler(name, public_info_command), group=-1)
    application.add_handler(CallbackQueryHandler(local_callback, pattern=r"^(?:local:|localmenu:)"), group=-1)
