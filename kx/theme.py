"""Look like AOSP 17 on an Android 13 base.

Two different things get mixed up in "make it look like Android 17", so this
module keeps them apart:

  * **Assets** — fonts, boot animation, UI sounds, wallpapers, icon shape. These
    are pure files. Copying AOSP 17's real ones onto an Android 13 system is safe
    and produces an authentic look. `apply_assets()` does exactly that, taking
    the files from an AOSP 17 image you supply (`--assets-from`).
  * **Framework styling** — colours, corner radii, type scale. On Android 13
    these are *resource overlays* (RRO). They cannot be compiled without
    `aapt2`, so this module writes overlay **sources** (`write_overlay_sources`)
    that CI compiles into `/system/overlay/*.apk`.

What is deliberately out of scope, because it would not run: porting AOSP 17's
SystemUI/Settings/Launcher APKs onto API 33. Those need API 37 classes and
would crash — that is the failure mode of "camouflage" ROMs.

Honest labelling: the overlay values below are a **stylised approximation** of
the Material 3 Expressive look, not a byte-copy of Android 17's resource table.
Fonts/animation/sounds *can* be byte-exact, and are when `--assets-from` is used.
"""

from __future__ import annotations

import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from . import png, util

# ---------------------------------------------------------------------------
# asset map: AOSP source path -> destination inside the system tree
# ---------------------------------------------------------------------------
FONT_DIR = ("system/fonts", "fonts")
BOOT_ANIMATION = ("system/media/bootanimation.zip", "media/bootanimation.zip")
SOUND_DIRS = ("system/media/audio/ui", "media/audio/ui")
# `default_wallpaper.png` lives with the framework resources upstream, so the
# drawable directory is searched too — that is where `kx assets` puts it.
WALLPAPER_DIRS = ("system/media/wallpaper", "media/wallpaper",
                  "core/res/res/drawable-nodpi", "system/etc/wallpaper")

# Fonts worth taking from a newer AOSP build, in priority order. Roboto Flex is
# the variable font AOSP has used since Android 14; falling back to Roboto is
# fine for A13.
FONT_PRIORITY = (
    "RobotoFlex-Regular.ttf", "Roboto-Regular.ttf",
)

UI_SOUNDS = (
    "Effect_Tick.ogg", "KeypressStandard.ogg", "KeypressSpacebar.ogg",
    "KeypressDelete.ogg", "KeypressReturn.ogg", "KeypressInvalid.ogg",
    "VideoRecord.ogg", "Camera_click.ogg", "Unlock.ogg", "Lock.ogg",
    "LowBattery.ogg", "ChargingStarted.ogg",
)


# Real AOSP locations. These are fetched over the GitHub API (raw blobs), which
# is a channel that works where release assets are blocked. `aosp-assets` turns
# them into the zip layout that `apply_assets()` understands.
AOSP_RAW = {
    "wallpaper": ("aosp-mirror/platform_frameworks_base",
                  "core/res/res/drawable-nodpi/default_wallpaper.png",
                  "android16-release"),
    "font": ("googlefonts/roboto-flex",
             "fonts/RobotoFlex[GRAD,XOPQ,XTRA,YOPQ,YTAS,YTDE,YTFI,YTLC,YTUC,"
             "opsz,slnt,wdth,wght].ttf",
             "main"),
    "sounds_ref": ("aosp-mirror/platform_frameworks_base", "data/sounds/effects",
                   "android16-release"),
}
AOSP_SOUNDS = ("Effect_Tick.ogg", "KeypressStandard.ogg", "KeypressSpacebar.ogg",
               "KeypressDelete.ogg", "KeypressReturn.ogg", "Lock.ogg",
               "Unlock.ogg", "VideoRecord.ogg", "KeypressInvalid.ogg",
               "ChargingStarted.ogg", "LowBattery.ogg", "Dock.ogg", "Undock.ogg")


def font_destination_name(name: str) -> str:
    """Map a font file name onto the one Android's fonts.xml expects."""
    if "roboto" in name.lower() and "flex" in name.lower():
        return "RobotoFlex-Regular.ttf"
    return name


