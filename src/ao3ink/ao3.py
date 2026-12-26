"""Archive of Our Own client.

AO3 has no API, so this reads its HTML pages. Each parse_* function takes HTML
and returns data, so the tests need no network.

AO3 rate limits clients hard (HTTP 429 "bot servers are currently overloaded"),
so every request goes through one throttle that waits between requests and
backs off on 429, on server errors, and on "busy" pages that come back as 200.

Some of the page states and markers here follow what two older AO3 tools learned
(FanFicFare and ao3downloader); the code is our own.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE = "https://archiveofourown.org"
USER_AGENT = "ao3ink/0.1 (personal e-reader sync)"

logger = logging.getLogger("ao3ink.ao3")


class AO3Error(Exception):
    pass


class LoginRequired(AO3Error):
    """The page is for logged-in users only."""


class LoginFailed(AO3Error):
    pass


class WorkGone(AO3Error):
    """The work does not exist or was deleted."""


class Cancelled(AO3Error):
    pass


class WorkHidden(AO3Error):
    """AO3 shows the work to nobody right now (a challenge not revealed yet), or not to this account."""


class AuthorNotFound(AO3Error):
    """AO3 has no user by that name."""


class AO3Busy(AO3Error):
    """AO3 asked us to wait longer than this client is allowed to wait."""

    def __init__(self, seconds: float):
        self.seconds = seconds
        super().__init__(f"AO3 is busy and asked us to wait {int(seconds)} seconds.")


# ---------------------------------------------------------------- URL helpers

_WORK_RE = re.compile(r"/works/(\d+)")
_SERIES_RE = re.compile(r"/series/(\d+)")


AO3_HOSTS = ("archiveofourown.org", "ao3.org", "archiveofourown.com", "archiveofourown.net")
_HOST_RE = re.compile(r"^(?:https?://)?([^/\s]+\.[A-Za-z]{2,})(?::\d+)?/", re.I)


def is_ao3_host(host: str) -> bool:
    host = host.lower().split(":")[0]
    return any(host == h or host.endswith("." + h) for h in AO3_HOSTS)


def parse_ref(text: str) -> tuple[str, int] | None:
    """Turn a pasted link or a bare number into ("work"|"series", id). Links to other sites give None."""
    text = text.strip()
    if not text:
        return None
    if text.isdigit():
        return ("work", int(text))
    if (m := _HOST_RE.match(text)) and not is_ao3_host(m.group(1)):
        return None
    if m := _SERIES_RE.search(text):
        return ("series", int(m.group(1)))
    if m := _WORK_RE.search(text):
        return ("work", int(m.group(1)))
    return None


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


# Pages that come back with HTTP 200 but hold no data: a Cloudflare check, or
# AO3's own "503" page. Reading one as data gives "your list is empty" or
# "AO3 changed its layout", which are both wrong. So the client waits and asks again.
_BUSY_TITLES = ("just a moment", "attention required", "access denied")
_BUSY_MARKERS = ('id="challenge-error-text"', 'id="cf-wrapper"', "_cf_chl_opt", "cf-browser-verification",
                 'class="heading">Error 503 - Service unavailable')
_TITLE_RE = re.compile(r"<title[^>]*>\s*(.*?)\s*</title>", re.I | re.S)


def page_is_busy(html: str) -> bool:
    """True for a 'busy' page that AO3 or its Cloudflare front sends with status 200."""
    head = html[:20000]
    title = (m.group(1).lower() if (m := _TITLE_RE.search(head)) else "")
    if title.startswith(_BUSY_TITLES):
        return True
    return any(marker in head for marker in _BUSY_MARKERS)


def work_page_state(html: str) -> tuple[str, str | None]:
    """Name the kind of page AO3 sent for a work.

    Returns (state, link): "work" (a normal work page), "adult" (the content
    warning; link goes on to the work), "locked" (signed-in users only),
    "gone" (deleted), "unrevealed" (in a challenge, not revealed yet),
    "forbidden" (AO3 does not let this account see it), or "unknown".
    """
    soup = _soup(html)
    if soup.select_one("h2.title.heading") is not None:
        return ("work", None)
    main = soup.select_one("#main")
    main_classes = main.get("class", []) if main else []
    text = soup.get_text(" ", strip=True)
    if "error-404" in main_classes or "Sorry, we couldn't find the work" in text:
        return ("gone", None)
    if "sessions-new" in main_classes or "only available to registered users" in text:
        return ("locked", None)
    if soup.select_one("p.caution") is not None:
        for a in soup.select("ul.actions a[href]"):
            if "view_adult=true" in a["href"]:
                return ("adult", urljoin(BASE, a["href"]))
    if "will be revealed soon" in text or any(
            n.select_one("a[href^='/collections/']") for n in soup.select("p.notice")):
        return ("unrevealed", None)
    for flash in soup.select("div.flash.error, div.flash.notice"):
        if "permission" in flash.get_text():
            return ("forbidden", None)
    return ("unknown", None)


# -------------------------------------------------------------------- parsers

@dataclass
class WorkInfo:
    id: int
    title: str
    author: str
    chapters: str
    complete: bool
    updated_at: int
    html_url: str
    epub_url: str | None
    restricted: bool = False


def _chapters_complete(chapters: str) -> bool:
    done, _, total = chapters.partition("/")
    return total.strip().isdigit() and done.strip() == total.strip()


def parse_work_page(html: str, work_id: int) -> WorkInfo:
    soup = _soup(html)
    title_el = soup.select_one("h2.title.heading")
    if title_el is None:
        raise AO3Error(f"Work {work_id}: the page has no work title. AO3 may have changed its layout.")
    restricted = title_el.find("img", alt=re.compile("Restricted", re.I)) is not None
    title = title_el.get_text(" ", strip=True)
    authors = [a.get_text(strip=True) for a in soup.select("h3.byline a[rel=author]")]
    author = ", ".join(authors) or (soup.select_one("h3.byline").get_text(strip=True) if soup.select_one("h3.byline") else "Anonymous")
    chapters_el = soup.select_one("dl.stats dd.chapters") or soup.select_one("dd.chapters")
    chapters = chapters_el.get_text(strip=True) if chapters_el else "1/1"

    html_url = epub_url = None
    for a in soup.select("li.download a[href]"):
        href = a["href"]
        label = a.get_text(strip=True).upper()
        if "/downloads/" not in href:
            continue
        if label == "EPUB" or href.split("?")[0].endswith(".epub"):
            epub_url = urljoin(BASE, href)
        elif label == "HTML" or href.split("?")[0].endswith(".html"):
            html_url = urljoin(BASE, href)
    if html_url is None and epub_url is None:
        raise AO3Error(f"Work {work_id}: the page has no download link.")
    stamp_src = epub_url or html_url
    stamp = parse_qs(urlparse(stamp_src).query).get("updated_at", ["0"])[0]
    return WorkInfo(
        id=work_id,
        title=title,
        author=author,
        chapters=chapters,
        complete=_chapters_complete(chapters),
        updated_at=int(stamp) if stamp.isdigit() else 0,
        html_url=html_url or "",
        epub_url=epub_url,
        restricted=restricted,
    )


@dataclass
class ListPage:
    work_ids: list[int] = field(default_factory=list)
    series_ids: list[int] = field(default_factory=list)
    next_url: str | None = None
    # work id -> "chapters|words|date" as the list shows it. When this is the same as at
    # the last check, the work has no new chapter, so its own page need not be read.
    fingerprints: dict[int, str] = field(default_factory=dict)


def blurb_fingerprint(item) -> str:
    """'chapters|words|date' from one work's entry on a list page, or "" if the entry has no stats."""
    ch = item.select_one("dl.stats dd.chapters")
    words = item.select_one("dl.stats dd.words")
    date = item.select_one("div.header p.datetime") or item.select_one("p.datetime")
    if ch is None or words is None or date is None:
        return ""
    return "|".join(x.get_text(strip=True) for x in (ch, words, date))


