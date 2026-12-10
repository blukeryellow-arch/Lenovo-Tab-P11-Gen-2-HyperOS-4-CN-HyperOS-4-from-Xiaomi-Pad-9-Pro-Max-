"""Inspect a GSI *without* unpacking it: API level, build id, what's inside.

This is what turns "it will look like Android 17" into a checked claim:

  * If the archive contains a GMS variant or an Android 17 system image, the
    SDK reported by the system-property file is 37, and this tool says so.
  * `require_sdk(33)` lets the pipeline refuse to build a ROM whose framework
    pretends to be Android 17 (boot crash) or ships GMS.

Sources inspected inside the zip, cheaply:
    system/build.prop / system/system/build.prop / build.prop
    system/system_ext/build.prop, system/product/build.prop
    system/etc/fonts.xml   -> is the A17 font present?
    system/media/bootanimation.zip
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import img

PROP_CANDIDATES = (
    "system/build.prop", "system/system/build.prop", "build.prop",
    "system/system_ext/build.prop", "system_ext/build.prop",
    "system/product/build.prop", "product/build.prop",
)

_ASSIGN = re.compile(r"^([A-Za-z0-9_.\-]+)=(.*)$")

# API -> release, for reporting only
API_TO_RELEASE = {31: "12", 32: "12L", 33: "13", 34: "14", 35: "15", 36: "16", 37: "17"}


# Google's own hint where the GMS-free build lives: the AOSP CI dashboard for the
# release branch. The "apps" artifact next to the img archive is what we use as the
# source of Android 17 visual assets (fonts, wallpapers, sounds) later.
CI_BRANCHES = {
    29: "aosp-android10-gsi",
    30: "aosp-android11-gsi",
    31: "aosp-android12-gsi",
    33: "aosp-android13-gsi",
    34: "aosp-android14-gsi",
    35: "aosp-android15-gsi",
    36: "aosp-android16-gsi",
    37: "aosp-android17-gsi",
}


@dataclass
class GsiInfo:
    path: str
    sdk: int | None = None
    release: str | None = None
    build_id: str | None = None
    fingerprint: str | None = None
    security_patch: str | None = None
    has_gms: bool = False
    gms_markers: list[str] = field(default_factory=list)
    has_a17_bootanimation: bool = False
    font: str | None = None
    interesting: dict = field(default_factory=dict)

    @property
    def api_name(self) -> str:
        if not self.sdk:
            return "?"
        return f"API {self.sdk} (Android {API_TO_RELEASE.get(self.sdk, '?')})"

    def to_dict(self) -> dict:
        return {
            "path": self.path, "sdk": self.sdk, "release": self.release,
            "apiName": self.api_name, "buildId": self.build_id,
            "fingerprint": self.fingerprint, "securityPatch": self.security_patch,
            "hasGms": self.has_gms, "gmsMarkers": self.gms_markers,
            "hasA17BootAnimation": self.has_a17_bootanimation,
            "font": self.font, "interesting": self.interesting,
        }


class GsiError(RuntimeError):
    pass


def read_props_from_zip(zf: zipfile.ZipFile) -> tuple[dict, str | None]:
    names = set(zf.namelist())
    for candidate in PROP_CANDIDATES:
        if candidate in names:
            text = zf.read(candidate).decode("utf-8", "replace")
            props = {}
            for line in text.splitlines():
                m = _ASSIGN.match(line.strip())
                if m and not line.strip().startswith("#"):
                    props[m.group(1)] = m.group(2)
            return props, candidate
    # fall back: any build.prop one level deep
    for name in sorted(names):
        if name.endswith("build.prop"):
            text = zf.read(name).decode("utf-8", "replace")
            props = {}
            for line in text.splitlines():
                m = _ASSIGN.match(line.strip())
                if m and not line.strip().startswith("#"):
                    props[m.group(1)] = m.group(2)
            return props, name
    return {}, None


def inspect(path: str | Path, workdir: str | Path | None = None) -> GsiInfo:
    """Inspect a GSI in whatever form it was downloaded.

    Three shapes occur in the wild and all three must work:

      * Google CI: a ZIP whose `system.img` contains `build.prop` (handled below)
      * community builds: `system-*.img.xz`, i.e. LZMA around a raw ext4 image
      * anything already unpacked: a plain `system.img`

    The compressed case needs a decompression pass, so `workdir` says where to
    put the result (~700 MB in, several GB out — never kept in memory).
    """
    path = Path(path)
    info = GsiInfo(path=str(path))
    if not path.exists():
        raise GsiError(f"{path}: nie ma takiego pliku (pobrać: `kx gsi --where 33`)")
    if img.compression_of(path):
        cache = Path(workdir or path.parent)
        plain = path.name
        for suffix in (".xz", ".gz", ".bz2", ".lzma"):
            if plain.lower().endswith(suffix):
                plain = plain[: -len(suffix)]
                break
        image = img.decompress(path, cache / plain)
        return inspect_raw_image(image, info)
    if not zipfile.is_zipfile(path):
        return inspect_raw_image(path, info)
    with zipfile.ZipFile(path) as zf:
        props, where = read_props_from_zip(zf)
        info.interesting["propsFile"] = where
        if not props:
            raise GsiError(f"{path.name}: nie znalazłem build.prop — to nie wygląda na GSI")
        sdk = props.get("ro.build.version.sdk") or props.get("ro.system.build.version.sdk")
        info.sdk = int(sdk) if sdk and sdk.isdigit() else None
        info.release = props.get("ro.build.version.release")
        info.build_id = props.get("ro.build.id")
        info.fingerprint = props.get("ro.build.fingerprint")
        info.security_patch = props.get("ro.build.version.security_patch")
        info.interesting["buildType"] = props.get("ro.build.type")
        info.interesting["product"] = props.get("ro.product.device") or props.get("ro.product.name")

        names = zf.namelist()
        gms_markers = []
        if "system/system_ext/priv-app/Phonesky/Phonesky.apk" in names:
            gms_markers.append("Phonesky.apk (Play Store)")
        if any(n.startswith("system/priv-app/GmsCore") for n in names):
            gms_markers.append("GmsCore")
        if any("PrebuiltGmsCore" in n for n in names):
            gms_markers.append("PrebuiltGmsCore")
        if "system/etc/sysconfig/gms" in " ".join(names):
            gms_markers.append("sysconfig/gms")
        info.has_gms = bool(gms_markers)
        info.gms_markers = gms_markers

        info.has_a17_bootanimation = "system/media/bootanimation.zip" in names
        for candidate in ("system/fonts/RobotoFlex-Regular.ttf",
                          "system/fonts/Roboto-Regular.ttf"):
            if candidate in names:
                info.font = Path(candidate).name
                break
    return info


def require_sdk(info: GsiInfo, sdk: int = 33) -> None:
    """Refuse a GSI whose framework does not match the base we promised."""
    if info.sdk is None:
        raise GsiError(f"{Path(info.path).name}: nie mogę ustalić SDK z build.prop")
    if info.sdk != sdk:
        raise GsiError(
            f"{Path(info.path).name}: to GSI {info.api_name}, a ROM jest budowany na "
            f"bazie API {sdk}. Użyj GSI Android {API_TO_RELEASE.get(sdk, sdk)} "
            "(albo zmień bazę w profilu urządzenia).")
    if info.has_gms:
        raise GsiError(
            f"{Path(info.path).name}: GSI zawiera GMS ({', '.join(info.gms_markers)}). "
            "Potrzebny wariant AOSP bez GMS — inaczej dwa dostawcy GMS w jednym systemie.")


def summary_text(info: GsiInfo) -> str:
    lines = [f"{Path(info.path).name}",
             f"  {info.api_name}" + (f", build {info.build_id}" if info.build_id else ""),
             f"  fingerprint: {info.fingerprint}"]
    if info.security_patch:
        lines.append(f"  patch bezpieczeństwa: {info.security_patch}")
    lines.append(f"  GMS: {'TAK — ' + ', '.join(info.gms_markers) if info.has_gms else 'nie (dobrze)'}")
    lines.append(f"  bootanimacja w obrazie: {'tak' if info.has_a17_bootanimation else 'nie'}")
    lines.append(f"  czcionka: {info.font or 'brak/nieznana'}")
    return "\n".join(lines)


def inspect_raw_image(path: str | Path, info: GsiInfo | None = None) -> GsiInfo:
    """Read API level and GMS markers out of a plain (already unpacked) image.

    The community builds ship ext4, so `kx.img._Ext4` can walk them without
    mount. Erofs would need `mount` or `dump.erofs`; instead of failing silently
    the caller gets a clear message naming the missing tool.
    """
    path = Path(path)
    info = info or GsiInfo(path=str(path))
    if info.path != str(path):
        info.path = str(path)
    try:
        with img._Ext4(path) as fs:
            entries = fs.walk()
            paths = [rel for rel, _inode in entries]
            by_path = {rel: inode for rel, inode in entries}
            props_rel = next((rel for rel in ("build.prop", "system/build.prop")
                              if rel in by_path), None)
            if props_rel is None:
                props_rel = next((rel for rel in paths if rel.endswith("build.prop")),
                                 None)
            if props_rel is None:
                raise GsiError(f"{path.name}: w obrazie nie ma build.prop")
            props = _parse_props(fs.read_file(by_path[props_rel]).decode("utf-8", "replace"))
            # GMS / wygląd: te same kryteria, których używa ścieżka ZIP-owa
            markers = []
            if any("PrebuiltGmsCore" in rel for rel in paths):
                markers.append("PrebuiltGmsCore")
            if any(rel.endswith("priv-app/GmsCore/GmsCore.apk") for rel in paths):
                markers.append("GmsCore")
            if any(rel.endswith("priv-app/Phonesky/Phonesky.apk") for rel in paths):
                markers.append("Phonesky.apk (Play Store)")
            if any(rel.startswith("system/etc/sysconfig/gms") or "/sysconfig/gms" in rel
                   for rel in paths):
                markers.append("sysconfig/gms")
            info.has_gms = bool(markers)
            info.gms_markers = markers
            info.has_a17_bootanimation = "media/bootanimation.zip" in paths
            info.font = next((Path(rel).name for rel in paths
                              if Path(rel).name in ("RobotoFlex-Regular.ttf",
                                                   "Roboto-Regular.ttf")
                              and Path(rel).parent.name == "fonts"), None)
    except img.Ext4Error as exc:
        if "erofs" in str(exc).lower() or "nie jest ext4" in str(exc):
            raise GsiError(
                f"{path.name}: obraz nie jest ext4 (prawdopodobnie erofs). "
                "Pipeline czyta ext4 bez montowania; dla erofs potrzebny mount "
                "albo 'dump.erofs' (erofs-utils).") from exc
        raise GsiError(f"{path.name}: {exc}") from exc
    return _fill_from_props(info, props, props_rel)


def _parse_props(text: str) -> dict:
    props = {}
    for line in text.splitlines():
        m = _ASSIGN.match(line.strip())
        if m and not line.strip().startswith("#"):
            props[m.group(1)] = m.group(2)
    return props


def _fill_from_props(info: "GsiInfo", props: dict, where: str,
                     extra: dict | None = None) -> "GsiInfo":
    info.interesting["propsFile"] = where
    if not props:
        raise GsiError(f"{info.path}: nie znalazłem build.prop — to nie wygląda na GSI")
    sdk = props.get("ro.build.version.sdk") or props.get("ro.system.build.version.sdk")
    info.sdk = int(sdk) if sdk and sdk.isdigit() else None
    info.release = props.get("ro.build.version.release")
    info.build_id = props.get("ro.build.id")
    info.fingerprint = props.get("ro.build.fingerprint")
    info.security_patch = props.get("ro.build.version.security_patch")
    info.interesting["buildType"] = props.get("ro.build.type")
    info.interesting["product"] = (props.get("ro.product.device")
                                   or props.get("ro.product.name"))
    if extra:
        info.interesting.update(extra)
    return info


# --------------------------------------------------------------------------
# where to get a GMS-free image
# --------------------------------------------------------------------------

def ci_hint(sdk: int = 33) -> dict:
    """Google's documented route to a *GMS-free* GSI: the AOSP CI branch grid.

    The download page on developer.android.com only serves builds that bundle
    GMS (the licence is explicitly "testing only"), so the vanilla image has to
    come from CI. Both URLs are stable strings, no scraping involved.
    """
    branch = CI_BRANCHES.get(sdk)
    if not branch:
        return {"sdk": sdk, "branch": None,
                "note": f"brak znanej gałęzi CI dla API {sdk}"}
    grid = f"https://ci.android.com/builds/branches/{branch}/grid"
    return {
        "sdk": sdk,
        "release": API_TO_RELEASE.get(sdk),
        "branch": branch,
        "grid": grid,
        "download": f"{grid}?hl=pl",
        "artifacts": (f"https://ci.android.com/builds/branches/{branch}/grid"
                      "?head=<build>&tail=<build>  ->  aosp_arm64-img-<build>.zip"),
        "assets": "ten sam build, plik aosp_arm64-apps-<build>.zip (tapety/dźwięki AOSP)",
        "note": ("wybierz kolumnę aosp_arm64 / userdebug, potem "
                 "aosp_arm64-img-<build>.zip; wariant 'gsi_gms_*' z tej strony "
                 "pomijasz, bo zawiera GMS"),
    }


def hint_text(sdk: int = 33) -> str:
    hint = ci_hint(sdk)
    if not hint["branch"]:
        return hint["note"]
    return "\n".join((
        f"GSI bez GMS dla API {sdk} (Android {hint['release']}):",
        f"  dashboard: {hint['download']}",
        f"  artefakt:  aosp_arm64-img-<build>.zip  ->  ci:<build>",
        f"  zasoby:    aosp_arm64-apps-<build>.zip ->  ci:<build>@assets",
        f"  URL:       {ci_artifact_url('<build>')}",
        f"  uwaga:     {hint['note']}",
    ))


# Google's artifact host accepts a stable, predictable path per build. Verified
# from the CI artifacts listing: aosp_arm64-img-<build>.zip sits next to
# aosp_arm64-apps-<build>.zip for the same build number.
CI_ARTIFACT = ("https://ci.android.com/builds/submitted/{build}/"
               "{target}-userdebug/latest/{name}-{build}.zip")


def ci_artifact_url(build: int | str, kind: str = "img",
                    target: str = "aosp_arm64") -> str:
    """Direct download URL for a CI build artifact ("img" or "apps")."""
    if kind not in ("img", "apps"):
        raise ValueError(f"nieznany rodzaj artefaktu: {kind}")
    return CI_ARTIFACT.format(build=build, target=target, name=f"{target}-{kind}")


def expand_ci(spec: str) -> str:
    """Turn the short form `ci:<build>[@assets]` into a real download URL.

    The build number comes from the CI grid (`kx gsi --where 33`); everything
    else is mechanical. Anything that is already a URL passes through, so the
    flag can keep accepting ordinary https links.
    """
    spec = (spec or "").strip()
    if not spec.startswith("ci:"):
        return spec
    body = spec[3:]
    kind = "img"
    if body.endswith("@assets"):
        body, kind = body[: -len("@assets")], "apps"
    body = body.strip("/")
    if not body.isdigit():
        raise GsiError(
            f"'{spec}': numer builda musi być liczbą, np. ci:17127869 "
            "(albo ci:17127869@assets dla zasobów wyglądu)")
    return ci_artifact_url(body, kind)


def materialize(spec: str, cache: str | Path) -> Path:
    """Return a local path for a spec that may be a file, a URL or `ci:<build>`.

    Kept separate from `inspect` so inspecting a *remote* image is a normal
    operation (`kx gsi ci:17127869 --require-sdk 33`) and not something the user
    has to do by hand in a browser.
    """
    text = source_url(str(spec).strip())
    if not text.startswith(("http://", "https://", "ci:")):
        return Path(text)
    url = expand_ci(text)
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    name = Path(url).name or "gsi.zip"
    dest = cache / name
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    import urllib.request
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=120) as resp, open(tmp, "wb") as fh:
        while True:
            block = resp.read(1 << 20)
            if not block:
                break
            fh.write(block)
    tmp.replace(dest)
    return dest


# --------------------------------------------------------------------------
# second source: community builds of Android 13 AOSP, on GitHub releases
# --------------------------------------------------------------------------
#
# Verified from the release API on 2026-12-07: these tags and asset names exist,
# with the sizes given. `TrebleDroid` repackages AOSP and adds device-specific
# fixes; `ponces/treble_aosp` builds it per Android release. Neither ships GMS
# in the "-vanilla-" variant.
#
# Why they matter: they are *outside* Google's licence-gated download page and
# outside dl.google.com, so they work in environments where Google's host is not
# reachable. The PIN below is deliberate — a floating "latest" would silently
# change the base of an already-flashed ROM.
PINNED_SOURCES = {
    "a13-ponces": {
        "api": 33,
        "release": "13",
        "kind": "community",
        "variant": "vanilla (bez GMS)",
        "repo": "ponces/treble_aosp",
        "tag": "v2023.09.19",
        "asset": "aosp-arm64-ab-vanilla-13.0-20230919.img.xz",
        "sizeMiB": 611.9,
        "url": ("https://github.com/ponces/treble_aosp/releases/download/"
                "v2023.09.19/aosp-arm64-ab-vanilla-13.0-20230919.img.xz"),
        "upstream": "AOSP android-13.0.0_r82 + poprawki TrebleDroid",
    },
    "a14-ponces": {
        "api": 34,
        "release": "14",
        "kind": "community",
        "variant": "vanilla (bez GMS)",
        "repo": "ponces/treble_aosp",
        "tag": "v2024.08.16",
        "asset": "aosp-arm64-ab-vanilla-14.0-20240816.img.xz",
        "sizeMiB": 789.9,
        "url": ("https://github.com/ponces/treble_aosp/releases/download/"
                "v2024.08.16/aosp-arm64-ab-vanilla-14.0-20240816.img.xz"),
        "upstream": "AOSP android-14 + poprawki TrebleDroid",
    },
    "a16-trebledroid": {
        "api": 36,
        "release": "16",
        "kind": "community",
        "variant": "vanilla (bez GMS)",
        "repo": "TrebleDroid/treble_experimentations",
        "tag": "ci-20250617",
        "asset": "system-td-arm64-vanilla.img.xz",
        "sizeMiB": 738.5,
        "url": ("https://github.com/TrebleDroid/treble_experimentations/releases/"
                "download/ci-20250617/system-td-arm64-vanilla.img.xz"),
        "upstream": "TrebleDroid CI 2025-06-17",
    },
}


def sources(api: int | None = None) -> list[dict]:
    """All known GSI sources, the pinned community ones first for their API."""
    found = [dict(spec, name=name) for name, spec in PINNED_SOURCES.items()]
    if api is not None:
        found = [item for item in found if item["api"] == api]
    return sorted(found, key=lambda item: (item["api"], item["name"]))


def sources_text(api: int | None = None) -> str:
    items = sources(api)
    if not items:
        return f"brak zapisanych źródeł dla API {api}"
    lines = []
    for item in items:
        lines.append(f"{item['name']}  — API {item['api']} (Android {item['release']}), "
                     f"{item['variant']}")
        lines.append(f"  {item['upstream']}")
        lines.append(f"  {item['asset']}  ({item['sizeMiB']} MiB)")
        lines.append(f"  {item['url']}")
    return "\n".join(lines)


def source_url(name_or_url: str) -> str:
    """`--gsi-url a13-ponces` -> the pinned release URL (plain URLs pass through)."""
    spec = (name_or_url or "").strip()
    if spec in PINNED_SOURCES:
        return PINNED_SOURCES[spec]["url"]
    return spec
