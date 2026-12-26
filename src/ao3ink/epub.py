"""Build an EPUB from AO3's HTML download.

Since November 2026 AO3 offers only HTML downloads. The HTML follows the
templates in otwcode/otwarchive app/views/downloads/: #preface, #chapters
(one "div.meta.group" + "div.userstuff" pair per chapter, or one bare
"div.userstuff" for a one-shot), then #afterword.

The EPUB holds one XHTML file per chapter so that the reader loads one
chapter at a time, plus EPUB 3 nav and EPUB 2 NCX tables of contents.
"""
from __future__ import annotations

import copy
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import escape
from io import BytesIO

from lxml import etree, html as lhtml


@dataclass
class Section:
    title: str
    body: str  # XHTML fragment
    in_toc: bool = True


@dataclass
class Story:
    work_id: int
    title: str
    author: str
    language: str = "en"
    sections: list[Section] = field(default_factory=list)
    authors: list[str] = field(default_factory=list)   # one entry per author, for the reader's author list
    summary: str = ""
    fandoms: list[str] = field(default_factory=list)
    series: list[tuple[str, int]] = field(default_factory=list)  # (series name, part number)
    published: str = ""  # YYYY-MM-DD


_PART_RE = re.compile(r"Part\s+(\d+)\s+of\s*$", re.I)
_PUBLISHED_RE = re.compile(r"Published:\s*(\d{4}-\d{2}-\d{2})")


def _text_with_breaks(el) -> str:
    """Plain text that keeps a line break for each <br> and each paragraph."""
    el = copy.deepcopy(el)
    for node in el.iter("br", "p", "div", "li"):
        node.tail = "\n" + (node.tail or "")
    lines = (re.sub(r"\s+", " ", line).strip() for line in el.text_content().split("\n"))
    return "\n".join(line for line in lines if line)


def _read_preface(preface, story: Story) -> None:
    """Fill in the series, summary, fandoms, authors and date from the download's preface."""
    for dt in preface.iter("dt"):
        name = _text(dt).rstrip(":").lower()
        dd = dt.getnext()
        if dd is None or dd.tag != "dd":
            continue
        if name in ("fandom", "fandoms"):
            story.fandoms = [_text(a) for a in dd.iter("a")] or [_text(dd)]
        elif name == "series":
            # "Part 2 of <a>Name</a>, Part 1 of <a>Other</a>"
            before = dd.text or ""
            for a in dd.iter("a"):
                if m := _PART_RE.search(before.strip().rstrip(",")):
                    story.series.append((_text(a), int(m.group(1))))
                before = a.tail or ""
        elif name == "stats":
            if m := _PUBLISHED_RE.search(_text(dd)):
                story.published = m.group(1)
    byline = preface.find('.//div[@class="byline"]')
    if byline is not None:
        story.authors = [_text(a) for a in byline.iter("a") if _text(a)]
    for p in preface.iter("p"):
        if _text(p).rstrip(":").lower() == "summary":
            quote = p.getnext()
            if quote is not None and quote.tag == "blockquote":
                story.summary = _text_with_breaks(quote)
            break


_LANG_CODES = {
    "english": "en", "español": "es", "français": "fr", "deutsch": "de", "italiano": "it",
    "português brasileiro": "pt-BR", "português europeu": "pt-PT", "русский": "ru",
    "中文-普通话 國語": "zh", "日本語": "ja", "한국어": "ko", "polski": "pl", "nederlands": "nl",
    "svenska": "sv", "suomi": "fi", "dansk": "da", "norsk": "no", "čeština": "cs",
    "magyar": "hu", "türkçe": "tr", "bahasa indonesia": "id", "tiếng việt": "vi",
}


def _text(el) -> str:
    return re.sub(r"\s+", " ", el.text_content()).strip() if el is not None else ""


