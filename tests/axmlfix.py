"""Minimal AXML writer, used only by the test suite.

It produces the subset of the binary-XML format that `kx.axml` reads back:
a UTF-8 string pool, the resource-map chunk with real Android attribute ids,
and start/end element chunks. This lets the tests build fake APKs whose
manifests behave exactly like aapt2 output (including android: attribute ids),
without shipping binary fixtures in git.
"""

from __future__ import annotations

import struct

RES_XML_TYPE = 0x0003
RES_STRING_POOL_TYPE = 0x0001
RES_XML_RESOURCE_MAP_TYPE = 0x0180
RES_XML_START_NAMESPACE = 0x0100
RES_XML_END_NAMESPACE = 0x0101
RES_XML_START_ELEMENT = 0x0102
RES_XML_END_ELEMENT = 0x0103

TYPE_STRING = 0x03
TYPE_INT_DEC = 0x10
TYPE_INT_BOOLEAN = 0x12

ANDROID_NS = "http://schemas.android.com/apk/res/android"

# attribute name -> android resource id (same ids kx.axml resolves)
ANDROID_IDS = {
    "name": 0x01010003,
    "minSdkVersion": 0x0101020C,
    "targetSdkVersion": 0x01010270,
    "versionCode": 0x0101021B,
    "versionName": 0x0101021C,
    "required": 0x0101028E,
    "exported": 0x01010010,
    "debuggable": 0x01010271,
    "label": 0x01010001,
}


def _len_prefix(n: int) -> bytes:
    """AOSP length encoding: one byte, or two when the value needs 15+ bits."""
    if n > 0x7FFF:
        raise ValueError("string too long for AXML test fixture")
    if n > 0x7F:
        return bytes([0x80 | (n >> 8), n & 0xFF])
    return bytes([n])


class _Pool:
    def __init__(self):
        self.strings: list[str] = []
        self.index: dict[str, int] = {}

    def add(self, value: str) -> int:
        if value not in self.index:
            self.index[value] = len(self.strings)
            self.strings.append(value)
        return self.index[value]

    def encode(self) -> tuple[bytes, int]:
        offsets = []
        data = bytearray()
        for value in self.strings:
            offsets.append(len(data))
            raw = value.encode("utf-8")
            # utf16 length, utf8 length (1 or 2 bytes each), bytes, NUL
            data += _len_prefix(len(value)) + _len_prefix(len(raw)) + raw + b"\x00"
        while len(data) % 4:
            data += b"\x00"
        header_size = 28
        start = header_size + 4 * len(self.strings)
        chunk_size = start + len(data)
        out = struct.pack("<HHIIIIII", RES_STRING_POOL_TYPE, header_size, chunk_size,
                          len(self.strings), 0, 0x100, start, 0)
        out += b"".join(struct.pack("<I", o) for o in offsets)
        out += bytes(data)
        return out, len(self.strings)


class Element:
    def __init__(self, name: str, **attrs):
        self.name = name
        self.attrs = attrs            # {"android:name": ..., "package": ...}
        self.children: list[Element] = []

    def add(self, child: "Element") -> "Element":
        self.children.append(child)
        return child


def _split(key: str) -> tuple[bool, str]:
    if key.startswith("android:"):
        return True, key.split(":", 1)[1]
    return False, key


def write(root: Element) -> bytes:
    pool = _Pool()
    ns_idx = pool.add(ANDROID_NS)
    prefix_idx = pool.add("android")
    # Pass 1: register every string the chunks will reference, in a fixed order.
    # (Encoding the pool before this would produce indices into nothing.)
    _prepare(root, pool)

    res_map: dict[int, int] = {}
    for key in _collect_attr_names(root):
        is_android, bare = _split(key)
        if is_android and bare in ANDROID_IDS:
            res_map[pool.index[bare]] = ANDROID_IDS[bare]

    strings, string_count = pool.encode()
    max_idx = max(res_map) if res_map else -1
    map_entries = [res_map.get(i, 0) for i in range(max_idx + 1)] if res_map else []
    res_chunk = struct.pack("<HHI", RES_XML_RESOURCE_MAP_TYPE, 8,
                            8 + 4 * len(map_entries))
    res_chunk += b"".join(struct.pack("<I", v) for v in map_entries)

    body = bytearray()

    def namespace(start: bool) -> bytes:
        return struct.pack("<HHIIIII", RES_XML_START_NAMESPACE if start
                           else RES_XML_END_NAMESPACE, 16, 24, 1, 0xFFFFFFFF,
                           prefix_idx, ns_idx)

    body += namespace(True)
    body += _element_chunks(root, pool)
    body += namespace(False)

    total = 8 + len(strings) + len(res_chunk) + len(body)
    header = struct.pack("<HHI", RES_XML_TYPE, 8, total)
    return header + strings + res_chunk + bytes(body)


