"""Desktop window (Qt / PySide6). Runs the same jobs as the command line in a worker thread.

The window is written for a reader of stories, not for a developer: one main button, plain words
for every state, and the technical log behind "Show details".
"""
from __future__ import annotations

import logging
import sys

import requests
import threading
import time
import webbrowser
from dataclasses import dataclass
from typing import Callable

import shiboken6
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, QObject, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QPen, QAction, QColor, QDesktopServices, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QDialog, QDoubleSpinBox, QFormLayout, QFrame,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QStackedWidget, QTableWidget,
    QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from . import __version__, hub, secrets, update
from .ao3 import AO3Busy, AO3Client, AuthorNotFound, AO3Error, Cancelled, LoginFailed, LoginRequired, parse_ref
from .crosspoint import CrossPointClient, CrossPointError, ReaderNotFound
from .library import Library, Work
from .header import HeaderBand
from .logfile import setup_logging
from .theme import DOTS, display_font, follow_system
from .sync import Engine, Progress

APP_NAME = "ao3ink"
logger = logging.getLogger("ao3ink.gui")
DEFAULT_HOST = "crosspoint.local"

# Roman pigments that read on light and on dark windows; see theme.py.
DOT_COLORS = DOTS

# The colours and the style sheet are in theme.py.


# ------------------------------------------------------------ plain words

def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def status_text(w: Work) -> str:
    """The Status column: what state the story is in, without the app's internal words."""
    s = w.status
    if s == "error":
        return {
            "gone": "No longer on AO3",
            "hidden": "Hidden on AO3 for now",
            "login": "Needs your AO3 sign-in",
        }.get(w.error_kind, "Couldn't download yet")
    return {
        "new": "Waiting to download",
        "update available": "New chapters to download",
        "ready to send": "Waiting for your reader",
        "on reader": "On your reader",
    }.get(s, s)


def problem_text(w: Work) -> str:
    """What went wrong with one story and what to do next."""
    name = f"“{w.title}”" if w.title else "This story"
    if w.error_kind == "gone":
        return (f"{name} is no longer on AO3. The author deleted or hid it. "
                "A copy that is already on your reader stays there. You can remove the story from this list.")
    if w.error_kind == "hidden":
        return (f"{name} is hidden on AO3 right now. Often it is part of a challenge that is not revealed yet. "
                "It is tried again each time you press Get new stories.")
    if w.error_kind == "login":
        return (f"{name} is only for signed-in AO3 users. "
                "Check your AO3 account in Settings, then press Get new stories.")
    return (f"{name} could not be downloaded. It is tried again each time you press Get new stories. "
            f"(Details: {w.error})")


def chapters_text(w: Work) -> str:
    have, _, total = w.chapters.partition("/")
    if not have:
        return ""
    if w.complete:
        return f"{have}, finished"
    if total and total != "?":
        return f"{have} of {total}"
    return f"{have} so far"


def time_left_text(seconds: float) -> str:
    if seconds < 45:
        return "Less than a minute left"
    minutes = round(seconds / 60)
    if minutes <= 1:
        return "About a minute left"
    if minutes < 90:
        return f"About {minutes} minutes left"
    hours, rest = divmod(round(minutes / 5) * 5, 60)
    text = f"About {plural(hours, 'hour')}"
    return f"{text} {rest} minutes left" if rest else f"{text} left"


@dataclass
class Problem:
    text: str
    action: str = ""  # "login", "reader", "feedback" or ""


def friendly_error(e: BaseException) -> Problem:
    """Turn an exception into a sentence and a next step."""
    if isinstance(e, LoginFailed):
        return Problem("AO3 did not accept your username or password. Nothing was changed. "
                       "Check them and try again.", "login")
    if isinstance(e, LoginRequired):
        return Problem("This needs your AO3 account. Enter your AO3 username and password first.", "login")
    if isinstance(e, ReaderNotFound):
        return Problem("Your reader was not found. On the reader, open File Transfer and wait until it "
                       "says it is connected.", "reader")
    if isinstance(e, CrossPointError):
        return Problem("The reader was found, but a story could not be copied to it. Check that the reader "
                       "still shows File Transfer and has free space, then press Send now.", "reader")
    if isinstance(e, AO3Busy):
        minutes = max(1, round(e.seconds / 60))
        return Problem(f"AO3 is busy right now and asked apps to wait about {minutes} "
                       f"minute{'s' if minutes != 1 else ''}. Nothing was changed. Try again after that.")
    if isinstance(e, AO3Error) and "kept refusing" in str(e):
        return Problem("AO3 is very busy right now and turned us away. Everything downloaded so far is kept. "
                       "Try again in an hour or so.")
    if isinstance(e, AO3Error):
        return Problem(f"AO3 answered in a way this app did not expect. Try again later. (Details: {e})")
    if isinstance(e, requests.Timeout):
        return Problem("AO3 is very slow right now and did not answer in time. Everything downloaded so far "
                       "is kept. Try again in a few minutes.")
    if isinstance(e, OSError):
        return Problem("Could not reach AO3. Check your internet connection and try again. "
                       "Everything downloaded so far is kept.")
    return Problem(f"Something unexpected went wrong. Everything downloaded so far is kept. ({e!r})", "feedback")


def dot_icon(color: str) -> QIcon:
    pm = QPixmap(14, 14)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    # A light ring keeps the dot visible on a selected (red) row.
    p.setPen(QPen(QColor("#FBF3DF"), 1.5))
    p.setBrush(QColor(color))
    p.drawEllipse(QRectF(1.75, 1.75, 10.5, 10.5))
    p.end()
    return QIcon(pm)


def soft(label: QLabel) -> QLabel:
    """Secondary text: the theme's muted colour."""
    label.setForegroundRole(QPalette.PlaceholderText)
    label.setWordWrap(True)
    return label


def heading(text: str, scale: float = 1.3) -> QLabel:
    lbl = QLabel(text)
    lbl.setFont(display_font(lbl.font(), scale))
    lbl.setWordWrap(True)
    return lbl


# ---------------------------------------------------------------- workers

class Job(QObject):
    log = Signal(str)
    changed = Signal()
    progress = Signal(object)  # a sync.Progress
    finished = Signal(object)  # None = success, else the exception

    def __init__(self, fn: Callable[[Engine], None], engine: Engine):
        super().__init__()
        self.fn = fn
        self.engine = engine

    def run(self) -> None:
        self.engine.log = self.log.emit
        self.engine.on_change = self.changed.emit
        self.engine.on_progress = self.progress.emit
        self.engine.on_problem = hub.report_error
        try:
            self.fn(self.engine)
        except Exception as e:  # show, do not crash the window
            self.finished.emit(e)
            return
        self.finished.emit(None)


class Background(QObject):
    """Run one short function off the window's thread and hand back its result or its exception.

    This object is not a child of the window: Qt would then delete it with the window, and a
    thread that reports back at that moment would crash the app. It keeps itself alive until
    its thread ends, and drops the result if the window is gone.
    """
    done = Signal(object)
    _alive: set["Background"] = set()

    def __init__(self, owner: QObject, fn: Callable[[], object], on_done: Callable[[object], None]):
        super().__init__()
        self._owner = owner
        self._on_done = on_done
        self.done.connect(self._deliver)
        Background._alive.add(self)
        self._thread = threading.Thread(target=self._run, args=(fn,), daemon=True)
        self._thread.start()

    def _run(self, fn) -> None:
        try:
            result = fn()
        except Exception as e:
            result = e
        try:
            self.done.emit(result)
        except RuntimeError:  # the app quit meanwhile
            pass

    @Slot(object)
    def _deliver(self, result) -> None:
        self._thread.join()  # sending the result is the last thing it does
        Background._alive.discard(self)
        if shiboken6.isValid(self._owner):
            self._on_done(result)

    def running(self) -> bool:
        """True until the window has the result, not only until the work ends."""
        return self in Background._alive


def find_reader(host: str, timeout: float = 4.0):
    return CrossPointClient(host or DEFAULT_HOST, timeout=timeout).status()


# ---------------------------------------------------------- shared panels

