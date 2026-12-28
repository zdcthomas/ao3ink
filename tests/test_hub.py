import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ao3ink import hub


class FakeHub:
    def __init__(self):
        self.status = 200
        self.posts: list[tuple[str, dict]] = []


@pytest.fixture
def fake_hub(monkeypatch):
    state = FakeHub()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.posts.append((self.path, body))
            self.send_response(state.status)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(hub, "HUB", f"http://127.0.0.1:{srv.server_address[1]}")
    hub._problems.clear()
    hub._reported.clear()
    yield state
    srv.shutdown()
    hub._problems.clear()
    hub._reported.clear()


def test_problems_do_not_say_what_somebody_reads():
    for text in (
        "Work 4242: the page has no download link.",
        "work 4242 is hidden at https://archiveofourown.org/works/4242",
        "Upload of The Lighthouse Keeper - mary.epub failed (500): full",
        "“The Lighthouse Keeper” does not look like an AO3 author name or link.",
        "AO3 has no author called mary (The Lighthouse Keeper).",
        "Max retries exceeded with url: /users/Mary/bookmarks?page=2",
        "Mary is signed out",
        "[Errno 13] Permission denied: '/Users/mary/Library/The Lighthouse Keeper.epub'",
        "Could not open /home/mary/epubs/Lighthouse.epub: disk full",
        r"Could not open C:\Users\mary\Lighthouse.epub",
        'KeyError: "The Lighthouse Keeper"',
        "Cannot create folder mary in /Lighthouse: no",
        "Upload of a (failed (1)) Lighthouse failed (500): no room for Lighthouse.epub",
    ):
        clean = hub.scrub(text, "mary")
        assert not any(s in clean for s in ("4242", "Lighthouse", "mary", "Mary")), clean


def test_usage_counts_are_off_until_turned_on(lib, fake_hub):
    hub.send_usage(lib, "app_start")
    assert fake_hub.posts == []
    hub.set_sharing(lib, True)
    first = lib.settings.usage_id
    hub.send_usage(lib, "stories_done", sent=2, result="ok")
    path, body = fake_hub.posts[0]
    assert path == "/api/events" and body["source"] == "ao3ink" and body["visitorId"] == first
    assert body["events"][0]["props"] == {"sent": 2, "result": "ok"}
    hub.set_sharing(lib, False)
    hub.send_usage(lib, "app_start")
    assert len(fake_hub.posts) == 1 and lib.settings.usage_id == ""
    hub.set_sharing(lib, True)
    assert lib.settings.usage_id not in ("", first)


def test_a_dead_hub_never_breaks_the_app(lib, monkeypatch):
    monkeypatch.setattr(hub, "HUB", "http://127.0.0.1:9")
    hub.set_sharing(lib, True)
    hub.send_usage(lib, "app_start")
    with pytest.raises(hub.HubError, match="internet connection"):
        hub.send_feedback("hello")


def _window(qtbot, lib):
    from ao3ink.gui import MainWindow

    win = MainWindow(lib)
    qtbot.addWidget(win)
    return win


def _form(qtbot, lib, win):
    from ao3ink.gui import FeedbackDialog

    dlg = FeedbackDialog(lib, win)
    qtbot.addWidget(dlg)
    return dlg


def test_feedback_sends_what_the_form_shows(qtbot, lib, fake_hub):
    from ao3ink.gui import QLabel

    win = _window(qtbot, lib)
    win.report(ValueError("odd page at https://archiveofourown.org/works/4242"))
    assert win.banner_button.text() == "Send feedback…"
    dlg = _form(qtbot, lib, win)
    assert not dlg.ok.isEnabled()                      # nothing written yet
    assert any("ValueError: odd page at (link)" in w.text() for w in dlg.findChildren(QLabel))
    dlg.text.setPlainText("It stopped.")
    dlg.contact.setText("mary@example.com")
    dlg.with_picture.setChecked(True)
    dlg.send()
    qtbot.waitUntil(lambda: dlg.sent, timeout=5000)
    path, body = fake_hub.posts[0]
    assert path == "/api/feedback" and body["body"] == "It stopped." and body["contact"] == "mary@example.com"
    assert body["context"]["version"] and body["errors"][0]["message"] == "ValueError: odd page at (link)"
    assert base64.b64decode(body["images"][0]["data"]).startswith(b"\x89PNG")


def test_feedback_without_details_sends_only_the_words(qtbot, lib, fake_hub):
    dlg = _form(qtbot, lib, _window(qtbot, lib))
    dlg.text.setPlainText("I love it")
    dlg.with_details.setChecked(False)
    dlg.send()
    qtbot.waitUntil(lambda: dlg.sent, timeout=5000)
    assert fake_hub.posts == [("/api/feedback", {"source": "ao3ink", "body": "I love it"})]


def test_a_failed_send_keeps_the_message(qtbot, lib, fake_hub):
    fake_hub.status = 429
    dlg = _form(qtbot, lib, _window(qtbot, lib))
    dlg.text.setPlainText("Long story")
    dlg.send()
    qtbot.waitUntil(lambda: dlg._task is None, timeout=5000)
    assert not dlg.sent and dlg.text.toPlainText() == "Long story" and dlg.ok.isEnabled()
    assert "ten minutes" in dlg.result.text()


def test_a_run_is_counted_only_with_permission(qtbot, lib, fake_hub):
    win = _window(qtbot, lib)
    win.report(None)
    hub.set_sharing(lib, True)
    win.report(None)
    qtbot.waitUntil(lambda: len(fake_hub.posts) == 1, timeout=5000)
    event = fake_hub.posts[0][1]["events"][0]
    assert event["name"] == "stories_done"
    assert event["props"] == {"downloaded": 0, "sent": 0, "problems": 0, "result": "ok"}


