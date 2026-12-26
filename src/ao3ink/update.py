"""Find a newer release on GitHub, and replace this copy of the app with it.

What happens depends on how the app was installed:

- the Mac app downloads the disk image, checks it, swaps the app and starts again
- a pipx install updates its own Python environment and starts again
- Nix and source folders are managed elsewhere, so the window only shows the release page

The download must come from this project's GitHub releases over HTTPS and match the SHA-256
that GitHub publishes for it. The app has no paid Apple signature, so that is the check there is.
"""
from __future__ import annotations

import hashlib
import importlib.util
import logging
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import requests
from platformdirs import user_cache_dir

from . import __version__

logger = logging.getLogger("ao3ink.update")

REPO = "zdcthomas/ao3ink"
FEED = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
FILES = f"https://github.com/{REPO}/releases/download/"
BUNDLE_ID = "io.github.zdcthomas.ao3ink"
MAC_LABELS = {"arm64": "Apple-Silicon", "x86_64": "Intel"}
MAX_BYTES = 500_000_000


class UpdateError(Exception):
    """The update did not happen. The installed app is unchanged."""


class UpdateStopped(UpdateError):
    pass


class NeedsHand(UpdateError):
    """The new version is downloaded and checked, but this app may not replace itself."""

    def __init__(self, reason: str, dmg: Path):
        super().__init__(reason)
        self.dmg = dmg


@dataclass
class Release:
    version: str
    page: str
    url: str = ""     # the disk image for this Mac; empty on other systems
    sha256: str = ""
    size: int = 0


def parse_version(text: str) -> tuple[int, ...] | None:
    """"v0.10.2" -> (0, 10, 2). None for anything else, such as a test release."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+){1,3})", text.strip())
    return tuple(int(n) for n in m.group(1).split(".")) if m else None


# ------------------------------------------------------- how it is installed

def install_kind() -> str:
    """"mac-app", "pipx" or "other"."""
    if getattr(sys, "frozen", False):
        return "mac-app" if sys.platform == "darwin" and bundle_path() else "other"
    if "pipx" in Path(sys.prefix).parts and importlib.util.find_spec("pip"):
        return "pipx"
    return "other"


def bundle_path() -> Path | None:
    """The .app folder this program runs from."""
    exe = Path(sys.executable).resolve()
    app = exe.parents[2] if len(exe.parents) > 2 else None
    return app if app and app.suffix == ".app" else None


# ------------------------------------------------------------------- check

def _headers() -> dict[str, str]:
    return {"User-Agent": f"ao3ink/{__version__}", "Accept": "application/vnd.github+json"}


def find_newer(feed: str = FEED, current: str = __version__, kind: str | None = None) -> Release | None:
    """The newest release, if it is newer than this version and has a file for this computer."""
    r = requests.get(feed, headers=_headers(), timeout=15)
    if r.status_code == 404:  # no release yet
        return None
    r.raise_for_status()
    data = r.json()
    new, now = parse_version(str(data.get("tag_name", ""))), parse_version(current)
    if new is None or now is None or new <= now:
        return None
    rel = Release(version=".".join(map(str, new)), page=RELEASES_PAGE)
    if (kind or install_kind()) != "mac-app":
        return rel
    ending = f"-{MAC_LABELS.get(platform.machine(), '?')}.dmg"
    for asset in data.get("assets", []):
        if str(asset.get("name", "")).endswith(ending):
            url, digest = str(asset.get("browser_download_url", "")), str(asset.get("digest") or "")
            if feed == FEED and not url.startswith(FILES):
                raise UpdateError(f"The release names a file outside this project: {url}")
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise UpdateError("The release has no checksum for its file.")
            rel.url, rel.sha256, rel.size = url, digest[7:], int(asset.get("size") or 0)
            return rel
    logger.info("Release %s has no file that ends in %s", rel.version, ending)
    return None


# ---------------------------------------------------------------- download

def download(rel: Release, folder: Path, on_percent: Callable[[int], None] = lambda p: None,
             stop: threading.Event | None = None) -> Path:
    """Get the release file and check it. A file that fails the check does not stay."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"AO3-Ink-{rel.version}.dmg"
    if not 0 < rel.size <= MAX_BYTES:
        raise UpdateError(f"The release names a file of {rel.size} bytes.")
    sha, got, shown = hashlib.sha256(), 0, -1
    try:
        with requests.get(rel.url, headers={"User-Agent": f"ao3ink/{__version__}"}, stream=True, timeout=30) as r:
            r.raise_for_status()
            with path.open("wb") as f:
                for block in r.iter_content(256 * 1024):
                    if stop is not None and stop.is_set():
                        raise UpdateStopped("Stopped.")
                    f.write(block)
                    sha.update(block)
                    got += len(block)
                    if got > rel.size:
                        break
                    if (percent := 100 * got // rel.size) != shown:
                        shown = percent
                        on_percent(percent)
        if got != rel.size or sha.hexdigest() != rel.sha256:
            raise UpdateError("The downloaded file is damaged: it does not match the release.")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


# --------------------------------------------------------------- the Mac app

def _clean_env() -> dict[str, str]:
    """A packaged app must not mistake itself for a child process of the one that starts it."""
    return {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}


def _run(*cmd: str | Path, timeout: float = 180) -> str:
    try:
        p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, env=_clean_env())
    except subprocess.TimeoutExpired as e:
        raise UpdateError(f"{Path(str(cmd[0])).name} did not finish in {timeout:.0f} seconds") from e
    if p.returncode:
        raise UpdateError(f"{Path(str(cmd[0])).name} failed ({p.returncode}): {(p.stderr or p.stdout).strip()[:500]}")
    return p.stdout


