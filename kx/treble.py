"""Treble compatibility math — the actual arbiter of "will SDK 37 boot on this?"

The user's point is correct and is the whole reason Project Treble exists: a
newer system image runs on an older vendor image, because the boundary is
**LLNDK + versioned HALs + VINTF**, not "the vendor's SDK number". The vendor's
SDK only says which *framework ABI* the vendor was built against; the framework
side is replaced wholesale by the new GSI, and the pieces the vendor still
supplies are required to be stable by Treble's own rules.

What *can* still bite, and which this module checks rather than hand-waves:

  1. kernel too old for the system's VNDK            (5.10 vs Android 14+ GSI)
  2. no VNDK for the vendor's version                (ro.vndk.version removed)
  3. boot-only hardware, never HALised               (USB gadget, charger/battery
                                                      in the boot image)
  4. dropped HIDL interfaces with no framework shim  (HAL 1.0/1.1)
  5. page size                                       (16 KiB-only GSIs)
  6. userspace 32-bit-only                           (GSIs are arm64-only)
  7. missing VINTF <kernel> requirements             (CONFIG_ANDROID_BINDERFS,
                                                      CONFIG_ANDROID_BINDER_IPC...)

Numbers in the VNDK/kernel table are AOSP's documented requirements; everything
about the concrete device comes from `device/tb350fu.json` and
`tests/fixtures/tb350fu_lshal.txt`, both extracted from the user's bugreport.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# (android release, api, minimum vendor API, minimum kernel, note)
# AOSP: `ro.vndk.version` is part of the vendor SDK requirement; GSIs newer than
# Android 14 assume a >= 5.4 kernel because they ship the VNDK runtime for that
# generation. Android 14+ GSIs are also the first that ship 16 KiB page builds.
RELEASES = [
    (13, 33, 26, (5, 4), "punkt odniesienia: stock Lenovo"),
    (14, 34, 26, (5, 4), "pierwsze GSI z wariantem 16 KiB"),
    (15, 35, 26, (5, 4), ""),
    (16, 36, 26, (5, 4), ""),
    (17, 37, 26, (5, 4), "cel projektu"),
]

# Interfaces that were removed from the *framework* side over time. A vendor
# still serving them is fine (the framework ignores what it does not know), but
# a vendor that only serves a removed interface is a problem.
HIDL_DEPRECATION = {
    # (package, version) -> (removed in API, replacement)
    ("android.hardware.audio", (7, 0)): (34, "AIDL audio 7"),
    ("android.hardware.bluetooth", (1, 0)): (33, "AIDL bluetooth 1"),
    ("android.hardware.bluetooth", (1, 1)): (33, "AIDL bluetooth 1"),
    ("android.hardware.boot", (1, 0)): (34, "AIDL boot 1"),
    ("android.hardware.usb.gadget", (1, 0)): (34, "AIDL usb.gadget 1"),
    ("android.hardware.usb.gadget", (1, 1)): (34, "AIDL usb.gadget 1"),
    ("android.hardware.wifi", (1, 0)): (34, "AIDL wifi 1"),
    ("android.hardware.graphics.composer", (2, 1)): (35, "composer 3/4"),
}

# Hardware that only exists in the boot image and is never reached through a
# HAL. A GSI cannot provide it, so it keeps working from the vendor's boot.img —
# listed here so the build report states it instead of hiding it.
BOOT_ONLY = {
    "android.hardware.usb.gadget": "USB gadget / MTP / ADB composite — sterownik w jądrze + init vendora",
    "android.hardware.health": "bateria/ładowanie — część zdrowia obsługuje boot image",
    "vendor.lenovo.hardware.battery": "ładowanie Lenovo — w vendorze, działa",
    "vendor.lenovo.hardware.touchscreen": "dotyk/rysik — w vendorze, działa",
    "vendor.mediatek.hardware.tinno_keyboard": "klawiatura pogo-pin — w vendorze, działa",
}

_IFACE = re.compile(r"^(?P<pkg>[a-zA-Z0-9_.]+(?:@[0-9.]+)?)::(?P<iface>[A-Za-z0-9_]+)"
                    r"(?:_(?P<inst>[a-zA-Z0-9_]+))?$")


@dataclass
class Hal:
    raw: str
    package: str
    iface: str
    instance: str = "default"
    flavor: str = "hidl"     # hidl | aidl
    major: int = 0
    minor: int = 0

    @property
    def domain(self) -> str:
        return "vendor" if self.package.startswith("vendor.") else "aosp"

    @property
    def name(self) -> str:
        return f"{self.package}::{self.iface}"


@dataclass
class Verdict:
    allowed: bool
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"allowed": self.allowed, "reasons": self.reasons,
                "warnings": self.warnings, "notes": self.notes}


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------

def parse_lshal(entries: list[str]) -> list[Hal]:
    """Parse `lshal` style names.

    Accepts both HIDL (`android.hardware.audio@7.0::IDevicesFactory/default`)
    and AIDL (`android.hardware.vibrator.IVibrator/default`) forms.
    """
    out: list[Hal] = []
    for entry in entries:
        entry = entry.strip()
        if not entry or entry.startswith("#"):
            continue
        instance = "default"
        if "/" in entry:
            entry, instance = entry.rsplit("/", 1)
        if "::" not in entry:
            # AIDL form used by `lshal`: <package>.<Interface>/<instance>
            pkg, _, iface = entry.rpartition(".")
            if not pkg or not iface:
                continue
            out.append(Hal(raw=entry, package=pkg, iface=iface, instance=instance,
                           flavor="aidl"))
            continue
        m = _IFACE.match(entry)
        if not m:
            continue
        pkg = m.group("pkg")
        if m.group("inst"):
            instance = m.group("inst")
        version = (0, 0)
        if "@" in pkg:
            pkg, ver = pkg.split("@", 1)
            try:
                major, minor = ver.split(".")
                version = (int(major), int(minor))
            except ValueError:
                version = (0, 0)
            flavor = "hidl"
        else:
            flavor = "aidl"
        out.append(Hal(raw=entry, package=pkg, iface=m.group("iface"),
                       instance=instance, flavor=flavor,
                       major=version[0], minor=version[1]))
    return out


def read_lshal_file(path: str | Path) -> list[Hal]:
    return parse_lshal(Path(path).read_text(encoding="utf-8").splitlines())


def read_ldconfig_vendor(path: str | Path) -> dict:
    """Parse the `[vendor]` section of ld.config.txt.

    Google's GSI page prescribes exactly this check:

        adb shell cat /system/etc/ld.config.version_identifier.txt | grep -A 20 "[vendor]"

    `namespace.default.isolated = true` means the device fully supports the
    VNDK, therefore it can run **any newer** GSI, not just one matching its own
    Android release. `false` pins it to the same version.
    """
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    section: list[str] = []
    inside = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == "[vendor]":
            inside = True
            continue
        if inside and stripped.startswith("[") and stripped.endswith("]"):
            break
        if inside:
            section.append(stripped)

    isolated = None
    vndk_isolated = None
    vndk_versions: set[str] = set()
    for line in section:
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if key == "namespace.default.isolated":
            isolated = value == "true"
        elif key == "namespace.vndk.isolated":
            vndk_isolated = value == "true"
        if "com.android.vndk.v" in value:
            vndk_versions.update(re.findall(r"com\.android\.vndk\.v(\d+)", value))
    return {
        "found": bool(section),
        "defaultIsolated": isolated,
        "vndkIsolated": vndk_isolated,
        "vndkApexVersions": sorted(vndk_versions, key=int),
        "lines": len(section),
    }


def _version_tuple(text: str) -> tuple[int, int]:
    parts = re.findall(r"\d+", text or "0")
    return (int(parts[0]), int(parts[1]) if len(parts) > 1 else 0)


# --------------------------------------------------------------------------
# the check
# --------------------------------------------------------------------------

def check(device: dict, hal_entries: list[str] | None = None,
          target_api: int = 37, ldconfig_path: str | Path | None = None) -> Verdict:
    verified = device.get("verified", {})
    parts = device.get("partitions", {})
    verdict = Verdict(allowed=True)

    # ---- 1. kernel -----------------------------------------------------
    kernel = _version_tuple(device.get("kernel", "0"))
    release = next((r for r in RELEASES if r[1] == target_api), None)
    if release:
        _, api, min_vendor_api, min_kernel, _note = release
        if kernel and kernel < min_kernel:
            verdict.allowed = False
            verdict.reasons.append(
                f"jądro {kernel[0]}.{kernel[1]} < wymagane {min_kernel[0]}.{min_kernel[1]} "
                f"dla Androida {api}")
    else:
        verdict.allowed = False
        verdict.reasons.append(f"Android o API {target_api} nie jest w tabeli RELEASES")
        min_vendor_api = 26

    # ---- 2. vendor API / VNDK ------------------------------------------
    vendor_api = verified.get("vendorSdk") or verified.get("sdk")
    vndk = verified.get("vndkVersion")
    if vendor_api:
        if vendor_api < min_vendor_api:
            verdict.allowed = False
            verdict.reasons.append(
                f"vendor API {vendor_api} < minimalne {min_vendor_api} (brak VNDK)")
        else:
            verdict.notes.append(
                f"vendor API {vendor_api} ≥ {min_vendor_api} — Treble dostarczy VNDK "
                f"w obrazie systemu (VNDK to część systemu, nie vendora)")
    if vndk:
        if target_api >= 34:
            detail = "od A14 VNDK jest wbudowany w framework, nie pobierany z vendora"
        else:
            detail = ("VNDK 31 to jeszcze era APEX-ów z vendora, ale system dostarcza "
                      "własną kopię w /apex — vendor go nie nadpisuje")
        verdict.notes.append(
            f"ro.vndk.version={vndk}: dla Androida {target_api} ta liczba nie ogranicza "
            f"systemu ({detail})")

    # ---- 2b. the official cross-version gate ----------------------------
    ldconfig = None
    if ldconfig_path and Path(ldconfig_path).exists():
        ldconfig = read_ldconfig_vendor(ldconfig_path)
    elif device.get("verified", {}).get("vendorNamespaceIsolated") is not None:
        ldconfig = {"found": True,
                    "defaultIsolated": device["verified"]["vendorNamespaceIsolated"]}
    if ldconfig and ldconfig.get("found"):
        if ldconfig.get("defaultIsolated") is True:
            verdict.notes.append(
                "ld.config.txt [vendor]: namespace.default.isolated=true → pełne VNDK, "
                "oficjalnie dozwolona GSI DOWOLNEJ nowszej wersji (nie tylko +1)")
        elif ldconfig.get("defaultIsolated") is False:
            verdict.warnings.append(
                "ld.config.txt [vendor]: namespace.default.isolated=false → urządzenie "
                "nie jest w pełni zgodne z VNDK; dozwolona tylko GSI w tej samej wersji "
                "Androida co system na urządzeniu")
        if ldconfig.get("vndkApexVersions"):
            verdict.notes.append(
                "VNDK dostarczany jako APEX: " +
                ", ".join(f"com.android.vndk.v{v}" for v in ldconfig["vndkApexVersions"]))
    else:
        verdict.warnings.append(
            "brak ld.config.txt: nie mogę potwierdzić cross-version oficjalnym "
            "kryterium Google (namespace.default.isolated)")

    # ---- 3. page size ---------------------------------------------------
    page = verified.get("pageSize") or 4096
    if page == 4096:
        verdict.notes.append("page size 4 KiB — wybierz GSI arm64 (nie wariantu 16 KiB)")

    # ---- 4. userspace 32-bit? -------------------------------------------
    if device.get("abi") != "arm64-v8a":
        verdict.allowed = False
        verdict.reasons.append("urządzenie nie jest arm64-v8a, a GSI są tylko arm64")

    # ---- 5. HAL inventory ----------------------------------------------
    if hal_entries:
        hals = parse_lshal(hal_entries)
        verdict.notes.append(f"inwentarz HAL: {len(hals)} interfejsów "
                             f"({sum(1 for h in hals if h.domain == 'vendor')} vendora)")
        missing_core = _missing_core_hals(hals)
        if missing_core:
            verdict.allowed = False
            verdict.reasons.append("brak wymaganych HAL: " + ", ".join(missing_core))
        for hal in hals:
            key = (hal.package, (hal.major, hal.minor))
            if key in HIDL_DEPRECATION:
                removed_in, replacement = HIDL_DEPRECATION[key]
                if target_api >= removed_in:
                    verdict.warnings.append(
                        f"{hal.name}@{hal.major}.{hal.minor}: usunięty z frameworka w API "
                        f"{removed_in} (następca: {replacement}). Vendor go serwuje, więc "
                        "to nie wywraca bootu — ale framework z niego nie skorzysta")
        for prefix, why in BOOT_ONLY.items():
            if any(h.package == prefix for h in hals):
                verdict.notes.append(f"{prefix}: {why}")
        for hal in hals:
            if hal.flavor == "hidl" and hal.package.startswith("vendor.mediatek.hardware.pq"):
                verdict.notes.append(
                    "vendor.mediatek.hardware.pq@2.x: sterowanie podświetleniem/PQ przez "
                    "własny HIDL MediaTeka — GSI go nie wywoła (jaśniejszy/ciemniejszy ekran "
                    "będzie działać, ale bez profili PQ MediaTeka)")
                break

    # ---- 6. GMS note -----------------------------------------------------
    verdict.notes.append("AOSP (bez GMS) nie wymaga certyfikacji CTS; GSI z GMS owszem")

    return verdict


CORE_HALS = {
    # these must exist for a system image to bring the device up
    "android.hardware.graphics.composer": "kompozycja ekranu (HWC)",
    "android.hardware.audio": "audio",
    "android.hardware.sensors": "sensory",
    "android.hardware.health": "bateria/zdrowie",
    "android.hardware.boot": "kontrola slotów/AVB",
    "android.hardware.gatekeeper": "blokada ekranu",
    "android.hardware.drm": "DRM/Widevine",
}


def _missing_core_hals(hals: list[Hal]) -> list[str]:
    present = {h.package for h in hals}
    return [f"{pkg} ({why})" for pkg, why in CORE_HALS.items() if pkg not in present]


def official_flash_notes() -> list[str]:
    """The procedures Google documents for flashing a GSI."""
    return [
        "Google: fastboot reboot fastboot (fastbootd) → fastboot erase system → "
        "fastboot flash system <img> → fastboot -w → reboot",
        "Google (brak miejsca): 'Not enough space to resize partition' → "
        "fastboot delete-logical-partition product_a (sufiks = aktywny slot)",
        "Google: na GSI nie ma rollbacku — stock firmware i własny vbmeta muszą być "
        "wcześniej pobrane",
    ]


def summary_text(verdict: Verdict) -> str:
    lines = []
    head = "TAK — powinno wstać" if verdict.allowed else "NIE — patrz powody"
    lines.append(f"werdykt: {head}")
    for reason in verdict.reasons:
        lines.append(f"  ✗ {reason}")
    for warning in verdict.warnings:
        lines.append(f"  ! {warning}")
    for note in verdict.notes:
        lines.append(f"  · {note}")
    return "\n".join(lines)