class AccountPanel(QWidget):
    """AO3 username and password, with a check against AO3 before they are saved."""
    checked = Signal(bool)
    waiting = Signal(float)  # AO3 asked us to wait this many seconds (sent from the worker thread)

    SIGN_IN_PAUSE = 3      # seconds between the two sign-in requests
    SIGN_IN_MAX_WAIT = 60  # wait longer than this and give up with "try again in N minutes"

    def __init__(self, lib: Library, have_password: bool, parent=None):
        super().__init__(parent)
        self.lib = lib
        self.verified = False
        self.network_trouble = False
        self._task: Background | None = None
        self._cancel = threading.Event()
        self._client: AO3Client | None = None
        self._cookies: tuple[str, list[dict]] | None = None
        self._gen = 0  # a newer attempt or Stop makes the answer of an older attempt count for nothing

        self.user = QLineEdit(lib.settings.ao3_username)
        self.user.setPlaceholderText("the name you sign in to AO3 with")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText("saved, leave empty to keep it" if have_password else "")
        self.button = QPushButton("Check sign-in")
        self.button.clicked.connect(self._button_clicked)
        self._countdown = QTimer(self)
        self._countdown.setInterval(1000)
        self._countdown.timeout.connect(self._tick)
        self._wait_left = 0
        self.waiting.connect(self._show_wait)
        self.result = QLabel("")
        self.result.setWordWrap(True)
        self.result.setVisible(False)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow("AO3 username", self.user)
        form.addRow("AO3 password", self.password)
        row = QHBoxLayout()
        row.addWidget(self.button)
        row.addStretch(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(form)
        lay.addLayout(row)
        lay.addWidget(self.result)
        lay.addWidget(soft(QLabel(
            "Your password is kept in this computer's password manager and is only ever sent to AO3.")))
        self.user.textEdited.connect(self._edited)
        self.password.textEdited.connect(self._edited)

    def _edited(self) -> None:
        self.verified = False
        self.network_trouble = False

    def filled(self) -> bool:
        return bool(self.user.text().strip() and self.password.text())

    def busy(self) -> bool:
        return self._task is not None and self._task.running()

    def _say(self, text: str) -> None:
        self.result.setText(text)
        self.result.setVisible(bool(text))

    def check(self) -> None:
        if self.busy():
            return
        user, pw = self.user.text().strip(), self.password.text()
        if not user or not pw:
            self._say("Type your AO3 username and password first.")
            return
        delay = min(self.lib.settings.request_delay, self.SIGN_IN_PAUSE)
        self._say("Asking AO3… this takes a few seconds.")
        self.button.setText("Stop")
        self._cancel.clear()
        client = self._client = AO3Client(
            delay=delay, cancel=self._cancel, on_wait=self.waiting.emit,
            max_wait=self.SIGN_IN_MAX_WAIT, attempts=3,
        )
        self._gen += 1
        gen = self._gen
        self._task = Background(self, lambda: client.login(user, pw),
                                lambda result: self._checked(result) if gen == self._gen else None)

    def _button_clicked(self) -> None:
        if self.busy():
            self.stop()
        else:
            self.check()

    def _show_wait(self, seconds: float) -> None:
        self._wait_left = int(seconds)
        self._tick()
        self._countdown.start()

    def _tick(self) -> None:
        if self._wait_left <= 0:
            self._countdown.stop()
            self._say("Asking AO3 again…")
            return
        self._say(f"AO3 is busy and asked us to wait. Trying again in {self._wait_left} seconds… "
                  "Press Stop to try later instead.")
        self._wait_left -= 1

    def _checked(self, result) -> None:
        self._countdown.stop()
        self.button.setText("Check sign-in")
        self.button.setEnabled(True)
        if isinstance(result, Cancelled):
            self._say("Stopped. Press Check sign-in to try again.")
            return
        if isinstance(result, Exception):
            self.verified = False
            self.network_trouble = not isinstance(result, LoginFailed)
            self._say("✗  " + friendly_error(result).text)
            self.checked.emit(False)
            return
        self.verified = True
        self._cookies = (self.user.text().strip(), self._client.cookies())
        self._say(f"✓  Signed in to AO3 as {self.user.text().strip()}.")
        self.checked.emit(True)

    def stop(self) -> None:
        """Give up on the running check at once; a late answer from AO3 is ignored."""
        self._cancel.set()
        if self.busy():
            self._gen += 1
            self._task = None
            self._checked(Cancelled("Stopped."))

    def save(self) -> str | None:
        """Store the account. Return the password when it can only be kept until the app quits."""
        s = self.lib.settings
        user, pw = self.user.text().strip(), self.password.text()
        if self.verified and self._cookies and self._cookies[0] == user:
            self.lib.save_cookies(self._cookies[1])  # the next job does not need to sign in again
        elif user != s.ao3_username or pw:
            self.lib.cookies_path.unlink(missing_ok=True)
        s.ao3_username = user
        self.lib.save()
        if pw and user and not secrets.set_password(user, pw):
            return pw
        return None


class ReaderPanel(QWidget):
    """How to put the reader in File Transfer, a button that looks for it, and the fallback address."""
    looked = Signal(bool)

    def __init__(self, lib: Library, parent=None):
        super().__init__(parent)
        self.lib = lib
        self.found: bool | None = None
        self._task: Background | None = None

        steps = QLabel(
            "<ol style='margin-left:-18px'>"
            "<li>Turn on your reader.</li>"
            "<li>On the reader, open <b>File Transfer</b> and join your home Wi-Fi.<br>"
            "It must be the same Wi-Fi that this computer uses.</li>"
            "<li>Wait until the reader's screen says it is connected, then press the button below.</li>"
            "</ol>")
        steps.setWordWrap(True)
        steps.setTextFormat(Qt.RichText)
        self.button = QPushButton("Look for my reader")
        self.button.clicked.connect(self.look)
        self.result = QLabel("")
        self.result.setWordWrap(True)
        self.result.setVisible(False)

        self.manual = QWidget()
        ml = QVBoxLayout(self.manual)
        ml.setContentsMargins(0, 6, 0, 0)
        hint = QLabel(
            "Still not found? The reader's File Transfer screen shows an address made of numbers, "
            "like 192.168.1.42. Type it here and look again:")
        hint.setWordWrap(True)
        self.host = QLineEdit("" if lib.settings.device_host == DEFAULT_HOST else lib.settings.device_host)
        self.host.setPlaceholderText("192.168.1.42")
        self.host.returnPressed.connect(self.look)
        ml.addWidget(hint)
        ml.addWidget(self.host)
        self.manual.setVisible(bool(self.host.text()))

        row = QHBoxLayout()
        row.addWidget(self.button)
        row.addStretch(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(steps)
        lay.addLayout(row)
        lay.addWidget(self.result)
        lay.addWidget(self.manual)

    def address(self) -> str:
        return self.host.text().strip() or DEFAULT_HOST

    def _say(self, text: str) -> None:
        self.result.setText(text)
        self.result.setVisible(bool(text))

    def look(self) -> None:
        if self._task is not None and self._task.running():
            return
        self._say("Looking for your reader…")
        self.button.setEnabled(False)
        host = self.address()
        self._task = Background(self, lambda: find_reader(host, timeout=6), self._looked)

    def _looked(self, result) -> None:
        self.button.setEnabled(True)
        self.found = not isinstance(result, Exception)
        if self.found:
            self._say("✓  Found your reader. You are all set.")
        else:
            self._say("✗  No reader found yet. Check that it shows File Transfer and is on the same Wi-Fi "
                      "as this computer, then look again.")
            self.manual.setVisible(True)
        self.looked.emit(self.found)

    def save(self) -> None:
        self.lib.settings.device_host = self.address()
        self.lib.save()


# --------------------------------------------------------------- dialogs

class NumberItem(QTableWidgetItem):
    """A cell that shows "76,448" but sorts by the number."""

    def __lt__(self, other) -> bool:
        return (self.data(Qt.UserRole) or 0) < (other.data(Qt.UserRole) or 0)


class AuthorDialog(QDialog):
    """Browse one author's works on AO3 and tick the ones to add."""
    page_loaded = Signal(object)   # (search number, BlurbPage), sent from the worker thread

    COLS = ["Title", "Fandom", "Chapters", "Words", "Updated"]

    def __init__(self, lib: Library, password: str | None = None, parent=None, prefill: str = ""):
        super().__init__(parent)
        self.lib = lib
        self.password = password
        self.setWindowTitle("Browse an author")
        self.resize(860, 600)
        self._cancel = threading.Event()
        self._task: Background | None = None
        self._gen = 0
        self._blurbs: dict[int, object] = {}
        self._started = 0.0

        lay = QVBoxLayout(self)
        lay.addWidget(heading("Browse an author", 1.3))
        lay.addWidget(QLabel("Type an author's AO3 name, or paste a link to any of their AO3 pages."))
        row = QHBoxLayout()
        self.name = QLineEdit(prefill)
        self.name.setPlaceholderText("for example: theirname, or https://archiveofourown.org/users/theirname")
        self.name.returnPressed.connect(self.look)
        self.look_button = QPushButton("Show their works")
        self.look_button.clicked.connect(self._look_clicked)
        row.addWidget(self.name, 1)
        row.addWidget(self.look_button)
        lay.addLayout(row)
        self.status = soft(QLabel(""))
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Show only titles or fandoms that contain…")
        self.filter.textChanged.connect(self._apply_filter)
        self.filter.setVisible(False)
        lay.addWidget(self.filter)

        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels([c.upper() for c in self.COLS])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        hh = self.table.horizontalHeader()
        hh.setFont(display_font(hh.font(), 0.95))
        hh.setMinimumHeight(30)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Interactive)
        hh.resizeSection(1, 200)
        for i in (2, 3, 4):
            hh.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        self.table.itemChanged.connect(self._count)
        self.table.currentCellChanged.connect(lambda r, *_: self._show_summary(r))
        self.table.cellDoubleClicked.connect(self._toggle_row)
        self.table.setVisible(False)
        lay.addWidget(self.table, 1)

        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.PlainText)
        self.summary.setMinimumHeight(48)
        self.summary.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.summary.setVisible(False)
        lay.addWidget(self.summary)

        bottom = QHBoxLayout()
        self.all_button = QPushButton("Tick all shown")
        self.all_button.clicked.connect(lambda: self._tick_all(True))
        self.none_button = QPushButton("Untick all")
        self.none_button.clicked.connect(lambda: self._tick_all(False))
        for b in (self.all_button, self.none_button):
            b.setVisible(False)
            bottom.addWidget(b)
        bottom.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.add_button = QPushButton("Add stories")
        self.add_button.setObjectName("primary")
        self.add_button.setFont(display_font(self.add_button.font()))
        self.add_button.setEnabled(False)
        self.add_button.clicked.connect(self.accept)
        bottom.addWidget(cancel)
        bottom.addWidget(self.add_button)
        lay.addLayout(bottom)

        self.page_loaded.connect(self._add_page)
        if not prefill:
            clip = QApplication.clipboard().text().strip()
            if "archiveofourown.org/users/" in clip and len(clip) < 500:
                self.name.setText(clip)

    # -- loading

    def busy(self) -> bool:
        return self._task is not None and self._task.running()

    def _look_clicked(self) -> None:
        if self.busy():
            self.stop()
        else:
            self.look()

    def look(self) -> None:
        text = self.name.text().strip()
        if not text or self.busy():
            return
        self.table.setRowCount(0)
        self._blurbs.clear()
        self._count()
        self._cancel.clear()
        self._started = time.monotonic()
        self.status.setText("Asking AO3 for their works… AO3 asks apps to go slowly, so each page of "
                            "20 works takes a little while.")
        self.look_button.setText("Stop")
        engine = Engine(self.lib, log=lambda m: logger.info("%s", m), cancel=self._cancel, password=self.password)
        self._gen += 1
        gen = self._gen
        self._task = Background(self, lambda: engine.author_works(text, on_page=lambda p: self.page_loaded.emit((gen, p))),
                                lambda result: self._loaded(result) if gen == self._gen else None)

    def stop(self) -> None:
        self._cancel.set()
        if self.busy():
            self._gen += 1
            self._task = None
            self._loaded(Cancelled("Stopped."))

    def _add_page(self, item) -> None:
        gen, page = item
        if gen != self._gen:  # from a search that was stopped or replaced
            return
        self.table.blockSignals(True)
        sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        for b in page.works:
            if b.id in self._blurbs:
                continue
            self._blurbs[b.id] = b
            self._add_row(b)
        self.table.setSortingEnabled(sorting)
        self.table.blockSignals(False)
        self.table.setVisible(True)
        self.filter.setVisible(True)
        self.all_button.setVisible(True)
        self.none_button.setVisible(True)
        self._count()
        if page.pages > page.page:
            per_page = (time.monotonic() - self._started) / max(page.page, 1)
            left = per_page * (page.pages - page.page)
            self.status.setText(f"Read page {page.page} of {page.pages} ({len(self._blurbs)} works so far). "
                                f"{time_left_text(left)}. You can start ticking stories now.")

    def _add_row(self, b) -> None:
        r = self.table.rowCount()
        self.table.insertRow(r)
        have = b.id in self.lib.works and not self.lib.works[b.id].ignored
        title = QTableWidgetItem(b.title + ("   (already in your list)" if have else "")
                                 + ("   (sign-in only)" if b.restricted else ""))
        title.setData(Qt.UserRole, b.id)
        title.setToolTip(b.summary or b.title)
        flags = Qt.ItemIsSelectable | Qt.ItemIsEnabled
        if not have:
            flags |= Qt.ItemIsUserCheckable
        title.setFlags(flags)
        title.setCheckState(Qt.Checked if have else Qt.Unchecked)
        if have:
            title.setForeground(self.palette().color(QPalette.PlaceholderText))
        fake = Work(id=b.id, chapters=b.chapters, complete=b.complete)
        words = NumberItem(f"{b.words:,}")
        words.setData(Qt.UserRole, b.words)
        cells = [title, QTableWidgetItem(b.fandoms), QTableWidgetItem(chapters_text(fake)), words,
                 QTableWidgetItem(b.updated)]
        cells[1].setToolTip(b.fandoms)
        for c, item in enumerate(cells):
            if c:
                item.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
            self.table.setItem(r, c, item)

    def _loaded(self, result) -> None:
        self.look_button.setText("Show their works")
        self._task = None
        self.table.setSortingEnabled(False)  # keep AO3's order: newest first
        if isinstance(result, Cancelled):
            self.status.setText(f"Stopped. Showing the {plural(len(self._blurbs), 'work')} read so far.")
            return
        if isinstance(result, Exception):
            # Our own messages (unknown author, not a name) are already plain; others get the plain version.
            plain = isinstance(result, (AuthorNotFound, LoginRequired)) or (
                type(result) is AO3Error and "does not look like" in str(result))
            self.status.setText(str(result) if plain else friendly_error(result).text)
            return
        n = len(result)
        if not n:
            self.status.setText("AO3 shows no works for this author. Check the name; works for signed-in users "
                                "only show when you are signed in.")
            return
        self.status.setText(f"{plural(n, 'work')}, newest first. Tick the ones you want, then press Add. "
                            "Double-click a row to tick it. Click a row to read its summary.")
        if self.table.rowCount():
            self.table.setCurrentCell(0, 0)

    # -- choosing

    def _row_id(self, r: int) -> int | None:
        item = self.table.item(r, 0)
        return item.data(Qt.UserRole) if item else None

    def _toggle_row(self, r: int, _c: int = 0) -> None:
        item = self.table.item(r, 0)
        if item and item.flags() & Qt.ItemIsUserCheckable:
            item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)

    def _tick_all(self, on: bool) -> None:
        self.table.blockSignals(True)
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if not self.table.isRowHidden(r) and item.flags() & Qt.ItemIsUserCheckable:
                item.setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.table.blockSignals(False)
        self._count()

    def chosen(self) -> list:
        out = []
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item.flags() & Qt.ItemIsUserCheckable and item.checkState() == Qt.Checked:
                out.append(self._blurbs[item.data(Qt.UserRole)])
        return out

    def _count(self, *_args) -> None:
        n = len(self.chosen()) if self.table.rowCount() else 0
        self.add_button.setEnabled(n > 0)
        self.add_button.setText(f"Add {plural(n, 'story', 'stories')}" if n else "Add stories")

    def _apply_filter(self, text: str) -> None:
        t = text.strip().lower()
        for r in range(self.table.rowCount()):
            b = self._blurbs.get(self._row_id(r))
            hit = not t or (b and (t in b.title.lower() or t in b.fandoms.lower()))
            self.table.setRowHidden(r, not hit)

    def _show_summary(self, r: int) -> None:
        b = self._blurbs.get(self._row_id(r)) if r >= 0 else None
        if b is None:
            self.summary.setVisible(False)
            return
        words = f"{b.words:,} words"
        self.summary.setText(f"{b.title} by {b.authors} · {words}\n{b.summary or '(no summary)'}")
        self.summary.setVisible(True)

    def reject(self) -> None:
        self.stop()
        super().reject()


class AddLinksDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add stories")
        self.resize(560, 320)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("Paste links to AO3 stories", 1.15))
        lay.addWidget(soft(QLabel(
            "Copy the address of a story or a series from your web browser and paste it here. "
            "One link per line. A series adds every story in it.")))
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText("https://archiveofourown.org/works/12345")
        lay.addWidget(self.text)
        self.count = QLabel("")
        lay.addWidget(self.count)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton("Add and download")
        self.ok.setObjectName("primary")
        self.ok.setFont(display_font(self.ok.font()))
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(self.ok)
        lay.addLayout(row)
        self.text.textChanged.connect(self._count)
        clip = QApplication.clipboard().text() if QApplication.clipboard() else ""
        if "archiveofourown.org/" in clip and len(clip) < 5000:
            self.text.setPlainText("\n".join(l.strip() for l in clip.splitlines() if parse_ref(l)))
        self._count()

    def links(self) -> list[str]:
        return [l for l in self.text.toPlainText().splitlines() if l.strip()]

    def _count(self) -> None:
        lines = self.links()
        good = sum(1 for l in lines if parse_ref(l))
        bad = len(lines) - good
        parts = []
        if good:
            parts.append(f"{plural(good, 'link')} found.")
        if bad:
            parts.append(f"{plural(bad, 'line')} {'is' if bad == 1 else 'are'} not an AO3 story or series link "
                         "and will be skipped.")
        self.count.setText(" ".join(parts))
        self.ok.setEnabled(good > 0)


class ReaderDialog(QDialog):
    def __init__(self, lib: Library, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Connect your reader")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("Connect your reader"))
        self.panel = ReaderPanel(lib)
        lay.addWidget(self.panel)
        lay.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        done = QPushButton("Done")
        done.setDefault(False)
        done.setAutoDefault(False)
        done.clicked.connect(self.accept)
        row.addWidget(done)
        lay.addLayout(row)


SHARE_LABEL = "Send usage counts to the maker of this app"
REPORTS_SINCE = (0, 3, 2)  # from this version on, error reports are on unless the user turns them off
ERRORS_LABEL = "Send a report when something in the app breaks"
SHARE_HELP = ("The counts say how many stories were downloaded and sent, under a random number. The reports say "
              "what broke and where in the app. Both carry the app version and your system, and never your name, "
              "your AO3 account or what you read.")


class FeedbackDialog(QDialog):
    """A message to the maker of the app. It shows everything that goes with the message."""

    def __init__(self, lib: Library, window: QWidget | None = None, draft: str = ""):
        super().__init__(window)
        self._window = window
        self._task: Background | None = None
        self.sent = False
        self.setWindowTitle("Send feedback")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.addWidget(heading("Tell the maker of this app", 1.15))
        lay.addWidget(soft(QLabel("Something does not work, or you have an idea? Write it here. "
                                  "It goes to the person who makes this app, not to AO3.")))
        self.text = QPlainTextEdit(draft)
        self.text.setAccessibleName("Your message")
        self.text.setPlaceholderText("What happened, and what did you expect?")
        self.text.setTabChangesFocus(True)
        self.text.textChanged.connect(self._changed)
        lay.addWidget(self.text)
        self.contact = QLineEdit()
        self.contact.setMaxLength(hub.MAX_CONTACT)
        self.contact.setPlaceholderText("only if you want an answer")
        form = QFormLayout()
        form.addRow("Your email", self.contact)
        lay.addLayout(form)

        self.details = {"version": __version__, "system": hub.system_name(), "install": update.install_kind()}
        self.problems = hub.recent_problems()
        self.with_details = QCheckBox("Send this with the message; it helps to find the problem")
        self.with_details.setChecked(True)
        lay.addWidget(self.with_details)
        lines = [f"App version {__version__} on {self.details['system']}"]
        lines += [f"Problem: {p['message']}" for p in self.problems]
        shown = soft(QLabel("\n".join(lines)))
        shown.setTextFormat(Qt.PlainText)
        shown.setContentsMargins(24, 0, 0, 0)
        lay.addWidget(shown)
        self.with_picture = QCheckBox("Send a picture of the app's window (it shows your list of stories)")
        self.with_picture.setVisible(window is not None)
        lay.addWidget(self.with_picture)

        self.result = QLabel("")
        self.result.setWordWrap(True)
        self.result.setVisible(False)
        lay.addWidget(self.result)
        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel = QPushButton("Cancel")
        self.cancel.setAutoDefault(False)
        self.cancel.clicked.connect(self.reject)
        self.ok = QPushButton("Send")
        self.ok.setObjectName("primary")
        self.ok.setFont(display_font(self.ok.font()))
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.send)
        row.addWidget(self.cancel)
        row.addWidget(self.ok)
        lay.addLayout(row)
        self._changed()

    def _changed(self) -> None:
        n = len(self.text.toPlainText().strip())
        self.ok.setEnabled(0 < n <= hub.MAX_TEXT and self._task is None)
        if n > hub.MAX_TEXT:
            self._say(f"The message is {plural(n - hub.MAX_TEXT, 'letter')} too long.")
        elif self._task is None:
            self._say("")

    def _say(self, text: str) -> None:
        self.result.setText(text)
        self.result.setVisible(bool(text))

    def send(self) -> None:
        if self._task is not None:
            return
        text, contact = self.text.toPlainText(), self.contact.text()
        details = self.details if self.with_details.isChecked() else None
        problems = self.problems if self.with_details.isChecked() else None
        picture = window_picture(self._window) if self._window and self.with_picture.isChecked() else b""
        self._say("Sending…")
        self._task = Background(self, lambda: hub.send_feedback(text, contact, details, problems, picture),
                                self._answered)
        self._changed()
        self.text.setReadOnly(True)

    def _answered(self, result) -> None:
        self._task = None
        self.text.setReadOnly(False)
        self._changed()
        if isinstance(result, Exception):
            self._say(str(result) if isinstance(result, hub.HubError)
                      else "Your message could not be sent. Try again later.")
            return
        self.sent = True
        self.accept()


