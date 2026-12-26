import zipfile
from io import BytesIO

import pytest

from ao3ink.ao3 import _chapters_complete, page_is_logged_in, parse_list_page, parse_login_token, parse_ref, parse_work_page
from ao3ink.epub import build_epub, parse_ao3_html, safe_filename

from conftest import FIX


def test_parse_ref():
    assert parse_ref("https://archiveofourown.org/works/123/chapters/456") == ("work", 123)
    assert parse_ref("archiveofourown.org/series/9") == ("series", 9)
    assert parse_ref(" 77 ") == ("work", 77)
    assert parse_ref("https://example.com") is None


def test_chapters_complete():
    assert _chapters_complete("3/3")
    assert not _chapters_complete("2/?")
    assert not _chapters_complete("2/5")


def test_work_page():
    w = parse_work_page((FIX / "work_page.html").read_text(), 4242)
    assert (w.title, w.author, w.chapters, w.complete) == ("The Lighthouse Keeper", "testauthor", "2/?", False)
    assert w.updated_at == 1790000000
    assert w.html_url.endswith("/downloads/4242/The_Lighthouse_Keeper.html?updated_at=1790000000")
    assert w.epub_url is None


def test_work_page_prefers_epub_when_offered():
    html = (FIX / "work_page.html").read_text().replace(
        "</ul>\n  </li>",
        '<li><a href="/downloads/4242/X.epub?updated_at=1790000001">EPUB</a></li></ul>\n  </li>', 1)
    w = parse_work_page(html, 4242)
    assert w.epub_url.endswith(".epub?updated_at=1790000001")
    assert w.updated_at == 1790000001


def test_list_page_and_pagination():
    p1 = parse_list_page((FIX / "bookmarks_p1.html").read_text())
    assert p1.work_ids == [4242] and p1.series_ids == [9]
    assert p1.next_url.endswith("/users/me/bookmarks?page=2")
    p2 = parse_list_page((FIX / "bookmarks_p2.html").read_text())
    assert p2.work_ids == [5000] and p2.next_url is None


def test_login_helpers():
    assert parse_login_token('<form id="new_user"><input name="authenticity_token" value="abc"/></form>') == "abc"
    assert page_is_logged_in('<body class="logged-in">')
    assert not page_is_logged_in('<body class="logged-out">')


def test_story_from_multichapter_download():
    st = parse_ao3_html((FIX / "download_multi.html").read_bytes(), 4242)
    assert st.title == "The Lighthouse Keeper"
    assert st.author == "testauthor"
    assert st.language == "fr"
    assert [s.title for s in st.sections] == ["Title page", "Chapter 1: Fog", "Chapter 2", "Afterword"]
    ch1 = st.sections[1].body
    assert "End of chapter one." in ch1           # chapter end notes stay with their chapter
    assert "<script" not in ch1 and "onclick" not in ch1
    assert "[image: a map]" in ch1 and "<img" not in ch1
    assert "<br />" in ch1 and "<br>" not in ch1   # XHTML, not HTML
    assert "toc-heading" not in st.sections[0].body


def test_epub_structure():
    st = parse_ao3_html((FIX / "download_multi.html").read_bytes(), 4242)
    data = build_epub(st)
    z = zipfile.ZipFile(BytesIO(data))
    names = z.namelist()
    assert names[0] == "mimetype"
    assert z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
    assert z.read("mimetype") == b"application/epub+zip"
    assert {"META-INF/container.xml", "OEBPS/content.opf", "OEBPS/nav.xhtml", "OEBPS/toc.ncx"} <= set(names)
    assert sum(n.startswith("OEBPS/text/") for n in names) == 4
    opf = z.read("OEBPS/content.opf").decode()
    assert "<dc:creator>testauthor</dc:creator>" in opf and "<dc:language>fr</dc:language>" in opf
    from lxml import etree
    for n in names:
        if n.endswith((".xhtml", ".opf", ".ncx", ".xml")):
            etree.fromstring(z.read(n))  # every file is well-formed XML


def test_safe_filename():
    assert safe_filename('A/B', 'Why? "Now": <yes>', 5) == "AB - Why Now yes (5).epub"
    long = safe_filename("x", "y" * 300, 1)
    assert len(long) < 110 and long.endswith("(1).epub")


