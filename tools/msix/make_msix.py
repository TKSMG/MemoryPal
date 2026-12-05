"""Package the PyInstaller build (release/MemoryPal) as an MSIX for the Microsoft Store.

The Store signs the package when it is published, so this makes an unsigned
MSIX. Partner Center gives the app an identity; set these repository
variables (Settings > Secrets and variables > Actions > Variables) to match it
before uploading, or the Store refuses the package:

  MSIX_IDENTITY_NAME       Package/Identity/Name, e.g. 12345YourName.MemoryPal
  MSIX_PUBLISHER           Package/Identity/Publisher, e.g. CN=ABCD1234-...
  MSIX_PUBLISHER_DISPLAY   Package/Properties/PublisherDisplayName

Usage: python tools/msix/make_msix.py release/MemoryPal release/MemoryPal-Windows-Store.msix
"""
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "latest_app"))

from memorypal import icon  # noqa: E402

# Two kinds of logo. Start tiles are full-bleed: the pine tile runs to every
# edge, so no plate colour shows around them. The package logo (StoreLogo,
# which App Installer shows) and the app-list/taskbar icons (Square44x44Logo)
# are the rounded tile on a transparent background, like the .exe icon; App
# Installer's flyout layout draws it without a plate.
# BackgroundColor stays "transparent": a solid colour there made Windows plate
# the taskbar icon, drawing it as a soft pine square instead of the crisp
# rounded tile the non-MSIX install shows. (mobile/assets/icon.png is a full-bleed
# square because iOS rounds it itself.)
SCALES = (100, 125, 150, 200, 400)
TARGET_SIZES = (16, 20, 24, 30, 32, 36, 40, 48, 60, 64, 72, 80, 96, 256)
# (name, width, height, tile share of the short side); share None = full-bleed.
LOGOS = (
    ("StoreLogo", 50, 50, 1.0),
    ("Square44x44Logo", 44, 44, 0.92),
    ("Square150x150Logo", 150, 150, None),
    ("Square310x310Logo", 310, 310, None),
    ("Wide310x150Logo", 310, 150, None),
)
# Middle of the tile's top-to-bottom shade (icon.LOGO_COLORS top/bottom), for
# App Installer's accent colour.
PLATE_COLOR = "#196b59"

# App Installer (the window that opens when you double-click the .msix) draws
# the package logo on its own square in the Windows accent colour, whatever the
# manifest's BackgroundColor says, so a full-bleed logo still sat on a blue
# frame. Its accent colour comes from this file at a fixed path in the package
# (learn.microsoft.com/windows/msix/app-installer/how-to-create-custom-app-installer-ux),
# so pine here makes the Install button pine. AccentColor alone left the logo's
# frame blue on Windows 11 (0.54.1). The window keeps its normal layout and
# Icon swaps in a big full-bleed logo of our own for the stretched package logo.
# (The "flyout" layout dropped the accent square but pushed the logo against
# the window's left edge.) It moves version and
# capabilities behind a link, which is fine for a store-signed app.
INSTALLER_LOGO = "Images/AppInstallerLogo.png"
INSTALLER_LOGO_SIZE = 256
APP_INSTALLER_DATA = """<?xml version="1.0" encoding="utf-8"?>
<AppInstallerUX xmlns="http://schemas.microsoft.com/msix/appinstallerux"
                xmlns:ux="http://schemas.microsoft.com/msix/appinstallerux"
                xmlns:ux2="http://schemas.microsoft.com/msix/appinstallerux/2"
                IgnorableNamespaces="ux ux2" Version="1.0.0">
  <UX AccentColor="{plate}">
    <Icon Logo="{logo}" />
  </UX>
</AppInstallerUX>
"""

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
         xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"
         xmlns:rescap="http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"
         IgnorableNamespaces="uap rescap">
  <Identity Name="{name}" Publisher="{publisher}" Version="{version}" ProcessorArchitecture="x64" />
  <Properties>
    <DisplayName>MemoryPal</DisplayName>
    <PublisherDisplayName>{publisher_display}</PublisherDisplayName>
    <Logo>Assets\\StoreLogo.png</Logo>
  </Properties>
  <Dependencies>
    <TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.17763.0" MaxVersionTested="10.0.26100.0" />
  </Dependencies>
  <Resources>
    <Resource Language="en-us" />
  </Resources>
  <Applications>
    <Application Id="MemoryPal" Executable="MemoryPal.exe" EntryPoint="Windows.FullTrustApplication">
      <uap:VisualElements DisplayName="MemoryPal" Description="Flashcards, memory practice and study plans."
                          BackgroundColor="transparent"
                          Square150x150Logo="Assets\\Square150x150Logo.png" Square44x44Logo="Assets\\Square44x44Logo.png">
        <uap:DefaultTile Wide310x150Logo="Assets\\Wide310x150Logo.png" Square310x310Logo="Assets\\Square310x310Logo.png" />
      </uap:VisualElements>
    </Application>
  </Applications>
  <Capabilities>
    <Capability Name="internetClient" />
    <rescap:Capability Name="runFullTrust" />
    <DeviceCapability Name="microphone" />
  </Capabilities>
