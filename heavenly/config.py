"""Environment parsing and shared constants. Loads .env from the repo root."""
from __future__ import annotations

import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(dotenv_path: Path, override: bool = False) -> None:
        if not dotenv_path.is_file():
            return
        for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            name = name.strip()
            value = value.strip().strip("\"'")
            if name and (override or name not in os.environ):
                os.environ[name] = value

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=ROOT / ".env", override=True)
logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "").strip()
MAX_DURATION = max(30, int(os.getenv("MAX_DURATION_SECONDS", "900")))
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "downloads"))
DATABASE_PATH = Path(os.getenv("DATABASE_PATH", str(ROOT / "heavenly.sqlite3")))
MAX_QUEUE = 8
MAX_SEARCH_RESULTS = 30
COMMAND_COOLDOWN_SECONDS = max(0, min(int(os.getenv("COMMAND_COOLDOWN_SECONDS", "3")), 60))
BOT_VERSION = "v4.1.0"
BOT_NAME = os.getenv("BOT_NAME", "Heavenly Bot").strip() or "Heavenly Bot"
WELCOME_GIF_URL = os.getenv(
    "WELCOME_GIF_URL",
    "https://media1.tenor.com/m/JvHbm8YXFKMAAAAd/dragon-ball-z-goku.gif",
).strip()

TELEGRAM_LINK_RE = re.compile(r"(?:https?://)?t\.me/[A-Za-z0-9_+\-/]+", re.IGNORECASE)

# One lock around every sqlite connection in the process; sqlite handles the
# file-level safety, this keeps handlers from stepping on each other's writes.
DATABASE_LOCK = threading.Lock()

CHESS_GAMES: dict[int, dict[str, Any]] = {}
USER_COMMAND_TIMESTAMPS: dict[int, float] = {}
GROUP_CONTENT_CACHE: dict[int, dict[str, Any]] = {}
GROUP_FILTER_CACHE: dict[int, list[str]] = {}
ADMIN_STATUS_CACHE: dict[tuple[int, int], tuple[float, bool]] = {}

COOLDOWN_EXEMPT_COMMANDS = {
    "start", "menu", "help", "commands", "search", "play", "playlist", "mood", "randomsong",
    "queue", "now", "status", "skip", "clear", "shuffle", "remove", "history", "favorite",
    "favorites", "unfavorite", "quote", "trivia", "chess", "rps", "truth", "dare", "8ball",
    "slot", "blackjack", "riddle", "wyr", "guess", "hangman", "wordchain", "mathrace",
    "typingrace", "reaction", "bomb", "quizbattle", "giveaway", "events", "event", "lottery",
    "wheel", "poll", "timer", "remind", "squid", "verify", "discover", "focus", "stopfocus", "wrapped",
}
