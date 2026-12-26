import pytest

pytest.importorskip("PySide6")

from ao3ink.library import Work  # noqa: E402


def wait_idle(qtbot, win):
    qtbot.waitUntil(lambda: win.thread is None, timeout=10000)


def statuses(win):
    return {win.table.item(r, 0).text(): win.table.item(r, 3).text() for r in range(win.table.rowCount())}


def test_window_shows_works_and_runs_a_job(qtbot, lib, fake_ao3, fake_reader):
    from ao3ink.gui import MainWindow

    lib.settings.device_host = fake_reader.base
    win = MainWindow(lib)
    qtbot.addWidget(win)
    assert win.pages.currentIndex() == 0            # the first-time page, not an empty table
    win.start(lambda e: (e.add_refs(["4242"]), win.sync_job(e)))
    wait_idle(qtbot, win)
    assert statuses(win) == {"The Lighthouse Keeper": "On your reader"}
    assert win.table.item(0, 2).text() == "2 so far"
    assert win.pages.currentIndex() == 1
    assert "Done." in win.log_view.toPlainText()
    assert not win.log_view.isVisibleTo(win)        # the log is behind "Show details"
    assert "1 story is now on your reader" in win.banner_text.text()
    assert "1 on your reader" in win.summary.text()


def test_reader_away_is_not_an_error(qtbot, lib, fake_ao3):
    from ao3ink.gui import MainWindow

    lib.settings.device_host = "127.0.0.1:9"        # nothing listens here
    win = MainWindow(lib)
    qtbot.addWidget(win)
    win.start(lambda e: (e.add_refs(["4242"]), win.sync_job(e)))
    wait_idle(qtbot, win)
    assert statuses(win) == {"The Lighthouse Keeper": "Waiting for your reader"}
    assert "waiting for your reader" in win.banner_text.text()
    assert win.banner_button.text() == "How to connect"
    assert win.reader_title.text() == "1 story waiting for your reader"


def test_waiting_stories_go_when_the_reader_appears(qtbot, lib, fake_ao3, fake_reader):
    from ao3ink.gui import MainWindow, find_reader

    lib.settings.device_host = "127.0.0.1:9"
    win = MainWindow(lib)
    qtbot.addWidget(win)
    win.start(lambda e: (e.add_refs(["4242"]), win.sync_job(e)))
    wait_idle(qtbot, win)
    lib.settings.device_host = fake_reader.base     # the reader is switched on
    win.reader_seen(find_reader(fake_reader.base))
    assert win.thread is not None                   # sending started by itself
    wait_idle(qtbot, win)
    assert statuses(win) == {"The Lighthouse Keeper": "On your reader"}
    assert win.reader_title.text() == "Your reader is connected"
    assert len(fake_reader.files) == 1


def test_wrong_password_says_what_to_do(qtbot, lib, fake_ao3, no_keychain):
    from ao3ink.gui import MainWindow

    no_keychain["me"] = "wrong"
    win = MainWindow(lib)
    qtbot.addWidget(win)
    win.follow_bookmarks()
    wait_idle(qtbot, win)
    assert "did not accept your username or password" in win.banner_text.text()
    assert win.banner_button.text() == "Check my account…"
    assert not lib.settings.follow_bookmarks        # a failed sign-in does not switch the list on


def test_follow_bookmarks_downloads_everything(qtbot, lib, fake_ao3, fake_reader, no_keychain):
    from ao3ink.gui import MainWindow

    no_keychain["me"] = "right-password"
    lib.settings.device_host = fake_reader.base
    win = MainWindow(lib)
    qtbot.addWidget(win)
    seen = []
    win.follow_bookmarks()
    win.job.progress.connect(lambda p: seen.append(p.phase))
    wait_idle(qtbot, win)
    assert lib.settings.follow_bookmarks
    assert win.table.rowCount() == 3 and len(fake_reader.files) == 3
    assert {"list", "check", "fetch", "send"} <= set(seen)
    assert "Downloaded 3 stories." in win.banner_text.text()


def test_problem_stories_are_explained(qtbot, lib):
    from ao3ink.gui import MainWindow

    lib.works[1] = Work(1, "Gone Girl", "a", error="Work 1 does not exist or was deleted.", error_kind="gone")
    lib.works[2] = Work(2, "Locked", "b", error="Work 2 is for logged-in AO3 users only.", error_kind="login")
    win = MainWindow(lib)
    qtbot.addWidget(win)
    assert statuses(win) == {"Gone Girl": "No longer on AO3", "Locked": "Needs your AO3 sign-in"}
    win.table.selectRow(0)
    assert "no longer on AO3" in win.selection_note.text()
    assert "2 need attention" in win.summary.text()


