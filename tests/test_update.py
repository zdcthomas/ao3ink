"""The app updates itself: find a release, check the file, swap the app, start again."""
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import ao3ink
from ao3ink import update

find_newer = update.find_newer  # the real one, for tests that replace it


class Feed:
    """A release feed like the one of GitHub, with one file per kind of Mac."""

    def __init__(self):
        self.tag, self.data, self.code = "v9.8.7", b"disk image" * 50_000, 200
        self.served: bytes | None = None  # what the download really gives, when it is not self.data
        self.digest: str | None = "sha256:" + hashlib.sha256(self.data).hexdigest()
        self.gate = threading.Event()
        self.gate.set()
        feed = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/latest":
                    body, code = json.dumps(feed.json()).encode(), feed.code
                else:
                    feed.gate.wait(10)
                    body, code = feed.data if feed.served is None else feed.served, 200
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.url = self.base + "/latest"

    def json(self):
        return {"tag_name": self.tag, "assets": [
            {"name": f"AO3-Ink-9.8.7-{label}.dmg", "size": len(self.data), "digest": self.digest,
             "browser_download_url": f"{self.base}/{label}.dmg"} for label in ("Apple-Silicon", "Intel")]}


@pytest.fixture
def feed():
    f = Feed()
    yield f
    f.gate.set()
    f.srv.shutdown()


@pytest.fixture
def mac(monkeypatch, tmp_path):
    """Pretend to be the Mac app, installed in a folder of the test."""
    app = make_app(tmp_path / "Applications" / "AO3 Ink.app", "0.0.1")
    monkeypatch.setattr(update, "install_kind", lambda: "mac-app")
    monkeypatch.setattr(update, "bundle_path", lambda: app)
    monkeypatch.setattr(update, "download_folder", lambda: tmp_path / "cache")
    monkeypatch.setattr(update.platform, "machine", lambda: "arm64")
    return app


def make_app(app: Path, version: str, bundle_id: str = update.BUNDLE_ID) -> Path:
    exe = app / "Contents" / "MacOS" / "AO3 Ink"
    exe.parent.mkdir(parents=True)
    exe.write_text(f"#!/bin/sh\necho {version}\n")
    exe.chmod(0o755)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(
        {"CFBundleIdentifier": bundle_id, "CFBundleExecutable": "AO3 Ink"}))
    return app


def said_version(app: Path) -> str:
    return subprocess.run([app / "Contents" / "MacOS" / "AO3 Ink"], capture_output=True, text=True).stdout.strip()


def fake_mac_tools(monkeypatch, source: Path):
    """Stand in for hdiutil, ditto and codesign; the program in the app itself is really run."""
    real, seen = update._run, []

    def run(*cmd, timeout=180):
        tool = Path(str(cmd[0])).name
        seen.append(tool)
        if cmd[1:2] == ("detach",):
            (cmd[2] / "Applications").unlink()
            shutil.rmtree(cmd[2] / "AO3 Ink.app")
            return ""
        if tool == "hdiutil":
            mount = Path(cmd[cmd.index("-mountpoint") + 1])
            os.symlink("/Applications", mount / "Applications")
            subprocess.run(["cp", "-R", source, mount / "AO3 Ink.app"], check=True)
            return ""
        if tool == "ditto":
            subprocess.run(["cp", "-R", f"{cmd[1]}/.", cmd[2]], check=True)
            return ""
        return "" if tool == "codesign" else real(*cmd, timeout=timeout)

    monkeypatch.setattr(update, "_run", run)
    return seen


# ------------------------------------------------------------------ check

@pytest.mark.parametrize("text, want", [
    ("v0.10.2", (0, 10, 2)), ("1.0", (1, 0)), ("v1.0-rc1", None), ("", None), ("nightly", None)])
def test_parse_version(text, want):
    assert update.parse_version(text) == want


@pytest.mark.parametrize("tag, current, newer", [
    ("v0.10.0", "0.9.0", True), ("v0.2.0", "0.2.0", False), ("v0.1.0", "0.2.0", False), ("v0.3.0-rc1", "0.2.0", False)])
def test_only_a_newer_release_counts(feed, tag, current, newer):
    feed.tag = tag
    assert bool(update.find_newer(feed.url, current, kind="pipx")) is newer


def test_no_release_yet(feed):
    feed.code = 404
    assert update.find_newer(feed.url, "0.1.0") is None


def test_each_mac_gets_its_own_file(feed, monkeypatch):
    for machine, label in (("arm64", "Apple-Silicon"), ("x86_64", "Intel")):
        monkeypatch.setattr(update.platform, "machine", lambda m=machine: m)
        assert update.find_newer(feed.url, "0.1.0", kind="mac-app").url.endswith(f"/{label}.dmg")


