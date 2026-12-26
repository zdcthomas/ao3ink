"""Command line: the same jobs as the window, for scripts and cron."""
from __future__ import annotations

import argparse
import getpass
import sys
from dataclasses import fields
from pathlib import Path

from . import __version__, secrets
from .ao3 import AO3Error
from .crosspoint import CrossPointError
from .epub import build_epub, parse_ao3_html, safe_filename
from .library import Library, Settings
from .logfile import setup_logging
from .sync import Engine


def _settings_set(lib: Library, pairs: list[str]) -> None:
    types = {f.name: f.type for f in fields(Settings)}
    for pair in pairs:
        key, _, value = pair.partition("=")
        if key not in types:
            raise SystemExit(f"Unknown setting {key}. Known: {', '.join(types)}")
        current = getattr(lib.settings, key)
        if isinstance(current, bool):
            value = value.lower() in ("1", "true", "yes", "on")
        elif isinstance(current, float):
            value = float(value)
        setattr(lib.settings, key, value)
    lib.save()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ao3ink", description="Send AO3 stories to an Xteink X4 running CrossPoint.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="show tracked works and their status")
    p = sub.add_parser("add", help="track AO3 work or series links")
    p.add_argument("links", nargs="+")
    p = sub.add_parser("remove", help="stop tracking works (by work id)")
    p.add_argument("ids", nargs="+", type=int)
    p = sub.add_parser("import", help="track your AO3 bookmarks or Marked for Later list")
    p.add_argument("which", choices=["bookmarks", "marked"])
    p = sub.add_parser("sync", help="check, download what changed, and send to the reader")
    p.add_argument("--no-send", action="store_true", help="build the EPUBs but do not send them")
    sub.add_parser("send", help="send built EPUBs that are not on the reader yet")
    sub.add_parser("login", help="save your AO3 password in the system keychain")
    sub.add_parser("logout", help="forget the saved AO3 password and login cookies")
    p = sub.add_parser("config", help="show settings, or set key=value")
    p.add_argument("pairs", nargs="*")
    p = sub.add_parser("convert", help="turn a saved AO3 HTML download into an EPUB (no network)")
    p.add_argument("html", type=Path)
    p.add_argument("-o", "--out", type=Path)
    p.add_argument("--id", type=int, default=0, help="the AO3 work id, for the EPUB identifier")
    args = ap.parse_args(argv)
    setup_logging()

    if args.cmd == "convert":
        story = parse_ao3_html(args.html.read_bytes(), args.id)
        out = args.out or args.html.with_name(safe_filename(story.author, story.title, args.id))
        out.write_bytes(build_epub(story))
        print(out)
        return 0

    lib = Library()
    eng = Engine(lib)
    try:
        if args.cmd == "list":
            for w in sorted(lib.active(), key=lambda w: (w.author.lower(), w.title.lower())):
                print(f"{w.id:>10}  {w.status:<17} {w.chapters:>7}  {w.author} - {w.title or '(not checked yet)'}")
                if w.error:
                    print(f"{'':>12}{w.error}")
        elif args.cmd == "add":
            ids = eng.add_refs(args.links)
            print(f"Tracking {len(ids)} work(s). Run `ao3ink sync` to download them.")
        elif args.cmd == "remove":
            for wid in args.ids:
                lib.remove(wid)
            lib.save()
        elif args.cmd == "import":
            if args.which == "bookmarks":
                eng.import_bookmarks()
            else:
                eng.import_marked_for_later()
        elif args.cmd == "sync":
            eng.sync(send=not args.no_send)
        elif args.cmd == "send":
            eng.send()
        elif args.cmd == "login":
            user = lib.settings.ao3_username or input("AO3 username: ").strip()
            lib.settings.ao3_username = user
            lib.save()
            pw = getpass.getpass(f"AO3 password for {user}: ")
            eng.password = pw
            if not secrets.set_password(user, pw):
                print("No system keychain found. The password is not saved; log in again next time.")
            lib.cookies_path.unlink(missing_ok=True)
            eng.ensure_login()
        elif args.cmd == "logout":
            secrets.delete_password(lib.settings.ao3_username)
            lib.cookies_path.unlink(missing_ok=True)
            print("Forgot the AO3 password and login cookies.")
        elif args.cmd == "config":
            if args.pairs:
                _settings_set(lib, args.pairs)
            for f in fields(Settings):
                print(f"{f.name} = {getattr(lib.settings, f.name)}")
            print(f"(settings: {lib.settings_path}; books: {lib.epub_dir})")
    except (AO3Error, CrossPointError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
