# PyInstaller recipe for the macOS app. Run from the project folder:
#     pyinstaller --noconfirm packaging/ao3ink.spec
import re
from pathlib import Path

root = Path(SPECPATH).parent
version = re.search(r'__version__ = "([^"]+)"', (root / "src/ao3ink/__init__.py").read_text())[1]

a = Analysis(
    [str(root / "packaging" / "launch.py")],
    pathex=[str(root / "src")],
    excludes=["tkinter", "pytest"],
)
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="AO3 Ink", console=False)
files = COLLECT(exe, a.binaries, a.datas, name="AO3 Ink")
app = BUNDLE(
    files,
    name="AO3 Ink.app",
    icon=str(root / "packaging" / "icon.png"),
    bundle_identifier="io.github.zdcthomas.ao3ink",
    version=version,
    info_plist={
        "CFBundleDisplayName": "AO3 Ink",
        "LSMinimumSystemVersion": "14.0",  # the oldest macOS that Qt's packages support
        "LSApplicationCategoryType": "public.app-category.books",
        "NSHighResolutionCapable": True,
        # macOS 15 and later ask before an app may talk to devices on the home network.
        "NSLocalNetworkUsageDescription": "AO3 Ink sends your stories to your e-reader over Wi-Fi.",
    },
)