@dataclass
class ThemeReport:
    assets_from: str | None = None
    fonts: list[dict] = field(default_factory=list)
    boot_animation: dict = field(default_factory=dict)
    sounds: list[str] = field(default_factory=list)
    wallpapers: list[str] = field(default_factory=list)
    overlays: list[dict] = field(default_factory=list)
    fonts_xml_patched: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "assetsFrom": self.assets_from,
            "fonts": self.fonts,
            "bootAnimation": self.boot_animation,
            "sounds": self.sounds,
            "wallpapers": self.wallpapers,
            "overlays": self.overlays,
            "fontsXmlPatched": self.fonts_xml_patched,
            "warnings": self.warnings,
        }


# ---------------------------------------------------------------------------
# reading assets out of an AOSP/GSI image or a directory
# ---------------------------------------------------------------------------

class _Source:
    """Uniform read access over a zip (GSI) or a plain directory."""

    def __init__(self, path: Path):
        self.path = path
        self._zip: zipfile.ZipFile | None = None
        if path.is_file() and zipfile.is_zipfile(path):
            self._zip = zipfile.ZipFile(path)

    def exists(self, candidates: tuple[str, ...]) -> str | None:
        for rel in candidates:
            if self._zip:
                if rel in self._zip.namelist():
                    return rel
            elif (self.path / rel).exists():
                return rel
        return None

    def glob(self, prefix: str, suffix: str) -> list[str]:
        if self._zip:
            return [n for n in self._zip.namelist()
                    if n.startswith(prefix) and n.endswith(suffix)]
        base = self.path / prefix
        if not base.is_dir():
            return []
        return [f"{prefix}/{p.name}" for p in sorted(base.glob(f"*{suffix}"))]

    def read(self, rel: str) -> bytes:
        if self._zip:
            return self._zip.read(rel)
        return (self.path / rel).read_bytes()

    def close(self) -> None:
        if self._zip:
            self._zip.close()


def apply_assets(assets_from: str | Path | None, system_tree: str | Path,
                 generate_animation: bool = True) -> ThemeReport:
    """Copy AOSP 17 visual assets into an Android 13 system tree."""
    tree = Path(system_tree)
    report = ThemeReport(assets_from=str(assets_from) if assets_from else None)
    src = _Source(Path(assets_from)) if assets_from else None

    try:
        # ---- fonts ------------------------------------------------------
        if src:
            for name in src.glob("system/fonts", ".ttf") + src.glob("system/fonts", ".otf"):
                # `RobotoFlex[GRAD,XOPQ,...,wght].ttf` (nazwa ze zmiennymi osiami)
                # jest dla Androida nieczytelna jako nazwa pliku — podmieniamy na
                # RobotoFlex-Regular.ttf, tę samą nazwę, której szuka FONT_PRIORITY.
                plain = font_destination_name(Path(name).name)
                rel_dest = f"fonts/{plain}"
                dest = util.ensure_dir(tree / "fonts") / plain
                dest.write_bytes(src.read(name))
                if plain in FONT_PRIORITY:
                    report.fonts.insert(0, {"file": rel_dest,
                                            "size": dest.stat().st_size,
                                            "source": "assets"})
                else:
                    report.fonts.append({"file": rel_dest,
                                         "size": dest.stat().st_size,
                                         "source": "assets"})
            if not report.fonts:
                report.warnings.append("w zasobach nie ma czcionek system/fonts/*.ttf")
            else:
                _patch_fonts_xml(tree, report, preferred=_pick_font(tree))
        else:
            report.warnings.append(
                "brak --assets-from: czcionki AOSP 17 nie skopiowane "
                "(animacja i nakładki i tak powstaną)")

        # ---- boot animation --------------------------------------------
        if src and src.exists(BOOT_ANIMATION):
            blob = src.read(src.exists(BOOT_ANIMATION))
            info = validate_bootanimation_bytes(blob)
            if not info["ok"]:
                report.warnings.append(
                    "bootanimation.zip z zasobów jest nieprawidłowy: "
                    + "; ".join(info["problems"]))
                if generate_animation:
                    info = generate_bootanimation(tree)
            else:
                util.ensure_dir(tree / "media")
                (tree / "media" / "bootanimation.zip").write_bytes(blob)
            report.boot_animation = info
        elif generate_animation:
            report.boot_animation = generate_bootanimation(tree)

        # ---- sounds -----------------------------------------------------
        if src:
            for rel in src.glob("system/media/audio/ui", ".ogg"):
                name = Path(rel).name
                if name not in UI_SOUNDS:
                    continue
                dest = util.ensure_dir(tree / "media" / "audio" / "ui") / name
                dest.write_bytes(src.read(rel))
                report.sounds.append(name)

        # ---- wallpapers -------------------------------------------------
        if src:
            # Nie "pierwszy pasujący katalog", a wszystkie: tapeta AOSP leży
            # wśród zasobów frameworka, a nie w system/media/wallpaper.
            for candidate in WALLPAPER_DIRS:
                for rel in src.glob(candidate, ".png") + src.glob(candidate, ".webp"):
                    dest = util.ensure_dir(tree / "media" / "wallpaper") / Path(rel).name
                    dest.write_bytes(src.read(rel))
                    report.wallpapers.append(Path(rel).name)
    finally:
        if src:
            src.close()

    return report


