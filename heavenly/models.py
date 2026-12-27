"""Shared dataclasses."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Track:
    title: str
    url: str
    duration: int = 0
    requester: str = ""