def _clean(el) -> None:
    """Change one element tree in place so that it is safe, offline XHTML."""
    for bad in el.xpath(".//script|.//style|.//iframe|.//object|.//embed|.//form|.//input|.//button"):
        bad.drop_tree()
    for hidden in el.xpath('.//*[contains(concat(" ", normalize-space(@class), " "), " toc-heading ")]'):
        hidden.drop_tree()
    # The reader has no network: show a remote image as its alt text.
    for img in el.xpath(".//img"):
        alt = (img.get("alt") or "").strip()
        span = lhtml.Element("span")
        span.text = f"[image: {alt}]" if alt else "[image]"
        span.tail = img.tail
        img.getparent().replace(img, span)
    for node in el.iter():
        if not isinstance(node.tag, str):
            continue
        for attr in list(node.attrib):
            if attr.startswith("on"):
                del node.attrib[attr]
        if node.tag == "a" and node.get("href", "").startswith("#"):
            # Internal end-note links point at ids in other files. Drop the link, keep the text.
            node.attrib.pop("href", None)


def _xhtml(el) -> str:
    _clean(el)
    return etree.tostring(el, method="xml", encoding="unicode")


def parse_ao3_html(data: bytes | str, work_id: int) -> Story:
    doc = lhtml.fromstring(data if isinstance(data, bytes) else data.encode("utf-8"))
    preface = doc.get_element_by_id("preface", None)
    chapters = doc.get_element_by_id("chapters", None)
    afterword = doc.get_element_by_id("afterword", None)
    if chapters is None:
        raise ValueError("The HTML has no #chapters element. It is not an AO3 download.")

    title = _text(preface.find(".//h1")) if preface is not None else ""
    byline = preface.find('.//div[@class="byline"]') if preface is not None else None
    author = re.sub(r"^by\s+", "", _text(byline)) if byline is not None else "Anonymous"
    language = "en"
    if preface is not None:
        for dt in preface.iter("dt"):
            if _text(dt).rstrip(":").lower() == "language":
                dd = dt.getnext()
                language = _LANG_CODES.get(_text(dd).lower(), "en")
    if not title:
        title = _text(doc.find(".//title")).split(" - ")[0] or f"Work {work_id}"

    story = Story(work_id=work_id, title=title, author=author, language=language)
    if preface is not None:
        _read_preface(preface, story)

    if preface is not None:
        story.sections.append(Section("Title page", _xhtml(preface)))

    children = [c for c in chapters if isinstance(c.tag, str)]
    metas = [c for c in children if c.tag == "div" and "meta" in c.get("class", "").split() and "group" in c.get("class", "").split()]
    if metas:
        current: list = []
        current_title = ""
        for c in children:
            if c in metas:
                if current:
                    story.sections.append(Section(current_title, "\n".join(_xhtml(x) for x in current)))
                heading = c.find('.//h2')
                current_title = _text(heading) or f"Chapter {len(story.sections)}"
                current = [c]
            elif current:
                current.append(c)
        if current:
            story.sections.append(Section(current_title, "\n".join(_xhtml(x) for x in current)))
    else:
        body = [c for c in children if not ("toc-heading" in c.get("class", "").split())]
        story.sections.append(Section(title, "\n".join(_xhtml(x) for x in body)))

    if afterword is not None:
        # Keep the afterword only when it holds more than the "please comment" line.
        if afterword.find('.//div[@class="meta"]') is not None:
            story.sections.append(Section("Afterword", _xhtml(afterword)))

    return story


# ------------------------------------------------------------------ writer

_CSS = """\
body { margin: 0 0.4em; line-height: 1.35; }
h1, h2 { text-align: center; }
h1 { font-size: 1.5em; margin: 1em 0 0.3em; }
h2 { font-size: 1.25em; margin: 1em 0 0.6em; }
p { margin: 0 0 0.7em; }
blockquote { margin: 0.6em 1.2em; }
.byline { text-align: center; margin-bottom: 1em; }
p.message { text-align: center; font-size: 0.85em; }
dl.tags dt { font-weight: bold; margin-top: 0.4em; }
dl.tags dd { margin: 0 0 0 1em; }
.meta { margin-bottom: 1em; }
hr { border: 0; border-top: 1px solid; margin: 1.2em 20%; }
"""