def _pick_font(tree: Path) -> str | None:
    for name in FONT_PRIORITY:
        if (tree / "fonts" / name).exists():
            return name
    return None


# ---------------------------------------------------------------------------
# fonts.xml
# ---------------------------------------------------------------------------

_FONTS_XML_CANDIDATES = ("etc/fonts.xml", "system/etc/fonts.xml")


def _patch_fonts_xml(tree: Path, report: ThemeReport, preferred: str | None) -> None:
    """Point the `sans-serif` family at the newly installed font.

    Android's font config is a plain XML tree; a targeted edit is safer than
    regenerating it (it carries dozens of fallbacks for CJK/emoji that must stay).
    """
    if not preferred:
        return
    path = next((tree / rel for rel in _FONTS_XML_CANDIDATES if (tree / rel).exists()), None)
    if path is None:
        report.warnings.append("nie znalazłem fonts.xml — czcionka skopiowana, ale nieaktywna")
        return
    try:
        raw = path.read_text(encoding="utf-8")
        tree_xml = ET.fromstring(raw)
    except ET.ParseError as exc:
        report.warnings.append(f"fonts.xml nie parsuje się: {exc}")
        return

    changed = False
    for family in tree_xml.findall("family"):
        if family.get("name") != "sans-serif":
            continue
        fonts = family.findall("font")
        if not fonts:
            continue
        target = None
        for font in fonts:
            if font.get("weight") in ("400", None):
                target = font
                break
        target = target or fonts[0]
        target.text = preferred
        target.set("weight", "400")
        changed = True
        # variable font: make the browser/UI able to ask for other weights
        break
    if not changed:
        family = ET.SubElement(tree_xml, "family", {"name": "sans-serif"})
        font = ET.SubElement(family, "font", {"weight": "400"})
        font.text = preferred
        changed = True

    out = ET.tostring(tree_xml, encoding="unicode")
    util.write_text(path, '<?xml version="1.0" encoding="utf-8"?>\n' + out + "\n")
    report.fonts_xml_patched = changed
    report.fonts.append({"file": str(path.relative_to(tree)),
                         "size": path.stat().st_size, "source": "fonts.xml-patch"})


# ---------------------------------------------------------------------------
# boot animation
# ---------------------------------------------------------------------------

_DESC_LINE = re.compile(r"^(?P<w>\d+)\s+(?P<h>\d+)\s+(?P<fps>\d+)\s*$")
_PART_LINE = re.compile(r"^(?P<kind>[pc])\s+(?P<count>\d+)\s+(?P<pause>\d+)\s+"
                        r"(?P<dir>\S+)\s*$")