def test_counts_start_off_and_error_reports_start_on(qtbot, lib):
    from ao3ink.gui import SettingsDialog, SetupWizard

    dlg = SettingsDialog(lib, None)
    qtbot.addWidget(dlg)
    wiz = SetupWizard(lib)
    qtbot.addWidget(wiz)
    assert not dlg.share.isChecked() and not wiz.share.isChecked()
    assert dlg.share_errors.isChecked() and wiz.share_errors.isChecked()
    dlg.share.setChecked(True)
    dlg.apply()
    assert lib.settings.send_error_reports         # each box is its own choice
    dlg.share_errors.setChecked(False)
    dlg.apply()
    assert not lib.settings.send_error_reports
    assert lib.settings.share_usage and lib.settings.usage_id


def test_settings_boxes_are_not_squeezed(qtbot, lib):
    from ao3ink.gui import SettingsDialog

    dlg = SettingsDialog(lib, None)
    qtbot.addWidget(dlg)
    dlg.show()
    for advanced in (False, True):
        dlg.adv_toggle.setChecked(advanced)
        qtbot.waitUntil(lambda: dlg.account.user.height() >= dlg.account.user.sizeHint().height(), timeout=2000)


@pytest.fixture
def watched(lib, monkeypatch):
    """The app with error reports on; the real hooks come back after the test."""
    import sys

    for owner in (sys, threading):
        monkeypatch.setattr(owner, "excepthook", lambda *a: None)
    monkeypatch.setattr(hub, "_library", None)
    hub.watch(lib)
    lib.settings.setup_done = True
    lib.settings.ao3_username = "mary"
    return lib


def _raised(error):
    try:
        raise error
    except Exception as e:
        return e


def test_an_unexpected_error_is_reported_once(qtbot, watched, fake_hub):
    for n in (1, 2):
        hub.report_error(_raised(ValueError(f"mary has 'The Lighthouse Keeper' at /works/{n}")))
    qtbot.waitUntil(lambda: bool(fake_hub.posts), timeout=5000)
    qtbot.wait(200)
    [(path, body)] = fake_hub.posts
    assert path == "/api/errors" and body["source"] == "ao3ink" and body["version"] and body["platform"]
    assert "visitorId" not in body
    [error] = body["errors"]
    assert error["message"] == "ValueError: … has '…' at (file)" and error["stack"].endswith("in _raised")


def test_nothing_is_reported_without_permission_or_for_what_is_normal(qtbot, watched, fake_hub):
    import requests

    from ao3ink import ao3, crosspoint

    for e in (requests.ConnectionError("x"), ao3.AO3Busy(60), ao3.LoginFailed("x"), ao3.WorkGone("x"),
              crosspoint.ReaderNotFound("x"), ao3.AO3Error("AO3 kept refusing requests (HTTP 503).")):
        assert hub.expected(e), e
        hub.report_error(_raised(e))
    watched.settings.send_error_reports = False
    hub.report_error(_raised(ValueError("x")))
    watched.settings.send_error_reports, watched.settings.setup_done = True, False
    hub.report_error(_raised(ValueError("x")))       # the setup has not shown the box yet
    qtbot.wait(300)
    assert fake_hub.posts == []


def test_errors_that_no_code_catches_are_reported(qtbot, watched, fake_hub):
    import sys

    e = _raised(RuntimeError("in a click"))
    sys.excepthook(type(e), e, e.__traceback__)
    t = threading.Thread(target=lambda: _raised(1 / 0))
    t.start()
    t.join()
    qtbot.waitUntil(lambda: len(fake_hub.posts) == 2, timeout=5000)
    assert {p[1]["errors"][0]["message"].split(":")[0] for p in fake_hub.posts} == {"RuntimeError", "ZeroDivisionError"}
    assert len(hub.recent_problems()) == 2


def test_a_page_the_app_cannot_read_is_reported_while_the_job_goes_on(qtbot, watched, fake_hub, monkeypatch):
    from ao3ink import ao3
    from ao3ink.sync import Engine

    def no_title(self, work_id):
        raise ao3.AO3Error(f"Work {work_id}: the page has no work title. AO3 may have changed its layout.")

    monkeypatch.setattr(ao3.AO3Client, "work_info", no_title)
    engine = Engine(watched, log=lambda m: None)
    engine.on_problem = hub.report_error
    engine.check([watched.add(1, "link"), watched.add(2, "link")])
    qtbot.waitUntil(lambda: bool(fake_hub.posts), timeout=5000)
    qtbot.wait(200)
    [(_, body)] = fake_hub.posts                     # one report, not one for each story
    assert body["errors"][0]["message"] == ("AO3Error: Work …: the page has no work title. "
                                            "AO3 may have changed its layout.")


def test_an_update_says_once_that_reports_are_on_now(qtbot, lib):
    win = _window(qtbot, lib)

    def said(before, on=True):
        lib.settings.last_version, lib.settings.send_error_reports = before, on
        win.banner_text.setText("")
        win.welcome_new_version()
        return "turn this off in Settings" in win.banner_text.text()

    assert said("0.2.0") and said("0.3.1")
    assert not said("0.3.1", on=False) and not said("0.3.2") and not said("")


def test_the_unasked_choice_of_version_0_3_1_does_not_count(tmp_path):
    from ao3ink.library import Settings

    path = tmp_path / "settings.json"
    path.write_text('{"share_errors": false}')
    assert Settings.load(path).send_error_reports
    path.write_text('{"send_error_reports": false}')
    assert not Settings.load(path).send_error_reports