def _page(title: str, body: str, lang: str, css: str = "style.css") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang}" lang="{lang}">\n'
        f'<head><meta charset="utf-8"/><title>{escape(title)}</title>'
        f'<link rel="stylesheet" type="text/css" href="{css}"/></head>\n'
        f"<body>\n{body}\n</body>\n</html>\n"
    )


def _extra_metadata(story: Story) -> str:
    """Authors, summary, fandoms, date and series. Series go in both the EPUB 3 form and the
    calibre form, because e-readers differ in which one they read."""
    out = [f"    <dc:creator>{escape(a)}</dc:creator>"
           for a in (story.authors or [story.author])]
    if story.summary:
        out.append(f"    <dc:description>{escape(story.summary)}</dc:description>")
    out += [f"    <dc:subject>{escape(f)}</dc:subject>" for f in story.fandoms if f]
    if story.published:
        out.append(f"    <dc:date>{story.published}</dc:date>")
    for i, (name, part) in enumerate(story.series, 1):
        out.append(f'    <meta property="belongs-to-collection" id="series{i}">{escape(name)}</meta>')
        out.append(f'    <meta refines="#series{i}" property="collection-type">series</meta>')
        out.append(f'    <meta refines="#series{i}" property="group-position">{part}</meta>')
    if story.series:
        name, part = story.series[0]
        out.append(f'    <meta name="calibre:series" content="{escape(name, {chr(34): "&quot;"})}"/>')
        out.append(f'    <meta name="calibre:series_index" content="{part}"/>')
    return "\n".join(out)


def build_epub(story: Story, modified: datetime | None = None) -> bytes:
    book_id = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'https://archiveofourown.org/works/{story.work_id}')}"
    modified = (modified or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    lang = story.language
    files = [(f"text/s{i:03d}.xhtml", s) for i, s in enumerate(story.sections, 1)]

    manifest = "\n".join(
        f'    <item id="s{i:03d}" href="{name}" media-type="application/xhtml+xml"/>'
        for i, (name, _) in enumerate(files, 1)
    )
    spine = "\n".join(f'    <itemref idref="s{i:03d}"/>' for i in range(1, len(files) + 1))
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="{lang}">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="bookid">{book_id}</dc:identifier>
    <dc:title>{escape(story.title)}</dc:title>
{_extra_metadata(story)}
    <dc:language>{lang}</dc:language>
    <dc:source>https://archiveofourown.org/works/{story.work_id}</dc:source>
    <dc:publisher>Archive of Our Own</dc:publisher>
    <meta property="dcterms:modified">{modified}</meta>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="css" href="style.css" media-type="text/css"/>
{manifest}
  </manifest>
  <spine toc="ncx">
{spine}
  </spine>
</package>
"""
    toc_items = [(name, s) for name, s in files if s.in_toc]
    nav_list = "\n".join(f'      <li><a href="{name}">{escape(s.title)}</a></li>' for name, s in toc_items)
    nav = _page(
        "Contents",
        f'<nav epub:type="toc" id="toc"><h2>Contents</h2>\n    <ol>\n{nav_list}\n    </ol>\n</nav>',
        lang,
    )
    points = "\n".join(
        f'    <navPoint id="p{i}" playOrder="{i}"><navLabel><text>{escape(s.title)}</text></navLabel>'
        f'<content src="{name}"/></navPoint>'
        for i, (name, s) in enumerate(toc_items, 1)
    )
    ncx = f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head><meta name="dtb:uid" content="{book_id}"/></head>
  <docTitle><text>{escape(story.title)}</text></docTitle>
  <navMap>
{points}
  </navMap>
</ncx>
"""
    container = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>
"""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/toc.ncx", ncx, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/style.css", _CSS, compress_type=zipfile.ZIP_DEFLATED)
        for name, s in files:
            z.writestr(f"OEBPS/{name}", _page(s.title, s.body, lang, "../style.css"), compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_filename(author: str, title: str, work_id: int, max_len: int = 90) -> str:
    """FAT32-safe "Author - Title (12345).epub" for the reader's SD card."""
    base = _UNSAFE.sub("", f"{author} - {title}").strip(" .")
    base = re.sub(r"\s+", " ", base)[:max_len].rstrip(" .")
    return f"{base} ({work_id}).epub"