def window_picture(window: QWidget) -> bytes:
    """The window as a PNG that is small enough to send, or nothing."""
    shot = window.grab()
    for width in (1600, 1200, 900, 600):
        small = shot.scaledToWidth(width, Qt.SmoothTransformation) if shot.width() > width else shot
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.WriteOnly)
        small.save(buffer, "PNG")
        if 0 < data.size() <= hub.MAX_IMAGE_BYTES:
            return bytes(data)
    return b""


class SettingsDialog(QDialog):
    def __init__(self, lib: Library, session_password: str | None, parent=None):
        super().__init__(parent)
        self.lib = lib
        s = lib.settings
        self.setWindowTitle("Settings")
        self.setMinimumWidth(540)
        lay = QVBoxLayout(self)

        box = QGroupBox("Your AO3 account")
        bl = QVBoxLayout(box)
        saved = bool(secrets.get_password(s.ao3_username)) or bool(session_password)
        self.account = AccountPanel(lib, saved)
        bl.addWidget(self.account)
        lay.addWidget(box)

        box = QGroupBox("Stories to bring to your reader")
        bl = QVBoxLayout(box)
        self.bookmarks = QCheckBox("Everything in my AO3 bookmarks")
        self.bookmarks.setChecked(s.follow_bookmarks)
        self.marked = QCheckBox("Everything in my Marked for Later list")
        self.marked.setChecked(s.follow_marked)
        self.wips = QCheckBox("Get new chapters of unfinished stories")
        self.wips.setChecked(s.keep_wips_updated)
        for w in (self.bookmarks, self.marked, self.wips):
            bl.addWidget(w)
        bl.addWidget(soft(QLabel("Stories you add with pasted links are always kept.")))
        lay.addWidget(box)

        box = QGroupBox("Your reader")
        bl = QVBoxLayout(box)
        self.auto_send = QCheckBox("Send waiting stories by themselves when the reader is connected")
        self.auto_send.setChecked(s.auto_send)
        bl.addWidget(self.auto_send)
        connect = QPushButton("Connect your reader…")
        connect.clicked.connect(self.connect_reader)
        row = QHBoxLayout()
        row.addWidget(connect)
        row.addStretch(1)
        bl.addLayout(row)
        lay.addWidget(box)

        self.adv_toggle = QToolButton()
        self.adv_toggle.setText("Advanced")
        self.adv_toggle.setCheckable(True)
        self.adv_toggle.setArrowType(Qt.RightArrow)
        self.adv_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.adv_toggle.setAutoRaise(True)
        self.adv_toggle.toggled.connect(self._toggle_advanced)
        lay.addWidget(self.adv_toggle)
        self.advanced = QWidget()
        adv = QVBoxLayout(self.advanced)
        adv.setContentsMargins(8, 0, 0, 0)
        adv.addWidget(soft(QLabel(
            "You should not need these. Change them only if someone who knows the app asks you to.")))
        form = QFormLayout()
        adv.addLayout(form)
        self.host = QLineEdit(s.device_host)
        form.addRow("Reader address", self.host)
        self.folder = QLineEdit(s.device_folder)
        form.addRow("Folder on the reader", self.folder)
        self.delay = QDoubleSpinBox()
        self.delay.setRange(5, 120)
        self.delay.setSuffix(" seconds")
        self.delay.setDecimals(0)
        self.delay.setValue(s.request_delay)
        form.addRow("Pause between AO3 pages", self.delay)
        form.addRow("", soft(QLabel("A shorter pause makes AO3 block the app for a while.")))
        open_folder = QPushButton("Open the folder")
        open_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(lib.epub_dir))))
        row = QHBoxLayout()
        row.addWidget(open_folder)
        row.addStretch(1)
        form.addRow("Copies on this computer", row)
        self.advanced.setVisible(False)
        lay.addWidget(self.advanced)

        self.updates = QCheckBox("Tell me when there is a new version of this app")
        self.updates.setChecked(s.check_updates)
        lay.insertWidget(lay.indexOf(self.adv_toggle), self.updates)
        self.share = QCheckBox(SHARE_LABEL)
        self.share.setChecked(s.share_usage)
        lay.insertWidget(lay.indexOf(self.adv_toggle), self.share)
        self.share_errors = QCheckBox(ERRORS_LABEL)
        self.share_errors.setChecked(s.send_error_reports)
        lay.insertWidget(lay.indexOf(self.adv_toggle), self.share_errors)
        lay.insertWidget(lay.indexOf(self.adv_toggle), soft(QLabel(SHARE_HELP)))

        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save")
        save.setObjectName("primary")
        save.setFont(display_font(save.font()))
        save.setAutoDefault(False)
        save.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(save)
        lay.addSpacing(6)
        lay.addLayout(row)

    def _toggle_advanced(self, on: bool) -> None:
        self.adv_toggle.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        self.advanced.setVisible(on)
        self._fit()

    def _fit(self) -> None:
        """Qt's own size is too low when long texts wrap, and it then squeezes the input boxes."""
        lay = self.layout()
        lay.activate()
        self.resize(self.width(), lay.totalHeightForWidth(self.width()))

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self._fit()

    def connect_reader(self) -> None:
        self.lib.settings.device_host = self.host.text().strip() or DEFAULT_HOST
        dlg = ReaderDialog(self.lib, self)
        if dlg.exec() == QDialog.Accepted:
            self.host.setText(dlg.panel.address())

    def done(self, code: int) -> None:
        self.account.stop()
        super().done(code)

    def apply(self) -> str | None:
        """Save the settings. Return the password when it must stay in memory only."""
        s = self.lib.settings
        s.device_host = self.host.text().strip() or DEFAULT_HOST
        folder = "/" + self.folder.text().strip().strip("/")
        s.device_folder = folder if folder != "/" else "/AO3"
        s.request_delay = float(self.delay.value())
        s.keep_wips_updated = self.wips.isChecked()
        s.follow_bookmarks = self.bookmarks.isChecked()
        s.follow_marked = self.marked.isChecked()
        s.auto_send = self.auto_send.isChecked()
        s.check_updates = self.updates.isChecked()
        hub.set_sharing(self.lib, self.share.isChecked())
        s.send_error_reports = self.share_errors.isChecked()
        return self.account.save()


