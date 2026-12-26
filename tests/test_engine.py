import pytest

from ao3ink.ao3 import LoginFailed
from ao3ink.crosspoint import CrossPointClient, CrossPointError
from ao3ink.sync import Engine


def engine(lib, log=None):
    return Engine(lib, log=(log.append if log is not None else lambda m: None))


def test_add_link_fetch_and_send(lib, fake_ao3, fake_reader):
    lib.settings.device_host = fake_reader.base
    e = engine(lib)
    assert e.add_refs(["https://archiveofourown.org/works/4242", "not a link"]) == [4242]
    w = lib.works[4242]
    assert w.status == "new"
    e.check([w])
    assert (w.title, w.chapters, w.complete) == ("The Lighthouse Keeper", "2/?", False)
    e.fetch([w])
    assert w.status == "ready to send"
    assert lib.epub_path(w).read_bytes()[:2] == b"PK"
    e.send()
    assert w.status == "on reader"
    assert "/AO3" in fake_reader.dirs
    assert fake_reader.files["/AO3/testauthor - The Lighthouse Keeper (4242).epub"][:2] == b"PK"


def test_wip_update_replaces_file_on_reader(lib, fake_ao3, fake_reader):
    lib.settings.device_host = fake_reader.base
    e = engine(lib)
    e.add_refs(["4242"])
    e.sync()
    assert lib.works[4242].status == "on reader"
    fake_ao3.updated_at[4242] += 100           # the author posts a chapter
    e.sync()
    w = lib.works[4242]
    assert w.status == "on reader" and w.sent_updated_at == fake_ao3.updated_at[4242]
    assert len(fake_reader.files) == 1         # replaced, not doubled


def test_complete_works_are_not_checked_again(lib, fake_ao3):
    e = engine(lib)
    e.add_refs(["4242"])
    w = lib.works[4242]
    e.check([w])
    w.complete = True
    assert e.works_to_check() == []
    lib.settings.keep_wips_updated = False
    w.complete = False
    assert e.works_to_check() == []


