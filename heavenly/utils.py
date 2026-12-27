"""Small shared helpers."""
from __future__ import annotations


def _prune_cache(cache: dict, max_entries: int = 4096) -> None:
    """Caps a growing cache dict by dropping its oldest half.

    USER_COMMAND_TIMESTAMPS and ADMIN_STATUS_CACHE grow one entry per user or
    (chat, user) pair and never shrink otherwise; on a Termux box that is slow
    memory creep across weeks of group traffic.
    """
    if len(cache) <= max_entries:
        return
    for key in list(cache)[: len(cache) // 2]:
        del cache[key]