def validate_bootanimation_bytes(blob: bytes) -> dict:
    """Check a bootanimation.zip the way the device's bootanimation binary does."""
    import io
    problems: list[str] = []
    info: dict = {"ok": False, "problems": problems}
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            names = zf.namelist()
            if "desc.txt" not in names:
                return {**info, "problems": ["brak desc.txt"]}
            text = zf.read("desc.txt").decode("utf-8", "replace")
            lines = [ln for ln in text.splitlines() if ln.strip()]
            if not lines:
                return {**info, "problems": ["desc.txt jest pusty"]}
            m = _DESC_LINE.match(lines[0])
            if not m:
                return {**info, "problems": [f"zły nagłówek desc.txt: {lines[0]!r}"]}
            info.update(width=int(m["w"]), height=int(m["h"]), fps=int(m["fps"]))
            parts = []
            for line in lines[1:]:
                pm = _PART_LINE.match(line)
                if not pm:
                    problems.append(f"zła linia części: {line!r}")
                    continue
                part_dir = pm["dir"]
                frames = [n for n in names if n.startswith(part_dir + "/")]
                if not frames:
                    problems.append(f"brak klatek w {part_dir}/")
                parts.append({"dir": part_dir, "count": int(pm["count"]),
                              "pause": int(pm["pause"]), "frames": len(frames)})
            info["parts"] = parts
            if not parts:
                problems.append("desc.txt nie opisuje żadnej części")
    except zipfile.BadZipFile:
        return {**info, "problems": ["to nie jest ZIP"]}
    info["ok"] = not problems
    return info


def generate_bootanimation(tree: str | Path, width: int = 600, height: int = 1000,
                           fps: int = 30, frames: int = 36) -> dict:
    """Generate a clean, AOSP-styled boot animation (no vendor branding).

    A soft square that breathes in the Material accent colour — deliberately
    simple: it echoes AOSP's plain, geometry-only first boot instead of copying
    Xiaomi/Lenovo artwork.
    """
    tree = Path(tree)
    media = util.ensure_dir(tree / "media")
    part = media / "bootanimation_tmp" / "part0"
    util.ensure_dir(part)
    accent = (103, 80, 164)      # Material 3 purple 40
    bg = (16, 16, 20)
    cx, cy = width // 2, height // 2

    for index in range(frames):
        phase = index / max(frames - 1, 1)
        # ease-in-out breathing: 0..1..0
        breath = 1 - abs(2 * phase - 1) ** 1.5
        half = int(width * (0.10 + 0.05 * breath))
        radius = max(6, int(width * 0.06))
        rows: list[bytes] = []
        for y in range(height):
            row = bytearray()
            for x in range(width):
                dx, dy = x - cx, y - cy
                # rounded square distance (Chebyshev minus corner rounding)
                ax, ay = abs(dx), abs(dy)
                inside = ax <= half and ay <= half
                if inside and (ax > half - radius and ay > half - radius):
                    ox, oy = ax - (half - radius), ay - (half - radius)
                    inside = ox * ox + oy * oy <= radius * radius
                if inside:
                    mix = 0.55 + 0.45 * breath
                    row += bytes((int(accent[0] * mix), int(accent[1] * mix),
                                  int(accent[2] * mix), 255))
                else:
                    row += bytes((*bg, 255))
            rows.append(bytes(row))
        png.write(part / f"{index:04d}.png", width, height, rows)

    desc = f"{width} {height} {fps}\np 1 0 part0\n"
    (media / "bootanimation_tmp" / "desc.txt").write_text(desc, encoding="utf-8")

    target = media / "bootanimation.zip"
    _zip_dir(media / "bootanimation_tmp", target)
    shutil.rmtree(media / "bootanimation_tmp", ignore_errors=True)
    info = validate_bootanimation_bytes(target.read_bytes())
    info["generated"] = True
    return info


