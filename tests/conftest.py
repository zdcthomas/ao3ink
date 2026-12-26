"""Fake AO3 and fake CrossPoint servers, so the tests need no network and no reader."""
from __future__ import annotations

import json
import threading
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

FIX = Path(__file__).parent / "fixtures"


def _serve(handler_cls):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


# ----------------------------------------------------------------- AO3

class FakeAO3State:
    def __init__(self):
        self.password = "right-password"
        self.throttle_next = 0      # answer this many requests with 429 first
        self.retry_after = "0"      # the Retry-After header on those 429s
        self.slow = 0.0             # seconds to stall every answer
        self.empty_lists = False    # bookmarks and Marked for Later come back empty
        self.slow_next = 0          # stall only this many answers by slow_once seconds
        self.slow_once = 0.0
        self.updated_at = {4242: 1790000000, 5000: 1790000500, 6000: 1790000600, 7001: 1790000700, 7003: 1790000900}
        self.requests: list[str] = []
        self.no_token_page = False    # the token page fails, so sign-in reads the login page
        self.busy_pages = 0           # answer this many requests with a Cloudflare "Just a moment" page
        self.public_lists = False     # signed-out bookmarks show the public part instead of a redirect
        self.later_date = "01 Dec 2026"   # the date on the Marked for Later entry of work 6000
        self.special_pages: dict[int, str] = {}  # work id -> fixture state_<kind>.html
        self.adult_needs_click = False


def make_ao3_handler(state: FakeAO3State, base_holder: dict):
    work_page = (FIX / "work_page.html").read_text()
    download = (FIX / "download_multi.html").read_bytes()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _logged_in(self) -> bool:
            return "_otwarchive_session=ok" in (self.headers.get("Cookie") or "")

        def _send(self, code: int, body: bytes | str = b"", headers: dict | None = None):
            if isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, where: str, extra: dict | None = None):
            self._send(302, b"", {"Location": base_holder["base"] + where, **(extra or {})})

        def do_GET(self):
            state.requests.append(self.path)
            if state.slow or state.slow_next:
                import time
                if state.slow_next:
                    state.slow_next -= 1
                    time.sleep(state.slow_once)
                else:
                    time.sleep(state.slow)
            if state.throttle_next:
                state.throttle_next -= 1
                return self._send(429, "The bot servers are currently overloaded", {"Retry-After": state.retry_after})
            u = urlparse(self.path)
            q = parse_qs(u.query)
            p = u.path
            body_cls = "logged-in" if self._logged_in() else "logged-out"
            if p == "/users/login":
                return self._send(200, '<html><body class="logged-out"><form id="new_user" action="/users/login">'
                                       '<input name="authenticity_token" value="tok123"/></form></body></html>')
            if p == "/users/me":
                return self._send(200, f'<html><body class="{body_cls}"></body></html>')
            if p == "/token_dispenser.json":
                if state.no_token_page:
                    return self._send(404, "nope")
                return self._send(200, '{"token":"tok123"}', {"Content-Type": "application/json"})
            if state.busy_pages:
                state.busy_pages -= 1
                return self._send(200, "<html><head><title>Just a moment...</title></head><body></body></html>")
            if p in ("/users/me/bookmarks", "/users/me/readings"):
                if not self._logged_in() and state.public_lists and p.endswith("bookmarks"):
                    # what AO3 does after a silent sign-out: the public part of the list, signed out
                    return self._send(200, (FIX / "bookmarks_p2.html").read_text().replace("logged-in", "logged-out"))
                if not self._logged_in():
                    return self._redirect("/users/login")
                if state.empty_lists:
                    return self._send(200, '<html><body class="logged-in"><div id="main"><h2>List</h2></div></body></html>')
                if p.endswith("readings"):
                    assert q.get("show") == ["to-read"]
                    return self._send(200, f'<html><body class="{body_cls}"><ol class="reading work index group">'
                                           '<li class="reading work blurb group" role="article"><div class="header module">'
                                           '<h4 class="heading"><a href="/works/6000">Later</a></h4>'
                                           f'<p class="datetime">{state.later_date}</p></div><dl class="stats">'
                                           '<dd class="words">900</dd><dd class="chapters">2/?</dd></dl></li></ol></body></html>')
                page = q.get("page", ["1"])[0]
                return self._send(200, (FIX / f"bookmarks_p{page}.html").read_bytes())
            if p == "/users/testauthor/works" or p == "/users/testauthor/pseuds/Other/works":
                page = q.get("page", ["1"])[0]
                return self._send(200, (FIX / f"author_p{page}.html").read_bytes())
            if p.startswith("/users/") and p.endswith("/works"):
                return self._send(404, "Error 404")
            if p == "/series/9":
                return self._send(200, f'<html><body class="{body_cls}"><ul class="series work index group">'
                                       '<li class="work blurb group" role="article"><h4 class="heading">'
                                       '<a href="/works/4242">x</a></h4></li>'
                                       '<li class="work blurb group" role="article"><h4 class="heading">'
                                       '<a href="/works/6000">y</a></h4></li></ul></body></html>')
            if p.startswith("/works/"):
                wid = int(p.split("/")[2])
                if wid in state.special_pages:
                    kind = state.special_pages[wid]
                    if kind == "adult" and q.get("view_adult") == ["true"] and state.adult_needs_click:
                        state.adult_needs_click = False
                        return self._send(200, (FIX / "state_adult.html").read_text())
                    if kind != "adult":
                        return self._send(200, (FIX / f"state_{kind}.html").read_text())
                if wid not in state.updated_at:
                    return self._send(404, "Error 404")
                if wid == 5000 and not self._logged_in():
                    return self._redirect("/users/login?restricted=true")
                html = work_page.replace("4242", str(wid)).replace("1790000000", str(state.updated_at[wid]))
                return self._send(200, html)
            if p.startswith("/downloads/"):
                wid = int(p.split("/")[2])
                if wid == 5000 and not self._logged_in():
                    return self._redirect("/users/login")
                return self._send(200, download.replace(b"4242", str(wid).encode()))
            return self._send(404, "nope")

        def do_POST(self):
            state.requests.append("POST " + self.path)
            n = int(self.headers.get("Content-Length", 0))
            form = parse_qs(self.rfile.read(n).decode())
            if self.path == "/users/login":
                ok = (form.get("authenticity_token") == ["tok123"]
                      and form.get("user[password]") == [state.password])
                if ok:
                    return self._redirect("/", {"Set-Cookie": "_otwarchive_session=ok; path=/"})
                return self._send(200, "<html><body class='logged-out'>bad</body></html>")
            return self._send(404, "nope")

    return H