class SetupWizard(QDialog):
    """First run: account, reader, and which stories to bring. Every step can be skipped."""

    def __init__(self, lib: Library, parent=None):
        super().__init__(parent)
        self.lib = lib
        self.session_password: str | None = None
        self.setWindowTitle("Set up ao3ink")
        self.setMinimumSize(560, 430)
        lay = QVBoxLayout(self)
        self.step = soft(QLabel(""))
        lay.addWidget(self.step)
        self.pages = QStackedWidget()
        lay.addWidget(self.pages, 1)

        # 1. welcome
        p, pl = self._page("Read AO3 stories on your reader")
        text = QLabel(
            "This app brings stories from Archive of Our Own to your Xteink reader and keeps them up to date "
            "when authors post new chapters.<br><br>"
            "Setting it up takes three short steps:"
            "<ol style='margin-left:-18px'><li>Your AO3 account</li><li>Your reader</li>"
            "<li>Which stories to bring</li></ol>"
            "You can skip any step and come back to it later in Settings.")
        text.setWordWrap(True)
        pl.addWidget(text)
        pl.addStretch(1)

        # 2. account
        p, pl = self._page("Your AO3 account")
        t = QLabel("The app signs in as you, so it can read your bookmarks, your Marked for Later list, "
                   "and stories that only signed-in users can see.")
        t.setWordWrap(True)
        pl.addWidget(t)
        pl.addSpacing(6)
        self.account = AccountPanel(lib, False)
        self.account.button.setVisible(False)  # Continue does the check
        self.account.checked.connect(self._account_checked)
        pl.addWidget(self.account)
        pl.addStretch(1)
        pl.addWidget(soft(QLabel("No AO3 account? Leave both boxes empty and continue. "
                                 "You can still paste links to public stories.")))

        # 3. reader
        p, pl = self._page("Your reader")
        self.reader = ReaderPanel(lib)
        pl.addWidget(self.reader)
        pl.addStretch(1)
        pl.addWidget(soft(QLabel("Reader not with you right now? Just continue. Stories are saved on this "
                                 "computer and sent when the reader shows up.")))

        # 4. stories
        p, pl = self._page("Which stories should go on your reader?")
        self.bookmarks = QCheckBox("Everything in my AO3 bookmarks")
        self.marked = QCheckBox("Everything in my Marked for Later list")
        self.wips = QCheckBox("Get new chapters of unfinished stories when they come out")
        self.wips.setChecked(lib.settings.keep_wips_updated)
        self.need_account = soft(QLabel("These two need your AO3 account. Go back to add it."))
        for w in (self.bookmarks, self.marked, self.need_account):
            pl.addWidget(w)
        pl.addSpacing(10)
        pl.addWidget(self.wips)
        pl.addSpacing(10)
        t = QLabel("You can also add single stories at any time by pasting their links.")
        t.setWordWrap(True)
        pl.addWidget(t)
        pl.addStretch(1)
        pl.addWidget(soft(QLabel(
            "The first download is slow on purpose: AO3 asks apps to take it easy, so 100 stories take about "
            "40 minutes. You can keep using your computer meanwhile. After that, only new stories and new "
            "chapters are fetched.")))
        pl.addSpacing(10)
        self.share = QCheckBox(SHARE_LABEL)
        self.share.setChecked(lib.settings.share_usage)
        pl.addWidget(self.share)
        self.share_errors = QCheckBox(ERRORS_LABEL)
        self.share_errors.setChecked(lib.settings.send_error_reports)
        pl.addWidget(self.share_errors)
        pl.addWidget(soft(QLabel(SHARE_HELP)))

        row = QHBoxLayout()
        self.back = QPushButton("Back")
        self.back.setAutoDefault(False)
        self.back.clicked.connect(self._back)
        self.next = QPushButton("Continue")
        self.next.setObjectName("primary")
        self.next.setFont(display_font(self.next.font()))
        self.next.setDefault(True)
        self.next.clicked.connect(self._next)
        row.addWidget(self.back)
        row.addStretch(1)
        row.addWidget(self.next)
        lay.addLayout(row)
        self._show(0)

    def _page(self, title: str):
        page = QWidget()
        pl = QVBoxLayout(page)
        pl.setContentsMargins(4, 4, 4, 4)
        pl.addWidget(heading(title))
        pl.addSpacing(6)
        self.pages.addWidget(page)
        return page, pl

    def _show(self, i: int) -> None:
        self.pages.setCurrentIndex(i)
        last = i == self.pages.count() - 1
        self.step.setText("Welcome" if i == 0 else f"Step {i} of {self.pages.count() - 1}")
        self.back.setVisible(i > 0)
        self.next.setText("Get started" if i == 0 else "Finish" if last else "Continue")
        if last:
            has = bool(self.lib.settings.ao3_username)
            for w in (self.bookmarks, self.marked):
                w.setEnabled(has)
                if not has:
                    w.setChecked(False)
            self.need_account.setVisible(not has)
            self.next.setText("Finish and get my stories" if has else "Finish")

    def _back(self) -> None:
        self._show(max(0, self.pages.currentIndex() - 1))

    def _next(self) -> None:
        i = self.pages.currentIndex()
        if i == 1:
            a = self.account
            if a.busy():
                return
            if a.filled() and not a.verified and not a.network_trouble:
                self.next.setEnabled(False)
                a.check()  # continues in _account_checked
                return
            if a.filled():  # verified, or AO3 cannot be reached and the user pressed Continue again
                self.session_password = a.save()
            elif not a.user.text().strip():
                self.lib.settings.ao3_username = ""
            else:
                a._say("Type your AO3 password too, or empty both boxes to go on without an account.")
                return
        elif i == 2:
            self.reader.save()
        elif i == self.pages.count() - 1:
            self.accept()
            return
        self._show(i + 1)

    def _account_checked(self, ok: bool) -> None:
        self.next.setEnabled(True)
        if ok:
            self.session_password = self.account.save()
            self._show(2)
        elif self.account.network_trouble:
            self.account._say(self.account.result.text() + " Or press Continue again to go on anyway.")

    def done(self, code: int) -> None:
        self.account.stop()
        super().done(code)

    def apply(self) -> None:
        s = self.lib.settings
        s.follow_bookmarks = self.bookmarks.isChecked()
        s.follow_marked = self.marked.isChecked()
        s.keep_wips_updated = self.wips.isChecked()
        s.setup_done = True
        hub.set_sharing(self.lib, self.share.isChecked())
        s.send_error_reports = self.share_errors.isChecked()
        self.lib.save()


# ----------------------------------------------------------- main window

