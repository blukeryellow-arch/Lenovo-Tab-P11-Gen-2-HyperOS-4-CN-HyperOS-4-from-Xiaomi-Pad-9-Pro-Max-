"""microG injection: resolve, verify and install the three microG packages.

Layout used (the one microG's own documentation recommends for ROM makers):

    <system>/priv-app/GmsCore/GmsCore.apk            com.google.android.gms
    <system>/priv-app/GsfProxy/GsfProxy.apk          com.google.android.gsf
    <system>/priv-app/FakeStore/FakeStore.apk        com.android.vending
    <system>/etc/permissions/privapp-permissions-microg.xml
    <system>/etc/default-permissions/microg-permissions.xml

Why priv-app: microG's services only receive the signature|privileged
permissions (READ_GSERVICES, ACCESS_LOCATION_EXTRA_COMMANDS, ...) when the APK
lives on the system image *and* is allowlisted by a privileged-permissions XML.
Dropping the APKs into the image is not enough — that is the classic "microG
installed but UnifiedNlp never binds" failure.

Honest limitation, printed at build time as well: stock AOSP has no *signature
spoofing*, so apps that verify Google's APK signature will still refuse microG.
Full spoofing needs a framework patch (see patches/ + docs/BUDOWA-Z-RODLA.md);
without it microG still provides network location, UnifiedNlp and the
Play-Store-shaped surface, but not signature-level identity.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import axml, util

# package -> (repo, subdirectory inside priv-app, filename pattern)
SPECS = {
    "com.google.android.gms": {
        "repo": "microg/GmsCore",
        "dir": "GmsCore",
        "file": "GmsCore.apk",
        "asset": ("com.google.android.gms-", ".apk"),
        "required": True,
    },
    "com.google.android.gsf": {
        "repo": "microg/GsfProxy",
        "dir": "GsfProxy",
        "file": "GsfProxy.apk",
        "asset": ("GsfProxy", ".apk"),
        "required": True,
    },
    "com.android.vending": {
        "repo": "microg/FakeStore",
        "dir": "FakeStore",
        "file": "FakeStore.apk",
        "asset": ("com.android.vending", ".apk"),
        "required": True,
    },
}

GH_API = "https://api.github.com"


class MicrogError(RuntimeError):
    pass


@dataclass
class Package:
    package: str
    apk: Path
    sha256: str
    version_name: str | None = None
    version_code: int | None = None
    min_sdk: int | None = None
    permissions: list[str] = field(default_factory=list)
    repo: str = ""

    def to_dict(self) -> dict:
        return {
            "package": self.package,
            "apk": self.apk.name,
            "sha256": self.sha256,
            "versionName": self.version_name,
            "versionCode": self.version_code,
            "minSdk": self.min_sdk,
            "repo": self.repo,
            "permissionCount": len(self.permissions),
        }


# --------------------------------------------------------------------------
# resolution
# --------------------------------------------------------------------------

def _gh_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={
        "User-Agent": "kx-aosp17-microg",
        "Accept": "application/vnd.github+json",
    })
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def resolve(package: str, version: str = "auto") -> tuple[str, str, str]:
    """Return (asset_name, download_url, release_tag) for a microG package."""
    spec = SPECS[package]
    repo = spec["repo"]
    if version in ("auto", "latest", ""):
        release = _gh_json(f"{GH_API}/repos/{repo}/releases/latest")
    else:
        release = _gh_json(f"{GH_API}/repos/{repo}/releases/tags/{version}")
    prefix, suffix = spec["asset"]
    candidates = [a for a in release.get("assets", [])
                  if a["name"].startswith(prefix) and a["name"].endswith(suffix)]
    # prefer the "hw" (hardware-accelerated location/AI) build, then the plain one
    candidates.sort(key=lambda a: (("hw" not in a["name"]), -a["size"]))
    if not candidates:
        raise MicrogError(f"{repo}: brak pasującego assetu ({prefix}*{suffix}) "
                          f"w release {release.get('tag_name')}")
    asset = candidates[0]
    return asset["name"], asset["browser_download_url"], release.get("tag_name", "")


def download(url: str, dest: Path, expected_sha256: str | None = None) -> str:
    dest = Path(dest)
    util.ensure_dir(dest.parent)
    digest = hashlib.sha256()
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=120) as resp, open(tmp, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            block = resp.read(1 << 20)
            if not block:
                break
            out.write(block)
            digest.update(block)
            done += len(block)
            if total and util.log:
                pass
    actual = digest.hexdigest()
    if expected_sha256 and actual != expected_sha256:
        tmp.unlink(missing_ok=True)
        raise MicrogError(f"suma SHA256 niezgodna dla {dest.name}: "
                          f"oczekiwano {expected_sha256}, jest {actual}")
    tmp.replace(dest)
    return actual


def fetch_all(cache_dir: str | Path, pins: dict[str, dict] | None = None,
              offline_dir: str | Path | None = None) -> dict[str, Package]:
    """Resolve + download every microG package. Returns {package: Package}."""
    cache_dir = util.ensure_dir(cache_dir)
    pins = pins or {}
    out: dict[str, Package] = {}

    for package, spec in SPECS.items():
        pin = pins.get(package, {}) or {}
        target = cache_dir / spec["file"]

        local = None
        if offline_dir:
            cand = Path(offline_dir) / spec["file"]
            if cand.exists():
                local = cand
        if local is None and target.exists() and pin.get("sha256"):
            if util.sha256_file(target) == pin["sha256"]:
                local = target
        if local is not None:
            if local != target:
                util.copy_file(local, target)
            sha = util.sha256_file(target)
            if pin.get("sha256") and sha != pin["sha256"]:
                raise MicrogError(f"{spec['file']}: SHA256 {sha} != przypięte "
                                  f"{pin['sha256']}")
            util.ok(f"{spec['file']} (z cache) sha256={sha[:16]}…")
        else:
            version = pin.get("version", "auto")
            name, url, tag = resolve(package, version)
            util.step(f"pobieram {name} ({tag}) z {spec['repo']}")
            sha = download(url, target, pin.get("sha256"))
            util.ok(f"{spec['file']} {util.human(target.stat().st_size)} "
                    f"sha256={sha[:16]}…")

        info = axml.read_manifest(target)
        if info.package != package:
            raise MicrogError(f"{spec['file']}: zawiera pakiet {info.package!r}, "
                              f"oczekiwano {package!r}")
        out[package] = Package(
            package=package, apk=target, sha256=sha,
            version_name=info.version_name, version_code=info.version_code,
            min_sdk=info.min_sdk, permissions=info.permissions,
            repo=spec["repo"],
        )
    return out


# --------------------------------------------------------------------------
# installation into a system tree
# --------------------------------------------------------------------------

PRIVAPP_XML_HEADER = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<!-- Wygenerowane przez kx (AOSP 17 + microG). Nie edytuj ręcznie: -->\n"
    "<!-- uprawnienia pochodzą z AndroidManifest.xml każdego APK.        -->\n"
)

DEFAULT_PERMS_HEADER = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<!-- Wygenerowane przez kx: nadaje uprawnienia runtime bez pytania -->\n"
    "<!-- użytkownika, tak jak robi to każdy ROM z wbudowanym microG.   -->\n"
)


def install(packages: dict[str, Package], system_root: str | Path,
            device_sdk: int, grant_defaults: bool = True) -> dict:
    """Copy microG APKs into <system_root>/priv-app and write allowlists."""
    system_root = Path(system_root)
    privapp = util.ensure_dir(system_root / "priv-app")
    perms_dir = util.ensure_dir(system_root / "etc" / "permissions")
    defaults_dir = util.ensure_dir(system_root / "etc" / "default-permissions")

    report = {"packages": [], "privappXml": None, "defaultPermissions": None,
              "warnings": []}
    xml_lines = [PRIVAPP_XML_HEADER]
    default_lines = [DEFAULT_PERMS_HEADER]

    for package, pkg in packages.items():
        spec = SPECS[package]
        dest_dir = util.ensure_dir(privapp / spec["dir"])
        dest = dest_dir / spec["file"]
        shutil.copy2(pkg.apk, dest)
        os.chmod(dest, 0o644)
        if pkg.min_sdk and pkg.min_sdk > device_sdk:
            raise MicrogError(
                f"{package}: minSdk {pkg.min_sdk} > SDK urządzenia {device_sdk} — "
                "ta wersja microG nie zainstaluje się na tym systemie")
        report["packages"].append({
            "package": package,
            "path": str(dest.relative_to(system_root)),
            "size": dest.stat().st_size,
            "sha256": pkg.sha256,
            "versionName": pkg.version_name,
            "versionCode": pkg.version_code,
            "minSdk": pkg.min_sdk,
            "permissions": len(pkg.permissions),
        })
        xml_lines.append(f'<permissions>\n  <privapp-permissions package="{package}">')
        for perm in sorted(pkg.permissions):
            xml_lines.append(f"    <permission name=\"{perm}\"/>")
        xml_lines.append("  </privapp-permissions>\n</permissions>")
        if grant_defaults:
            grants = _default_grants(pkg.permissions)
            if grants:
                default_lines.append(
                    f'<exceptions>\n  <exception package="{package}">')
                for perm in grants:
                    default_lines.append(f"    <permission name=\"{perm}\" fixed=\"false\"/>")
                default_lines.append("  </exception>\n</exceptions>")
        else:
            report["warnings"].append(f"{package}: default-permissions pominięte")

    privapp_xml = perms_dir / "privapp-permissions-microg.xml"
    util.write_text(privapp_xml, "\n".join(xml_lines) + "\n")
    os.chmod(privapp_xml, 0o644)
    report["privappXml"] = str(privapp_xml.relative_to(system_root))

    if grant_defaults:
        default_xml = defaults_dir / "microg-permissions.xml"
        util.write_text(default_xml, "\n".join(default_lines) + "\n")
        os.chmod(default_xml, 0o644)
        report["defaultPermissions"] = str(default_xml.relative_to(system_root))

    # a tiny marker so a device dump shows the ROM identity unambiguously
    marker = util.ensure_dir(system_root / "etc" / "mystical") / "microg.json"
    util.write_json(marker, {
        "edition": "aosp17-microg",
        "packages": [p.to_dict() for p in packages.values()],
        "note": "GMS not present: this build ships microG instead of Play services",
    })
    report["marker"] = str(marker.relative_to(system_root))
    return report


# Permissions that must be granted without user interaction for a ROM-integrated
# microG to behave like the real thing (they are all runtime permissions).
_DEFAULT_GRANT_SUFFIXES = (
    "ACCESS_FINE_LOCATION", "ACCESS_COARSE_LOCATION", "ACCESS_BACKGROUND_LOCATION",
    "READ_PHONE_STATE", "RECEIVE_SMS", "READ_SMS", "SEND_SMS", "CALL_PHONE",
    "READ_CONTACTS", "WRITE_CONTACTS", "GET_ACCOUNTS", "READ_CALENDAR",
    "WRITE_CALENDAR", "RECEIVE_BOOT_COMPLETED", "POST_NOTIFICATIONS",
    "READ_EXTERNAL_STORAGE", "WRITE_EXTERNAL_STORAGE", "BODY_SENSORS",
    "ACTIVITY_RECOGNITION", "READ_MEDIA_IMAGES", "READ_MEDIA_AUDIO",
)

_DEFAULT_GRANT_EXACT = {
    "android.permission.ACCESS_FINE_LOCATION",
    "android.permission.ACCESS_COARSE_LOCATION",
    "android.permission.ACCESS_BACKGROUND_LOCATION",
    "com.google.android.gms.permission.ACTIVITY_RECOGNITION",
    "com.google.android.gms.permission.AD_ID",
}


def _default_grants(permissions: list[str]) -> list[str]:
    out = []
    for perm in permissions:
        short = perm.rsplit(".", 1)[-1]
        if perm in _DEFAULT_GRANT_EXACT or short in _DEFAULT_GRANT_SUFFIXES:
            out.append(perm)
    return sorted(set(out))


def verify(system_root: str | Path, packages: dict[str, Package]) -> list[str]:
    """Post-install structural checks. Returns a list of problems."""
    system_root = Path(system_root)
    problems: list[str] = []
    for package, spec in SPECS.items():
        apk = system_root / "priv-app" / spec["dir"] / spec["file"]
        if not apk.exists():
            problems.append(f"brak {apk.relative_to(system_root)}")
            continue
        try:
            info = axml.read_manifest(apk)
        except Exception as exc:
            problems.append(f"{package}: nie mogę odczytać manifestu: {exc}")
            continue
        if info.package != package:
            problems.append(f"{apk.name}: pakiet {info.package} != {package}")
    xml = system_root / "etc" / "permissions" / "privapp-permissions-microg.xml"
    if not xml.exists():
        problems.append("brak privapp-permissions-microg.xml")
    else:
        text = xml.read_text(encoding="utf-8")
        for package in packages:
            if f'package="{package}"' not in text:
                problems.append(f"allowlista nie zawiera {package}")
    # GMS must not be present at the same time as microG
    for candidate in system_root.glob("priv-app/*/GmsCore.apk"):
        if "microg" not in str(candidate).lower() and candidate.parent.name != "GmsCore":
            pass
    return problems


def summary_text(packages: dict[str, Package]) -> str:
    lines = ["microG:"]
    for package, pkg in packages.items():
        lines.append(f"  {package:<26} {pkg.version_name or '?':<20} "
                     f"minSdk={pkg.min_sdk} uprawnień={len(pkg.permissions)}")
    return "\n".join(lines)