def test_progress_text_and_time_left(qtbot, lib):
    from ao3ink.gui import MainWindow, time_left_text
    from ao3ink.sync import Progress

    assert time_left_text(20) == "Less than a minute left"
    assert time_left_text(8 * 60) == "About 8 minutes left"
    assert time_left_text(100 * 60) == "About 1 hour 40 minutes left"
    lib.settings.request_delay = 12
    win = MainWindow(lib)
    qtbot.addWidget(win)
    win.thread = object()                           # pretend a job runs
    win.on_progress(Progress("fetch", 4, 23, "The Lighthouse Keeper", 480))
    win.thread = None
    assert win.activity_title.text() == "Downloading “The Lighthouse Keeper”"
    assert win.activity_sub.text() == "Story 4 of 23  ·  About 8 minutes left"


def test_setup_wizard_checks_the_login_and_saves_choices(qtbot, lib, fake_ao3, fake_reader, no_keychain):
    from ao3ink.gui import SetupWizard

    lib.settings.ao3_username = ""
    wiz = SetupWizard(lib)
    qtbot.addWidget(wiz)
    wiz._next()                                     # welcome -> account
    wiz.account.user.setText("me")
    wiz.account.password.setText("wrong")
    wiz._next()
    qtbot.waitUntil(lambda: not wiz.account.busy() and wiz.next.isEnabled(), timeout=10000)
    assert wiz.pages.currentIndex() == 1            # stays on the account step
    assert "did not accept" in wiz.account.result.text()
    wiz.account.password.setText("right-password")
    wiz._next()
    qtbot.waitUntil(lambda: wiz.pages.currentIndex() == 2, timeout=10000)
    assert no_keychain["me"] == "right-password" and lib.load_cookies()
    wiz.reader.host.setText(fake_reader.base)
    wiz.reader.look()
    qtbot.waitUntil(lambda: wiz.reader.found is not None, timeout=10000)
    assert wiz.reader.found
    wiz._next()                                     # reader -> stories
    assert wiz.bookmarks.isEnabled()
    wiz.bookmarks.setChecked(True)
    wiz.apply()
    assert lib.settings.follow_bookmarks and not lib.settings.follow_marked
    assert lib.settings.setup_done and lib.settings.device_host == fake_reader.base


def test_setup_wizard_without_account_or_reader(qtbot, lib):
    from ao3ink.gui import SetupWizard

    lib.settings.ao3_username = ""
    wiz = SetupWizard(lib)
    qtbot.addWidget(wiz)
    for _ in range(3):
        wiz._next()
    assert wiz.pages.currentIndex() == 3
    assert not wiz.bookmarks.isEnabled() and not wiz.need_account.isHidden()


def test_settings_keep_developer_options_out_of_sight(qtbot, lib):
    from ao3ink.gui import SettingsDialog

    dlg = SettingsDialog(lib, None)
    qtbot.addWidget(dlg)
    assert dlg.advanced.isHidden()
    dlg.bookmarks.setChecked(True)
    dlg.apply()
    assert lib.settings.follow_bookmarks


def test_roman_theme_light_and_dark(qapp, tmp_path, monkeypatch):
    from PySide6.QtGui import QPalette

    from ao3ink import theme

    monkeypatch.setattr(theme, "user_cache_dir", lambda _app: str(tmp_path))
    for dark, colors in ((False, theme.LIGHT), (True, theme.DARK)):
        theme.apply_theme(qapp, dark=dark)
        assert qapp.palette().color(QPalette.Highlight).name().lower() == colors.red.lower()
        assert colors.gold in qapp.styleSheet()
    assert sorted(p.suffix for p in tmp_path.iterdir()) == [".png", ".png"]


def _panel(qtbot, lib):
    from ao3ink.gui import AccountPanel

    panel = AccountPanel(lib, have_password=False)
    qtbot.addWidget(panel)
    panel.user.setText("me")
    panel.password.setText("right-password")
    return panel


def test_sign_in_gives_up_when_ao3_asks_for_a_long_wait(qtbot, lib, fake_ao3):
    fake_ao3.throttle_next = 1
    fake_ao3.retry_after = "600"
    panel = _panel(qtbot, lib)
    panel.SIGN_IN_PAUSE = 0
    panel.check()
    qtbot.waitUntil(lambda: not panel.busy(), timeout=10000)
    assert "about 10 minutes" in panel.result.text()
    assert panel.button.text() == "Check sign-in"
    assert not panel.verified


def test_sign_in_shows_a_countdown_for_a_short_wait(qtbot, lib, fake_ao3):
    fake_ao3.throttle_next = 1
    fake_ao3.retry_after = "2"
    panel = _panel(qtbot, lib)
    panel.SIGN_IN_PAUSE = 0
    panel.check()
    qtbot.waitUntil(lambda: "Trying again in" in panel.result.text(), timeout=5000)
    qtbot.waitUntil(lambda: panel.verified, timeout=10000)
    assert "Signed in" in panel.result.text()


