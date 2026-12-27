"""The jobs that the window and the command line run: add, import, check, fetch, send."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable

from . import secrets
from .ao3 import (AO3Client, AO3Error, Cancelled, LoginFailed, LoginRequired, WorkGone, WorkHidden, parse_author_ref,
                  parse_ref)
from .crosspoint import CrossPointClient
from .epub import build_epub, parse_ao3_html, safe_filename
from .library import SOURCE_BOOKMARKS, SOURCE_MARKED, SOURCE_URL, Library, Work

Log = Callable[[str], None]


@dataclass
class Progress:
    """Where a job is, for a progress display. The log carries the detail."""
    phase: str               # "login", "list", "check", "fetch", "send" or "wait"
    index: int = 0           # 1-based position in this phase; 0 = not counted
    total: int = 0
    title: str = ""          # the work's title, or the list's name
    seconds_left: float = 0  # estimate for the AO3 part of the job; 0 = unknown
    wait: float = 0          # phase "wait": the seconds AO3 asked us to pause


def error_kind(e: Exception) -> str:
    if isinstance(e, WorkGone):
        return "gone"
    if isinstance(e, WorkHidden):
        return "hidden"
    if isinstance(e, (LoginRequired, LoginFailed)):
        return "login"
    return "other"


class Engine:
    def __init__(
        self,
        lib: Library,
        log: Log = print,
        cancel: threading.Event | None = None,
        password: str | None = None,
        on_change: Callable[[], None] = lambda: None,
        on_progress: Callable[[Progress], None] = lambda p: None,
    ):
        self.lib = lib
        self.log = log
        self.cancel = cancel or threading.Event()
        self.password = password  # used when the system keychain is not available
        self.on_change = on_change
        self.on_progress = on_progress
        self._ao3: AO3Client | None = None
        self._login_failed: LoginFailed | None = None
        self._fresh_login = False  # signed in with the password during this job
        self.notes: list[str] = []  # plain sentences for the end-of-job message, e.g. an empty list
        # Called with the exception when one story fails and the job goes on.
        self.on_problem: Callable[[BaseException], None] = lambda e: None
        self._fetch_scope: list[Work] | None = None  # sync: the works that fetch() gets after check()

    # ------------------------------------------------------------ helpers

    @property
    def ao3(self) -> AO3Client:
        if self._ao3 is None:
            self._ao3 = AO3Client(
                delay=self.lib.settings.request_delay,
                cookies=self.lib.load_cookies(),
                cancel=self.cancel,
                log=lambda m: self.log(m),
                on_wait=lambda s: self.on_progress(Progress("wait", wait=s)),
            )
        return self._ao3

    def _needs_fetch(self, works: Iterable[Work]) -> int:
        return sum(1 for w in works if w.status in ("new", "update available"))

    def _changed(self) -> None:
        self.lib.save()
        self.on_change()

    def ensure_login(self, fresh: bool = False) -> str:
        """Make sure AO3 knows who we are.

        Saved sign-in cookies are trusted without a check: checking costs an AO3 page, and
        AO3 can be very slow. When a page then needs the sign-in and AO3 sends us to its
        sign-in page instead, _with_login_retry calls this again with fresh=True.
        """
        user = self.lib.settings.ao3_username.strip()
        if not user:
            raise LoginRequired("Set your AO3 username in Settings first.")
        if not fresh and self.ao3.logged_in_as == user:
            return user
        if self._login_failed is not None:
            raise self._login_failed  # do not send a refused password to AO3 again in the same job
        if not fresh and self.lib.load_cookies():
            self.ao3.logged_in_as = user
            return user
        password = self.password or secrets.get_password(user)
        if not password:
            raise LoginRequired("Enter your AO3 password in Settings first.")
        self.on_progress(Progress("login"))
        self.log(f"Signing in to AO3 as {user}...")
        try:
            self.ao3.login(user, password)
        except LoginFailed as e:
            self._login_failed = e
            raise
        self._fresh_login = True
        self.lib.save_cookies(self.ao3.cookies())
        self.log("Signed in.")
        return user

    # ------------------------------------------------------------ adding

    def add_refs(self, texts: Iterable[str]) -> list[int]:
        added: list[int] = []
        for text in texts:
            ref = parse_ref(text)
            if ref is None:
                if text.strip():
                    self.log(f"Not an AO3 work or series link: {text.strip()}")
                continue
            kind, num = ref
            if kind == "work":
                ids = [num]
            else:
                self.log(f"Reading series {num}...")
                ids = self._with_login_retry(lambda: self.ao3.series_work_ids(num))
            for wid in ids:
                if self.lib.add(wid, SOURCE_URL) is not None:
                    added.append(wid)
        self._changed()
        return added

    def _import(self, source: str, label: str, fetch_list) -> list[int]:
        user = self.ensure_login()
        if source == SOURCE_BOOKMARKS:
            self.lib.settings.follow_bookmarks = True
        elif source == SOURCE_MARKED:
            self.lib.settings.follow_marked = True
        self.log(f"Reading your {label}...")
        self.on_progress(Progress("list", title=label))
        page = self._with_login_retry(lambda: fetch_list(user))
        ids = list(page.work_ids)
        fingerprints = dict(page.fingerprints)
        for sid in page.series_ids:
            self.log(f"Reading bookmarked series {sid}...")
            series = self._with_login_retry(lambda: self.ao3.series(sid))
            ids += [w for w in series.work_ids if w not in ids]
            fingerprints.update(series.fingerprints)
        new = [w for w in ids if w not in self.lib.works]
        for wid in ids:
            w = self.lib.add(wid, source)  # skips works the user removed
            if w is not None and wid in fingerprints:
                w.list_fingerprint = fingerprints[wid]
        self._changed()
        self.log(f"{label.capitalize()}: {len(ids)} works, {len(new)} new.")
        if not ids:
            self.notes.append(f"Your {label} on AO3 {'are' if label == 'bookmarks' else 'is'} empty.")
        return ids

    def author_works(self, text: str, on_page=lambda _page: None):
        """List an author's works from their name or a link to their AO3 page.

        Saved sign-in cookies are sent, so works for signed-in users show too.
        """
        ref = parse_author_ref(text)
        if ref is None:
            raise AO3Error(f"“{text.strip()}” does not look like an AO3 author name or link.")
        user, pseud = ref
        signed_in = bool(self.lib.load_cookies() and self.lib.settings.ao3_username)
        if signed_in:
            self.ao3.logged_in_as = self.lib.settings.ao3_username.strip()
        self.log(f"Reading the works of {pseud + ' (' + user + ')' if pseud else user}...")
        read = lambda: self.ao3.author_works(user, pseud, on_page=on_page)  # noqa: E731
        return self._with_login_retry(read) if signed_in else read()

    def add_blurbs(self, blurbs) -> list[int]:
        """Track works picked from an author's page; their names show in the list at once."""
        added = []
        for b in blurbs:
            w = self.lib.add(b.id, SOURCE_URL)
            if w is None:
                continue
            if not w.title:
                w.title, w.author, w.chapters, w.complete = b.title, b.authors, b.chapters, b.complete
            added.append(b.id)
        self._changed()
        return added

    def import_bookmarks(self) -> list[int]:
        return self._import(SOURCE_BOOKMARKS, "bookmarks", self.ao3.bookmarks)

    def import_marked_for_later(self) -> list[int]:
        return self._import(SOURCE_MARKED, "Marked for Later list", self.ao3.marked_for_later)

    def _with_login_retry(self, fn):
        """Run fn; if AO3 wants a sign-in (none yet, or the saved one expired), sign in once and run it again."""
        try:
            return fn()
        except LoginRequired:
            if self._fresh_login:
                raise  # signed in during this job already, so the page is really closed to us
            if self.ao3.logged_in_as:
                self.log("The saved AO3 sign-in has expired.")
            self.ensure_login(fresh=True)
            return fn()

    # ------------------------------------------------------------ checking

    def check(self, works: Iterable[Work], report: bool = True) -> list[Work]:
        """Read each work's page and record its chapters and update stamp."""
        checked = []
        works = list(works)
        delay = self.lib.settings.request_delay
        for i, w in enumerate(works):
            if self.cancel.is_set():
                raise Cancelled("Stopped.")
            later = self._needs_fetch(self._fetch_scope if self._fetch_scope is not None else works)
            if report:
                self.on_progress(Progress("check", i + 1, len(works), w.title, (len(works) - i + later) * delay))
            try:
                info = self._with_login_retry(lambda: self.ao3.work_info(w.id))
            except Cancelled:
                raise
            except (WorkGone, LoginRequired, AO3Error) as e:
                self.on_problem(e)
                w.error = str(e)
                w.error_kind = error_kind(e)
                self.log(str(e))
                self._changed()
                continue
            was = w.updated_at
            w.title, w.author, w.chapters = info.title, info.author, info.chapters
            w.complete, w.updated_at, w.restricted = info.complete, info.updated_at, info.restricted
            w.download_url = info.epub_url or info.html_url
            w.checked_fingerprint, w.checked_at = w.list_fingerprint, time.time()
            w.error = ""
            if was and info.updated_at > was:
                self.log(f"New update: {w.title} ({w.chapters} chapters)")
            else:
                self.log(f"Checked: {w.title} ({w.chapters} chapters)")
            checked.append(w)
            self._changed()
        return checked

    # A work in progress whose list entry shows no change is still read once a week,
    # because an edit to a chapter changes neither the chapter count nor (always) the date.
    RECHECK_AFTER = 7 * 24 * 3600

    def unchanged_on_list(self, w: Work) -> bool:
        """True when the bookmarks or Marked for Later page shows the same chapters, words and date as at the last check."""
        return bool(w.list_fingerprint and w.list_fingerprint == w.checked_fingerprint
                    and time.time() - w.checked_at < self.RECHECK_AFTER)

    def works_to_check(self) -> list[Work]:
        """New works, plus works in progress when 'keep WIPs updated' is on, unless their list entry shows no change."""
        keep = self.lib.settings.keep_wips_updated
        out, skipped = [], 0
        for w in self.lib.active():
            if not w.updated_at or w.error:
                out.append(w)
            elif keep and not w.complete:
                if self.unchanged_on_list(w):
                    skipped += 1
                else:
                    out.append(w)
        if skipped:
            self.log(f"{skipped} works in progress show no new chapters on your AO3 lists. Not reading their pages.")
        return out

    # ------------------------------------------------------------ fetching

    def fetch(self, works: Iterable[Work]) -> list[Work]:
        """Download each work that is new or changed and build its EPUB."""
        done = []
        works = [w for w in works if w.status in ("new", "update available")]
        delay = self.lib.settings.request_delay
        for i, w in enumerate(works):
            if self.cancel.is_set():
                raise Cancelled("Stopped.")
            left = len(works) - i + sum(1 for x in works[i:] if not x.download_url)
            self.on_progress(Progress("fetch", i + 1, len(works), w.title, left * delay))
            try:
                if not w.download_url:
                    self.check([w], report=False)
                    if w.error:
                        continue
                kind, data = self._with_login_retry(lambda: self.ao3.download(w.id, w.download_url))
                if kind == "html":
                    data = build_epub(parse_ao3_html(data, w.id))
            except Cancelled:
                raise
            except (AO3Error, ValueError) as e:
                self.on_problem(e)
                w.error = str(e)
                w.error_kind = error_kind(e)
                w.download_url = ""  # the link may be stale; check again next time
                self.log(f"Download failed for work {w.id}: {e}")
                self._changed()
                continue
            if not w.filename:  # keep the first name so that the reader's copy is replaced, not doubled
                w.filename = safe_filename(w.author, w.title, w.id)
            self.lib.epub_path(w).write_bytes(data)
            w.built_updated_at = w.updated_at or 1
            w.error = ""
            self.log(f"Saved: {w.filename}")
            done.append(w)
            self._changed()
        return done

    # ------------------------------------------------------------ sending

    def send(self, works: Iterable[Work] | None = None) -> list[Work]:
        pending = [
            w for w in (works if works is not None else self.lib.active())
            if w.status == "ready to send" and w.filename and self.lib.epub_path(w).exists()
        ]
        if not pending:
            self.log("Nothing new to send to the reader.")
            return []
        s = self.lib.settings
        dev = CrossPointClient(s.device_host)
        st = dev.status()
        self.log(f"Found the reader: {st.device}, CrossPoint {st.version}, {st.ip}")
        dev.ensure_dir(s.device_folder)
        sent = []
        for i, w in enumerate(pending):
            if self.cancel.is_set():
                raise Cancelled("Stopped.")
            self.log(f"Sending {w.filename}...")
            self.on_progress(Progress("send", i + 1, len(pending), w.title))
            dev.upload(s.device_folder, w.filename, self.lib.epub_path(w).read_bytes(), overwrite=True)
            w.sent_updated_at = w.built_updated_at
            sent.append(w)
            self._changed()
        self.log(f"Sent {len(sent)} book(s) to {s.device_folder} on the reader.")
        return sent

    # ------------------------------------------------------------ all

    def sync(self, send: bool = True) -> None:
        """Read the imported lists again, check works, fetch what changed, then send."""
        if self.lib.settings.follow_bookmarks:
            self.import_bookmarks()
        if self.lib.settings.follow_marked:
            self.import_marked_for_later()
        self._fetch_scope = self.lib.active()
        try:
            self.check(self.works_to_check())
        finally:
            self._fetch_scope = None
        self.fetch(self.lib.active())
        if send:
            self.send()