def parse_list_page(html: str) -> ListPage:
    """Parse a bookmarks, Marked for Later, or series page."""
    soup = _soup(html)
    page = ListPage()
    items = soup.select("li.bookmark, li.reading, li.work.blurb, ul.series li.work")
    if not items:
        items = soup.select("li[role=article]")
    for item in items:
        link = item.select_one("h4.heading a[href]")
        if link is None:  # "This has been deleted" blurbs have no link
            continue
        ref = parse_ref(link["href"])
        if ref is None:
            continue
        kind, num = ref
        target = page.work_ids if kind == "work" else page.series_ids
        if num not in target:
            target.append(num)
        if kind == "work" and (fp := blurb_fingerprint(item)):
            page.fingerprints[num] = fp
    nxt = soup.select_one("ol.pagination li.next a[href]") or soup.select_one("ol.pagination a[rel=next]")
    if nxt is not None:
        page.next_url = urljoin(BASE, nxt["href"])
    return page


_AUTHOR_RE = re.compile(r"/users/([^/?#\s]+)(?:/pseuds/([^/?#\s]+))?")
_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


def parse_author_ref(text: str) -> tuple[str, str | None] | None:
    """Turn an author's name or any link to their AO3 pages into (user, pseud or None)."""
    text = text.strip().lstrip("@")
    if not text:
        return None
    if m := _AUTHOR_RE.search(text):
        return (unquote(m.group(1)), unquote(m.group(2)) if m.group(2) else None)
    if " (" in text and text.endswith(")"):  # AO3 shows a pseud as "Pseud (user)"
        pseud, user = text[:-1].split(" (", 1)
        if _NAME_RE.match(user.strip()):
            return (user.strip(), pseud.strip())
    if _NAME_RE.match(text):
        return (text, None)
    return None