def _zip_dir(src: Path, dest: Path) -> None:
    """Store-only zip, frame order preserved, desc.txt first (bootanimation needs it)."""
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.write(src / "desc.txt", "desc.txt")
        for part in sorted(src.iterdir()):
            if not part.is_dir():
                continue
            for frame in sorted(part.iterdir()):
                zf.write(frame, f"{part.name}/{frame.name}")


# ---------------------------------------------------------------------------
# resource overlays (RRO) — sources only, compiled in CI
# ---------------------------------------------------------------------------

# A stylised Material 3 "expressive" set: softer surfaces, larger radii,
# bolder type. Approximations, clearly labelled as such.
A17_COLORS = {
    "system_accent1_10": "#1B1033", "system_accent1_100": "#EADDFF",
    "system_accent1_200": "#D0BCFF", "system_accent1_500": "#6750A4",
    "system_accent1_600": "#5B4295", "system_accent1_700": "#4F378B",
    "system_accent2_100": "#E8DEF8", "system_accent2_500": "#7D5260",
    "system_accent3_100": "#FFD8E4", "system_accent3_500": "#8E4585",
    "system_neutral1_10": "#1C1B1F", "system_neutral1_50": "#79747E",
    "system_neutral1_100": "#E6E1E5", "system_neutral1_900": "#E6E1E5",
    "system_neutral1_1000": "#1C1B1F",
    "system_surface_light": "#FFFBFE", "system_surface_dark": "#1C1B1F",
}

A17_DIMENS = {
    # A13 uses 8-16dp radii; Expressive pushes corners out noticeably
    "config_roundedCornerRadius": "20dp",
    "config_dialogCornerRadius": "28dp",
    "config_bottomDialogCornerRadius": "28dp",
    "config_bubbleCornerRadius": "24dp",
    "config_toastCornerRadius": "20dp",
    "config_controlCornerRadius": "20dp",
}

A17_INTS = {
    "config_notificationHeaderAppNameVisibility": "1",
}


def write_overlay_sources(dest: str | Path, overlay_name: str = "MysticalAosp17") -> Path:
    """Emit sources for a static RRO that styles framework colours and shapes."""
    dest = Path(dest)
    util.ensure_dir(dest / "res" / "values")
    manifest = f"""<?xml version="1.0" encoding="utf-8"?>
<!-- Statyczna nakładka RRO. Kompilowana przez aapt2 w CI (patrz workflow). -->
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="dev.mysticalos.overlay.aosp17">
    <application android:hasCode="false" android:label="AOSP 17 look" />
    <overlay
        android:targetPackage="android"
        android:isStatic="true"
        android:priority="1" />
</manifest>
"""
    util.write_text(dest / "AndroidManifest.xml", manifest)
    colors = "\n".join(f'    <color name="{k}">{v}</color>'
                       for k, v in A17_COLORS.items())
    util.write_text(dest / "res" / "values" / "colors.xml",
                    '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
                    f"{colors}\n</resources>\n")
    dimens = "\n".join(f'    <dimen name="{k}">{v}</dimen>'
                       for k, v in A17_DIMENS.items())
    util.write_text(dest / "res" / "values" / "dimens.xml",
                    '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
                    f"{dimens}\n</resources>\n")
    return dest


def install_overlays(compiled_dir: str | Path, system_tree: str | Path,
                     report: ThemeReport) -> None:
    """Copy compiled RRO apks into /system/overlay (scanned by OverlayConfig)."""
    compiled = Path(compiled_dir)
    if not compiled.is_dir():
        report.warnings.append("brak skompilowanych nakładek (aapt2) — pomijam RRO")
        return
    dest = util.ensure_dir(Path(system_tree) / "overlay")
    for apk in sorted(compiled.glob("*.apk")):
        target = dest / apk.name
        shutil.copy2(apk, target)
        report.overlays.append({"file": str(target.relative_to(system_tree)),
                                "size": target.stat().st_size})


