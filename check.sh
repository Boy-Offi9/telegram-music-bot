#!/usr/bin/env bash
set -eu

cd "$(dirname "$0")"
python3 -m py_compile bot.py local_features.py
sh -n start.sh install.sh
python3 - <<'PY'
from pathlib import Path
import ast

source = Path("bot.py").read_text(encoding="utf-8")
module = ast.parse(source)
quote_count = 0
for node in module.body:
    if isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "QUOTES" for target in node.targets):
        quote_count = len(ast.literal_eval(node.value))
if quote_count < 100:
    raise SystemExit(f"quote library has only {quote_count} entries")
print(f"checks passed: {quote_count} quotes")

required = "rules admins report id info staff invite groupinfo ban unban mute unmute kick warn unwarn warns resetwarns pin unpin unpinall purge del lock unlock welcome setwelcome setrules setphoto settitle slowmode antispam filter notes save get clear promote demote quote meme joke dice flip rps truth dare 8ball roast compliment ship love slot blackjack trivia riddle wyr fact horoscope balance daily work pay top leaderboard level shop buy".split()
registered = set()
for node in ast.walk(module):
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "CommandHandler" or not node.args:
        continue
    argument = node.args[0]
    if isinstance(argument, ast.Constant):
        registered.add(argument.value)
    elif isinstance(argument, ast.List):
        registered.update(item.value for item in argument.elts if isinstance(item, ast.Constant))
missing = [name for name in required if name not in registered]
if missing:
    raise SystemExit("missing command handlers: " + ", ".join(missing))
print(f"checks passed: {len(registered)} command handlers")
PY
