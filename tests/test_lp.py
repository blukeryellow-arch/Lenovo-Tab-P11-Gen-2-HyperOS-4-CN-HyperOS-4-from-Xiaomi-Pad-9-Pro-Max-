"""super.img (liblp) round-trip tests.

The byte layout was validated against AOSP `metadata_format.h` (v10) and
`utility.cpp`; these tests lock in the invariants that matter for flashing:
geometry copies, primary+backup metadata, exact file size, and extents that do
not overlap.
"""

import hashlib
import struct

import pytest

from kx import lp
from kx.util import sha256_file


def make_image(tmp_path, partitions, total=64 << 20, **kwargs):
    parts = []
    for name, size, byte in partitions:
        src = tmp_path / f"{name}.bin"
        src.write_bytes(bytes([byte]) * size)
        parts.append(lp.BuildPartition(name, src))
    out = tmp_path / "super.img"
    report = lp.build_super(out, parts, total_size=total, **kwargs)
    return out, report


def test_geometry_is_written_twice_with_valid_checksum(tmp_path):
    out, _ = make_image(tmp_path, [("system", 1 << 20, 0xAB)])
    raw = out.read_bytes()
    geo_a = lp.parse_geometry(raw[:4096])
    geo_b = lp.parse_geometry(raw[4096:8192])
    assert geo_a.checksum_ok and geo_b.checksum_ok
    assert geo_a.metadata_max_size == geo_b.metadata_max_size
    # the backup copy must be byte identical
    assert raw[:4096] == raw[4096:8192]


def test_metadata_primary_and_backup_copies_match(tmp_path):
    out, _ = make_image(tmp_path, [("system", 1 << 20, 0x11)],
                        metadata_max_size=4096, slot_count=2)
    meta = lp.read_super(out, slot=0)
    geo = meta.geometry
    primary = out.read_bytes()[geo.primary_offset(0):geo.primary_offset(0) + geo.metadata_max_size]
    backup = out.read_bytes()[geo.backup_offset(0):geo.backup_offset(0) + geo.metadata_max_size]
    assert primary == backup
    assert lp.read_super(out, slot=1).slot == 1


def test_exact_file_size_and_no_overflow(tmp_path):
    out, report = make_image(tmp_path, [("system", 3 * (1 << 20) + 123, 0x7F)],
                             total=64 << 20)
    assert out.stat().st_size == 64 << 20
    assert report["used_bytes"] <= 64 << 20
    problems, _ = lp.verify(out, deep=True)
    assert problems == []


def test_partition_content_is_preserved(tmp_path):
    out, _ = make_image(tmp_path, [("system", (1 << 20) + 4097, 0xC3)])
    meta = lp.read_super(out)
    part = meta.partition("system")
    ext = meta.extents_of(part)[0]
    blob = out.read_bytes()[ext.target_data * 512:ext.target_data * 512 + (1 << 20) + 4097]
    assert blob == b"\xC3" * ((1 << 20) + 4097)


def test_written_bytes_end_with_zero_padding(tmp_path):
    size = 1_234_567
    out, _ = make_image(tmp_path, [("system", size, 0x55)])
    meta = lp.read_super(out)
    ext = meta.extents_of(meta.partition("system"))[0]
    start = ext.target_data * 512
    # everything after the declared size up to the extent end must be zero
    assert out.read_bytes()[start + size:start + ext.num_bytes] == b"\x00" * (ext.num_bytes - size)


def test_too_big_partitions_are_rejected(tmp_path):
    src = tmp_path / "big.bin"
    src.write_bytes(b"\x00" * (8 << 20))
    with pytest.raises(lp.LpError, match="nie mieszczą się"):
        lp.build_super(tmp_path / "super.img", [lp.BuildPartition("system", src)],
                       total_size=4 << 20)


def test_alignment_is_respected(tmp_path):
    out, report = make_image(tmp_path, [("a", 1000, 1), ("b", 1000, 2)], total=16 << 20)
    offsets = [p["offset"] for p in report["partitions"]]
    assert all(o % (1 << 20) == 0 for o in offsets)
    assert offsets == sorted(offsets)


