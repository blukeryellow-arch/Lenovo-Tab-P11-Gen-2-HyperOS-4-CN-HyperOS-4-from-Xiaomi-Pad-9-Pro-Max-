"""Debloat: remove Google apps (GMS) and vendor bloat from a system tree.

Rules live in `device/<codename>.json` so a build is auditable: nothing is
deleted that is not named in a profile, and everything deleted is reported with
its size. Anything matched is moved to a `.removed/` folder when `--keep` is
used, so a wrong guess is recoverable without a re-download.
"""

from __future__ import annotations

import fnmatch
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import util

# Packages that make up Google Mobile Services. On an AOSP + microG build these
# must go: microG *provides* com.google.android.gms / .gsf / Play Store, and two
# providers of the same package cannot be installed at once.
GMS_PACKAGE_PATTERNS = (
    "com.google.android.gms",
    "com.google.android.gsf",
    "com.android.vending",
    "com.google.android.gms.*",
    "com.google.android.gsf.*",
    "com.google.android.apps.*",
    "com.google.android.setupwizard",
    "com.google.android.partnersetup",
    "com.google.android.syncadapters.*",
    "com.google.android.backuptransport",
    "com.google.android.feedback",
    "com.google.android.printservice.recommendation",
    "com.google.android.ext.shared",
    "com.google.android.ext.services",
    "com.google.android.webview",       # keep unless a replacement WebView is shipped
    "com.google.android.tag",
    "com.google.android.gm",
    "com.google.android.apps.youtube.music",
    "com.google.android.googlequicksearchbox",
    "com.google.android.apps.restore",
    "com.google.android.projection.gearhead",
    "com.google.android.tts",
    "com.google.android.calendar",
    "com.google.android.deskclock",
    "com.google.android.contacts",
    "com.google.android.dialer",
    "com.google.android.apps.messaging",
    "com.google.android.youtube",
    "com.google.android.music",
    "com.google.android.videos",
    "com.google.android.apps.photos",
    "com.google.android.apps.maps",
    "com.google.android.inputmethod.latin",
)

# Vendor telemetry/analytics that has no business on a tablet without the
# vendor's cloud: safe to disable, destructive to keep if it phones home.
VENDOR_TELEMETRY_PATTERNS = (
    "com.lenovo.*analytics*",
    "com.lenovo.*telemetry*",
    "com.lenovo.*ota*",
    "com.lenovo.*feedback*",
    "com.lenovo.*vantage*",
    "com.miui.analytics",
    "com.miui.msa.global",
    "com.miui.discovery",
    "com.miui.cloudservice*",
    "com.miui.yellowpage",
    "com.miui.joyose",
    "com.miui.daemon",
)

# Apps whose removal breaks boot, radio, or the framework itself. Never matched.
PROTECTED_PATTERNS = (
    "android",
    "com.android.systemui",
    "com.android.settings",
    "com.android.phone",
    "com.android.shell",
    "com.android.bluetooth",
    "com.android.providers.*",
    "com.android.se",
    "com.android.keychain",
    "com.android.certinstaller",
    "com.android.packageinstaller",
    "com.android.permissioncontroller",
    "com.android.externalstorage",
    "com.android.documentsui",
    "com.android.launcher3",
    "com.android.webview",
    "com.android.media*",
    "com.android.inputmethod.latin",
)


@dataclass
class Removal:
    package: str
    path: Path
    size: int
    reason: str


@dataclass
class DebloatReport:
    scanned_apps: int = 0
    removed: list[Removal] = field(default_factory=list)
    kept_protected: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    freed_bytes: int = 0

    def to_dict(self) -> dict:
        return {
            "scannedApps": self.scanned_apps,
            "removedCount": len(self.removed),
            "freedBytes": self.freed_bytes,
            "removed": [
                {"package": r.package, "path": str(r.path), "size": r.size,
                 "reason": r.reason}
                for r in sorted(self.removed, key=lambda r: -r.size)
            ],
            "keptProtected": sorted(set(self.kept_protected)),
        }


def _match(name: str, patterns: tuple[str, ...] | list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def _apk_package(apk: Path) -> str | None:
    try:
        from . import axml
        return axml.read_manifest(apk).package
    except Exception:
        return None


def _dir_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def scan(system_root: str | Path,
         gms_patterns: list[str] | None = None,
         vendor_patterns: list[str] | None = None,
         keep_gms_webview: bool = True) -> list[Removal]:
    """Find candidates without touching the filesystem."""
    system_root = Path(system_root)
    gms = list(gms_patterns or GMS_PACKAGE_PATTERNS)
    if keep_gms_webview:
        gms = [p for p in gms if p != "com.google.android.webview"]
    vendor = list(vendor_patterns or VENDOR_TELEMETRY_PATTERNS)
    findings: list[Removal] = []
    for app_dir in ("app", "priv-app", "system_ext/app", "system_ext/priv-app",
                    "product/app", "product/priv-app", "app_backup"):
        base = system_root / app_dir
        if not base.is_dir():
            continue
        for entry in sorted(base.iterdir()):
            apk = entry / f"{entry.name}.apk" if entry.is_dir() else None
            if apk is None or not apk.exists():
                candidates = list(entry.glob("*.apk")) if entry.is_dir() else []
                apk = candidates[0] if candidates else None
            if apk is None:
                continue
            package = _apk_package(apk) or entry.name
            if _match(package, PROTECTED_PATTERNS) or _match(entry.name, PROTECTED_PATTERNS):
                continue
            reason = None
            if _match(package, gms) or _match(entry.name, gms):
                reason = "gms"
            elif _match(package.lower(), vendor) or _match(entry.name.lower(), vendor):
                reason = "vendor-telemetry"
            if reason:
                findings.append(Removal(package=package, path=entry,
                                        size=_dir_size(entry), reason=reason))
    return findings


def run(system_root: str | Path, keep_copy: bool = True, dry_run: bool = False,
        **kwargs) -> DebloatReport:
    system_root = Path(system_root)
    report = DebloatReport()
    findings = scan(system_root, **kwargs)
    for removal in findings:
        report.scanned_apps += 1
        if dry_run:
            report.removed.append(removal)
            report.freed_bytes += removal.size
            continue
        dest = None
        if keep_copy:
            dest = system_root / ".removed" / removal.path.name
            util.ensure_dir(dest.parent)
            if dest.exists():
                continue
        try:
            if removal.path.is_dir():
                if keep_copy:
                    shutil.move(str(removal.path), str(dest))
                else:
                    shutil.rmtree(removal.path)
            else:
                if keep_copy:
                    shutil.move(str(removal.path), str(dest))
                else:
                    removal.path.unlink()
        except OSError as exc:
            util.warn(f"nie usunięto {removal.path}: {exc}")
            continue
        report.removed.append(removal)
        report.freed_bytes += removal.size
    return report


def summary_text(report: DebloatReport) -> str:
    lines = [f"aplikacje usunięte: {len(report.removed)} "
             f"({util.human(report.freed_bytes)})"]
    for reason in ("gms", "vendor-telemetry"):
        group = [r for r in report.removed if r.reason == reason]
        if not group:
            continue
        lines.append(f"  [{reason}] {len(group)}:")
        for removal in sorted(group, key=lambda r: -r.size)[:20]:
            lines.append(f"    {removal.package:<44} {util.human(removal.size):>10}")
    return "\n".join(lines)