@dataclass
class Blurb:
    """One work as AO3 lists it on an author's page."""
    id: int
    title: str
    authors: str
    fandoms: str
    words: int
    chapters: str
    complete: bool
    updated: str          # the date AO3 shows, e.g. "22 Dec 2026"
    summary: str
    restricted: bool = False


@dataclass
class BlurbPage:
    works: list[Blurb] = field(default_factory=list)
    next_url: str | None = None
    page: int = 1
    pages: int = 1       # how many pages AO3 says there are


def parse_blurb_page(html: str) -> BlurbPage:
    soup = _soup(html)
    out = BlurbPage()
    for li in soup.select("li.work.blurb[role=article], li.work.blurb"):
        link = li.select_one("div.header h4.heading a[href^='/works/']") or li.select_one("h4.heading a[href*='/works/']")
        if link is None:  # a hidden or "mystery" work
            continue
        ref = parse_ref(link["href"])
        if ref is None or ref[0] != "work":
            continue
        authors = ", ".join(a.get_text(strip=True) for a in li.select("h4.heading a[rel=author]")) or "Anonymous"
        fandoms = ", ".join(a.get_text(strip=True) for a in li.select("h5.fandoms a.tag"))
        words_el = li.select_one("dl.stats dd.words")
        words = int(re.sub(r"\D", "", words_el.get_text()) or 0) if words_el else 0
        ch_el = li.select_one("dl.stats dd.chapters")
        chapters = ch_el.get_text(strip=True) if ch_el else "1/1"
        date_el = li.select_one("p.datetime")
        summary_el = li.select_one("blockquote.summary")
        work = Blurb(
            id=ref[1],
            title=link.get_text(" ", strip=True),
            authors=authors,
            fandoms=fandoms,
            words=words,
            chapters=chapters,
            complete=_chapters_complete(chapters),
            updated=date_el.get_text(strip=True) if date_el else "",
            summary=summary_el.get_text("\n", strip=True) if summary_el else "",
            restricted=li.find("img", alt=re.compile("Restricted", re.I)) is not None,
        )
        if all(w.id != work.id for w in out.works):
            out.works.append(work)
    pag = soup.select_one("ol.pagination")
    if pag is not None:
        nums = [int(t) for t in (x.get_text(strip=True) for x in pag.select("li a, li span")) if t.isdigit()]
        cur = pag.select_one("li span.current, li .current")
        out.page = int(cur.get_text(strip=True)) if cur and cur.get_text(strip=True).isdigit() else 1
        out.pages = max(nums + [out.page])
        nxt = pag.select_one("li.next a[href]") or pag.select_one("a[rel=next]")
        if nxt is not None:
            out.next_url = urljoin(BASE, nxt["href"])
    return out


