"""Android binary XML (AXML) reader.

`aapt2` is not available in this environment (and often not on the build box),
so we read `AndroidManifest.xml` directly. That gives the ground truth needed to
install microG safely: the real package name, versionCode, minSdk, the full
`<uses-permission>` list (to generate a privapp allowlist) and the HOME activity
(launchers never declare CATEGORY_LAUNCHER on the launcher activity itself).

Implemented from the AOSP resource format:
  frameworks/base/libs/androidfw/include/androidfw/ResourceTypes.h
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

# resource ids -> attribute names we care about
ANDROID_ATTRS = {
    0x01010003: "name",
    0x01010006: "permission",
    0x01010024: "value",
    0x01010025: "resource",
    0x0101020C: "minSdkVersion",
    0x01010270: "targetSdkVersion",
    0x0101021B: "versionCode",
    0x0101021C: "versionName",
    0x0101028E: "required",
    0x0101021A: "versionCodeMajor",
    0x01010572: "compileSdkVersion",
    0x01010573: "compileSdkVersionCodename",
    0x01010576: "platformBuildVersionCode",
    0x01010577: "platformBuildVersionName",
    0x01010566: "extractNativeLibs",
    0x01010271: "debuggable",
    0x01010010: "exported",
    0x01010003: "name",
}

RES_XML_TYPE = 0x0003
RES_STRING_POOL_TYPE = 0x0001
RES_XML_RESOURCE_MAP_TYPE = 0x0180
RES_XML_START_NAMESPACE = 0x0100
RES_XML_END_NAMESPACE = 0x0101
RES_XML_START_ELEMENT = 0x0102
RES_XML_END_ELEMENT = 0x0103
RES_XML_CDATA = 0x0104

TYPE_REFERENCE = 0x01
TYPE_STRING = 0x03
TYPE_INT_DEC = 0x10
TYPE_INT_HEX = 0x11
TYPE_INT_BOOLEAN = 0x12

UTF8_FLAG = 1 << 8


class AxmlError(ValueError):
    pass


@dataclass
class Attr:
    ns: str | None
    name: str
    value: str | int | bool | None


@dataclass
class Element:
    name: str
    attrs: dict[str, Attr] = field(default_factory=dict)
    children: list["Element"] = field(default_factory=list)
    parent: "Element | None" = None

    def attr(self, name: str):
        a = self.attrs.get(name)
        return None if a is None else a.value

    def find_all(self, name: str) -> Iterator["Element"]:
        for child in self.children:
            if child.name == name:
                yield child
            yield from child.find_all(name)


class StringPool:
    def __init__(self, data: bytes, offset: int):
        (self.type, self.header_size, self.size, self.count, self.style_count,
         self.flags, self.strings_start, self.styles_start) = _unpack(
            "<HHIIIIII", data, offset)
        self.data = data
        self.offset = offset
        self._cache: dict[int, str] = {}
        self._offsets = []
        idx = offset + self.header_size
        for i in range(self.count):
            (off,) = _unpack("<I", data, idx + i * 4)
            self._offsets.append(off)
        self.utf8 = bool(self.flags & UTF8_FLAG)
        self.base = offset + self.strings_start

    def get(self, index: int) -> str:
        if index in self._cache:
            return self._cache[index]
        if not 0 <= index < len(self._offsets):
            return ""
        pos = self.base + self._offsets[index]
        data = self.data
        if self.utf8:
            # Two lengths, in this order: UTF-16 code units, then UTF-8 bytes.
            # They differ for any non-ASCII string, and only the second one is
            # the byte count we may slice with.
            _units, pos = _pool_len(data, pos)
            n_bytes, pos = _pool_len(data, pos)
            value = data[pos:pos + n_bytes].decode("utf-8", "replace")
        else:
            (n,) = _unpack("<H", data, pos)
            pos += 2
            if n & 0x8000:                      # 15-bit length, high bit set
                (low,) = _unpack("<H", data, pos)
                n = ((n & 0x7FFF) << 16) | low
                pos += 2
            value = data[pos:pos + n * 2].decode("utf-16-le", "replace")
        self._cache[index] = value
        return value


def _pool_len(data: bytes, pos: int) -> tuple[int, int]:
    """AOSP string-pool length: one byte, or two bytes when the high bit is set."""
    b0 = data[pos]
    if b0 & 0x80:
        return ((b0 & 0x7F) << 8) | data[pos + 1], pos + 2
    return b0, pos + 1


def _unpack(fmt: str, data: bytes, offset: int):
    import struct
    size = struct.calcsize(fmt)
    if offset + size > len(data):
        raise AxmlError("odczyt poza zakresem pliku AXML")
    return struct.unpack_from(fmt, data, offset)


def parse(data: bytes) -> Element:
    (ctype, header_size, total) = _unpack("<HHI", data, 0)
    if ctype != RES_XML_TYPE:
        raise AxmlError(f"nie jest AXML (typ {ctype:#x})")
    pool: StringPool | None = None
    res_map: list[int] = []
    root: Element | None = None
    stack: list[Element] = []
    offset = header_size
    end = min(total, len(data))
    while offset + 8 <= end:
        ctype, chdr, csize = _unpack("<HHI", data, offset)
        if csize < 8 or offset + csize > end:
            break
        if ctype == RES_STRING_POOL_TYPE:
            pool = StringPool(data, offset)
        elif ctype == RES_XML_RESOURCE_MAP_TYPE:
            count = (csize - chdr) // 4
            for i in range(count):
                (rid,) = _unpack("<I", data, offset + chdr + i * 4)
                res_map.append(rid)
        elif ctype == RES_XML_START_ELEMENT:
            if pool is None:
                raise AxmlError("element bez tablicy stringów")
            el = _read_element(data, offset, chdr, pool, res_map)
            if stack:
                el.parent = stack[-1]
                stack[-1].children.append(el)
            else:
                root = el
            stack.append(el)
        elif ctype == RES_XML_END_ELEMENT:
            if stack:
                stack.pop()
        offset += csize
    if root is None:
        raise AxmlError("AXML bez elementu głównego")
    return root


def _read_element(data: bytes, offset: int, chdr: int, pool: StringPool,
                  res_map: list[int]) -> Element:
    base = offset + chdr
    (ns_idx, name_idx, attr_start, attr_size, attr_count) = _unpack(
        "<IIHHH", data, base)
    name = pool.get(name_idx)
    el = Element(name=name)
    for i in range(attr_count):
        pos = base + attr_start + i * attr_size
        a_ns, a_name, a_raw, v_size, v_res0, v_type, v_data = _unpack(
            "<IIIHBBI", data, pos)
        attr_name = pool.get(a_name)
        if not attr_name:
            rid = res_map[a_name] if a_name < len(res_map) else 0
            attr_name = ANDROID_ATTRS.get(rid, f"0x{rid:08x}")
        value = _attr_value(pool, a_raw, v_type, v_data)
        ns = pool.get(a_ns) if a_ns != 0xFFFFFFFF else None
        el.attrs[attr_name] = Attr(ns=ns, name=attr_name, value=value)
    return el


def _attr_value(pool: StringPool, raw: int, v_type: int, data: int):
    if raw != 0xFFFFFFFF and raw < pool.count:
        return pool.get(raw)
    if v_type == TYPE_STRING:
        return pool.get(data)
    if v_type == TYPE_INT_BOOLEAN:
        return bool(data)
    if v_type in (TYPE_INT_DEC, TYPE_INT_HEX):
        return data if data < 2 ** 31 else data - 2 ** 32
    if v_type == TYPE_REFERENCE:
        return f"@0x{data:08x}"
    return None


# --------------------------------------------------------------------------
# manifest-level helpers
# --------------------------------------------------------------------------

@dataclass
class ManifestInfo:
    package: str
    version_name: str | None
    version_code: int | None
    min_sdk: int | None
    target_sdk: int | None
    permissions: list[str] = field(default_factory=list)
    uses_libraries: list[str] = field(default_factory=list)
    home_activities: list[str] = field(default_factory=list)
    activities: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    receivers: list[str] = field(default_factory=list)
    providers: list[str] = field(default_factory=list)
    application_class: str | None = None
    debuggable: bool = False
    native_libs: list[str] = field(default_factory=list)
    has_extract_native_libs: bool | None = None

    def to_dict(self) -> dict:
        return {
            "package": self.package,
            "versionName": self.version_name,
            "versionCode": self.version_code,
            "minSdk": self.min_sdk,
            "targetSdk": self.target_sdk,
            "permissions": sorted(self.permissions),
            "usesLibraries": sorted(self.uses_libraries),
            "homeActivities": self.home_activities,
            "applicationClass": self.application_class,
            "debuggable": self.debuggable,
            "nativeLibs": self.native_libs,
        }


def read_manifest(apk: str | Path) -> ManifestInfo:
    apk = Path(apk)
    with zipfile.ZipFile(apk) as zf:
        try:
            raw = zf.read("AndroidManifest.xml")
        except KeyError:
            raise AxmlError(f"{apk}: brak AndroidManifest.xml") from None
        root = parse(raw)
        app_name = None
        app_el = next((c for c in root.children if c.name == "application"), None)
        if app_el is not None:
            app_name = app_el.attr("name")
        min_sdk = target_sdk = None
        for el in root.find_all("uses-sdk"):
            if el.attr("minSdkVersion") is not None:
                min_sdk = _as_int(el.attr("minSdkVersion"))
            if el.attr("targetSdkVersion") is not None:
                target_sdk = _as_int(el.attr("targetSdkVersion"))
        if min_sdk is None:
            # AAPT2 writes them onto <manifest> on newer builds
            min_sdk = _as_int(root.attr("minSdkVersion"))
        info = ManifestInfo(
            package=str(root.attr("package") or ""),
            version_name=_as_str(root.attr("versionName")),
            version_code=_as_int(root.attr("versionCode")),
            min_sdk=min_sdk,
            target_sdk=target_sdk or _as_int(root.attr("targetSdkVersion")),
            application_class=app_name,
            debuggable=bool(root.attr("debuggable")),
        )
        perm_els = list(root.find_all("uses-permission"))
        perm_els += list(root.find_all("uses-permission-sdk-23"))
        for el in perm_els:
            name = el.attr("name")
            if name:
                info.permissions.append(str(name))
        for el in root.find_all("uses-library"):
            name = el.attr("name")
            if name:
                info.uses_libraries.append(str(name).replace("android.test.", ""))
        if app_el is not None:
            for comp_type, bucket in (("activity", info.activities),
                                      ("activity-alias", info.activities),
                                      ("service", info.services),
                                      ("receiver", info.receivers),
                                      ("provider", info.providers)):
                for comp in app_el.children:
                    if comp.name != comp_type:
                        continue
                    comp_name = comp.attr("name")
                    if comp_name:
                        bucket.append(str(comp_name))
                    if comp_type.startswith("activity"):
                        cats = {str(c.attr("name") or "") for c in comp.find_all("category")}
                        if "android.intent.category.HOME" in cats and comp_name:
                            info.home_activities.append(str(comp_name))
            info.has_extract_native_libs = app_el.attr("extractNativeLibs")
        for name in zf.namelist():
            if name.startswith("lib/arm64-v8a/") and name.endswith(".so"):
                info.native_libs.append(name.split("/")[-1])
    return info


def _as_int(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value), 0)
    except ValueError:
        return None


def _as_str(value):
    if value is None:
        return None
    return str(value)