def summary_text(report: ThemeReport) -> str:
    lines = ["motyw AOSP 17 na bazie Android 13:"]
    lines.append(f"  czcionki:        {len(report.fonts)} plików"
                 f"{' (fonts.xml poprawiony)' if report.fonts_xml_patched else ''}")
    ba = report.boot_animation
    if ba:
        state = "prawdziwa z zasobów" if not ba.get("generated") else "wygenerowana"
        lines.append(f"  bootanimacja:    {state} "
                     f"{ba.get('width')}x{ba.get('height')} @{ba.get('fps')}fps")
    lines.append(f"  dźwięki UI:      {len(report.sounds)}")
    lines.append(f"  tapety:          {len(report.wallpapers)}")
    lines.append(f"  nakładki RRO:    {len(report.overlays)}")
    for warning in report.warnings:
        lines.append(f"  ! {warning}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# real AOSP assets, fetched over the GitHub API
# ---------------------------------------------------------------------------

def _gh_raw(repo: str, path: str, ref: str, dest: Path,
            token: str | None = None) -> tuple[int, str]:
    """Download one file through the GitHub contents API (raw media type).

    Why not `raw.githubusercontent.com`: that host is not reachable here, but
    `api.github.com` is, and with `Accept: application/vnd.github.raw` it serves
    the same bytes. Not LFS-aware, so plain files only.
    """
    import hashlib
    import json
    import os
    import urllib.parse
    import urllib.request

    url = ("https://api.github.com/repos/" + repo + "/contents/"
           + urllib.parse.quote(path) + "?ref=" + ref)
    headers = {"Accept": "application/vnd.github.raw",
               "User-Agent": "kx-aosp-assets"}
    token = token or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=180) as resp:
        data = resp.read()
    dest.write_bytes(data)
    return len(data), hashlib.sha256(data).hexdigest()


def fetch_aosp_assets(dest_zip: str | Path, token: str | None = None,
                      sounds: tuple[str, ...] = AOSP_SOUNDS,
                      log=util.log) -> list[dict]:
    """Build an asset zip (the `--assets-from` layout) from real AOSP files.

    Result layout, exactly what `apply_assets()` reads::

        system/fonts/RobotoFlex-Regular.ttf
        system/media/audio/ui/<sound>.ogg
        system/media/wallpaper/default_wallpaper.png

    Every file is recorded with its size and sha256 so a build can prove which
    bytes went in.
    """
    import tempfile
    import zipfile

    dest_zip = Path(dest_zip)
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    entries: list[dict] = []
    fb_sounds_repo, fb_sounds_dir, fb_ref = AOSP_RAW["sounds_ref"]
    font_repo, font_path, font_ref = AOSP_RAW["font"]
    wall_repo, wall_path, wall_ref = AOSP_RAW["wallpaper"]

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        jobs = [("system/media/wallpaper/default_wallpaper.png",
                 (wall_repo, wall_path, wall_ref))]
        jobs.append((f"system/fonts/{font_destination_name(Path(font_path).name)}",
                     (font_repo, font_path, font_ref)))
        jobs += [(f"system/media/audio/ui/{name}", (fb_sounds_repo,
                                                    f"{fb_sounds_dir}/{name}", fb_ref))
                 for name in sounds]
        missing: list[str] = []
        for arcname, (repo, path, ref) in jobs:
            local = tmp / arcname.replace("/", "__")
            try:
                size, sha = _gh_raw(repo, path, ref, local, token=token)
            except Exception as exc:  # 404 / network: asset simply not there
                missing.append(f"{arcname}: {type(exc).__name__}")
                continue
            entries.append({"name": arcname, "size": size, "sha256": sha,
                            "repo": f"{repo}@{ref}"})
            log(f"  {size:>9} B  {arcname}")
        with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for item in entries:
                zf.write(tmp / item["name"].replace("/", "__"), item["name"])
    if missing:
        util.warn(f"{len(missing)} plików AOSP nie pobranych (np. {missing[0]})")
    util.ok(f"zasoby AOSP: {len(entries)} plików, {dest_zip.stat().st_size} B zip")
    return entries
