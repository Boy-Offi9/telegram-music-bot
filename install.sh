#!/usr/bin/env bash
set -eu

cd "$(dirname "$0")"

if ! command -v pkg >/dev/null 2>&1; then
  echo "This installer is intended for Termux. Install it from F-Droid or GitHub first."
  exit 1
fi

echo "[1/4] Updating Termux packages..."
pkg update -y

echo "[2/4] Installing Python and ffmpeg..."
pkg install -y python ffmpeg

echo "[3/4] Installing Python dependencies..."
# The unrelated `telegram` package shadows python-telegram-bot's imports.
python3 -m pip uninstall -y telegram 2>/dev/null || true
python3 -m pip install --upgrade --no-cache-dir -r requirements.txt

if [ ! -f .env ]; then
  echo "[4/4] Creating .env..."
  printf '%s\n' \
    'BOT_TOKEN=' \
    'YOUTUBE_API_KEY=' \
    'MAX_DURATION_SECONDS=900' \
    'DOWNLOAD_DIR=downloads' \
    'BOT_NAME=Heavenly Bot' \
    'WELCOME_GIF_URL=https://media1.tenor.com/m/JvHbm8YXFKMAAAAd/dragon-ball-z-goku.gif' \
    'DATABASE_PATH=heavenly.sqlite3' > .env
else
  echo "[4/4] Keeping existing .env file..."
fi

ensure_env_key() {
  key="$1"
  value="$2"
  if ! grep -q "^${key}=" .env; then
    printf '%s=%s\n' "$key" "$value" >> .env
  fi
}

ensure_env_key BOT_TOKEN ""
ensure_env_key YOUTUBE_API_KEY ""
ensure_env_key MAX_DURATION_SECONDS "900"
ensure_env_key DOWNLOAD_DIR "downloads"
ensure_env_key BOT_NAME "Heavenly Bot"
ensure_env_key WELCOME_GIF_URL "https://media1.tenor.com/m/JvHbm8YXFKMAAAAd/dragon-ball-z-goku.gif"
ensure_env_key DATABASE_PATH "heavenly.sqlite3"
ensure_env_key COMMAND_COOLDOWN_SECONDS "3"

echo
echo "Installation complete. Edit .env and add BOT_TOKEN, then run:"
echo "  sh start.sh"
