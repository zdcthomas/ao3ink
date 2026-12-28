# AO3 Ink

A desktop app that sends Archive of Our Own (AO3) stories to an Xteink X4
e-reader that runs [CrossPoint](https://github.com/crosspoint-reader/crosspoint-reader)
firmware.

**[Download for Mac](https://github.com/zdcthomas/ao3ink/releases/latest)** ·
[Install on a Mac](#install-on-a-mac) · [Install on Linux](#install-on-linux)

- Paste AO3 work or series links.
- Import your AO3 bookmarks or your Marked for Later list (needs your AO3 login).
- Browse an author's works and tick the ones you want (Add stories → Browse an
  author's works…).
- Keep works in progress updated: each sync checks them for new chapters and
  replaces the copy on the reader. A work in progress whose entry on your
  bookmarks or Marked for Later list shows no change is not read again, except
  once a week.
- Each book carries its series, part number, summary and fandom, so readers that
  group books by series can do so.
- Send the books to the reader over Wi-Fi.

## Install on a Mac

You need macOS 14 (Sonoma) or later.

1. Find out which Mac you have. Open the Apple menu and choose **About This
   Mac**. It shows either **Chip: Apple** (M1, M2 and so on) or **Processor:
   Intel**.
2. Open the [latest release](https://github.com/zdcthomas/ao3ink/releases/latest).
   Under **Assets**, download the file that ends in `Apple-Silicon.dmg` or
   `Intel.dmg`.
3. Open the downloaded file. Drag **AO3 Ink** onto the **Applications** folder.
4. Open **AO3 Ink** from Applications. The first time, macOS stops it, because
   the app does not have a paid Apple developer signature. Click **Done**, not
   **Move to Trash**.
5. Open **System Settings → Privacy & Security** and scroll down to
   **Security**. Next to the line about AO3 Ink, click **Open Anyway**. Confirm
   with your password.

You do steps 4 and 5 only for a version that you install by hand.

macOS can also ask these questions:

- **Find devices on your local network?** Click **Allow**. The app sends books
  to your reader over your Wi-Fi. If you clicked Don't Allow, turn on AO3 Ink in
  **System Settings → Privacy & Security → Local Network**.
- **Use your confidential information in your keychain?** The app keeps your AO3
  password in the Mac's keychain. macOS can ask again after an update. Click
  **Always Allow**.

**To update,** click **Update now** when the app says that a new version is ready.
It gets the new version, installs it and opens again. Your stories and settings
stay. Version 0.1.0 cannot do this yet: download the new version and drag it onto
Applications one more time.

## Install on Linux

With [pipx](https://pipx.pypa.io) (Python 3.11 or later):

```bash
pipx install git+https://github.com/zdcthomas/ao3ink
```

Then start the window with `ao3ink-gui`. When a new version is ready, the window
offers **Update now**.

With Nix, this starts the window without an install:

```bash
nix run github:zdcthomas/ao3ink
```

With Nix, the window tells you about a new version, and Nix installs it: add
`--refresh` to the command above.

## First use

The first start opens a short setup:

1. **Your AO3 account.** The app checks the username and password with AO3
   before it saves them. The password goes in the system keychain (macOS
   Keychain or the Linux Secret Service). Leave both empty to use pasted links
   to public works only.
2. **Your reader.** On the reader, open **File Transfer** and join your Wi-Fi
   network, then click **Look for my reader**. If the reader is not found, type
   the address on its screen. Skip the step when the reader is not around.
3. **Which stories.** Tick your bookmarks, your Marked for Later list, or both.

After that, **Get new stories** does everything: it reads the lists again,
checks unfinished works for new chapters, downloads what changed and sends it.

- The reader does not have to be on. Books wait on the computer; the window
  looks for the reader every 10 seconds and sends them when it shows File
  Transfer. Turn this off in Settings.
- The window shows what it is doing and about how long is left. The technical
  log is behind **Show details**.
- The reader address, the folder on the reader (`/AO3`) and the pause between
  AO3 requests are in Settings under **Advanced**.
- When a story gets new chapters, its file on the reader is replaced, and
  CrossPoint then forgets the reading position in it. Use the chapter list on the
  reader to find your place.
- At each start the app asks GitHub if there is a new version of the app. Turn this
  off in Settings.

## Feedback, usage counts and error reports

**Send feedback…** at the bottom of the window (also in the Help menu) sends a
message to the maker of the app. The form shows what goes with the message: the
app version, the system, and the last problems of this run without story titles,
links or your AO3 name. You can leave that out. A picture of the window goes with
it only if you tick the box.

**Usage counts** are off until you turn them on in the setup or in Settings. They
say that the app started, or that a run ended: how many stories were downloaded,
sent or had a problem, with the app version, the system and a random number. They
never carry story titles, authors, links or your AO3 name. If you turn them off,
the app forgets the random number.

**Error reports** are on. You can turn them off in the setup or in Settings, and nothing
is sent before you finish the setup. When something in the app breaks in a way it did
not expect, a report says what broke and where in
the code, with the app version and the system. Titles, links, file names and your
AO3 name are taken out first. AO3 being busy, a wrong password or a missing reader
is not an error, so nothing is sent for those.

All of them go to a small server of this project. It does not store IP addresses. The code
is in [hub.py](src/ao3ink/hub.py).

## How it works

- AO3 has no API. The app reads AO3's HTML pages.
- Since November 2026 AO3 offers only HTML downloads. The app builds the EPUB
  itself: one file per chapter, with a table of contents. If AO3 offers EPUB
  again, the app uses AO3's EPUB.
- AO3 limits automated clients. The app waits 12 seconds between requests
  (change this in Settings) and waits longer when AO3 answers HTTP 429.
  A list of 100 works takes about 40 minutes on the first sync.
- The reader's web server takes the books: `POST /upload` on CrossPoint's
  File Transfer mode.
- Settings: `ao3ink config`. Local copies of the books: `ao3ink config` shows
  the folder.

## Command line

The pipx install also gives you the `ao3ink` command. With Nix, use
`nix run github:zdcthomas/ao3ink#cli --` in its place.

```bash
ao3ink add https://archiveofourown.org/works/12345
```

```bash
ao3ink import bookmarks
```

```bash
ao3ink sync
```

`ao3ink sync --no-send` builds the books without the reader.
`ao3ink convert work.html` turns a saved AO3 HTML download into an EPUB.

## Tests

```bash
nix develop path:. -c env QT_QPA_PLATFORM=offscreen python -m pytest
```

The tests use made-up stories and two fake servers (AO3 and the reader). They
need no network.

## Make a release

1. Change `__version__` in `src/ao3ink/__init__.py`, and push to `main`. It is the
   only place that holds the version.
2. Push a tag with the same number:

```bash
git tag v0.2.1 && git push origin v0.2.1
```

GitHub Actions then tests and builds the Mac app for Apple Silicon and Intel, and
makes the release with both files. Before that, it checks that the built app can
update itself. The installed apps offer the release to their users by themselves. See
[macos-release.yml](.github/workflows/macos-release.yml).

## Credits

Some of the AO3 page handling (busy pages, sign-out detection, special work
pages, list fingerprints) follows what [FanFicFare](https://github.com/JimmXinu/FanFicFare)
and [ao3downloader](https://github.com/nianeyna/ao3downloader) learned. The code
here is written fresh; no code was copied from them.

## Licence

[MIT](LICENSE). The Mac app also contains Python, Qt for Python (LGPL-3) and other
open-source packages, each under its own licence.

This is an unofficial app. It is not connected to the Organization for
Transformative Works, Archive of Our Own, Xteink or CrossPoint.
