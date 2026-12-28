"""Local state: settings, the tracked works, and the built EPUB files."""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from platformdirs import user_config_dir, user_data_dir

APP = "ao3ink"

SOURCE_URL = "url"
SOURCE_BOOKMARKS = "bookmarks"
SOURCE_MARKED = "marked-for-later"


def _write_json(path: Path, data, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    if private:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


@dataclass
class Settings:
    ao3_username: str = ""
    device_host: str = "crosspoint.local"
    device_folder: str = "/AO3"
    request_delay: float = 12.0  # seconds between AO3 requests
    keep_wips_updated: bool = True
    follow_bookmarks: bool = False   # read the AO3 bookmarks again on every sync
    follow_marked: bool = False      # read the Marked for Later list again on every sync
    auto_send: bool = True           # window: send waiting books when the reader appears
    setup_done: bool = False         # window: the first-run setup was finished or skipped
    check_updates: bool = True       # window: look for a new version of the app at each start
    last_version: str = ""           # window: the version that ran last, to say when it was updated
    share_usage: bool = False        # window: send usage counts to the maker of the app (see hub.py)
    usage_id: str = ""               # a random number for those counts; empty while they are off
    # window: send a report when something unexpected fails (see hub.py). Version 0.3.1 wrote
    # "share_errors": false for everybody without a question, so that name is not read any more.
    send_error_reports: bool = True

    @classmethod
    def load(cls, path: Path) -> "Settings":
        if not path.exists():
            return cls()
        raw = json.loads(path.read_text(encoding="utf-8"))
        known = {f.name for f in fields(cls)}
        s = cls(**{k: v for k, v in raw.items() if k in known})
        s._file_keys = set(raw)
        return s

    def save(self, path: Path) -> None:
        _write_json(path, asdict(self))


@dataclass
class Work:
    id: int
    title: str = ""
    author: str = ""
    chapters: str = ""          # as AO3 shows it, e.g. "5/?" or "12/12"
    complete: bool = False
    updated_at: int = 0         # AO3's updated_at stamp from the download link
    restricted: bool = False    # visible to logged-in users only
    sources: list[str] = field(default_factory=list)
    filename: str = ""          # EPUB file name in the local epub folder
    built_updated_at: int = 0   # updated_at of the local EPUB
    sent_updated_at: int = 0    # updated_at of the copy on the reader
    error: str = ""
    error_kind: str = ""        # "gone", "hidden", "login" or "other"; the window words the status from it
    download_url: str = ""      # from the last check; carries updated_at
    ignored: bool = False       # removed by the user; list imports skip it
    # "chapters|words|date" from the last bookmarks or Marked for Later page, and the same at the
    # last check of the work's own page. Equal means no new chapter, so the check can be skipped.
    list_fingerprint: str = ""
    checked_fingerprint: str = ""
    checked_at: float = 0.0     # time.time() of the last check of the work's own page

    @property
    def url(self) -> str:
        return f"https://archiveofourown.org/works/{self.id}"

    @property
    def status(self) -> str:
        if self.ignored:
            return "removed"
        if self.error:
            return "error"
        if not self.built_updated_at:
            return "new"
        if self.updated_at > self.built_updated_at:
            return "update available"
        if self.built_updated_at > self.sent_updated_at:
            return "ready to send"
        return "on reader"


class Library:
    def __init__(self, data_dir: Path | None = None, config_dir: Path | None = None):
        self.data_dir = Path(data_dir or user_data_dir(APP))
        self.config_dir = Path(config_dir or user_config_dir(APP))
        self.epub_dir = self.data_dir / "epubs"
        self.epub_dir.mkdir(parents=True, exist_ok=True)
        self.settings = Settings.load(self.settings_path)
        self.works: dict[int, Work] = {}
        if self.works_path.exists():
            for raw in json.loads(self.works_path.read_text(encoding="utf-8")):
                known = {f.name for f in fields(Work)}
                w = Work(**{k: v for k, v in raw.items() if k in known})
                self.works[w.id] = w
        # Settings files from before the follow_* settings: a list was followed once it was imported.
        file_keys = getattr(self.settings, "_file_keys", None)
        if file_keys is not None:
            sources = {src for w in self.active() for src in w.sources}
            if "follow_bookmarks" not in file_keys:
                self.settings.follow_bookmarks = SOURCE_BOOKMARKS in sources
            if "follow_marked" not in file_keys:
                self.settings.follow_marked = SOURCE_MARKED in sources

    @property
    def settings_path(self) -> Path:
        return self.config_dir / "settings.json"

    @property
    def works_path(self) -> Path:
        return self.data_dir / "works.json"

    @property
    def cookies_path(self) -> Path:
        return self.data_dir / "ao3-cookies.json"

    def save(self) -> None:
        self.settings.save(self.settings_path)
        _write_json(self.works_path, [asdict(w) for w in sorted(self.works.values(), key=lambda w: w.id)])

    def add(self, work_id: int, source: str) -> Work | None:
        """Track a work. A work the user removed comes back only from a pasted link."""
        w = self.works.get(work_id)
        if w is None:
            w = self.works[work_id] = Work(id=work_id)
        elif w.ignored:
            if source != SOURCE_URL:
                return None
            w.ignored = False
        if source not in w.sources:
            w.sources.append(source)
        return w

    def active(self) -> list[Work]:
        return [w for w in self.works.values() if not w.ignored]

    def remove(self, work_id: int) -> None:
        """Stop tracking a work and delete its local EPUB. The reader's copy stays."""
        w = self.works.get(work_id)
        if w is None:
            return
        if w.filename:
            (self.epub_dir / w.filename).unlink(missing_ok=True)
        self.works[work_id] = Work(id=w.id, title=w.title, author=w.author, sources=w.sources, ignored=True)

    def epub_path(self, w: Work) -> Path:
        return self.epub_dir / w.filename

    def load_cookies(self) -> list[dict]:
        if self.cookies_path.exists():
            data = json.loads(self.cookies_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        return []

    def save_cookies(self, cookies: list[dict]) -> None:
        _write_json(self.cookies_path, cookies, private=True)