@pytest.fixture
def fake_ao3(monkeypatch):
    from ao3ink import ao3

    state = FakeAO3State()
    holder: dict = {}
    srv, base = _serve(make_ao3_handler(state, holder))
    holder["base"] = base
    monkeypatch.setattr(ao3, "BASE", base)
    yield state
    srv.shutdown()


# ----------------------------------------------------------- CrossPoint

class FakeReader:
    def __init__(self):
        self.files: dict[str, bytes] = {}   # "/AO3/x.epub" -> bytes
        self.dirs: set[str] = {"/"}


def make_reader_handler(dev: FakeReader):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body):
            if not isinstance(body, (bytes, str)):
                body = json.dumps(body)
            if isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/api/status":
                return self._send(200, {"version": "2.0.0", "device": "X4", "ip": "127.0.0.1", "mode": "STA"})
            if u.path == "/api/files":
                path = q.get("path", ["/"])[0].rstrip("/") or "/"
                prefix = "" if path == "/" else path
                out = [{"name": d.rsplit("/", 1)[1], "isDirectory": True}
                       for d in dev.dirs if d != "/" and d.rsplit("/", 1)[0] == prefix]
                out += [{"name": f.rsplit("/", 1)[1], "isDirectory": False}
                        for f in dev.files if f.rsplit("/", 1)[0] == prefix]
                return self._send(200, out)
            return self._send(404, "nope")

        def do_POST(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            n = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(n)
            if u.path == "/mkdir":
                form = parse_qs(raw.decode())
                parent = form["path"][0].rstrip("/")
                dev.dirs.add(f"{parent}/{form['name'][0]}")
                return self._send(200, "Folder created")
            if u.path == "/upload":
                folder = q.get("path", ["/"])[0].rstrip("/")
                if (folder or "/") not in dev.dirs:
                    return self._send(400, "ERROR:Failed to create file")
                msg = BytesParser(policy=HTTP).parsebytes(
                    b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw)
                part = next(msg.iter_parts())
                name = part.get_filename()
                full = f"{folder}/{name}"
                if full in dev.files and q.get("overwrite", [""])[0] not in ("1", "true"):
                    return self._send(400, f"File already exists: {name}")
                dev.files[full] = part.get_payload(decode=True)
                return self._send(200, f"File uploaded successfully: {name}")
            return self._send(404, "nope")

    return H


@pytest.fixture
def fake_reader():
    dev = FakeReader()
    srv, base = _serve(make_reader_handler(dev))
    dev.base = base
    yield dev
    srv.shutdown()


@pytest.fixture
def lib(tmp_path):
    from ao3ink.library import Library

    lib = Library(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    lib.settings.request_delay = 0
    lib.settings.ao3_username = "me"
    return lib


@pytest.fixture(autouse=True)
def no_keychain(monkeypatch):
    """Never touch the real system keychain in tests."""
    from ao3ink import secrets

    store: dict = {}
    monkeypatch.setattr(secrets, "get_password", lambda u: store.get(u))
    monkeypatch.setattr(secrets, "set_password", lambda u, p: store.__setitem__(u, p) or True)
    monkeypatch.setattr(secrets, "delete_password", lambda u: store.pop(u, None))
    return store
