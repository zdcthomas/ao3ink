"""Send feedback, and usage counts when the user turned them on, to the maker of the app.

Both go to one small server of this project. It asks for no key: a key in an open-source app is
not a secret. What a user reads is private, so nothing here carries a story title, an author, a
link, or the AO3 name. Usage counts are off until the user ticks the box.
"""
from __future__ import annotations

import base64
import logging
import os
import platform
import re
import sys
import time
import uuid
from collections import deque

import requests

from . import __version__
from .library import Library

logger = logging.getLogger("ao3ink.hub")

HUB = os.environ.get("AO3INK_HUB", "https://zdc-feedback-hub.fly.dev")
SOURCE = "ao3ink"
TIMEOUT = 30  # the server sleeps when nobody uses it and needs a few seconds to wake up
MAX_TEXT = 2000
MAX_CONTACT = 200
MAX_IMAGE_BYTES = 800_000


class HubError(Exception):
    """The message was not sent. The text is for the user."""


def system_name() -> str:
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]} ({platform.machine()})"
    return f"{platform.system()} ({platform.machine()})"


# --------------------------------------------------------- recent problems

_problems: deque[dict] = deque(maxlen=5)


def scrub(text: str, username: str = "") -> str:
    """Take out what says which stories somebody reads, or who they are."""
    text = re.sub(r"https?://\S+", "(link)", text)
    text = re.sub(r"/(users|works|series)/\S+", r"/\1/…", text)
    text = re.sub(r"“[^”]*”", "“…”", text)
    text = re.sub(r"\b([Ww]ork) \d+", r"\1 …", text)
    text = re.sub(r"(Upload of ).+?( failed)", r"\1…\2", text)
    text = re.sub(r"(no author called ).+", r"\1…", text)
    if username:
        text = re.sub(re.escape(username), "…", text, flags=re.IGNORECASE)
    return text


def remember_problem(error: BaseException, username: str = "") -> None:
    """Keep the last few problems of this run, so that a report can carry them."""
    message = scrub(f"{type(error).__name__}: {error}", username)
    _problems.append({"source": "app", "message": message[:500], "at": int(time.time() * 1000)})


def recent_problems() -> list[dict]:
    return list(_problems)


# ----------------------------------------------------------------- sending

def _post(path: str, body: dict) -> None:
    r = requests.post(HUB + path, json={"source": SOURCE, **body}, timeout=TIMEOUT,
                      headers={"User-Agent": f"ao3ink/{__version__}"})
    logger.info("POST %s -> %s", path, r.status_code)
    r.raise_for_status()


def send_feedback(text: str, contact: str = "", details: dict | None = None,
                  problems: list[dict] | None = None, picture: bytes = b"") -> None:
    body: dict = {"body": text.strip()[:MAX_TEXT]}
    if contact.strip():
        body["contact"] = contact.strip()[:MAX_CONTACT]
    if details:
        body["context"] = details
    if problems:
        body["errors"] = problems
    if picture:
        body["images"] = [{"mime": "image/png", "data": base64.b64encode(picture).decode()}]
    try:
        _post("/api/feedback", body)
    except requests.HTTPError as e:
        if e.response.status_code == 429:
            raise HubError("That is a lot of messages in a short time. Try again in ten minutes.") from e
        raise HubError("Your message could not be sent. Try again later.") from e
    except requests.RequestException as e:
        raise HubError("Your message could not be sent. Check your internet connection and try again.") from e


def send_usage(lib: Library, name: str, **counts: bool | int | str) -> None:
    """Send one usage event. Does nothing when the user did not turn it on, and never raises."""
    s = lib.settings
    if not (s.share_usage and s.usage_id):
        return
    event = {"name": name, "at": int(time.time() * 1000), **({"props": counts} if counts else {})}
    try:
        _post("/api/events", {"visitorId": s.usage_id, "version": __version__,
                              "platform": system_name(), "events": [event]})
    except requests.RequestException as e:
        logger.info("Usage count not sent: %s", type(e).__name__)


def set_sharing(lib: Library, on: bool) -> None:
    """Turn usage counts on or off. Off also forgets the random number, so on again starts new."""
    s = lib.settings
    s.share_usage = on
    s.usage_id = (s.usage_id or uuid.uuid4().hex) if on else ""