def parse_login_token(html: str) -> str:
    soup = _soup(html)
    el = soup.select_one("form#new_user input[name=authenticity_token]") or soup.select_one(
        "input[name=authenticity_token]"
    )
    if el is None or not el.get("value"):
        raise AO3Error("The login page has no authenticity_token.")
    return el["value"]


def page_is_logged_in(html: str) -> bool:
    soup = _soup(html)
    body = soup.find("body")
    classes = body.get("class", []) if body else []
    return "logged-in" in classes


# --------------------------------------------------------------------- client

class AO3Client:
    def __init__(
        self,
        delay: float = 12.0,
        cookies: list[dict] | None = None,
        cancel: threading.Event | None = None,
        log: Callable[[str], None] = lambda _msg: None,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] | None = None,
        on_wait: Callable[[float], None] = lambda _seconds: None,
        max_wait: float | None = None,
        attempts: int = 5,
        timeout: float | tuple[float, float] = (10, 90),
    ):
        self.delay = delay
        self.cancel = cancel or threading.Event()
        self.log = log
        self.on_wait = on_wait  # called with the seconds when AO3 tells us to back off
        self.max_wait = max_wait  # wait longer than this and AO3Busy is raised instead
        self.attempts = attempts
        self.timeout = timeout  # (connect, read) seconds
        self.http = session or requests.Session()
        self.http.headers["User-Agent"] = USER_AGENT
        self._sleep_fn = sleep
        self._last = 0.0
        self.logged_in_as: str | None = None
        for c in cookies or []:
            self.http.cookies.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))

    # -- throttle

    def _sleep(self, seconds: float) -> None:
        if self._sleep_fn is not None:
            self._sleep_fn(seconds)
            return
        if self.cancel.wait(seconds):
            raise Cancelled("Stopped.")

    def _throttle(self) -> None:
        if self.cancel.is_set():
            raise Cancelled("Stopped.")
        wait = self._last + self.delay - time.monotonic()
        if wait > 0:
            self._sleep(wait)
        self._last = time.monotonic()

    # Statuses worth asking again after a pause: too many requests, and server or Cloudflare trouble.
    RETRY_STATUSES = {429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 530}

    def request(self, method: str, url: str, check_busy: bool = True, **kw) -> requests.Response:
        kw.setdefault("timeout", self.timeout)
        where = urlparse(url).path  # no query string, never the form data
        r = None
        timeouts = 0
        server_errors = 0
        for attempt in range(self.attempts):
            self._throttle()
            started = time.monotonic()
            try:
                r = self.http.request(method, url, **kw)
            except requests.RequestException as e:
                logger.warning("%s %s failed after %.1fs: %s", method, where, time.monotonic() - started, type(e).__name__)
                # AO3 is sometimes very slow. Reading a page again is safe; sending a form again is not.
                # A page that times out twice rarely answers on a third try, so give up after one retry.
                timeouts += isinstance(e, requests.Timeout)
                if isinstance(e, requests.Timeout) and method == "GET" and timeouts < 2 and attempt + 1 < self.attempts:
                    self.log("AO3 is very slow and did not answer in time. Trying once more.")
                    continue
                raise
            logger.info("%s %s -> %s in %.1fs", method, where, r.status_code, time.monotonic() - started)
            busy_page = (check_busy and method == "GET" and r.status_code == 200
                         and "html" in r.headers.get("Content-Type", "text/html") and page_is_busy(r.text))
            if r.status_code in self.RETRY_STATUSES or busy_page:
                if method != "GET" and r.status_code != 429:
                    return r  # a form may have gone through; do not send it twice
                what = "a busy page" if busy_page else f"HTTP {r.status_code}"
                retry = r.headers.get("Retry-After", "")
                if r.status_code in (429, 503) or busy_page:
                    wait = int(retry) if retry.isdigit() else 60 * (attempt + 1)
                else:  # 500, 502, 504, Cloudflare 52x: a short pause, and only twice
                    server_errors += 1
                    if server_errors > 2:
                        return r
                    wait = int(retry) if retry.isdigit() else 30 * server_errors
                wait = min(wait, 900)
                logger.warning("AO3 sent %s; waiting %ss (Retry-After=%r)", what, wait, retry)
                if self.max_wait is not None and wait > self.max_wait:
                    raise AO3Busy(wait)
                if r.status_code == 429 or busy_page or r.status_code == 503:
                    self.log(f"AO3 asks us to slow down ({what}). Waiting {wait} s.")
                else:
                    self.log(f"AO3 had a problem ({what}). Waiting {wait} s, then trying again.")
                self.on_wait(wait)
                self._sleep(wait)
                continue
            return r
        if r is not None and r.status_code == 200:  # busy pages to the end
            raise AO3Error("AO3 kept sending a 'please wait' page. Try again later.")
        raise AO3Error(f"AO3 kept refusing requests (HTTP {r.status_code}). Try again later.")

    def get(self, url: str, **kw) -> requests.Response:
        return self.request("GET", url, **kw)

    def cookies(self) -> list[dict]:
        return [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path} for c in self.http.cookies]

    # -- login

    def _login_token(self) -> str:
        """AO3's small token page answers faster than the whole sign-in page; use that page if it fails."""
        try:
            r = self.get(f"{BASE}/token_dispenser.json", check_busy=False)
            if r.ok and (token := json.loads(r.text).get("token")):
                return token
        except (ValueError, AttributeError, requests.RequestException) as e:
            logger.info("token page did not work (%s); reading the sign-in page", type(e).__name__)
        return parse_login_token(self.get(f"{BASE}/users/login").text)

    def login(self, username: str, password: str) -> None:
        token = self._login_token()
        r = self.request(
            "POST",
            f"{BASE}/users/login",
            data={
                "authenticity_token": token,
                "user[login]": username,
                "user[password]": password,
                "user[remember_me]": "1",
                "commit": "Log In",
            },
            allow_redirects=False,
        )
        if r.status_code not in (301, 302, 303) or "/users/login" in r.headers.get("Location", ""):
            raise LoginFailed("AO3 did not accept the username or password.")
        # Send the session cookies to download.archiveofourown.org too.
        for c in list(self.http.cookies):
            if c.domain.lstrip(".") == "archiveofourown.org" and not c.domain.startswith("."):
                self.http.cookies.set(c.name, c.value, domain=".archiveofourown.org", path=c.path)
        self.logged_in_as = username

    def check_login(self, username: str) -> bool:
        r = self.get(f"{BASE}/users/{username}")
        ok = page_is_logged_in(r.text)
        self.logged_in_as = username if ok else None
        return ok

    # -- works

    def work_info(self, work_id: int) -> WorkInfo:
        r = self.get(f"{BASE}/works/{work_id}", params={"view_adult": "true"})
        if r.status_code == 404:
            raise WorkGone(f"Work {work_id} does not exist or was deleted.")
        if "/users/login" in r.url:
            raise LoginRequired(f"Work {work_id} is for logged-in AO3 users only.")
        r.raise_for_status()
        state, link = work_page_state(r.text)
        if state == "adult" and link:  # the content warning came back; follow its "Proceed" link once
            r = self.get(link)
            r.raise_for_status()
            state, _ = work_page_state(r.text)
        if state == "gone":
            raise WorkGone(f"Work {work_id} does not exist or was deleted.")
        if state == "locked":
            raise LoginRequired(f"Work {work_id} is for logged-in AO3 users only.")
        if state == "unrevealed":
            raise WorkHidden(f"Work {work_id} is part of a challenge and stays hidden until the reveal.")
        if state == "forbidden":
            raise WorkHidden(f"AO3 does not let this account see work {work_id} right now.")
        return parse_work_page(r.text, work_id)

    def download(self, work_id: int, url: str) -> tuple[str, bytes]:
        """Return ("epub", bytes) or ("html", bytes) from a work's download link."""
        kind = "epub" if urlparse(url).path.endswith(".epub") else "html"
        r = self.get(url, check_busy=False)  # the story text itself may contain any words
        if "/users/login" in r.url:
            raise LoginRequired(f"Work {work_id} is for logged-in AO3 users only.")
        if r.status_code == 404:
            raise WorkGone(f"Work {work_id}: AO3 has no download at {url}.")
        r.raise_for_status()
        if kind == "epub" and not r.content.startswith(b"PK"):
            raise AO3Error(f"Work {work_id}: the download is not an EPUB file.")
        if kind == "html" and b'id="chapters"' not in r.content:
            raise AO3Error(f"Work {work_id}: the download is not an AO3 story file.")
        return kind, r.content

    # -- lists

    def _check_signed_in(self, r: requests.Response) -> None:
        """A list page still loads after AO3 signs us out, but without private items. Catch that."""
        if "/users/login" in r.url:
            raise LoginRequired("Log in to AO3 to read this list.")
        if self.logged_in_as and r.ok and not page_is_logged_in(r.text):
            raise LoginRequired("AO3 signed the app out.")

    def _walk(self, url: str, params: dict | None = None) -> ListPage:
        found = ListPage()
        page_no = 0
        while url:
            page_no += 1
            r = self.get(url, params=params)
            params = None  # the next link carries its own query
            self._check_signed_in(r)
            r.raise_for_status()
            page = parse_list_page(r.text)
            for w in page.work_ids:
                if w not in found.work_ids:
                    found.work_ids.append(w)
            for s in page.series_ids:
                if s not in found.series_ids:
                    found.series_ids.append(s)
            found.fingerprints.update(page.fingerprints)
            self.log(f"Read page {page_no}: {len(page.work_ids)} works.")
            url = page.next_url
        return found

    def author_works(self, user: str, pseud: str | None = None,
                     on_page: Callable[[BlurbPage], None] = lambda _p: None) -> list[Blurb]:
        """Every work AO3 lists on an author's page (or one pseud's page), newest first."""
        path = f"/users/{quote(user)}/pseuds/{quote(pseud)}/works" if pseud else f"/users/{quote(user)}/works"
        url: str | None = f"{BASE}{path}"
        works: list[Blurb] = []
        while url:
            r = self.get(url, params={"view_adult": "true"} if url.endswith("/works") else None)
            if r.status_code == 404:
                raise AuthorNotFound(f"AO3 has no author called {user}" + (f" ({pseud})" if pseud else "") + ".")
            self._check_signed_in(r)
            r.raise_for_status()
            page = parse_blurb_page(r.text)
            works += [w for w in page.works if all(x.id != w.id for x in works)]
            on_page(page)
            url = page.next_url
        return works

    def series(self, series_id: int) -> ListPage:
        return self._walk(f"{BASE}/series/{series_id}")

    def series_work_ids(self, series_id: int) -> list[int]:
        return self.series(series_id).work_ids

    def bookmarks(self, username: str) -> ListPage:
        return self._walk(f"{BASE}/users/{username}/bookmarks")

    def marked_for_later(self, username: str) -> ListPage:
        return self._walk(f"{BASE}/users/{username}/readings", {"show": "to-read"})