def test_a_release_without_a_checksum_is_refused(feed, mac):
    feed.digest = None
    with pytest.raises(update.UpdateError, match="checksum"):
        update.find_newer(feed.url)


def test_the_real_feed_may_only_name_files_of_this_project(feed, mac, monkeypatch):
    monkeypatch.setattr(update, "FEED", feed.url)
    with pytest.raises(update.UpdateError, match="outside this project"):
        update.find_newer(feed.url)


# --------------------------------------------------------------- download

def test_download_is_checked_and_reports_progress(feed, mac, tmp_path):
    seen = []
    path = update.download(update.find_newer(feed.url), tmp_path / "d", seen.append)
    assert path.read_bytes() == feed.data
    assert seen == sorted(set(seen)) and seen[-1] == 100


@pytest.mark.parametrize("served", [b"evil image" * 50_000, b"disk image", b"disk image" * 50_001])
def test_a_wrong_download_is_thrown_away(feed, mac, tmp_path, served):
    feed.served = served
    with pytest.raises(update.UpdateError, match="damaged"):
        update.download(update.find_newer(feed.url), tmp_path / "d")
    assert not list((tmp_path / "d").iterdir())


def test_download_can_be_stopped(feed, mac, tmp_path):
    stop = threading.Event()
    stop.set()
    with pytest.raises(update.UpdateStopped):
        update.download(update.find_newer(feed.url), tmp_path / "d", stop=stop)
    assert not list((tmp_path / "d").iterdir())


# ---------------------------------------------------------------- install

def test_the_mac_app_is_replaced(feed, mac, monkeypatch, tmp_path):
    tools = fake_mac_tools(monkeypatch, make_app(tmp_path / "new" / "AO3 Ink.app", "9.8.7"))
    update.install(update.find_newer(feed.url))
    assert said_version(mac) == "9.8.7"
    assert tools[:4] == ["hdiutil", "ditto", "hdiutil", "codesign"]
    assert not list((tmp_path / "cache").iterdir())
    update.clean_up(mac)                               # the next start removes the old copy
    assert [p.name for p in mac.parent.iterdir()] == ["AO3 Ink.app"]


@pytest.mark.parametrize("version, bundle_id, why", [
    ("9.8.6", update.BUNDLE_ID, "holds version"), ("9.8.7", "com.example.other", "another app")])
def test_a_wrong_app_in_the_disk_image_changes_nothing(feed, mac, monkeypatch, tmp_path, version, bundle_id, why):
    fake_mac_tools(monkeypatch, make_app(tmp_path / "new" / "AO3 Ink.app", version, bundle_id))
    with pytest.raises(update.UpdateError, match=why):
        update.install(update.find_newer(feed.url))
    assert said_version(mac) == "0.0.1"
    assert [p.name for p in mac.parent.iterdir()] == ["AO3 Ink.app"]


def test_when_macos_refuses_the_swap_the_disk_image_stays_for_the_user(feed, mac, monkeypatch, tmp_path):
    fake_mac_tools(monkeypatch, make_app(tmp_path / "new" / "AO3 Ink.app", "9.8.7"))
    monkeypatch.setattr(update.os, "rename", lambda a, b: (_ for _ in ()).throw(PermissionError("not permitted")))
    with pytest.raises(update.NeedsHand) as e:
        update.install(update.find_newer(feed.url))
    assert e.value.dmg.read_bytes() == feed.data
    assert said_version(mac) == "0.0.1"


def test_a_swap_that_fails_halfway_is_undone(tmp_path):
    app = make_app(tmp_path / "AO3 Ink.app", "0.0.1")
    with pytest.raises(OSError):
        update.swap(app, tmp_path / "missing.app", tmp_path / "old.app")
    assert said_version(app) == "0.0.1"


def test_an_app_opened_from_the_disk_image_is_not_replaced(tmp_path):
    with pytest.raises(update.NeedsHand):
        update.install_mac(tmp_path / "x.dmg", "9.8.7", Path("/Volumes/AO3 Ink/AO3 Ink.app"))


def test_restart_waits_until_this_copy_ended(monkeypatch, tmp_path):
    first = subprocess.Popen(["sleep", "30"])
    mark = tmp_path / "started"
    monkeypatch.setattr(update.os, "getpid", lambda: first.pid)
    monkeypatch.setattr(update, "install_kind", lambda: "pipx")
    cmd = update.restart_command()
    helper = subprocess.Popen(cmd[:5] + ["touch", str(mark)])
    time.sleep(0.6)
    assert not mark.exists()
    first.kill()
    first.wait()
    helper.wait(timeout=10)
    assert mark.exists()


# ----------------------------------------------------------------- window

