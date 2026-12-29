"""Command registration completeness: docs/commands.md vs actual handlers.

Every command documented in docs/commands.md must be registered as a
CommandHandler somewhere in bot.py or local_features.py, except for a small
explicit allowlist with reasons. The analysis is AST-based (same technique
check.sh uses) plus name-variable loops used by register_local_features.
"""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def registered_commands():
    registered = set()
    for filename in ("bot.py", "local_features.py"):
        tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
        # Collect names assigned to list variables that are later used as
        # CommandHandler(name, ...) arguments inside for-loops.
        name_lists = {}
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, (ast.List, ast.Tuple))
            ):
                values = [
                    elt.value
                    for elt in node.value.elts
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                ]
                if values:
                    name_lists[node.targets[0].id] = values
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "CommandHandler":
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant):
                registered.add(arg.value)
            elif isinstance(arg, ast.List):
                registered.update(e.value for e in arg.elts if isinstance(e, ast.Constant))
            elif isinstance(arg, ast.Name):
                registered.update(name_lists.get(arg.id, []))
        for node in ast.walk(tree):
            if isinstance(node, ast.For) and isinstance(node.target, ast.Name):
                var = node.target.id
                for call in ast.walk(node):
                    if (
                        isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Name)
                        and call.func.id == "CommandHandler"
                        and call.args
                        and isinstance(call.args[0], ast.Name)
                        and call.args[0].id == var
                    ):
                        if isinstance(node.iter, ast.Tuple):
                            registered.update(e.value for e in node.iter.elts if isinstance(e, ast.Constant))
                        elif isinstance(node.iter, ast.Name):
                            registered.update(name_lists.get(node.iter.id, []))
                        elif isinstance(node.iter, ast.List):
                            registered.update(e.value for e in node.iter.elts if isinstance(e, ast.Constant))
    return registered


def documented_commands():
    text = (ROOT / "docs" / "commands.md").read_text(encoding="utf-8")
    return set(re.findall(r"/([a-z0-9_]+)", text))


# Documented tokens that are deliberately not standalone CommandHandlers,
# with the reason for each.
KNOWN_NON_HANDLERS = {
    # Sub-commands of /filter (bot.filter_command parses "add"/"list"/"remove";
    # docs additionally mention /filters and /delfilter as aliases).
    "filters": "sub-command/alias of /filter",
    "delfilter": "sub-command/alias of /filter",
    # Documented in the economy table but no handler exists yet in the source.
    "beg": "documented but not implemented upstream",
}


def test_every_documented_command_is_registered():
    registered = registered_commands()
    docs = documented_commands()
    missing = {
        name for name in docs
        if name not in registered and name not in KNOWN_NON_HANDLERS
    }
    assert not missing, f"commands documented but never registered: {sorted(missing)}"


def test_known_non_handlers_are_actually_absent():
    registered = registered_commands()
    for name, reason in KNOWN_NON_HANDLERS.items():
        if name == "beg":
            assert name not in registered, f"/{name} is now implemented; update KNOWN_NON_HANDLERS ({reason})"
        else:
            assert name not in registered


def registered_bot_commands():
    """Commands registered with constant/list arguments in bot.py only.
    This is the same population check.sh counts (108 handlers)."""
    tree = ast.parse((ROOT / "bot.py").read_text(encoding="utf-8"))
    registered = set()
    name_lists = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, (ast.List, ast.Tuple))
        ):
            values = [
                elt.value
                for elt in node.value.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            ]
            if values:
                name_lists[node.targets[0].id] = values
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "CommandHandler":
            continue
        arg = node.args[0]
        if isinstance(arg, ast.Constant):
            registered.add(arg.value)
        elif isinstance(arg, ast.List):
            registered.update(e.value for e in arg.elts if isinstance(e, ast.Constant))
    return registered


def test_bot_registered_commands_superset_of_docs():
    # Every bot.py command must be documented, except internal aliases.
    docs = documented_commands()
    undocumented = registered_bot_commands() - docs
    assert undocumented <= {"image", "settitle"}, f"undocumented commands: {sorted(undocumented)}"


def test_check_sh_required_commands_are_registered():
    # Mirrors the "required" list embedded in check.sh.
    required = (
        "rules admins report id info staff invite groupinfo ban unban mute unmute kick warn "
        "unwarn warns resetwarns pin unpin unpinall purge del lock unlock welcome setwelcome "
        "setrules setphoto settitle slowmode antispam filter notes save get clear promote "
        "demote quote meme joke dice flip rps truth dare 8ball roast compliment ship love "
        "slot blackjack trivia riddle wyr fact horoscope balance daily work pay top leaderboard level shop buy"
    ).split()
    registered = registered_commands()
    missing = [name for name in required if name not in registered]
    assert not missing, f"check.sh-required commands missing: {missing}"


def test_registration_count_matches_check_sh_expectation():
    # check.sh reports 108 command handlers in bot.py; same source of truth.
    assert len(registered_bot_commands()) == 108
    # local_features.py adds variable-driven registrations on top.
    assert len(registered_commands()) > len(registered_bot_commands())