class MainWindow(QMainWindow):
    COLS = ["Title", "Author", "Chapters", "Status"]
    WATCH_MS = 10_000
    UPDATE_MS = 24 * 60 * 60 * 1000
    update_percent = Signal(int)

    def __init__(self, lib: Library, watch_reader: bool = False):
        super().__init__()
        self.lib = lib
        self.session_password: str | None = None
        self.cancel = threading.Event()
        self.thread: QThread | None = None
        self.job: Job | None = None
        self.reader_found: bool | None = None  # None = not looked yet
        self._reader_missing = False           # the last job could not send because no reader answered
        self._probe: Background | None = None
        self._before: dict[int, tuple[int, int]] = {}
        self._progress: Progress | None = None
        self._eta: float | None = None
        self._eta_start = 0.0
        self._banner_action = ""
        self._feedback_draft = ""              # an unsent message, for the next time the form opens
        self._release: update.Release | None = None  # a newer version, once found
        self._update_check: Background | None = None
        self._updating: Background | None = None
        self._update_stop = threading.Event()
        self._icons = {k: dot_icon(c) for k, c in DOT_COLORS.items()}
        self.setWindowTitle(APP_NAME)
        self.resize(900, 740)
        if not lib.settings.setup_done and (lib.settings.ao3_username or lib.works):
            lib.settings.setup_done = True  # used before the setup existed

        central = QWidget()
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(HeaderBand())
        body = QWidget()
        outer.addWidget(body, 1)
        root = QVBoxLayout(body)
        root.setContentsMargins(14, 12, 14, 10)
        root.setSpacing(10)
        self.setCentralWidget(central)
        self.busy_widgets: list[QWidget] = []

        # -- top row: the one main action, and adding stories
        top = QHBoxLayout()
        self.sync_button = QPushButton("Get new stories")
        self.sync_button.setObjectName("primary")
        self.sync_button.setFont(display_font(self.sync_button.font()))
        self.sync_button.setToolTip("Looks for new stories and new chapters, downloads them, "
                                    "and sends them to your reader.")
        self.sync_button.clicked.connect(self.sync)
        self.add_button = QPushButton("Add stories")
        add_menu = QMenu(self.add_button)
        add_menu.addAction("Paste story links…", self.add_links)
        add_menu.addAction("Browse an author's works…", self.browse_author)
        add_menu.addAction("Everything in my AO3 bookmarks", self.follow_bookmarks)
        add_menu.addAction("Everything in my Marked for Later list", self.follow_marked)
        self.add_button.setMenu(add_menu)
        self.add_button.setProperty("hasMenu", True)
        settings = QPushButton("Settings")
        settings.clicked.connect(self.open_settings)
        top.addWidget(self.sync_button)
        top.addWidget(self.add_button)
        top.addStretch(1)
        top.addWidget(settings)
        root.addLayout(top)
        self.busy_widgets += [self.sync_button, self.add_button, settings]

        # -- what is happening now
        self.activity = QFrame()
        self.activity.setObjectName("card")
        al = QVBoxLayout(self.activity)
        al.setContentsMargins(14, 10, 14, 12)
        row = QHBoxLayout()
        self.activity_title = heading("", 1.05)
        self.stop_button = QPushButton("Stop")
        self.stop_button.clicked.connect(self.stop)
        row.addWidget(self.activity_title, 1)
        row.addWidget(self.stop_button, 0, Qt.AlignTop)
        al.addLayout(row)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        al.addWidget(self.bar)
        self.activity_sub = QLabel("")
        al.addWidget(self.activity_sub)
        self.activity_note = soft(QLabel(""))
        al.addWidget(self.activity_note)
        self.activity.setVisible(False)
        root.addWidget(self.activity)

        # -- a new version of the app
        self.update_card = QFrame()
        self.update_card.setObjectName("card")
        ul = QHBoxLayout(self.update_card)
        ul.setContentsMargins(14, 10, 10, 10)
        self.update_text = QLabel("")
        self.update_text.setWordWrap(True)
        self.update_button = QPushButton("")
        self.update_button.clicked.connect(self.update_clicked)
        self.update_close = QToolButton()
        self.update_close.setText("✕")
        self.update_close.setAutoRaise(True)
        self.update_close.setToolTip("Not now. The app asks again the next time you open it.")
        self.update_close.clicked.connect(lambda: self.update_card.setVisible(False))
        ul.addWidget(self.update_text, 1)
        ul.addWidget(self.update_button)
        ul.addWidget(self.update_close, 0, Qt.AlignTop)
        self.update_card.setVisible(False)
        self.update_percent.connect(self.show_update_percent)
        root.addWidget(self.update_card)

        # -- what happened last
        self.banner = QFrame()
        self.banner.setObjectName("card")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(14, 10, 10, 10)
        self.banner_icon = QLabel()
        self.banner_text = QLabel("")
        self.banner_text.setWordWrap(True)
        self.banner_button = QPushButton("")
        self.banner_button.clicked.connect(self.banner_clicked)
        close = QToolButton()
        close.setText("✕")
        close.setAutoRaise(True)
        close.setToolTip("Hide this message")
        close.clicked.connect(lambda: self.banner.setVisible(False))
        bl.addWidget(self.banner_icon, 0, Qt.AlignTop)
        bl.addWidget(self.banner_text, 1)
        bl.addWidget(self.banner_button)
        bl.addWidget(close, 0, Qt.AlignTop)
        self.banner.setVisible(False)
        root.addWidget(self.banner)

        # -- the stories, or the first-time page
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels([c.upper() for c in self.COLS])  # inscription capitals
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.AscendingOrder)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        hh = self.table.horizontalHeader()
        hh.setFont(display_font(hh.font(), 0.95))
        hh.setSortIndicatorShown(False)  # still sorts on click; the arrow read badly on red
        hh.setMinimumHeight(30)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setHighlightSections(False)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for i in range(1, len(self.COLS)):
            hh.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.doubleClicked.connect(lambda idx: self.open_on_ao3())
        self.table.itemSelectionChanged.connect(self.show_selection)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._empty_page())
        self.pages.addWidget(self.table)
        root.addWidget(self.pages, 1)

        self.selection_note = QLabel("")
        self.selection_note.setWordWrap(True)
        self.selection_note.setVisible(False)
        root.addWidget(self.selection_note)

        # -- the reader
        self.reader_card = QFrame()
        self.reader_card.setObjectName("card")
        rl = QHBoxLayout(self.reader_card)
        rl.setContentsMargins(14, 10, 10, 10)
        self.reader_dot = QLabel()
        text = QVBoxLayout()
        text.setSpacing(2)
        self.reader_title = heading("", 1.0)
        self.reader_sub = soft(QLabel(""))
        text.addWidget(self.reader_title)
        text.addWidget(self.reader_sub)
        self.reader_button = QPushButton("")
        self.reader_button.clicked.connect(self.reader_clicked)
        rl.addWidget(self.reader_dot, 0, Qt.AlignTop)
        rl.addLayout(text, 1)
        rl.addWidget(self.reader_button)
        root.addWidget(self.reader_card)

        # -- footer: totals, and the technical log for whoever helps
        foot = QHBoxLayout()
        self.summary = soft(QLabel(""))
        self.summary.setWordWrap(False)
        self.details_toggle = QToolButton()
        self.details_toggle.setText("Show details")
        self.details_toggle.setCheckable(True)
        self.details_toggle.setAutoRaise(True)
        self.details_toggle.setToolTip("The technical record of what the app did. Useful when asking for help.")
        self.details_toggle.toggled.connect(self.toggle_details)
        self.feedback_button = QToolButton()
        self.feedback_button.setText("Send feedback…")
        self.feedback_button.setAutoRaise(True)
        self.feedback_button.clicked.connect(self.open_feedback)
        foot.addWidget(self.summary, 1)
        foot.addWidget(self.feedback_button)
        foot.addWidget(self.details_toggle)
        root.addLayout(foot)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        self.log_view.setFixedHeight(150)
        self.log_view.setVisible(False)
        root.addWidget(self.log_view)

        self._build_menus()
        self.tick = QTimer(self)
        self.tick.setInterval(1000)
        self.tick.timeout.connect(self.update_activity)
        self.watch = QTimer(self)
        self.watch.setInterval(self.WATCH_MS)
        self.watch.timeout.connect(self.look_for_reader)
        self.refresh()
        if watch_reader:
            self.watch.start()
            QTimer.singleShot(0, self.look_for_reader)
            self.update_timer = QTimer(self)
            self.update_timer.setInterval(self.UPDATE_MS)
            self.update_timer.timeout.connect(self.look_for_update)
            self.update_timer.start()
            QTimer.singleShot(0, self.look_for_update)
            self.welcome_new_version()
            self.count_usage("app_start")

    def _empty_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.addStretch(2)
        col = QVBoxLayout()
        col.setSpacing(8)
        title = heading("No stories yet", 1.5)
        title.setAlignment(Qt.AlignCenter)
        text = QLabel("Choose where your stories come from. You can use more than one, and change it later.")
        text.setAlignment(Qt.AlignCenter)
        text.setWordWrap(True)
        col.addWidget(title)
        col.addWidget(text)
        col.addSpacing(10)
        for label, fn in (
            ("Everything in my AO3 bookmarks", self.follow_bookmarks),
            ("Everything in my Marked for Later list", self.follow_marked),
            ("Paste story links…", self.add_links),
            ("Browse an author's works…", self.browse_author),
        ):
            b = QPushButton(label)
            b.setMinimumHeight(36)
            b.clicked.connect(fn)
            self.busy_widgets.append(b)
            col.addWidget(b)
        self.setup_again = QPushButton("Run the setup again")
        self.setup_again.setFlat(True)
        self.setup_again.clicked.connect(self.first_run)
        self.busy_widgets.append(self.setup_again)
        col.addSpacing(6)
        col.addWidget(self.setup_again)
        holder = QWidget()
        holder.setLayout(col)
        holder.setMaximumWidth(420)
        outer.addWidget(holder, 0, Qt.AlignHCenter)
        outer.addStretch(3)
        return page

    def _build_menus(self) -> None:
        self.menu_actions: list[QAction] = []
        mb = self.menuBar()
        mb.setFont(display_font(mb.font(), 0.9))  # serif capitals, like the title band
        m = mb.addMenu("Stories")
        for label, fn in (
            ("Get New Stories", self.sync),
            ("Paste Story Links…", self.add_links),
            ("Browse an Author's Works…", self.browse_author),
            ("Send Waiting Stories to the Reader", self.send_now),
        ):
            self.menu_actions.append(m.addAction(label, fn))
        m.addSeparator()
        a = m.addAction("Settings…", self.open_settings)
        a.setMenuRole(QAction.PreferencesRole)
        self.menu_actions.append(a)
        m = mb.addMenu("Help")
        self.menu_actions.append(m.addAction("Connect Your Reader…", self.connect_reader))
        self.menu_actions.append(m.addAction("Run the Setup Again…", self.first_run))
        self.menu_actions.append(m.addAction("Check for a New Version…", self.ask_for_update))
        m.addAction("Send Feedback…", self.open_feedback)  # stays on while a job runs
        self.details_action = m.addAction("Show Details")
        self.details_action.setCheckable(True)
        self.details_action.toggled.connect(self.details_toggle.setChecked)
        for menu in mb.findChildren(QMenu):  # the drop-downs keep the normal font
            menu.setFont(QApplication.font())

    # -- table

    def selected_ids(self) -> list[int]:
        rows = {i.row() for i in self.table.selectedIndexes()}
        return [self.table.item(r, 0).data(Qt.UserRole) for r in sorted(rows)]

    def waiting(self) -> list[Work]:
        return [w for w in self.lib.active() if w.status == "ready to send"]

    def refresh(self) -> None:
        works = sorted(self.lib.active(), key=lambda w: (w.author.lower(), w.title.lower()))
        keep = set(self.selected_ids())
        self.table.setSortingEnabled(False)
        self.table.blockSignals(True)
        self.table.setRowCount(len(works))
        for r, w in enumerate(works):
            title = QTableWidgetItem(w.title or "New story (details appear once it is downloaded)")
            title.setData(Qt.UserRole, w.id)
            title.setToolTip(w.url)
            status = QTableWidgetItem(self._icons.get(w.status, self._icons["off"]), status_text(w))
            if w.error:
                status.setToolTip(problem_text(w))
            for c, item in enumerate([title, QTableWidgetItem(w.author), QTableWidgetItem(chapters_text(w)), status]):
                self.table.setItem(r, c, item)
        self.table.setSortingEnabled(True)
        hh = self.table.horizontalHeader()
        self.table.sortItems(hh.sortIndicatorSection(), hh.sortIndicatorOrder())
        if keep:
            self.table.setSelectionMode(QAbstractItemView.MultiSelection)
            for r in range(self.table.rowCount()):
                if self.table.item(r, 0).data(Qt.UserRole) in keep:
                    self.table.selectRow(r)
            self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.blockSignals(False)
        self.pages.setCurrentIndex(1 if works else 0)
        self.setup_again.setVisible(not self.lib.settings.ao3_username)
        self.update_sync_button()

        on_reader = sum(1 for w in works if w.status == "on reader")
        problems = sum(1 for w in works if w.status == "error")
        parts = [plural(len(works), "story", "stories")] if works else []
        if on_reader:
            parts.append(f"{on_reader} on your reader")
        if self.waiting():
            parts.append(f"{len(self.waiting())} waiting for your reader")
        if problems:
            parts.append(f"{plural(problems, 'needs', 'need')} attention")
        self.summary.setText("  ·  ".join(parts))
        self.show_selection()
        self.update_reader_card()

    def update_sync_button(self) -> None:
        s = self.lib.settings
        something = bool(self.lib.active()) or s.follow_bookmarks or s.follow_marked
        self.sync_button.setEnabled(something and self.thread is None and self._updating is None)

    def show_selection(self) -> None:
        ids = self.selected_ids()
        w = self.lib.works.get(ids[0]) if len(ids) == 1 else None
        show = bool(w and w.error and not w.ignored)
        self.selection_note.setText(problem_text(w) if show else "")
        self.selection_note.setVisible(show)

    def context_menu(self, pos) -> None:
        ids = self.selected_ids()
        if not ids:
            return
        busy = self.thread is not None
        m = QMenu(self)
        m.addAction("Open on AO3", self.open_on_ao3)
        m.addAction("Download again", self.redownload).setEnabled(not busy)
        m.addAction("Send to the reader again", self.resend).setEnabled(not busy)
        m.addSeparator()
        m.addAction("Remove from this list", self.remove_selected).setEnabled(not busy)
        m.exec(self.table.viewport().mapToGlobal(pos))

    def open_on_ao3(self) -> None:
        for wid in self.selected_ids()[:5]:
            webbrowser.open(f"https://archiveofourown.org/works/{wid}")

    def redownload(self) -> None:
        ids = self.selected_ids()
        for wid in ids:
            w = self.lib.works[wid]
            w.built_updated_at = 0
            w.download_url = ""
            w.error = ""
        self.lib.save()

        def job(e: Engine) -> None:
            e.fetch([e.lib.works[i] for i in ids])
            self.send_if_possible(e)

        self.start(job)

    def resend(self) -> None:
        ids = self.selected_ids()
        for wid in ids:
            self.lib.works[wid].sent_updated_at = 0
        self.lib.save()
        self.start(lambda e: e.send([e.lib.works[i] for i in ids]))

    def remove_selected(self) -> None:
        ids = self.selected_ids()
        n = len(ids)
        what = f"“{self.lib.works[ids[0]].title or 'this story'}”" if n == 1 else f"these {n} stories"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Remove from this list")
        box.setText(f"Remove {what} from this list?")
        box.setInformativeText(
            "The app stops downloading new chapters for it. A copy that is already on your reader stays there. "
            "Your AO3 bookmarks are not changed.")
        remove = box.addButton("Remove", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        if box.clickedButton() is not remove:
            return
        for wid in ids:
            self.lib.remove(wid)
        self.lib.save()
        self.table.clearSelection()
        self.refresh()

    # -- reader

    def look_for_reader(self) -> None:
        if self.thread is not None or (self._probe is not None and self._probe.running()):
            return
        host = self.lib.settings.device_host
        self._probe = Background(self, lambda: find_reader(host), self.reader_seen)

    def reader_seen(self, result) -> None:
        found = not isinstance(result, Exception)
        appeared = found and not self.reader_found
        self.reader_found = found
        if found:
            self._reader_missing = False
        self.update_reader_card()
        if appeared and self.lib.settings.auto_send and self.waiting() and self.thread is None:
            self.log("The reader is connected. Sending the waiting stories.")
            self.send_now()

    def update_reader_card(self) -> None:
        n = len(self.waiting())
        stories = plural(n, "story", "stories")
        busy = self.thread is not None or self._updating is not None
        if self.reader_found:
            self.reader_dot.setPixmap(self._icons["on reader"].pixmap(14, 14))
            self.reader_title.setText("Your reader is connected")
            self.reader_sub.setText(f"{stories} waiting to be sent." if n else "Everything is on it.")
            self.reader_button.setText("Send now")
            self.reader_button.setVisible(n > 0)
        else:
            self.reader_dot.setPixmap(self._icons["ready to send" if n else "off"].pixmap(14, 14))
            auto = self.lib.settings.auto_send and self.watch.isActive()
            if n:
                self.reader_title.setText(f"{stories} waiting for your reader")
                self.reader_sub.setText(
                    "On the reader, open File Transfer. " +
                    ("The stories are then sent by themselves." if auto else "Then press Send now."))
            else:
                self.reader_title.setText("Your reader is not connected")
                self.reader_sub.setText("That is fine. You only need it when there are stories to send.")
            self.reader_button.setText("Send now" if n and not auto else "How to connect")
            self.reader_button.setVisible(True)
        self.reader_button.setEnabled(not busy)

    def reader_clicked(self) -> None:
        if self.reader_button.text() == "Send now":
            self.send_now()
        else:
            self.connect_reader()

    def connect_reader(self) -> None:
        dlg = ReaderDialog(self.lib, self)
        dlg.exec()
        dlg.panel.save()
        if dlg.panel.found is not None:
            self.reader_seen(None if dlg.panel.found else ReaderNotFound("not found"))

    # -- new versions of the app

    def welcome_new_version(self) -> None:
        s = self.lib.settings
        if s.last_version and s.last_version != __version__:
            text = f"This is now version {__version__} of the app."
            if sys.platform == "darwin":
                text += (" The Mac may ask one time if the app can use your saved AO3 password. "
                         "Click Always Allow.")
            if s.send_error_reports and (update.parse_version(s.last_version) or (0,)) < REPORTS_SINCE:
                text += (" New: when something in the app breaks, it now tells the maker of the app what broke. "
                         "It never says your name or what you read. You can turn this off in Settings.")
            self.show_banner(text, "good")
        if s.last_version != __version__:
            s.last_version = __version__
            self.lib.save()

    def look_for_update(self, asked: bool = False) -> None:
        """Ask GitHub for the newest version. By itself this is silent unless there is one."""
        if not (asked or self.lib.settings.check_updates) or self._updating is not None:
            return
        if self._update_check is not None and self._update_check.running():
            return
        self._update_check = Background(self, update.find_newer, lambda r: self.update_looked(r, asked))

    def ask_for_update(self) -> None:
        self.look_for_update(asked=True)

    def update_looked(self, result, asked: bool) -> None:
        if isinstance(result, Exception):
            self.log(f"Could not look for a new version: {result}")
            if asked:
                self.show_banner("Could not look for a new version. Check your internet connection "
                                 "and try again.", "problem")
            return
        self._release = result
        if result is None:
            self.update_card.setVisible(False)
            if asked:
                self.show_banner(f"You have the newest version ({__version__}).", "good")
            return
        self.log(f"Version {result.version} is available. This is {__version__}.")
        self.offer_update(f"A new version of this app is ready ({result.version}). "
                          "Your stories and settings stay as they are.")

    def offer_update(self, text: str) -> None:
        self.update_text.setText(text)
        self.update_button.setText("Show how" if update.install_kind() == "other" else "Update now")
        self.update_button.setEnabled(self.thread is None)
        self.update_button.setVisible(True)
        self.update_close.setVisible(True)
        self.update_card.setVisible(True)

    def update_clicked(self) -> None:
        if self._updating is not None:  # the button says Stop now
            self._update_stop.set()
            self.update_button.setEnabled(False)
            return
        if self.thread is not None or self._release is None:
            return
        if update.install_kind() == "other":
            QDesktopServices.openUrl(QUrl(self._release.page))
            return
        rel = self._release
        self._update_stop.clear()
        self._updating = Background(
            self, lambda: update.install(rel, self.update_percent.emit, self._update_stop), self.updated)
        self.set_controls(False)
        self.update_text.setText("Getting the new version…")
        self.update_button.setText("Stop")
        self.update_button.setVisible(bool(rel.url))
        self.update_close.setVisible(False)

    def show_update_percent(self, percent: int) -> None:
        if self._updating is None or self._update_stop.is_set():
            return
        if percent < 100:
            self.update_text.setText(f"Getting the new version… {percent}%")
        else:
            self.update_text.setText("Installing the new version. The app then opens again by itself.")
            self.update_button.setVisible(False)

    def updated(self, result) -> None:
        self._updating = None
        self.set_controls(True)
        if result is None:
            self.log("The new version is installed. Starting it.")
            update.restart()
            self.close()
            QApplication.quit()
            return
        self.log(f"The app was not updated: {result}")
        if isinstance(result, update.NeedsHand):
            QMessageBox.information(
                self, APP_NAME,
                "The new version is downloaded, but the Mac does not let the app replace itself.\n\n"
                "Press OK. This app then closes, and a window with the new version opens. In that window, drag "
                "AO3 Ink onto Applications and choose Replace. Then open AO3 Ink again.")
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(result.dmg)))
            self.close()
            QApplication.quit()
        elif isinstance(result, update.UpdateStopped):
            self.offer_update(f"Stopped. Version {self._release.version} is still ready when you want it.")
        else:
            hub.report_error(result)
            self.offer_update("The update did not work. Nothing was changed, and you can keep using the app. "
                              "Try again later.")

    # -- jobs

    def log(self, msg: str) -> None:
        self.log_view.appendPlainText(msg)
        logger.info("%s", msg)

    def toggle_details(self, on: bool) -> None:
        self.log_view.setVisible(on)
        self.details_toggle.setText("Hide details" if on else "Show details")
        self.details_action.setChecked(on)

    def send_if_possible(self, e: Engine) -> None:
        """Send what is waiting. A reader that is not around is normal, not a failure."""
        if not any(w.status == "ready to send" for w in e.lib.active()):
            return
        try:
            e.send()
        except ReaderNotFound as ex:
            self._reader_missing = True
            e.log(str(ex))

    def sync_job(self, e: Engine, before: Callable[[Engine], None] | None = None) -> None:
        try:
            if before:
                before(e)
            e.sync(send=False)
        except Cancelled:
            raise
        except (AO3Error, OSError):
            self.send_if_possible(e)  # what is already downloaded can still go to the reader
            raise
        self.send_if_possible(e)

    def sync(self) -> None:
        self.start(self.sync_job)

    def _follow(self, name: str) -> None:
        def before(e: Engine) -> None:
            e.ensure_login()  # a wrong login must not switch the list on
            setattr(e.lib.settings, name, True)

        self.start(lambda e: self.sync_job(e, before))

    def follow_bookmarks(self) -> None:
        self._follow("follow_bookmarks")

    def follow_marked(self) -> None:
        self._follow("follow_marked")

    def send_now(self) -> None:
        self.start(lambda e: e.send())

    def add_links(self) -> None:
        dlg = AddLinksDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        links = dlg.links()

        def job(e: Engine) -> None:
            works = [e.lib.works[i] for i in e.add_refs(links)]
            e.check(works)
            e.fetch(works)
            self.send_if_possible(e)

        self.start(job)

    def browse_author(self) -> None:
        if self.thread is not None:
            return
        dlg = AuthorDialog(self.lib, self.session_password, self)
        if dlg.exec() != QDialog.Accepted:
            return
        picked = dlg.chosen()

        def job(e: Engine) -> None:
            works = [e.lib.works[i] for i in e.add_blurbs(picked)]
            e.check(works)
            e.fetch(works)
            self.send_if_possible(e)

        self.start(job)

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.lib, self.session_password, self)
        if dlg.exec() == QDialog.Accepted:
            pw = dlg.apply()
            if pw:
                self.session_password = pw
                self.show_banner(
                    "Saved. This computer has no password manager the app can use, so your AO3 password is "
                    "remembered only until you close the app.", "info")
            self.log("Settings saved.")
            self.refresh()

    def open_feedback(self) -> None:
        dlg = FeedbackDialog(self.lib, self, self._feedback_draft)
        dlg.exec()
        self._feedback_draft = "" if dlg.sent else dlg.text.toPlainText()
        if dlg.sent:
            self.show_banner("Your message was sent. Thank you!", "good")

    def count_usage(self, name: str, **counts) -> None:
        if self.lib.settings.share_usage:
            Background(self, lambda: hub.send_usage(self.lib, name, **counts), lambda _result: None)

    def first_run(self) -> None:
        """The guided setup. Runs by itself on the first start; also in the Help menu."""
        if self.thread is not None:
            return
        wiz = SetupWizard(self.lib, self)
        if wiz.exec() != QDialog.Accepted:
            return
        wiz.apply()
        if wiz.session_password:
            self.session_password = wiz.session_password
        self.refresh()
        if wiz.reader.found:
            self.reader_seen(None)
        if self.lib.settings.follow_bookmarks or self.lib.settings.follow_marked:
            self.sync()

    def start(self, fn: Callable[[Engine], None]) -> None:
        if self.thread is not None or self._updating is not None:
            return
        self.cancel.clear()
        self._reader_missing = False
        self._before = {w.id: (w.built_updated_at, w.sent_updated_at) for w in self.lib.active()}
        self._progress = None
        self._eta = None
        engine = self._engine = Engine(self.lib, cancel=self.cancel, password=self.session_password)
        self.thread = QThread(self)
        self.job = Job(fn, engine)
        self.job.moveToThread(self.thread)
        self.thread.started.connect(self.job.run)
        self.job.log.connect(self.log)
        self.job.changed.connect(self.refresh)
        self.job.progress.connect(self.on_progress)
        self.job.finished.connect(self.done)
        self.set_busy(True)
        self.thread.start()

    def stop(self) -> None:
        self.cancel.set()
        self.stop_button.setEnabled(False)
        self.activity_title.setText("Stopping…")
        self.log("Stopping after the current request…")

    def done(self, error: BaseException | None) -> None:
        self.thread.quit()
        self.thread.wait()
        self.thread = None
        self.job = None
        self.set_busy(False)
        self.refresh()
        self.report(error)

    def set_controls(self, on: bool) -> None:
        for w in self.busy_widgets:
            w.setEnabled(on)
        for a in self.menu_actions:
            a.setEnabled(on)
        self.update_button.setEnabled(on or self._updating is not None)
        self.update_sync_button()
        self.update_reader_card()

    def set_busy(self, busy: bool) -> None:
        self.set_controls(not busy)
        self.stop_button.setEnabled(busy)
        self.activity.setVisible(busy)
        if busy:
            self.banner.setVisible(False)
            self.tick.start()
            self.update_activity()
        else:
            self.tick.stop()

    # -- progress

    def on_progress(self, p: Progress) -> None:
        now = time.monotonic()
        if p.phase == "wait":
            if self._eta is not None:
                self._eta += p.wait
        elif p.phase in ("check", "fetch") and p.seconds_left > 0:
            if self._eta is None:
                self._eta_start = now
            self._eta = now + p.seconds_left
        elif p.phase != "login":
            self._eta = None
        self._progress = p
        self.update_activity()

    def update_activity(self) -> None:
        if self.thread is None or self.cancel.is_set():
            return
        p = self._progress
        delay = self.lib.settings.request_delay
        slow = ("AO3 asks apps to go slowly, so each story takes about "
                f"{max(1, round(2 * delay / 5)) * 5} seconds. You can leave this open and do something else.")
        if p is None:
            title, sub, note = "Getting started…", "", ""
        elif p.phase == "login":
            title, sub, note = "Signing in to AO3…", "", ""
        elif p.phase == "list":
            title = f"Reading your {p.title}…"
            sub, note = "Finding out which stories are new.", "AO3 shows 20 stories per page, and each page takes a moment."
        elif p.phase == "check":
            title = f"Checking “{p.title}” for new chapters" if p.title else "Looking up a new story"
            sub, note = f"Story {p.index} of {p.total}", slow
        elif p.phase == "fetch":
            title = f"Downloading “{p.title}”" if p.title else "Downloading a story"
            sub, note = f"Story {p.index} of {p.total}", slow
        elif p.phase == "send":
            title = f"Sending “{p.title}” to your reader"
            sub, note = f"Story {p.index} of {p.total}", "Keep the reader on its File Transfer screen."
        else:  # wait
            minutes = max(1, round(p.wait / 60))
            title = f"AO3 is busy and asked us to wait about {plural(minutes, 'minute')}"
            sub, note = "", "Nothing is wrong. The app carries on by itself when the wait is over."
        now = time.monotonic()
        if p is not None and p.phase == "send":
            self.bar.setRange(0, max(1, p.total))
            self.bar.setValue(p.index - 1)
        elif self._eta is not None:
            left = max(0.0, self._eta - now)
            spent = now - self._eta_start
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(1000 * spent / (spent + left)) if spent + left > 0 else 0)
            sub = f"{sub}  ·  {time_left_text(left)}" if sub else time_left_text(left)
        else:
            self.bar.setRange(0, 0)  # moving stripe: working, length unknown
        self.activity_title.setText(title)
        self.activity_sub.setText(sub)
        self.activity_sub.setVisible(bool(sub))
        self.activity_note.setText(note)
        self.activity_note.setVisible(bool(note))

    # -- what happened

    def show_banner(self, text: str, tone: str, action: str = "") -> None:
        icon = {"good": "on reader", "problem": "error", "info": "new", "waiting": "ready to send"}[tone]
        self.banner_icon.setPixmap(self._icons[icon].pixmap(14, 14))
        self.banner_text.setText(text)
        self._banner_action = action
        self.banner_button.setText({"login": "Check my account…", "reader": "How to connect",
                                    "feedback": "Send feedback…"}.get(action, ""))
        self.banner_button.setVisible(bool(action))
        self.banner.setVisible(True)

    def banner_clicked(self) -> None:
        if self._banner_action == "login":
            self.open_settings()
        elif self._banner_action == "reader":
            self.connect_reader()
        elif self._banner_action == "feedback":
            self.open_feedback()

    def report(self, error: BaseException | None) -> None:
        """Say in one or two sentences what the job did and what, if anything, to do next."""
        works = self.lib.active()
        got = sum(1 for w in works if w.built_updated_at != self._before.get(w.id, (0, 0))[0] and w.built_updated_at)
        sent = sum(1 for w in works if w.sent_updated_at != self._before.get(w.id, (0, 0))[1] and w.sent_updated_at)
        # CrossPoint forgets the reading position when a book is replaced, and has no way to put it back.
        replaced = sum(1 for w in works if 0 < self._before.get(w.id, (0, 0))[1] != w.sent_updated_at > 0)
        waiting = len(self.waiting())
        problems = sum(1 for w in works if w.status == "error")
        self.count_usage("stories_done", downloaded=got, sent=sent, problems=problems,
                         result=type(error).__name__ if error else "ok")
        said = list(getattr(self, "_engine", None).notes if getattr(self, "_engine", None) else [])
        if got:
            said.append(f"Downloaded {plural(got, 'story', 'stories')}.")
        if sent:
            said.append(f"{plural(sent, 'story is', 'stories are')} now on your reader.")
        if replaced:
            said.append("A story with new chapters opens at the start again. "
                        "Find your place with the chapter list on the reader.")
        attention = f"{plural(problems, 'story needs', 'stories need')} attention. Click one in the list to see why."

        if isinstance(error, Cancelled):
            self.log("Stopped.")
            self.show_banner(" ".join(["Stopped."] + said + ["Everything downloaded so far is kept."]), "info")
            return
        if error is not None:
            self.log(f"Problem: {error}")
            hub.remember_problem(error, self.lib.settings.ao3_username)
            hub.report_error(error)
            if isinstance(error, ReaderNotFound):
                self.reader_found = False
                self.update_reader_card()
            prob = friendly_error(error)
            self.show_banner(" ".join(said + [prob.text]), "problem", prob.action)
            return
        self.log("Done.")
        if sent:
            self.reader_found = True
            self.update_reader_card()
        if self._reader_missing and waiting:
            self.reader_found = False
            self.update_reader_card()
            auto = self.lib.settings.auto_send and self.watch.isActive()
            said = said[:1] + [
                f"{plural(waiting, 'story is', 'stories are')} waiting for your reader. Open File Transfer on the "
                "reader" + (" and they are sent by themselves." if auto else ", then press Send now.")]
            if problems:
                said.append(attention)
            self.show_banner(" ".join(said), "waiting", "reader")
            return
        if not (got or sent):
            said.append("Everything is up to date. No new stories or chapters.")
        if problems:
            said.append(attention)
        self.show_banner(" ".join(said), "problem" if problems and not (got or sent) else "good")

    def closeEvent(self, ev) -> None:
        if self.thread is not None:
            if self.isVisible() and QMessageBox.question(
                self, APP_NAME,
                "The app is still working. Quit anyway?\n\nEverything downloaded so far is kept, and the rest "
                "continues next time you press Get new stories.",
            ) != QMessageBox.Yes:
                ev.ignore()
                return
            self.cancel.set()
            self.thread.quit()
            self.thread.wait(3000)
        self._update_stop.set()
        self.watch.stop()
        super().closeEvent(ev)