def _prepare(root: Element, pool: "_Pool") -> None:
    stack = [root]
    while stack:
        el = stack.pop()
        pool.add(el.name)
        for key, value in el.attrs.items():
            is_android, bare = _split(key)
            pool.add(bare)
            if is_android:
                pool.add(ANDROID_NS)
            if isinstance(value, str):
                pool.add(value)
        stack.extend(reversed(el.children))


def _collect_attr_names(root: Element) -> list[str]:
    names: list[str] = []
    stack = [root]
    while stack:
        el = stack.pop()
        names.extend(el.attrs.keys())
        stack.extend(el.children)
    return names


def _element_chunks(el: Element, pool: _Pool) -> bytes:
    name_idx = pool.add(el.name)
    attrs = []
    for key, value in el.attrs.items():
        is_android, bare = _split(key)
        name = pool.add(bare)
        ns = pool.add(ANDROID_NS) if is_android else 0xFFFFFFFF
        if isinstance(value, bool):
            raw, vtype, data = 0xFFFFFFFF, TYPE_INT_BOOLEAN, int(value)
        elif isinstance(value, int):
            raw, vtype, data = 0xFFFFFFFF, TYPE_INT_DEC, value
        else:
            idx = pool.add(str(value))
            raw, vtype, data = idx, TYPE_STRING, idx
        attrs.append((ns, name, raw, vtype, data))

    # node: ns, name, attributeStart, attributeSize, attributeCount,
    #       idIndex, classIndex, styleIndex   (AOSP ResXMLTree_attrExt)
    ext = struct.pack("<IIHHHHHH", 0xFFFFFFFF, name_idx, 20, 20, len(attrs), 0, 0, 0)
    body = ext + b"".join(struct.pack("<IIIHBBI", ns, nm, raw, 8, 0, vt, d)
                          for ns, nm, raw, vt, d in attrs)
    start = struct.pack("<HHIII", RES_XML_START_ELEMENT, 16, 16 + len(body),
                        1, 0xFFFFFFFF) + body
    out = bytearray(start)
    for child in el.children:
        out += _element_chunks(child, pool)
    # END_ELEMENT: header(16) + lineComment, comment, ns, name = 24 bytes total
    end = struct.pack("<HHIIIII", RES_XML_END_ELEMENT, 16, 24, 1, 0xFFFFFFFF,
                      0xFFFFFFFF, name_idx)
    out += end
    return bytes(out)


def manifest(package: str, min_sdk: int = 34, target_sdk: int = 37,
             version_name: str = "1.0", version_code: int = 1,
             permissions: list[str] | None = None,
             home_activity: str | None = None,
             app_class: str | None = None) -> bytes:
    root = Element("manifest", package=package,
                   **{"android:versionCode": version_code,
                      "android:versionName": version_name})
    root.add(Element("uses-sdk", **{"android:minSdkVersion": min_sdk,
                                    "android:targetSdkVersion": target_sdk}))
    for perm in permissions or []:
        root.add(Element("uses-permission", **{"android:name": perm}))
    app_attrs = {}
    if app_class:
        app_attrs["android:name"] = app_class
    app = root.add(Element("application", **app_attrs))
    if home_activity:
        activity = app.add(Element("activity", **{"android:name": home_activity}))
        intent = activity.add(Element("intent-filter"))
        intent.add(Element("action",
                           **{"android:name": "android.intent.action.MAIN"}))
        intent.add(Element("category",
                           **{"android:name": "android.intent.category.HOME"}))
    return write(root)