def test_bookmarks_need_login_and_expand_series(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "right-password"
    e = engine(lib)
    ids = e.import_bookmarks()
    assert sorted(ids) == [4242, 5000, 6000]   # page 1, page 2, and series 9
    assert lib.load_cookies()                  # the login is saved for next time
    assert "bookmarks" in lib.works[5000].sources


def test_saved_login_is_reused(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "right-password"
    engine(lib).import_marked_for_later()
    fake_ao3.requests.clear()
    ids = engine(lib).import_marked_for_later()
    assert ids == [6000]
    assert not any(r.startswith("POST /users/login") for r in fake_ao3.requests)


def test_wrong_password(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "wrong"
    with pytest.raises(LoginFailed):
        engine(lib).import_bookmarks()


def test_locked_work_logs_in_when_needed(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "right-password"
    e = engine(lib)
    e.add_refs(["5000"])
    e.fetch([lib.works[5000]])
    assert lib.works[5000].status == "ready to send"
    assert e.ao3.logged_in_as == "me"


def test_locked_work_without_login_is_an_error_not_a_crash(lib, fake_ao3):
    e = engine(lib)
    e.add_refs(["5000"])
    e.check([lib.works[5000]])
    assert lib.works[5000].status == "error"
    assert "password" in lib.works[5000].error


def test_backs_off_on_429(lib, fake_ao3):
    log = []
    fake_ao3.throttle_next = 2
    e = engine(lib, log)
    e.add_refs(["4242"])
    e.check([lib.works[4242]])
    assert lib.works[4242].title == "The Lighthouse Keeper"
    assert sum("slow down" in m for m in log) == 2


def test_removed_work_stays_removed_on_import(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "right-password"
    e = engine(lib)
    e.import_bookmarks()
    lib.remove(5000)
    e.import_bookmarks()
    assert lib.works[5000].ignored
    assert 5000 not in [w.id for w in lib.active()]
    e.add_refs(["5000"])                       # a pasted link brings it back
    assert not lib.works[5000].ignored


def test_library_round_trip(lib, fake_ao3):
    from ao3ink.library import Library
    engine(lib).add_refs(["4242"])
    again = Library(data_dir=lib.data_dir, config_dir=lib.config_dir)
    assert 4242 in again.works and again.settings.ao3_username == "me"


def test_reader_unreachable_message():
    with pytest.raises(CrossPointError, match="File Transfer"):
        CrossPointClient("127.0.0.1:9", timeout=1).status()


def test_upload_without_overwrite_refuses_duplicate(fake_reader):
    dev = CrossPointClient(fake_reader.base)
    dev.ensure_dir("/Books/AO3")
    dev.upload("/Books/AO3", "a.epub", b"PK1")
    with pytest.raises(CrossPointError, match="already exists"):
        dev.upload("/Books/AO3", "a.epub", b"PK2", overwrite=False)
    dev.upload("/Books/AO3", "a.epub", b"PK3")
    assert fake_reader.files["/Books/AO3/a.epub"] == b"PK3"


def test_sync_reports_progress_and_kinds_of_problems(lib, fake_ao3):
    seen = []
    e = Engine(lib, log=lambda m: None, on_progress=seen.append)
    e.add_refs(["4242", "5000", "777"])            # public, locked (no password saved), deleted
    lib.settings.request_delay = 10
    e.ao3.delay = 0
    e.sync(send=False)
    assert [(p.phase, p.index, p.total) for p in seen if p.phase == "check"] == [
        ("check", 1, 3), ("check", 2, 3), ("check", 3, 3)]
    assert seen[0].seconds_left == 60              # 3 pages to read and 3 downloads to come
    assert [p.phase for p in seen].count("fetch") == 1
    assert lib.works[5000].error_kind == "login" and lib.works[777].error_kind == "gone"


def test_refused_password_is_sent_only_once(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "wrong"
    e = engine(lib)
    e.add_refs(["5000"])
    lib.add(5000, "url")
    e.check([lib.works[5000], lib.works[5000]])
    assert sum(r == "POST /users/login" for r in fake_ao3.requests) == 1


def test_old_settings_file_keeps_following_imported_lists(lib, fake_ao3, no_keychain):
    import json
    from ao3ink.library import Library

    no_keychain["me"] = "right-password"
    engine(lib).import_marked_for_later()
    raw = json.loads(lib.settings_path.read_text())
    for key in ("follow_bookmarks", "follow_marked"):
        raw.pop(key)
    lib.settings_path.write_text(json.dumps(raw))
    again = Library(data_dir=lib.data_dir, config_dir=lib.config_dir)
    assert again.settings.follow_marked and not again.settings.follow_bookmarks


def test_saved_sign_in_is_trusted_and_renewed_when_expired(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "right-password"
    lib.save_cookies([{"name": "_otwarchive_session", "value": "expired", "domain": "127.0.0.1", "path": "/"}])
    log = []
    ids = engine(lib, log).import_bookmarks()
    assert sorted(ids) == [4242, 5000, 6000]
    assert any("expired" in m for m in log)
    assert sum(r == "POST /users/login" for r in fake_ao3.requests) == 1
    assert not any(r.startswith("/users/me?") or r == "/users/me" for r in fake_ao3.requests)  # no profile-page check


def test_slow_page_is_read_again(fake_ao3):
    from ao3ink.ao3 import AO3Client
    from ao3ink import ao3

    fake_ao3.slow_next, fake_ao3.slow_once = 1, 1.5
    log = []
    client = AO3Client(delay=0, timeout=(2, 0.5), log=log.append)
    info = client.work_info(4242)
    assert info.title == "The Lighthouse Keeper"
    assert any("did not answer in time" in m for m in log)


def test_author_works_reads_every_page_and_skips_repeats(lib, fake_ao3):
    pages = []
    works = engine(lib).author_works("https://archiveofourown.org/users/testauthor", on_page=pages.append)
    assert [w.id for w in works] == [4242, 7001, 7002, 7003]
    assert [(p.page, p.pages) for p in pages] == [(1, 2), (2, 2)]


def test_unknown_author_and_bad_name(lib, fake_ao3):
    from ao3ink.ao3 import AO3Error, AuthorNotFound

    with pytest.raises(AuthorNotFound):
        engine(lib).author_works("nobody_here")
    with pytest.raises(AO3Error, match="does not look like"):
        engine(lib).author_works("not a name")


def test_picked_works_show_names_at_once_then_download(lib, fake_ao3):
    e = engine(lib)
    works = e.author_works("testauthor")
    ids = e.add_blurbs([w for w in works if w.id in (7001, 7003)])
    assert ids == [7001, 7003]
    assert lib.works[7001].title == "Salt Roads" and lib.works[7001].status == "new"
    e.check([lib.works[i] for i in ids])
    e.fetch([lib.works[i] for i in ids])
    assert all(lib.works[i].status == "ready to send" for i in ids)


def test_empty_lists_are_reported(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "right-password"
    fake_ao3.empty_lists = True
    e = engine(lib)
    e.import_bookmarks()
    e.import_marked_for_later()
    assert e.notes == ["Your bookmarks on AO3 are empty.", "Your Marked for Later list on AO3 is empty."]


@pytest.mark.parametrize("kind,error_kind", [("gone", "gone"), ("locked", "login"), ("unrevealed", "hidden"),
                                             ("forbidden", "hidden")])
def test_special_work_pages_get_a_plain_status(lib, fake_ao3, kind, error_kind):
    fake_ao3.special_pages[4242] = kind
    e = engine(lib)
    e.add_refs(["4242"])
    e.check([lib.works[4242]])
    w = lib.works[4242]
    assert w.status == "error" and w.error_kind == error_kind
    assert "layout" not in w.error


def test_content_warning_page_is_followed_once(lib, fake_ao3):
    fake_ao3.special_pages[4242] = "adult"
    fake_ao3.adult_needs_click = True
    e = engine(lib)
    e.add_refs(["4242"])
    e.check([lib.works[4242]])
    assert lib.works[4242].updated_at == 1790000000 and not lib.works[4242].error


def test_busy_page_is_waited_out_not_read_as_an_empty_list(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "right-password"
    e = engine(lib)
    e.ensure_login()
    waits = []
    e.ao3._sleep_fn = waits.append  # no real waiting in the test
    fake_ao3.busy_pages = 1
    ids = e.import_bookmarks()
    assert ids and not e.notes
    assert 60 in waits


def test_silent_sign_out_on_a_list_signs_in_again(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "right-password"
    lib.save_cookies([{"name": "_otwarchive_session", "value": "expired", "domain": "127.0.0.1", "path": "/"}])
    fake_ao3.public_lists = True
    e = engine(lib)
    ids = e.import_bookmarks()
    assert "POST /users/login" in fake_ao3.requests
    assert 4242 in ids  # a work from page 1, which the signed-out page did not show


def test_sign_in_uses_the_token_page_or_falls_back(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "right-password"
    engine(lib).ensure_login(fresh=True)
    assert "/token_dispenser.json" in fake_ao3.requests and "/users/login" not in fake_ao3.requests
    fake_ao3.requests.clear()
    fake_ao3.no_token_page = True
    engine(lib).ensure_login(fresh=True)
    assert "/users/login" in fake_ao3.requests


def test_unchanged_list_entry_skips_the_work_page(lib, fake_ao3, no_keychain):
    no_keychain["me"] = "right-password"
    e = engine(lib)
    e.import_marked_for_later()
    e.check(e.works_to_check())
    assert lib.works[6000].checked_fingerprint == "2/?|900|01 Dec 2026"
    assert lib.works[6000] not in engine(lib).works_to_check()
    # a new chapter changes the list entry, so the work page is read again
    fake_ao3.later_date = "22 Dec 2026"
    e2 = engine(lib)
    e2.import_marked_for_later()
    assert lib.works[6000] in e2.works_to_check()
    # and once a week it is read anyway
    lib.works[6000].list_fingerprint = lib.works[6000].checked_fingerprint
    lib.works[6000].checked_at -= 8 * 24 * 3600
    assert lib.works[6000] in engine(lib).works_to_check()