@pytest.fixture
def win(qtbot, lib, monkeypatch):
    pytest.importorskip("PySide6")
    from ao3ink import gui
    w = gui.MainWindow(lib)
    qtbot.addWidget(w)
    monkeypatch.setattr(gui.QApplication, "quit", lambda: None)
    return w


def look(qtbot, win, monkeypatch, feed, **kw):
    monkeypatch.setattr(update, "find_newer", lambda: find_newer(feed.url))
    win.look_for_update(**kw)
    qtbot.waitUntil(lambda: not win._update_check.running(), timeout=5000)


def test_window_offers_and_installs_a_new_version(qtbot, win, feed, mac, monkeypatch, tmp_path):
    fake_mac_tools(monkeypatch, make_app(tmp_path / "new" / "AO3 Ink.app", "9.8.7"))
    restarted = []
    monkeypatch.setattr(update, "restart", lambda: restarted.append(True))
    assert not win.update_card.isVisibleTo(win)
    look(qtbot, win, monkeypatch, feed)
    assert win.update_card.isVisibleTo(win) and "9.8.7" in win.update_text.text()
    assert win.update_button.text() == "Update now"
    feed.gate.clear()
    win.update_button.click()
    assert win.update_button.text() == "Stop" and win.update_button.isEnabled()
    assert not win.sync_button.isEnabled() and not win.add_button.isEnabled()
    win.start(lambda e: pytest.fail("a job started during the update"))
    assert win.thread is None
    feed.gate.set()
    qtbot.waitUntil(lambda: bool(restarted), timeout=10000)
    assert said_version(mac) == "9.8.7"


def test_window_can_stop_the_update(qtbot, win, feed, mac, monkeypatch):
    look(qtbot, win, monkeypatch, feed)
    feed.gate.clear()
    win.update_button.click()
    win.update_button.click()
    feed.gate.set()
    qtbot.waitUntil(lambda: win._updating is None, timeout=10000)
    assert "Stopped" in win.update_text.text() and win.update_button.text() == "Update now"
    assert win.add_button.isEnabled() and said_version(mac) == "0.0.1"


def test_window_says_when_the_update_fails(qtbot, win, feed, mac, monkeypatch):
    feed.served = b"broken"
    look(qtbot, win, monkeypatch, feed)
    win.update_button.click()
    qtbot.waitUntil(lambda: win._updating is None, timeout=10000)
    assert "Nothing was changed" in win.update_text.text() and win.update_button.isEnabled()


def test_window_explains_the_step_by_hand(qtbot, win, feed, mac, monkeypatch):
    from ao3ink import gui
    said, opened = [], []
    monkeypatch.setattr(gui.QMessageBox, "information", lambda *a: said.append(a[2]))
    monkeypatch.setattr(gui.QDesktopServices, "openUrl", lambda u: opened.append(u.toLocalFile()))
    win._updating = object()
    win.updated(update.NeedsHand("no", Path("/tmp/x.dmg")))
    assert "drag" in said[0] and opened == ["/tmp/x.dmg"]


def test_a_copy_that_cannot_update_itself_opens_the_release_page(qtbot, win, feed, monkeypatch):
    from ao3ink import gui
    opened = []
    monkeypatch.setattr(update, "install_kind", lambda: "other")
    monkeypatch.setattr(gui.QDesktopServices, "openUrl", lambda u: opened.append(u.toString()))
    look(qtbot, win, monkeypatch, feed)
    assert win.update_button.text() == "Show how"
    win.update_button.click()
    assert opened == [update.RELEASES_PAGE] and win._updating is None


def test_checking_is_silent_unless_asked(qtbot, win, feed, monkeypatch):
    feed.code = 500
    look(qtbot, win, monkeypatch, feed)
    assert not win.banner.isVisibleTo(win) and not win.update_card.isVisibleTo(win)
    look(qtbot, win, monkeypatch, feed, asked=True)
    assert "Could not look" in win.banner_text.text()
    feed.code, feed.tag = 200, "v" + ao3ink.__version__
    look(qtbot, win, monkeypatch, feed, asked=True)
    assert "newest version" in win.banner_text.text()


def test_the_check_can_be_switched_off(win, lib, monkeypatch):
    monkeypatch.setattr(update, "find_newer", lambda: pytest.fail("asked GitHub"))
    lib.settings.check_updates = False
    win.look_for_update()
    assert win._update_check is None


def test_the_first_start_of_a_new_version_says_so(win, lib):
    win.welcome_new_version()
    assert not win.banner.isVisibleTo(win) and lib.settings.last_version == ao3ink.__version__
    lib.settings.last_version = "0.0.1"
    win.welcome_new_version()
    assert ao3ink.__version__ in win.banner_text.text()
