"""A small log file of what the app did, for when something goes wrong.

It records AO3 and reader requests (method, page, answer code, time taken) and
the messages the window shows under "Show details". It never records passwords,
cookies or story text.
"""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from platformdirs import user_log_dir


def log_path() -> Path:
    return Path(user_log_dir("ao3ink")) / "ao3ink.log"


def setup_logging() -> Path:
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("ao3ink")
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        h = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(h)
    root.setLevel(logging.INFO)
    return path