</Package>
"""


def store_version():
    """pyproject's 0.48.3 as 0.48.3.0: the Store wants four parts with the last one 0."""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    parts = re.search(r'^version\s*=\s*"([\d.]+)"', text, re.M).group(1).split(".")
    return ".".join((parts + ["0", "0", "0"])[:3] + ["0"])


def tile_image(side, master):
    """The rounded logo tile, side x side, with transparent corners."""
    if side <= 64:
        # Drawn directly at small sizes, which stays crisp where a shrunk copy blurs.
        rows = icon.render_icon_pixels(side)
        return Image.frombytes("RGBA", (side, side), bytes(value for row in rows for pixel in row for value in pixel))
    return master.resize((side, side), Image.LANCZOS)


def shade(width, height):
    """The tile's top-to-bottom shade as a full rectangle."""
    top, bottom = icon.rgba(icon.LOGO_COLORS["top"]), icon.rgba(icon.LOGO_COLORS["bottom"])
    column = Image.new("RGBA", (1, height))
    for y in range(height):
        column.putpixel((0, y), tuple(icon.blend(top, bottom, (y + 0.5) / height)))
    return column.resize((width, height), Image.NEAREST)


def logo(width, height, share, master):
    side = min(width, height)
    if share is None:
        # Full-bleed: the rounded tile at full height over its own shade, so the
        # corners vanish into a plain pine rectangle with the mark centred. Built
        # at the master's size and shrunk as one opaque picture, so the tile's
        # edge leaves no faint arc. (Plates are never taller than wide.)
        big = master.width
        big_width = round(big * width / side)
        canvas = shade(big_width, big)
        canvas.alpha_composite(master, ((big_width - big) // 2, 0))
        return canvas.resize((width, height), Image.LANCZOS)
    tile_side = max(1, round(side * share))
    if side - tile_side < 2 and side >= 16:
        tile_side = side - 2  # keep at least a 1px edge so the corners read as rounded
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    canvas.alpha_composite(tile_image(tile_side, master), ((width - tile_side) // 2, (height - tile_side) // 2))
    return canvas


def master_image():
    rows = icon.render_icon_pixels(1024, scale=1)
    return Image.frombytes("RGBA", (1024, 1024), bytes(value for row in rows for pixel in row for value in pixel))


def write_assets(folder):
    """Every scale and target size Windows asks for, so it never stretches a small image.

    The qualified names (scale-200, targetsize-32_altform-unplated, ...) only
    work through resources.pri, which make_pri() builds from this folder.
    """
    folder.mkdir(parents=True, exist_ok=True)
    master = master_image()
    for name, width, height, share in LOGOS:
        for scale in SCALES:
            logo(round(width * scale / 100), round(height * scale / 100), share, master).save(folder / f"{name}.scale-{scale}.png")
    for size in TARGET_SIZES:
        image = logo(size, size, LOGOS[1][3], master)
        # Plain (tile background, which is transparent), dark taskbar and light taskbar.
        for suffix in ("", "_altform-unplated", "_altform-lightunplated"):
            image.save(folder / f"Square44x44Logo.targetsize-{size}{suffix}.png")


def make_pri(sdk_tool, layout):
    """Index Assets/ into resources.pri so Windows can pick the right logo file."""
    makepri = Path(sdk_tool).with_name("makepri.exe")
    makepri = str(makepri) if makepri.exists() else (shutil.which("makepri") or sys.exit("makepri.exe not found; install the Windows 10/11 SDK."))
    with tempfile.TemporaryDirectory() as temp:
        project = Path(temp) / "pri"
        shutil.copytree(layout / "Assets", project / "Assets")
        shutil.copy(layout / "AppxManifest.xml", project / "AppxManifest.xml")
        config = Path(temp) / "priconfig.xml"
        subprocess.run([makepri, "createconfig", "/cf", str(config), "/dq", "en-US", "/pv", "10.0.0", "/o"], check=True)
        # One resources.pri with every scale: the default config splits scales into
        # resources.scale-*.pri, which only work as separate packages in a bundle.
        text = config.read_text(encoding="utf-8")
        config.write_text(re.sub(r"\s*<packaging>.*?</packaging>", "", text, flags=re.S), encoding="utf-8")
        subprocess.run([makepri, "new", "/pr", str(project), "/cf", str(config), "/mn", str(project / "AppxManifest.xml"),
                        "/of", str(layout / "resources.pri"), "/o"], check=True)
        # Print what the index holds for the taskbar logo, so a build log shows
        # whether the targetsize/unplated files were picked up.
        dump = Path(temp) / "dump.xml"
        subprocess.run([makepri, "dump", "/if", str(layout / "resources.pri"), "/of", str(dump), "/dt", "detailed", "/o"], check=True)
        text = dump.read_text(encoding="utf-8", errors="replace")
        start = text.find('name="Square44x44Logo.png"')
        print(text[max(0, start - 200):start + 12000] if start >= 0 else "resources.pri has no Square44x44Logo.png entry")


def find_makeappx():
    found = shutil.which("makeappx")
    if found:
        return found
    kits = sorted(glob.glob(r"C:\Program Files (x86)\Windows Kits\10\bin\10.*\x64\makeappx.exe"))
    if not kits:
        sys.exit("makeappx.exe not found; install the Windows 10/11 SDK.")
    return kits[-1]


def main(app_dir, out_path):
    app_dir, out_path = Path(app_dir), Path(out_path)
    if not (app_dir / "MemoryPal.exe").exists():
        sys.exit(f"{app_dir} has no MemoryPal.exe; build the app first.")
    with tempfile.TemporaryDirectory() as temp:
        layout = Path(temp) / "layout"
        shutil.copytree(app_dir, layout)
        write_assets(layout / "Assets")
        data = layout / "Msix.AppInstaller.Data"
        data.mkdir()
        # A big full-bleed logo for App Installer, which otherwise stretches the
        # 50px StoreLogo and blurs it. Full-bleed, because the normal layout
        # still draws its accent square behind the logo and rounded corners
        # would let the blue show. The docs don't say whether
        # Icon/@Logo is relative to the package root or to this folder, so the
        # same path works from both.
        big = logo(INSTALLER_LOGO_SIZE, INSTALLER_LOGO_SIZE, None, master_image())
        for base in (layout, data):
            (base / "Images").mkdir(exist_ok=True)
            big.save(base / INSTALLER_LOGO)
        (data / "MSIXAppInstallerData.xml").write_text(
            APP_INSTALLER_DATA.format(plate=PLATE_COLOR, logo=INSTALLER_LOGO.replace("/", "\\")), encoding="utf-8")
        (layout / "AppxManifest.xml").write_text(MANIFEST.format(
            name=escape(os.environ.get("MSIX_IDENTITY_NAME") or "MemoryPal.MemoryPal"),
            publisher=escape(os.environ.get("MSIX_PUBLISHER") or "CN=MemoryPal"),
            publisher_display=escape(os.environ.get("MSIX_PUBLISHER_DISPLAY") or "MemoryPal"),
            version=store_version(),
            plate=PLATE_COLOR,
        ), encoding="utf-8")
        makeappx = find_makeappx()
        make_pri(makeappx, layout)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([makeappx, "pack", "/o", "/d", str(layout), "/p", str(out_path)], check=True)
    print(f"Built {out_path}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