def self_test(picture: str) -> int:
    """Check a built app: the window draws, a book builds, and the parts that a package can miss are there.

    Uses a temporary folder and no network, so it never touches the user's library.
    """
    import tempfile
    from pathlib import Path

    from .epub import build_epub, parse_ao3_html

    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    follow_system(app)
    with tempfile.TemporaryDirectory() as tmp:
        win = MainWindow(Library(data_dir=Path(tmp) / "data", config_dir=Path(tmp) / "config"))
        win.show()
        app.processEvents()
        checks = {
            "window": win.grab().save(picture),
            "book": build_epub(parse_ao3_html(
                '<div id="preface"><h1>T</h1></div><div id="chapters"><p>x</p></div>', 1)).startswith(b"PK"),
            "certificates": Path(requests.certs.where()).exists(),
            "password store": secrets.store_name(),
        }
        win.close()
    for name, result in checks.items():
        print(f"{name}: {result}")
    return 0 if all(checks.values()) else 1


def main() -> int:
    if sys.argv[1:] == ["--version"]:
        print(__version__)
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        return self_test(sys.argv[2])
    if len(sys.argv) == 3 and sys.argv[1] == "--test-update":
        return update.test_update(sys.argv[2])
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    follow_system(app)
    setup_logging()
    update.clean_up()
    lib = Library()
    hub.watch(lib)
    win = MainWindow(lib, watch_reader=True)
    win.show()
    if not lib.settings.setup_done:
        QTimer.singleShot(0, win.first_run)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
