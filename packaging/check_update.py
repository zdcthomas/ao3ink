"""For the release build on macOS: does the built app really update itself?

    python packaging/check_update.py "dist/AO3 Ink.app" "next/AO3 Ink.app" 99.0.0

Puts the first app in /Applications, offers it the second one as a release on this computer,
and checks that the first app replaces itself, starts again and tidies up.
"""
import hashlib
import json
import platform
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

LABEL = {"arm64": "Apple-Silicon", "x86_64": "Intel"}[platform.machine()]
old_app, new_app, version = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
app = Path("/Applications") / old_app.name
exe = app / "Contents" / "MacOS" / "AO3 Ink"


def run(*cmd, **kw):
    return subprocess.run([str(c) for c in cmd], check=True, text=True, **kw)


def version_of_installed() -> str:
    return run(exe, "--version", capture_output=True, timeout=120).stdout.strip()


assert not app.exists(), f"{app} is already there"
with tempfile.TemporaryDirectory() as tmp:
    content, dmg = Path(tmp) / "content", Path(tmp) / f"AO3-Ink-{version}-{LABEL}.dmg"
    content.mkdir()
    run("ditto", new_app, content / new_app.name)
    (content / "Applications").symlink_to("/Applications")
    for left in range(4, -1, -1):  # hdiutil sometimes answers "Resource busy" on these machines
        try:
            run("hdiutil", "create", "-volname", "AO3 Ink", "-srcfolder", content, "-format", "UDZO", "-ov", dmg)
            break
        except subprocess.CalledProcessError:
            if not left:
                raise
            time.sleep(5)
    data = dmg.read_bytes()

    class Feed(BaseHTTPRequestHandler):
        def do_GET(self):
            body = data
            if self.path == "/latest":
                body = json.dumps({"tag_name": f"v{version}", "assets": [{
                    "name": dmg.name, "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                    "browser_download_url": f"{base}/{dmg.name}"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Feed)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()

    run("ditto", old_app, app)
    before = version_of_installed()
    assert before != version
    run(exe, "--test-update", f"{base}/latest", timeout=300)

after = version_of_installed()
assert after == version, f"still {after}"
run("codesign", "--verify", "--deep", "--strict", app)

deadline = time.monotonic() + 60
running = lambda: subprocess.run(["pgrep", "-f", str(exe)], capture_output=True).returncode == 0  # noqa: E731
leftovers = lambda: [p.name for p in app.parent.glob(".AO3 Ink*")]  # noqa: E731
while not (running() and not leftovers()):
    assert time.monotonic() < deadline, f"started again: {running()}, left behind: {leftovers()}"
    time.sleep(1)
time.sleep(5)
assert running(), "the new version started and then stopped"
print(f"Updated {before} -> {after}, and the new version is running.")
subprocess.run(["pkill", "-f", str(exe)])