def test_stop_ends_sign_in_at_once(qtbot, lib, fake_ao3):
    fake_ao3.slow = 3
    panel = _panel(qtbot, lib)
    panel.SIGN_IN_PAUSE = 0
    panel.check()
    assert panel.button.text() == "Stop"
    panel.button.click()
    assert not panel.busy()
    assert "Stopped" in panel.result.text()
    qtbot.wait(3500)  # the late answer from AO3 must change nothing
    assert "Stopped" in panel.result.text() and not panel.verified


def test_log_file_records_requests_but_not_the_password(lib, fake_ao3, tmp_path, monkeypatch, no_keychain):
    import logging

    from ao3ink import logfile
    from ao3ink.sync import Engine

    monkeypatch.setattr(logfile, "user_log_dir", lambda _app: str(tmp_path))
    path = logfile.setup_logging()
    no_keychain["me"] = "right-password"
    Engine(lib, log=lambda m: None).import_bookmarks()
    for h in logging.getLogger("ao3ink").handlers:
        h.flush()
    text = path.read_text()
    assert "POST /users/login -> 302" in text and "GET /users/me/bookmarks -> 200" in text
    assert "right-password" not in text and "_otwarchive_session" not in text
    for h in list(logging.getLogger("ao3ink").handlers):
        logging.getLogger("ao3ink").removeHandler(h)


def test_author_dialog_lists_ticks_and_adds(qtbot, lib, fake_ao3):
    from PySide6.QtCore import Qt

    from ao3ink.gui import AuthorDialog
    from ao3ink.library import Work

    lib.works[4242] = Work(id=4242, title="The Lighthouse Keeper")  # already in the list
    dlg = AuthorDialog(lib, prefill="testauthor")
    qtbot.addWidget(dlg)
    dlg.look()
    qtbot.waitUntil(lambda: not dlg.busy(), timeout=10000)
    assert dlg.table.rowCount() == 4
    assert "4 works" in dlg.status.text()
    first = dlg.table.item(0, 0)
    assert "already in your list" in first.text() and not (first.flags() & Qt.ItemIsUserCheckable)
    assert not dlg.add_button.isEnabled()
    dlg._toggle_row(1)
    dlg._toggle_row(3)
    assert [b.id for b in dlg.chosen()] == [7001, 7003]
    assert dlg.add_button.text() == "Add 2 stories"
    dlg.filter.setText("winter")
    assert [dlg.table.isRowHidden(r) for r in range(4)] == [True, True, True, False]
    dlg._tick_all(False)  # only the shown row changes
    assert [b.id for b in dlg.chosen()] == [7001]
    dlg.table.setCurrentCell(1, 0)
    assert "Two travellers" in dlg.summary.text()


def test_author_dialog_explains_unknown_author(qtbot, lib, fake_ao3):
    from ao3ink.gui import AuthorDialog

    dlg = AuthorDialog(lib, prefill="nobody_here")
    qtbot.addWidget(dlg)
    dlg.look()
    qtbot.waitUntil(lambda: not dlg.busy(), timeout=10000)
    assert "no author called nobody_here" in dlg.status.text()


def test_empty_list_shows_in_the_result(qtbot, lib, fake_ao3, no_keychain):
    from ao3ink.gui import MainWindow

    no_keychain["me"] = "right-password"
    fake_ao3.empty_lists = True
    win = MainWindow(lib)
    qtbot.addWidget(win)
    win.start(lambda e: e.import_bookmarks())
    qtbot.waitUntil(lambda: win.thread is None, timeout=10000)
    assert "Your bookmarks on AO3 are empty." in win.banner_text.text()


def test_background_result_for_a_deleted_window_is_dropped(qtbot):
    import threading

    import shiboken6
    from PySide6.QtWidgets import QWidget

    from ao3ink.gui import Background

    go = threading.Event()
    got = []
    owner = QWidget()
    task = Background(owner, lambda: go.wait(5), got.append)
    shiboken6.delete(owner)
    go.set()
    qtbot.waitUntil(lambda: task not in Background._alive, timeout=5000)
    assert got == []


def test_background_is_running_until_its_result_is_shown(qtbot):
    from PySide6.QtWidgets import QWidget

    from ao3ink.gui import Background

    owner = QWidget()
    qtbot.addWidget(owner)
    got = []
    task = Background(owner, lambda: "done", got.append)
    task._thread.join()  # the work is over, but the window did not get the result yet
    assert task.running() and got == []
    qtbot.waitUntil(lambda: not task.running(), timeout=5000)
    assert got == ["done"]


def test_a_replaced_story_warns_about_the_reading_position(qtbot, lib, fake_ao3, fake_reader):
    from ao3ink.gui import MainWindow

    lib.settings.device_host = fake_reader.base
    win = MainWindow(lib)
    qtbot.addWidget(win)
    win.start(lambda e: (e.add_refs(["4242"]), win.sync_job(e)))
    wait_idle(qtbot, win)
    assert "opens at the start again" not in win.banner_text.text()
    lib.works[4242].sent_updated_at -= 100          # the reader holds an older copy
    win.start(lambda e: e.send())
    wait_idle(qtbot, win)
    assert "opens at the start again" in win.banner_text.text()