def test_group_limit_is_enforced_on_verify(tmp_path):
    out, _ = make_image(tmp_path, [("system", 4 << 20, 3)], total=16 << 20,
                        group_name="main", group_max_size=8 << 20)
    assert lp.verify(out)[0] == []
    # rebuild with an impossible limit
    out2, _ = make_image(tmp_path, [("system", 4 << 20, 3)], total=16 << 20,
                         group_name="main", group_max_size=1 << 20)
    problems, _ = lp.verify(out2)
    assert any("przekracza limit" in p for p in problems)


def test_primary_corruption_falls_back_to_backup_copy(tmp_path):
    """liblp keeps a backup; a damaged primary must not make the image unreadable."""
    out, _ = make_image(tmp_path, [("system", 1 << 20, 0xAA)])
    geo = lp.read_super(out).geometry
    data = bytearray(out.read_bytes())
    data[geo.primary_offset(0) + 90] ^= 0xFF          # inside the header
    damaged = tmp_path / "damaged.img"
    damaged.write_bytes(bytes(data))
    meta = lp.read_super(damaged)
    assert meta.from_backup is True
    assert meta.partition("system") is not None


def test_corruption_of_all_copies_is_detected(tmp_path):
    out, _ = make_image(tmp_path, [("system", 1 << 20, 0xAA)])
    geo = lp.read_super(out).geometry
    data = bytearray(out.read_bytes())
    for slot in range(geo.metadata_slot_count):
        for offset in (geo.primary_offset(slot), geo.backup_offset(slot)):
            data[offset + 90] ^= 0xFF                # break every header copy
    bad = tmp_path / "bad.img"
    bad.write_bytes(bytes(data))
    problems, _ = lp.verify(bad)
    assert problems, "uszkodzenie wszystkich kopii musi być wykryte"


def test_checksum_mismatch_is_reported_not_ignored(tmp_path):
    out, _ = make_image(tmp_path, [("system", 1 << 20, 0xAA)])
    geo = lp.read_super(out).geometry
    data = bytearray(out.read_bytes())
    # flip a byte in the table data (after the 256-byte header) in every copy:
    # the header still parses, but the tables checksum no longer matches
    for slot in range(geo.metadata_slot_count):
        for offset in (geo.primary_offset(slot), geo.backup_offset(slot)):
            data[offset + 256 + 4] ^= 0xFF
    bad = tmp_path / "bad.img"
    bad.write_bytes(bytes(data))
    meta = lp.read_super(bad)
    assert meta.header.checksums_ok is False
    problems, _ = lp.verify(bad)
    assert any("sumy kontrolne" in p for p in problems)


def test_unpack_extracts_identical_content(tmp_path):
    out, _ = make_image(tmp_path, [("system", (1 << 20) + 777, 0x42),
                                   ("vendor", 512 << 10, 0x24)])
    dest = tmp_path / "parts"
    written = lp.unpack(out, dest)
    names = {p.name for p in written}
    assert names == {"system.img", "vendor.img"}
    meta = lp.read_super(out)
    declared = {"system": (1 << 20) + 777, "vendor": 512 << 10}
    for part in meta.partitions:
        blob = (dest / f"{part.name}.img").read_bytes()
        assert len(blob) == meta.part_size(part)
        fill = bytes([0x42 if part.name == "system" else 0x24])
        # the data itself, then zero padding up to the 512-byte sector boundary
        assert blob[:declared[part.name]] == fill * declared[part.name]
        assert blob[declared[part.name]:] == b"\x00" * (len(blob) - declared[part.name])


def test_tinyprint_is_readable(tmp_path):
    out, _ = make_image(tmp_path, [("system", 1 << 20, 1), ("product", 2 << 20, 2)])
    text = lp.tinyprint(lp.read_super(out))
    assert "system" in text and "product" in text and "groups: default, main" in text


def test_group_entry_size_is_48_bytes():
    """The single most common reimplementation bug: liblp groups are 48 B packed."""
    assert lp.GROUP_ENTRY_SIZE == 48
    assert struct.calcsize("<36sIQ") == 48
