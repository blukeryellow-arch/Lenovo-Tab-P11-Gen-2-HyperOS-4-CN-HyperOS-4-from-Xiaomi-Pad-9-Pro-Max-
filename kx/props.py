"""Property handling: read/patch `build.prop` style files safely.

Every edit is recorded so a build report can show exactly what was changed, and
so a ROM can be audited without diffing gigabytes of images.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_ASSIGN = re.compile(r"^([A-Za-z0-9_.\-]+)=(.*)$")


@dataclass
class PropChange:
    key: str
    old: str | None
    new: str | None
    action: str  # set / added / removed


@dataclass
class PropFile:
    path: Path
    lines: list[str]
    changes: list[PropChange] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path) -> "PropFile":
        p = Path(path)
        text = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
        return cls(path=p, lines=text.splitlines())

    # -- reading ---------------------------------------------------------
    def get(self, key: str) -> str | None:
        for line in self.lines:
            m = _ASSIGN.match(line.strip())
            if m and m.group(1) == key:
                return m.group(2)
        return None

    def as_dict(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for line in self.lines:
            m = _ASSIGN.match(line.strip())
            if m and not line.strip().startswith("#"):
                out[m.group(1)] = m.group(2)
        return out

    # -- writing ---------------------------------------------------------
    def set(self, key: str, value: str) -> None:
        if not _KEY_OK.match(key):
            raise ValueError(f"nieprawidłowy klucz prop: {key!r}")
        if "\n" in value or "\r" in value:
            raise ValueError("wartość prop nie może zawierać znaków nowej linii")
        for i, line in enumerate(self.lines):
            m = _ASSIGN.match(line.strip())
            if m and m.group(1) == key:
                old = m.group(2)
                if old == value:
                    return
                self.lines[i] = f"{key}={value}"
                self.changes.append(PropChange(key, old, value, "set"))
                return
        self.lines.append(f"{key}={value}")
        self.changes.append(PropChange(key, None, value, "added"))

    def remove(self, key: str) -> None:
        kept, removed = [], []
        for line in self.lines:
            m = _ASSIGN.match(line.strip())
            if m and m.group(1) == key:
                removed.append(m.group(2))
                continue
            kept.append(line)
        if removed:
            self.lines = kept
            self.changes.append(PropChange(key, removed[0], None, "removed"))

    def save(self) -> None:
        from . import util
        util.write_text(self.path, "\n".join(self.lines) + "\n")


_KEY_OK = re.compile(r"^[A-Za-z0-9_.\-]{1,128}$")


# Properties that make a Google-certified build claim things it is not. On an
# AOSP + microG build these must either be rewritten or removed, otherwise apps
# (and Play Integrity) get contradictory answers.
GMS_PROP_KEYS = (
    "ro.com.google.clientidbase",
    "ro.com.google.gmsversion",
    "ro.com.google.clientidbase.ms",
    "ro.com.google.clientidbase.am",
    "ro.com.google.clientidbase.gmm",
    "ro.com.google.clientidbase.yt",
)

IDENTITY_PROPS = {
    # Framework jest API 33 — nie udajemy 37. Te dwa propsy opisują tylko
    # pochodzenie zasobów wizualnych i obecność microG.
    "ro.aosp17.microg": "1",
    "ro.mysticalos.look": "aosp17-style",
    "ro.mysticalos.edition": "aosp17-microg",
    "persist.sys.microg.enabled": "true",
}


def strip_gms_props(prop: PropFile) -> list[PropChange]:
    for key in GMS_PROP_KEYS:
        prop.remove(key)
    return prop.changes


def apply_identity(prop: PropFile, version: str) -> list[PropChange]:
    start = len(prop.changes)
    for key, value in IDENTITY_PROPS.items():
        prop.set(key, value)
    prop.set("ro.mysticalos.version", version)
    return prop.changes[start:]


def validate_build_prop(prop: PropFile) -> list[str]:
    """Catch the classic mistakes that turn into a bootloop or a bricked radio."""
    problems = []
    props = prop.as_dict()
    sdk = props.get("ro.build.version.sdk", "")
    if sdk and not sdk.isdigit():
        problems.append(f"ro.build.version.sdk nie jest liczbą: {sdk!r}")
    for key in ("ro.build.version.release", "ro.build.version.security_patch"):
        if key in props and not props[key].strip():
            problems.append(f"{key} jest pusty")
    if "ro.build.fingerprint" in props:
        fp = props["ro.build.fingerprint"]
        if fp.count("/") < 3:
            problems.append(f"podejrzany ro.build.fingerprint: {fp!r}")
    # A vendor mismatch is what usually kills a cross-device port
    for key in ("ro.vendor.build.version.sdk", "ro.system.build.version.sdk"):
        value = props.get(key)
        if value and sdk and value != sdk and key.startswith("ro.system"):
            problems.append(f"{key}={value} != ro.build.version.sdk={sdk}")
    return problems
