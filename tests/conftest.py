"""Shared pytest fixtures for the Heavenly Bot test suite.

The bot module reads BOT_TOKEN and DATABASE_PATH from the environment at
import time and never starts the event loop or talks to Telegram on import
(`main()` is only called under `if __name__ == "__main__"`), so importing it
inside pytest is safe as long as the env vars are set first.
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("BOT_TOKEN", "test:token")
if not os.environ.get("DATABASE_PATH"):
    os.environ["DATABASE_PATH"] = str(
        Path(tempfile.gettempdir()) / f"heavenly-pytest-{os.getpid()}.sqlite3"
    )

import pytest


@pytest.fixture(scope="session")
def bot():
    import bot as bot_module

    bot_module.init_database()
    return bot_module


@pytest.fixture(scope="session")
def lf():
    import local_features as lf_module

    lf_module.init_local_database()
    return lf_module
