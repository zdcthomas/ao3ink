"""Send feedback to the maker of the app, error reports unless the user turned them off, and usage counts if the user turned them on.

They go to one small server of this project. It asks for no key: a key in an open-source app is
not a secret. What a user reads is private, so nothing here carries a story title, an author, a
link, or the AO3 name. Error reports are on, and the setup and Settings have a box to turn them off;
nothing goes out before the setup showed it. Usage counts are off until the user ticks the box.
"""
from __future__ import annotations

import base64
import logging
import os
import platform
import re
import sys
import threading
import time
import traceback
import uuid
from collections import deque

import requests

from . import __version__
from .ao3 import AO3Busy, AO3Error, AuthorNotFound, Cancelled, LoginFailed, LoginRequired, WorkGone, WorkHidden
from .crosspoint import ReaderNotFound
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
    text = re.sub(r"“[^”]*”", "“…”", text)
    text = re.sub(r"(Upload of ).+(failed \(\d+\)).*", r"\1… \2", text, flags=re.DOTALL)
    text = re.sub(r"(Cannot create folder ).+", r"\1…", text, flags=re.DOTALL)
    text = re.sub(r"\"[^\"]*\"|'[^']*'", "'…'", text)       # Python quotes file names and page text
    text = re.sub(r"(?<![\w.])(?:~|[A-Za-z]:)?[/\\][^\s:,)]+", "(file)", text)
    text = re.sub(r"\b([Ww]ork) \d+", r"\1 …", text)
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


# ----------------------------------------------------------- error reports

EXPECTED = (AO3Busy, AuthorNotFound, Cancelled, LoginFailed, LoginRequired, WorkGone, WorkHidden, ReaderNotFound,
            requests.RequestException, ConnectionError, TimeoutError, HubError)
EXPECTED_TEXT = re.compile(r"kept refusing|kept sending|does not look like an AO3 author")
MAX_REPORTS = 10  # in one run of the app: one broken thing can fail for each story

_library: Library | None = None
_reported: set[str] = set()


def expected(error: BaseException) -> bool:
    """True for what is not a fault in the app: no internet, AO3 busy, a wrong password, a deleted story."""
    return isinstance(error, EXPECTED) or (isinstance(error, AO3Error) and bool(EXPECTED_TEXT.search(str(error))))


def describe(error: BaseException, username: str = "") -> dict:
    """What a report says: the kind of error, its scrubbed words, and where in the code. No values of variables."""
    frames = traceback.extract_tb(error.__traceback__)
    places = [f"{re.split(r'[\\/]', f.filename)[-1]}:{f.lineno} in {f.name}" for f in frames]
    report = {"kind": "app", "message": scrub(f"{type(error).__name__}: {error}", username)[:500],
              "at": int(time.time() * 1000)}
    if places:
        report["stack"] = "\n".join(places)[-4000:]
    ours = [f for f in frames if "ao3ink" in f.filename]
    if ours and not isinstance(error, AO3Error):
        # The same type in the same function is the same error, whatever page or file it met.
        report["group"] = f"{type(error).__name__} in {re.split(r'[\\/]', ours[-1].filename)[-1]} {ours[-1].name}"[:200]
    return report


def report_error(error: BaseException) -> None:
    """Send an unexpected error, once per run, unless the user turned that off. Returns at once and never raises."""
    if _library is None or expected(error):
        return
    s = _library.settings
    if not (s.send_error_reports and s.setup_done):  # before the setup, the user has not seen the box
        return
    try:
        report = describe(error, _library.settings.ao3_username)
    except Exception as e:  # an error with a broken text must not become a second error
        logger.info("Error report not made: %s", type(e).__name__)
        return
    key = report.get("group", report["message"])
    if key in _reported or len(_reported) >= MAX_REPORTS:
        return
    _reported.add(key)
    threading.Thread(target=_send_error, args=(report,), daemon=True).start()


def _send_error(report: dict) -> None:
    try:
        _post("/api/errors", {"version": __version__, "platform": system_name(), "errors": [report]})
    except requests.RequestException as e:
        logger.info("Error report not sent: %s", type(e).__name__)


def watch(lib: Library) -> None:
    """Report errors for this library's user from now on, also those that no code catches."""
    global _library
    _library = lib
    before, thread_before = sys.excepthook, threading.excepthook

    def seen(error: BaseException | None) -> None:
        if isinstance(error, Exception):
            logger.error("Unexpected error", exc_info=error)
            if not expected(error):
                remember_problem(error, lib.settings.ao3_username)
            report_error(error)

    def hook(kind, error, tb) -> None:
        seen(error)
        before(kind, error, tb)

    def thread_hook(args) -> None:
        seen(args.exc_value)
        thread_before(args)

    sys.excepthook, threading.excepthook = hook, thread_hook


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
