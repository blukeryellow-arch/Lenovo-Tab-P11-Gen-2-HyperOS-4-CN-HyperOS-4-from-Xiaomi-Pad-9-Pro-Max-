"""Reader/writer for the Android *logical partition* (liblp) metadata.

The binary layout is taken from AOSP `platform_system_core`,
`fs_mgr/liblp/include/liblp/metadata_format.h` (LP_METADATA_MAJOR_VERSION 10),
and the on-disk placement of geometry / metadata copies from
`fs_mgr/liblp/utility.cpp`:

    +---------------------------+ offset 0
    | geometry                  | 4096 B
    | geometry (backup)         | 4096 B
    | metadata slot 0..N-1      | metadata_max_size * slot_count
    | metadata backup slot 0..N-1| metadata_max_size * slot_count
    | logical partitions        | first_logical_sector
    +---------------------------+

`lpunpack`/`lpmake` do the same thing; this module exists so that the kx
pipeline can read a `super.img` and assemble one with nothing but Python.
"""

from __future__ import annotations

import hashlib
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

from . import util

GEOMETRY_MAGIC = 0x616C4467
HEADER_MAGIC = 0x414C5030


def looks_like_super(path: str | os.PathLike) -> bool:
    """Is this file a liblp `super` image? Cheap check for auto-detection."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(4)
    except OSError:
        return False
    return len(head) == 4 and struct.unpack("<I", head)[0] == GEOMETRY_MAGIC
MAJOR_VERSION = 10
MINOR_VERSION_MIN = 0
MINOR_VERSION_MAX = 2

GEOMETRY_SIZE = 4096
SECTOR = 512
RESERVED_BYTES = 4096

ATTR_READONLY = 1 << 0
ATTR_SLOT_SUFFIXED = 1 << 1

TARGET_LINEAR = 0
TARGET_ZERO = 1

HEADER_FLAG_VIRTUAL_AB = 0x1

# struct sizes, in bytes, of a single table entry
PARTITION_ENTRY_SIZE = 52
EXTENT_ENTRY_SIZE = 24
GROUP_ENTRY_SIZE = 48  # packed: char[36] + u32 + u64
BLOCK_DEVICE_ENTRY_SIZE = 64

_GEOMETRY_STRUCT = struct.Struct("<II32sIII")
_HEADER_STRUCT = struct.Struct("<IHHI32sI32s")
_DESCRIPTOR_STRUCT = struct.Struct("<III")
_PARTITION_STRUCT = struct.Struct("<36sIIII")
_EXTENT_STRUCT = struct.Struct("<QIQI")
_GROUP_STRUCT = struct.Struct("<36sIQ")
_BLOCK_DEVICE_STRUCT = struct.Struct("<QIIQ36sI")


class LpError(ValueError):
    """Malformed or unsupported logical partition metadata."""


@dataclass
class Geometry:
    magic: int
    struct_size: int
    checksum_ok: bool
    metadata_max_size: int
    metadata_slot_count: int
    logical_block_size: int

    def primary_offset(self, slot: int) -> int:
        _check_slot(slot, self.metadata_slot_count)
        return RESERVED_BYTES + GEOMETRY_SIZE * 2 + self.metadata_max_size * slot

    def backup_offset(self, slot: int) -> int:
        _check_slot(slot, self.metadata_slot_count)
        start = (RESERVED_BYTES + GEOMETRY_SIZE * 2
                 + self.metadata_max_size * self.metadata_slot_count)
        return start + self.metadata_max_size * slot

    @property
    def total_metadata_size(self) -> int:
        return RESERVED_BYTES + (GEOMETRY_SIZE + self.metadata_max_size
                                 * self.metadata_slot_count) * 2


def _check_slot(slot: int, count: int) -> None:
    if not 0 <= slot < count:
        raise LpError(f"slot {slot} poza zakresem (slot_count={count})")


@dataclass
class TableDescriptor:
    offset: int
    num_entries: int
    entry_size: int


@dataclass
class Header:
    major: int
    minor: int
    header_size: int
    tables_size: int
    flags: int
    partitions: TableDescriptor
    extents: TableDescriptor
    groups: TableDescriptor
    block_devices: TableDescriptor
    checksums_ok: bool = True
    problems: list[str] = field(default_factory=list)


@dataclass
class Partition:
    name: str
    attributes: int
    first_extent_index: int
    num_extents: int
    group_index: int

    @property
    def readonly(self) -> bool:
        return bool(self.attributes & ATTR_READONLY)


@dataclass
class Extent:
    num_sectors: int
    target_type: int
    target_data: int
    target_source: int

    @property
    def num_bytes(self) -> int:
        return self.num_sectors * SECTOR


@dataclass
class Group:
    name: str
    flags: int
    maximum_size: int


@dataclass
class BlockDevice:
    first_logical_sector: int
    alignment: int
    alignment_offset: int
    size: int
    partition_name: str
    flags: int


@dataclass
class Metadata:
    geometry: Geometry
    header: Header
    partitions: list[Partition]
    extents: list[Extent]
    groups: list[Group]
    block_devices: list[BlockDevice]
    slot: int = 0
    from_backup: bool = False

    # -- convenience -----------------------------------------------------
    def partition(self, name: str) -> Partition | None:
        for part in self.partitions:
            if part.name == name:
                return part
        return None

    def extents_of(self, part: Partition) -> list[Extent]:
        start = part.first_extent_index
        return self.extents[start:start + part.num_extents]

    def part_size(self, part: Partition) -> int:
        return sum(e.num_bytes for e in self.extents_of(part))

    def group_of(self, part: Partition) -> Group | None:
        if 0 <= part.group_index < len(self.groups):
            return self.groups[part.group_index]
        return None

    def used_bytes(self) -> int:
        total = 0
        for part in self.partitions:
            for ext in self.extents_of(part):
                if ext.target_type == TARGET_LINEAR:
                    total += ext.num_bytes
        return total

    def allocations(self) -> list[tuple[str, int, int]]:
        """[(name, absolute_offset, length)] for LINEAR extents."""
        out = []
        for part in self.partitions:
            for ext in self.extents_of(part):
                if ext.target_type == TARGET_LINEAR:
                    out.append((part.name, ext.target_data * SECTOR, ext.num_bytes))
        return out

    def to_dict(self) -> dict:
        return {
            "geometry": {
                "metadata_max_size": self.geometry.metadata_max_size,
                "metadata_slot_count": self.geometry.metadata_slot_count,
                "logical_block_size": self.geometry.logical_block_size,
                "checksum_ok": self.geometry.checksum_ok,
                "total_metadata_size": self.geometry.total_metadata_size,
            },
            "header": {
                "major": self.header.major,
                "minor": self.header.minor,
                "header_size": self.header.header_size,
                "flags": self.header.flags,
                "virtual_ab": bool(self.header.flags & HEADER_FLAG_VIRTUAL_AB),
                "checksums_ok": self.header.checksums_ok,
                "problems": self.header.problems,
            },
            "slot": self.slot,
            "from_backup": self.from_backup,
            "groups": [
                {"name": g.name, "maximum_size": g.maximum_size, "flags": g.flags}
                for g in self.groups
            ],
            "block_devices": [
                {
                    "partition_name": bd.partition_name,
                    "size": bd.size,
                    "first_logical_sector": bd.first_logical_sector,
                    "alignment": bd.alignment,
                    "alignment_offset": bd.alignment_offset,
                    "flags": bd.flags,
                }
                for bd in self.block_devices
            ],
            "partitions": [
                {
                    "name": p.name,
                    "size": self.part_size(p),
                    "group": (self.group_of(p).name if self.group_of(p) else None),
                    "attributes": p.attributes,
                    "readonly": p.readonly,
                    "extents": [
                        {
                            "offset": e.target_data * SECTOR,
                            "num_sectors": e.num_sectors,
                            "type": "linear" if e.target_type == TARGET_LINEAR else "zero",
                        }
                        for e in self.extents_of(p)
                    ],
                }
                for p in self.partitions
            ],
            "total_partition_bytes": self.used_bytes(),
        }


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------

def parse_geometry(data: bytes) -> Geometry:
    if len(data) < _GEOMETRY_STRUCT.size:
        raise LpError("niepełne dane geometrii")
    (magic, struct_size, checksum, metadata_max_size, slot_count,
     logical_block_size) = _GEOMETRY_STRUCT.unpack_from(data, 0)
    if magic != GEOMETRY_MAGIC:
        raise LpError(f"złe magic geometry: {magic:#x} (oczekiwano {GEOMETRY_MAGIC:#x})")
    if struct_size != _GEOMETRY_STRUCT.size:
        raise LpError(f"nieobsługiwany struct_size geometrii: {struct_size}")
    if logical_block_size < SECTOR or logical_block_size % SECTOR:
        raise LpError(f"logical_block_size musi być wielokrotnością {SECTOR}: "
                      f"{logical_block_size}")
    # checksum covers the struct with the checksum field zeroed
    buf = bytearray(data[:struct_size])
    buf[8:40] = b"\x00" * 32
    checksum_ok = hashlib.sha256(bytes(buf)).digest() == checksum
    return Geometry(
        magic=magic,
        struct_size=struct_size,
        checksum_ok=checksum_ok,
        metadata_max_size=metadata_max_size,
        metadata_slot_count=slot_count or 1,
        logical_block_size=logical_block_size,
    )


def parse_metadata(data: bytes, geometry: Geometry, slot: int = 0,
                   from_backup: bool = False) -> Metadata:
    if len(data) < 80:
        raise LpError("niepełny nagłówek metadanych")
    (magic, major, minor, header_size, header_checksum, tables_size,
     tables_checksum) = _HEADER_STRUCT.unpack_from(data, 0)
    if magic != HEADER_MAGIC:
        raise LpError(f"złe magic nagłówka: {magic:#x}")
    if major != MAJOR_VERSION:
        raise LpError(f"nieobsługiwana wersja major metadanych: {major}")
    if minor > MINOR_VERSION_MAX:
        raise LpError(f"wersja minor {minor} jest nowsza niż obsługiwana")
    if header_size < 80 or header_size > len(data):
        raise LpError(f"podejrzany header_size: {header_size}")

    problems: list[str] = []
    buf = bytearray(data[:header_size])
    buf[12:44] = b"\x00" * 32
    header_ok = hashlib.sha256(bytes(buf)).digest() == header_checksum
    if not header_ok:
        problems.append("zła suma kontrolna nagłówka")

    tables_ok = hashlib.sha256(data[header_size:header_size + tables_size]).digest() \
        == tables_checksum
    if not tables_ok:
        problems.append("zła suma kontrolna tabel")

    descs = [_DESCRIPTOR_STRUCT.unpack_from(data, 80 + i * 12) for i in range(4)]
    flags = 0
    if header_size >= 132:
        (flags,) = struct.unpack_from("<I", data, 128)

    header = Header(
        major=major, minor=minor, header_size=header_size, tables_size=tables_size,
        flags=flags,
        partitions=TableDescriptor(*descs[0]),
        extents=TableDescriptor(*descs[1]),
        groups=TableDescriptor(*descs[2]),
        block_devices=TableDescriptor(*descs[3]),
        checksums_ok=header_ok and tables_ok,
        problems=problems,
    )

    base = header_size
    parts = _read_table(data, base, header.partitions, PARTITION_ENTRY_SIZE,
                        _PARTITION_STRUCT, "partycji")
    exts = _read_table(data, base, header.extents, EXTENT_ENTRY_SIZE,
                       _EXTENT_STRUCT, "ekstentów")
    groups = _read_table(data, base, header.groups, GROUP_ENTRY_SIZE,
                         _GROUP_STRUCT, "grup")
    devices = _read_table(data, base, header.block_devices, BLOCK_DEVICE_ENTRY_SIZE,
                          _BLOCK_DEVICE_STRUCT, "urządzeń blokowych")

    partitions = [
        Partition(name=_name(raw[0]), attributes=raw[1],
                  first_extent_index=raw[2], num_extents=raw[3], group_index=raw[4])
        for raw in parts
    ]
    extents = [Extent(num_sectors=r[0], target_type=r[1], target_data=r[2],
                      target_source=r[3]) for r in exts]
    group_list = [Group(name=_name(r[0]), flags=r[1], maximum_size=r[2]) for r in groups]
    block_devices = [
        BlockDevice(first_logical_sector=r[0], alignment=r[1], alignment_offset=r[2],
                    size=r[3], partition_name=_name(r[4]), flags=r[5])
        for r in devices
    ]

    # sanity: extents must stay inside the partition table
    for part in partitions:
        if part.first_extent_index + part.num_extents > len(extents):
            raise LpError(f"partycja {part.name} wskazuje poza tabelę ekstentów")
    for part in partitions:
        if part.group_index >= len(group_list):
            raise LpError(f"partycja {part.name} wskazuje nieistniejącą grupę")

    return Metadata(geometry=geometry, header=header, partitions=partitions,
                    extents=extents, groups=group_list, block_devices=block_devices,
                    slot=slot, from_backup=from_backup)


def _name(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("ascii", "replace")


def _read_table(data: bytes, base: int, desc: TableDescriptor, expected_size: int,
                struct_type: struct.Struct, what: str) -> list[tuple]:
    if desc.num_entries == 0:
        return []
    if desc.entry_size != expected_size:
        raise LpError(f"nieoczekiwany rozmiar wpisu tabeli {what}: {desc.entry_size} "
                      f"(oczekiwano {expected_size})")
    start = base + desc.offset
    end = start + desc.num_entries * desc.entry_size
    if end > len(data):
        raise LpError(f"tabela {what} wychodzi poza metadane")
    return [struct_type.unpack_from(data, start + i * desc.entry_size)
            for i in range(desc.num_entries)]


def read_super(path: str | os.PathLike, slot: int | None = None) -> Metadata:
    """Read metadata from a super image, trying primary then backup copies."""
    path = Path(path)
    size = path.stat().st_size
    with open(path, "rb") as fh:
        geo_raw = fh.read(GEOMETRY_SIZE)
        geometry = parse_geometry(geo_raw)
        fh.seek(GEOMETRY_SIZE)
        backup_geo = fh.read(GEOMETRY_SIZE)
        if backup_geo[:4] != geo_raw[:4]:
            util.warn("kopia zapasowa geometrii różni się od podstawowej")

        slots = [slot] if slot is not None else list(range(geometry.metadata_slot_count))
        attempts: list[tuple[int, bool, int]] = []
        for sl in slots:
            attempts.append((sl, False, geometry.primary_offset(sl)))
            attempts.append((sl, True, geometry.backup_offset(sl)))

        last_error: Exception | None = None
        for sl, is_backup, offset in attempts:
            if offset + 80 > size:
                continue
            fh.seek(offset)
            raw = fh.read(geometry.metadata_max_size)
            try:
                meta = parse_metadata(raw, geometry, slot=sl, from_backup=is_backup)
            except LpError as exc:
                last_error = exc
                continue
            if not meta.header.checksums_ok:
                util.warn(f"metadane (slot {sl}{', backup' if is_backup else ''}) "
                          f"mają błędne sumy kontrolne — dane mogą być uszkodzone")
            return meta
        raise LpError(f"nie udało się odczytać metadanych z {path}: {last_error}")


# --------------------------------------------------------------------------
# writing
# --------------------------------------------------------------------------

def _geometry_bytes(metadata_max_size: int, slot_count: int,
                    logical_block_size: int) -> bytes:
    if metadata_max_size % SECTOR:
        raise LpError("metadata_max_size musi być wielokrotnością 512")
    struct_only = struct.pack("<II32sIII", GEOMETRY_MAGIC, _GEOMETRY_STRUCT.size,
                              b"\x00" * 32, metadata_max_size, slot_count,
                              logical_block_size)
    checksum = hashlib.sha256(struct_only).digest()
    packed = struct.pack("<II32sIII", GEOMETRY_MAGIC, _GEOMETRY_STRUCT.size, checksum,
                         metadata_max_size, slot_count, logical_block_size)
    return packed + b"\x00" * (GEOMETRY_SIZE - len(packed))


def _metadata_bytes(partitions: list[Partition], extents: list[Extent],
                    groups: list[Group], devices: list[BlockDevice],
                    max_size: int, virtual_ab: bool = False) -> bytes:
    part_table = b"".join(
        _PARTITION_STRUCT.pack(_fixed(p.name, 36), p.attributes, p.first_extent_index,
                               p.num_extents, p.group_index) for p in partitions)
    ext_table = b"".join(
        _EXTENT_STRUCT.pack(e.num_sectors, e.target_type, e.target_data,
                            e.target_source) for e in extents)
    group_table = b"".join(
        _GROUP_STRUCT.pack(_fixed(g.name, 36), g.flags, g.maximum_size) for g in groups)
    dev_table = b"".join(
        _BLOCK_DEVICE_STRUCT.pack(d.first_logical_sector, d.alignment, d.alignment_offset,
                                  d.size, _fixed(d.partition_name, 36), d.flags)
        for d in devices)

    tables = part_table + ext_table + group_table + dev_table
    header_size = 256
    minor = 2 if virtual_ab else 0
    flags = HEADER_FLAG_VIRTUAL_AB if virtual_ab else 0

    desc_off = 0
    descs = []
    for blob, entry_size in ((part_table, PARTITION_ENTRY_SIZE),
                             (ext_table, EXTENT_ENTRY_SIZE),
                             (group_table, GROUP_ENTRY_SIZE),
                             (dev_table, BLOCK_DEVICE_ENTRY_SIZE)):
        descs.append((desc_off, len(blob) // entry_size, entry_size))
        desc_off += len(blob)

    tables_checksum = hashlib.sha256(tables).digest()
    header = bytearray(header_size)
    _HEADER_STRUCT.pack_into(header, 0, HEADER_MAGIC, MAJOR_VERSION, minor, header_size,
                             b"\x00" * 32, len(tables), tables_checksum)
    for i, (off, num, size) in enumerate(descs):
        _DESCRIPTOR_STRUCT.pack_into(header, 80 + i * 12, off, num, size)
    struct.pack_into("<I", header, 128, flags)
    # header checksum covers the whole header with the checksum field zeroed
    hdr_checksum = hashlib.sha256(bytes(header)).digest()
    header[12:44] = hdr_checksum

    blob = bytes(header) + tables
    if len(blob) > max_size:
        raise LpError(
            f"metadane ({len(blob)} B) nie mieszczą się w metadata_max_size "
            f"({max_size} B) — zwiększ metadata_max_size albo usuń partycje")
    return blob + b"\x00" * (max_size - len(blob))


def _fixed(text: str, size: int) -> bytes:
    raw = text.encode("ascii")
    if len(raw) > size:
        raise LpError(f"nazwa '{text}' dłuższa niż {size} B")
    return raw + b"\x00" * (size - len(raw))


@dataclass
class BuildPartition:
    name: str
    source: Path | None
    size: int | None = None
    readonly: bool = True
    fill_byte: int = 0


def build_super(output: str | os.PathLike,
                partitions: Iterable[BuildPartition],
                total_size: int,
                group_name: str = "main",
                group_max_size: int | None = None,
                metadata_max_size: int = 65536,
                slot_count: int = 2,
                logical_block_size: int = 4096,
                alignment: int = 1 << 20,
                virtual_ab: bool = False,
                seed_offset: int | None = None) -> dict:
    """Assemble a flashable super.img without lpmake.

    Returns a small report dict (offsets of every written partition).
    """
    output = Path(output)
    parts = list(partitions)
    if not parts:
        raise LpError("brak partycji do zapisania")
    if alignment % SECTOR:
        raise LpError("alignment musi być wielokrotnością 512")

    meta_bytes = RESERVED_BYTES + GEOMETRY_SIZE * 2 + metadata_max_size * slot_count * 2
    first_logical = util.align_up(meta_bytes, alignment)
    if seed_offset is not None:
        first_logical = util.align_up(seed_offset, alignment)
    if total_size < first_logical:
        raise LpError(f"total_size ({total_size}) mniejsze niż obszar metadanych "
                      f"({first_logical})")

    cursor = first_logical
    extent_table: list[Extent] = []
    part_table: list[Partition] = []
    report = {"output": str(output), "first_logical_sector": first_logical // SECTOR,
              "partitions": [], "warnings": []}

    sizes: list[int] = []
    for bp in parts:
        if bp.size is None:
            if bp.source is None:
                raise LpError(f"partycja {bp.name}: brak źródła i rozmiaru")
            bp.size = Path(bp.source).stat().st_size
        sizes.append(bp.size)

    total_needed = sum(util.align_up(s, alignment) for s in sizes)
    if first_logical + total_needed > total_size:
        raise LpError(
            "partycje nie mieszczą się w super.img: potrzebne "
            f"{util.human(first_logical + total_needed)}, dostępne {util.human(total_size)}. "
            "Zwiększ --size (rozmiar partycji super w urządzeniu) albo zmniejsz partycje.")

    with open(output, "wb") as out:
        # 1) geometry, twice
        geo = _geometry_bytes(metadata_max_size, slot_count, logical_block_size)
        out.write(geo)
        out.write(geo)

        # 2) place data and remember extents
        for bp, part_size in zip(parts, sizes):
            cursor = util.align_up(cursor, alignment)
            first_sector = cursor // SECTOR
            num_sectors = util.align_up(part_size, SECTOR) // SECTOR
            extent_table.append(Extent(num_sectors=num_sectors, target_type=TARGET_LINEAR,
                                       target_data=first_sector, target_source=0))
            part_table.append(Partition(name=bp.name,
                                        attributes=ATTR_READONLY if bp.readonly else 0,
                                        first_extent_index=len(extent_table) - 1,
                                        num_extents=1,
                                        group_index=1))
            report["partitions"].append({
                "name": bp.name,
                "offset": cursor,
                "offset_sectors": first_sector,
                "size": part_size,
                "extent_sectors": num_sectors,
            })
            if bp.source is not None:
                _copy_into(out, bp.source, cursor, part_size, bp.fill_byte)
            else:
                _write_zeros(out, cursor, part_size)
            cursor += num_sectors * SECTOR

        # 3) groups: liblp always has an implicit "default" group at index 0
        groups = [Group(name="default", flags=0, maximum_size=0)]
        if group_name and group_name != "default":
            groups.append(Group(name=group_name, flags=0,
                                maximum_size=group_max_size or 0))

        block_devices = [BlockDevice(first_logical_sector=first_logical // SECTOR,
                                    alignment=alignment, alignment_offset=0,
                                    size=total_size, partition_name="super", flags=0)]

        # 4) metadata: primary copies then backup copies
        blob = _metadata_bytes(part_table, extent_table, groups, block_devices,
                               metadata_max_size, virtual_ab=virtual_ab)
        for slot in range(slot_count):
            out.seek(RESERVED_BYTES + GEOMETRY_SIZE * 2 + metadata_max_size * slot)
            out.write(blob)
        backup_base = (RESERVED_BYTES + GEOMETRY_SIZE * 2
                       + metadata_max_size * slot_count)
        for slot in range(slot_count):
            out.seek(backup_base + metadata_max_size * slot)
            out.write(blob)

        # 5) make the file exactly the requested size
        if out.tell() < total_size:
            out.truncate(total_size)

    report["written_bytes"] = total_size
    report["used_bytes"] = cursor
    report["free_bytes"] = total_size - cursor
    return report


def _copy_into(fh, src: Path, offset: int, size: int, fill_byte: int = 0) -> None:
    src = Path(src)
    real = src.stat().st_size
    fh.seek(offset)
    remaining = size
    with open(src, "rb") as s:
        while remaining > 0:
            block = s.read(min(util.CHUNK, remaining))
            if not block:
                break
            fh.write(block)
            remaining -= len(block)
    if remaining > 0:
        _pad(fh, remaining, fill_byte)


def _write_zeros(fh, offset: int, size: int) -> None:
    fh.seek(offset)
    block = b"\x00" * (1 << 20)
    remaining = size
    while remaining > 0:
        n = min(len(block), remaining)
        fh.write(block[:n])
        remaining -= n


def _pad(fh, size: int, fill_byte: int) -> None:
    block = bytes([fill_byte]) * (1 << 20)
    while size > 0:
        n = min(len(block), size)
        fh.write(block[:n])
        size -= n


# --------------------------------------------------------------------------
# verification
# --------------------------------------------------------------------------

def verify(path: str | os.PathLike, deep: bool = False) -> tuple[list[str], dict]:
    """Structural verification of a super image. Returns (problems, report)."""
    path = Path(path)
    problems: list[str] = []
    report: dict = {"path": str(path), "file_size": path.stat().st_size}
    try:
        meta = read_super(path)
    except LpError as exc:
        return [f"nie można odczytać metadanych: {exc}"], report

    report.update(meta.to_dict())
    if not meta.geometry.checksum_ok:
        problems.append("suma kontrolna geometrii jest nieprawidłowa")
    if not meta.header.checksums_ok:
        problems.append("sumy kontrolne metadanych są nieprawidłowe")
    if not meta.block_devices:
        problems.append("brak wpisu block_devices w metadanych")
    else:
        bd = meta.block_devices[0]
        report["block_device_size"] = bd.size
        if bd.size and path.stat().st_size < bd.size:
            problems.append(
                f"plik ({util.human(path.stat().st_size)}) jest mniejszy niż rozmiar "
                f"urządzenia w metadanych ({util.human(bd.size)})")
        report["first_logical_sector"] = bd.first_logical_sector

    # overlapping extents / out of file range
    spans = sorted(meta.allocations(), key=lambda x: x[1])
    prev_end = 0
    for name, off, length in spans:
        if off < prev_end:
            problems.append(f"partycja {name} nachodzi na poprzednią "
                            f"(offset {off} < {prev_end})")
        prev_end = max(prev_end, off + length)
        if path.stat().st_size and prev_end > path.stat().st_size:
            problems.append(f"partycja {name} wykracza poza koniec pliku")
    report["extents_checked"] = len(spans)

    # group limits
    for group in meta.groups:
        if not group.maximum_size:
            continue
        used = sum(meta.part_size(p) for p in meta.partitions
                   if meta.group_of(p) and meta.group_of(p).name == group.name)
        report.setdefault("group_usage", {})[group.name] = {
            "used": used, "max": group.maximum_size}
        if used > group.maximum_size:
            problems.append(f"grupa {group.name} przekracza limit: "
                            f"{util.human(used)} > {util.human(group.maximum_size)}")

    # every partition has at least one LINEAR extent that is not all-zero
    for part in meta.partitions:
        exts = meta.extents_of(part)
        if not exts:
            problems.append(f"partycja {part.name} nie ma ekstentów")
            continue
        if all(e.num_sectors == 0 for e in exts):
            problems.append(f"partycja {part.name} ma zerowy rozmiar")

    if deep:
        report["hashes"] = {}
        with open(path, "rb") as fh:
            for part in meta.partitions:
                h = hashlib.sha256()
                for ext in meta.extents_of(part):
                    if ext.target_type != TARGET_LINEAR:
                        continue
                    fh.seek(ext.target_data * SECTOR)
                    remaining = ext.num_bytes
                    while remaining > 0:
                        block = fh.read(min(util.CHUNK, remaining))
                        if not block:
                            break
                        h.update(block)
                        remaining -= len(block)
                report["hashes"][part.name] = h.hexdigest()

    return problems, report


# --------------------------------------------------------------------------
# extraction (lpunpack equivalent)
# --------------------------------------------------------------------------

def unpack(path: str | os.PathLike, outdir: str | os.PathLike,
           names: list[str] | None = None) -> list[Path]:
    """Extract logical partitions from a super image to separate .img files."""
    meta = read_super(path)
    outdir = util.ensure_dir(outdir)
    wanted = set(names) if names else None
    written: list[Path] = []
    with open(path, "rb") as src:
        for part in meta.partitions:
            if wanted and part.name not in wanted:
                continue
            dest = outdir / f"{part.name}.img"
            size = meta.part_size(part)
            with open(dest, "wb") as out:
                for ext in meta.extents_of(part):
                    if ext.target_type == TARGET_ZERO:
                        _write_zeros(out, out.tell(), ext.num_bytes)
                        continue
                    src.seek(ext.target_data * SECTOR)
                    remaining = ext.num_bytes
                    while remaining > 0:
                        block = src.read(min(util.CHUNK, remaining))
                        if not block:
                            raise LpError(f"nieoczekiwany koniec pliku przy {part.name}")
                        out.write(block)
                        remaining -= len(block)
                    # trim to declared size for the last extent
                out.truncate(size)
            written.append(dest)
    return written


def tinyprint(meta: Metadata) -> str:
    """Compact `lpdump`-like listing."""
    lines = []
    geo = meta.geometry
    lines.append(f"metadata: slot={meta.slot} backup={meta.from_backup} "
                 f"version={meta.header.major}.{meta.header.minor}")
    lines.append(f"geometry: max_size={geo.metadata_max_size} "
                 f"slots={geo.metadata_slot_count} "
                 f"logical_block_size={geo.logical_block_size}")
    if meta.block_devices:
        bd = meta.block_devices[0]
        lines.append(f"super: size={util.human(bd.size)} "
                     f"first_logical_sector={bd.first_logical_sector} "
                     f"alignment={bd.alignment}")
    groups = ", ".join(g.name or "?" for g in meta.groups)
    lines.append(f"groups: {groups}")
    for part in meta.partitions:
        group = meta.group_of(part)
        lines.append(f"  {part.name:<20} {util.human(meta.part_size(part)):>10} "
                     f"group={group.name if group else '-':<8} "
                     f"ro={'yes' if part.readonly else 'no '}")
    lines.append(f"razem: {util.human(meta.used_bytes())}")
    return "\n".join(lines)