def _side_paths(app: Path) -> tuple[Path, Path]:
    """Hidden names next to the app, for the new copy and the old one. Same disk, so a rename is instant."""
    return app.with_name(f".{app.stem}.new.app"), app.with_name(f".{app.stem}.old.app")


def clean_up(app: Path | None = None) -> None:
    """Remove what an earlier update left behind. Only touches names that this module makes."""
    shutil.rmtree(download_folder(), ignore_errors=True)
    app = app or (bundle_path() if install_kind() == "mac-app" else None)
    if app and app.exists():
        for p in _side_paths(app):
            shutil.rmtree(p, ignore_errors=True)


def download_folder() -> Path:
    return Path(user_cache_dir("ao3ink")) / "update"


def _check_app(app: Path, version: str) -> None:
    """The new copy is this app, whole, the promised version, and it starts on this Mac."""
    _run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    if info.get("CFBundleIdentifier") != BUNDLE_ID:
        raise UpdateError(f"The disk image holds another app: {info.get('CFBundleIdentifier')}")
    said = _run(app / "Contents" / "MacOS" / info["CFBundleExecutable"], "--version").strip()
    if said != version:
        raise UpdateError(f"The disk image holds version {said!r}, not {version}.")


def swap(app: Path, new: Path, old: Path) -> None:
    """Put `new` in the place of `app`. If the second step fails, the first is undone."""
    os.rename(app, old)
    try:
        os.rename(new, app)
    except OSError:
        os.rename(old, app)
        raise


def install_mac(dmg: Path, version: str, app: Path) -> None:
    """Replace `app` with the one on the disk image. On any failure `app` is unchanged."""
    if app.is_relative_to("/Volumes") or "AppTranslocation" in app.parts:
        raise NeedsHand("The app does not run from the Applications folder.", dmg)
    new, old = _side_paths(app)
    try:
        for p in (new, old):
            if p.exists():
                shutil.rmtree(p)
        mount = Path(tempfile.mkdtemp(prefix="ao3ink-"))
        _run("/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", mount, dmg)
        try:
            found = [p for p in mount.glob("*.app") if not p.is_symlink()]
            if len(found) != 1:
                raise UpdateError(f"The disk image holds {len(found)} apps.")
            try:
                new.mkdir()
            except OSError as e:
                raise NeedsHand(f"This account may not change {app.parent}: {e}", dmg) from e
            _run("/usr/bin/ditto", found[0], new)
        finally:
            try:
                _run("/usr/bin/hdiutil", "detach", mount, "-force")
                mount.rmdir()
            except (UpdateError, OSError) as e:  # untidy, but no reason to give up
                logger.warning("Could not let go of the disk image: %s", e)
        _check_app(new, version)
        try:
            swap(app, new, old)
        except OSError as e:  # macOS can refuse to let an app change the Applications folder
            raise NeedsHand(f"macOS did not let the app replace itself: {e}", dmg) from e
    except BaseException:
        shutil.rmtree(new, ignore_errors=True)
        raise


# ------------------------------------------------------------ all of it

def install(rel: Release, on_percent: Callable[[int], None] = lambda p: None,
            stop: threading.Event | None = None) -> None:
    """Download and install `rel`. The caller then calls restart() and quits."""
    kind = install_kind()
    logger.info("Updating %s -> %s (%s)", __version__, rel.version, kind)
    if kind == "mac-app":
        app = bundle_path()
        dmg = download(rel, download_folder(), on_percent, stop)
        install_mac(dmg, rel.version, app)
        dmg.unlink(missing_ok=True)
    elif kind == "pipx":
        _run(sys.executable, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check",
             f"https://github.com/{REPO}/archive/refs/tags/v{rel.version}.tar.gz", timeout=900)
    else:
        raise UpdateError("This copy of the app cannot update itself.")


_WAIT = 'while kill -0 "$1" 2>/dev/null; do sleep 0.2; done; shift; '


def restart_command() -> list[str]:
    """A small shell job that waits until this process ends and then starts the app again."""
    pid = str(os.getpid())
    if install_kind() == "mac-app":
        app = bundle_path()
        return ["/bin/sh", "-c", _WAIT + 'open "$1"; rm -rf "$2"', "sh", pid, str(app), str(_side_paths(app)[1])]
    return ["/bin/sh", "-c", _WAIT + 'exec "$@"', "sh", pid, sys.executable, "-m", "ao3ink.gui"]


def restart() -> None:
    subprocess.Popen(restart_command(), start_new_session=True, env=_clean_env(), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_update(feed: str) -> int:
    """For the release build: update this very app from a release feed on this computer, and start it again."""
    if urlparse(feed).hostname != "127.0.0.1":
        print("The test feed must be on 127.0.0.1.")
        return 2
    rel = find_newer(feed)
    if rel is None:
        print("no newer version")
        return 1
    install(rel)
    restart()
    print(f"installed {rel.version}")
    return 0