def test_author_page_blurbs():
    from ao3ink.ao3 import parse_blurb_page

    p1 = parse_blurb_page((FIX / "author_p1.html").read_text())
    assert [w.id for w in p1.works] == [4242, 7001, 7002]
    assert (p1.page, p1.pages) == (1, 2)
    assert p1.next_url.endswith("/users/testauthor/works?page=2")
    salt = p1.works[1]
    assert (salt.title, salt.authors, salt.fandoms, salt.words, salt.chapters, salt.complete) == (
        "Salt Roads", "testauthor", "Original Work", 54301, "12/12", True)
    assert salt.updated == "10 Jan 2026" and salt.summary == "Two travellers and a mule."
    assert p1.works[2].restricted and not salt.restricted
    assert p1.works[0].summary == "A test summary & more."
    p2 = parse_blurb_page((FIX / "author_p2.html").read_text())
    assert (p2.page, p2.pages, p2.next_url) == (2, 2, None)


def test_author_ref():
    from ao3ink.ao3 import parse_author_ref

    assert parse_author_ref("testauthor") == ("testauthor", None)
    assert parse_author_ref(" @testauthor ") == ("testauthor", None)
    assert parse_author_ref("https://archiveofourown.org/users/testauthor/pseuds/Other%20Name/works?page=2") == (
        "testauthor", "Other Name")
    assert parse_author_ref("archiveofourown.org/users/testauthor/profile") == ("testauthor", None)
    assert parse_author_ref("Pen Name (testauthor)") == ("testauthor", "Pen Name")
    assert parse_author_ref("two words") is None
    assert parse_author_ref("") is None


@pytest.mark.parametrize("kind", ["gone", "locked", "unrevealed", "forbidden", "adult"])
def test_work_page_states(kind):
    from ao3ink.ao3 import work_page_state

    state, link = work_page_state((FIX / f"state_{kind}.html").read_text())
    assert state == kind
    assert (link is not None) == (kind == "adult")


def test_normal_work_page_state():
    from ao3ink.ao3 import work_page_state

    assert work_page_state((FIX / "work_page.html").read_text()) == ("work", None)


def test_busy_pages():
    from ao3ink.ao3 import page_is_busy

    assert page_is_busy("<html><head><title>Just a moment...</title></head></html>")
    assert page_is_busy('<html><body><div id="cf-wrapper"></div></body></html>')
    assert page_is_busy((FIX / "state_busy_503.html").read_text())
    assert not page_is_busy((FIX / "work_page.html").read_text())
    assert not page_is_busy((FIX / "bookmarks_p1.html").read_text())


def test_links_to_other_sites_are_not_works():
    assert parse_ref("https://www.fanfiction.net/works/123") is None
    assert parse_ref("https://ao3.org/works/123") == ("work", 123)
    assert parse_ref("archiveofourown.org/collections/fest/works/0123") == ("work", 123)
    assert parse_ref("https://download.archiveofourown.org/downloads/77/x.html") is None


def test_list_fingerprint():
    from ao3ink.ao3 import parse_list_page

    page = parse_list_page((FIX / "author_p1.html").read_text())
    assert page.fingerprints[7001] == "12/12|54,301|10 Jan 2026"


def test_story_metadata_goes_into_the_epub():
    from ao3ink.epub import build_epub, parse_ao3_html

    story = parse_ao3_html((FIX / "download_multi.html").read_bytes(), 4242)
    assert story.series == [("Lights & Sea", 2)]
    assert story.summary == "A test summary & more."
    assert story.fandoms == ["Original Work"] and story.authors == ["testauthor"]
    assert story.published == "2026-01-01"
    with zipfile.ZipFile(BytesIO(build_epub(story))) as z:
        opf = z.read("OEBPS/content.opf").decode() if "OEBPS/content.opf" in z.namelist() else next(
            z.read(n).decode() for n in z.namelist() if n.endswith(".opf"))
    assert '<meta property="belongs-to-collection" id="series1">Lights &amp; Sea</meta>' in opf
    assert '<meta refines="#series1" property="group-position">2</meta>' in opf
    assert '<meta name="calibre:series_index" content="2"/>' in opf
    assert "<dc:description>A test summary &amp; more.</dc:description>" in opf
