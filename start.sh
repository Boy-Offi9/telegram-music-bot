#!/usr/bin/env bash
set -u
cd "$(dirname "$0")"
if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock || true
fi

if ! python3 -c 'from telegram import Update; from telegram.ext import Application' >/dev/null 2>&1; then
  echo "Telegram dependencies are missing or conflicted. Run this first:"
  echo "  sh install.sh"
  exit 1
fi

while true; do
  python3 bot.py
  exit_code=$?
  if [ "$exit_code" -eq 0 ] || [ "$exit_code" -eq 130 ] || [ "$exit_code" -eq 143 ]; then
    exit "$exit_code"
  fi
  echo "⚠️ Heavenly Bot stopped unexpectedly (exit $exit_code). Restarting in 5 seconds..."
  sleep 5
done
