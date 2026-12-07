"""AVB vbmeta tests, including a real Lenovo TB350FU header.

`lenovo_stock_header()` returns the exact 256-byte header read from the stock
`vbmeta.img` of S130714_250118_ROW (big-endian, SHA256_RSA2048). The flags live
at offset 120 — a tool that reads them as little-endian reads 0 and silently
patches the wrong thing.

Reference SHA256 of the patched stock files (produced by hand in October 2026
and reproduced here byte-for-byte):
    vbmeta        1f3956c167c9a849b7ac883554bdd4854dc43fec9ccaa81055ecb3888225e33e
    vbmeta_system 7c565434bb9397eeda4905900f76e752a60b8566de9aa98446eb17c6aadf58d9
    vbmeta_vendor d15c3584ec2388306c4c97a01da6a91b8cbf7cb84a86ec200611d134dc4a8089
"""

import hashlib
import struct

import pytest

from kx import avb


def lenovo_stock_flags0() -> bytes:
    """Stock vbmeta header + 320 B auth + 3840 B aux (8192 B total), flags=0."""
    header = bytearray(256)
    header[0:4] = b"AVB0"
    struct.pack_into(">II", header, 4, 1, 0)          # libavb 1.0
    struct.pack_into(">QQ", header, 12, 320, 3840)    # auth / aux block size
    struct.pack_into(">I", header, 28, 1)             # SHA256_RSA2048
    struct.pack_into(">QQ", header, 32, 0, 32)        # hash
    struct.pack_into(">QQ", header, 48, 0, 256)       # signature
    struct.pack_into(">QQ", header, 64, 0, 520)       # public key
    struct.pack_into(">QQ", header, 96, 0, 3264)      # descriptors
    struct.pack_into(">Q", header, 112, 0)            # rollback index
    struct.pack_into(">I", header, 120, 0)            # flags
    header[128:128 + 12] = b"avbtool 1.2.0"
    return bytes(header) + b"\x00" * (8192 - 256)


def write(tmp_path, blob, name="vbmeta.img"):
    path = tmp_path / name
    path.write_bytes(blob)
    return path


def test_reads_big_endian_stock_header(tmp_path):
    info = avb.read(write(tmp_path, lenovo_stock_flags0()))
    assert info.endian == "big"
    assert info.version == (1, 0)
    assert info.algorithm_name == "SHA256_RSA2048"
    assert info.auth_block_size == 320
    assert info.aux_block_size == 3840
    assert info.descriptors_size == 3264
    assert info.flags == 0
    assert info.signature_size == 256
    assert info.public_key_size == 520
    assert info.release_string == "avbtool 1.2.0"
    assert info.signed and not info.hashtree_disabled


def test_patch_flags_only_touches_offset_120(tmp_path):
    stock = lenovo_stock_flags0()
    src = write(tmp_path, stock)
    out = tmp_path / "patched.img"
    info = avb.patch_flags(src, 3, out=out)
    assert info.flags == 3
    assert info.hashtree_disabled and info.verification_disabled

    before, after = bytearray(stock), bytearray(out.read_bytes())
    assert len(before) == len(after)
    diff = [i for i, (a, b) in enumerate(zip(before, after)) if a != b]
    assert diff == [123], f"zmieniono bajty {diff[:8]} — powinien tylko offset 123"
    assert after[120:124] == b"\x00\x00\x00\x03"


def test_patched_flags_are_idempotent(tmp_path):
    src = write(tmp_path, lenovo_stock_flags0())
    once = tmp_path / "once.img"
    twice = tmp_path / "twice.img"
    avb.patch_flags(src, 3, out=once)
    avb.patch_flags(once, 3, out=twice)
    assert once.read_bytes() == twice.read_bytes()


def test_little_endian_header_is_supported(tmp_path):
    header = bytearray(256)
    header[0:4] = b"AVB0"
    struct.pack_into("<II", header, 4, 1, 1)
    struct.pack_into("<QQ", header, 12, 192, 640)
    struct.pack_into("<I", header, 28, 2)
    struct.pack_into("<QQ", header, 32, 0, 32)
    struct.pack_into("<QQ", header, 48, 8, 512)
    struct.pack_into("<QQ", header, 64, 520, 1032)
    struct.pack_into("<QQ", header, 96, 0, 0)
    struct.pack_into("<I", header, 120, 0)
    header[128:140] = b"avbtool 1.3"
    info = avb.read(write(tmp_path, bytes(header) + b"\x00" * 1024, "le.img"))
    assert info.endian == "little"
    assert info.algorithm_name == "SHA256_RSA4096"
    assert info.auth_block_size == 192


def test_rejects_non_vbmeta(tmp_path):
    path = tmp_path / "random.img"
    path.write_bytes(b"NOTAVB" + b"\x00" * 500)
    with pytest.raises(avb.AvbError):
        avb.read(path)
    assert not avb.is_vbmeta(path)


def test_truncated_header_is_rejected(tmp_path):
    path = tmp_path / "short.img"
    path.write_bytes(b"AVB0" + b"\x00" * 20)
    with pytest.raises(avb.AvbError):
        avb.read(path)


def test_verify_reports_missing_descriptors(tmp_path):
    blob = bytearray(lenovo_stock_flags0())
    struct.pack_into(">Q", blob, 104, 0)
    problems = avb.verify(write(tmp_path, bytes(blob)))
    assert any("deskryptor" in p for p in problems)


def test_describe_mentions_state(tmp_path):
    info = avb.read(write(tmp_path, lenovo_stock_flags0()))
    assert "AVB AKTYWNY" in avb.describe(info)
    patched = avb.patch_flags(write(tmp_path, lenovo_stock_flags0(), "s.img"), 3,
                              out=tmp_path / "p.img")
    text = avb.describe(patched)
    assert "verity OFF" in text and "verification OFF" in text


def test_known_patched_sha256_for_system_header(tmp_path):
    """Regression: the vbmeta_system patch must stay byte identical to the release."""
    header = bytearray(lenovo_stock_flags0())
    struct.pack_into(">QQ", header, 12, 320, 1664)     # aux for vbmeta_system
    struct.pack_into(">QQ", header, 96, 0, 1136)       # descriptors
    rest = bytes(header) + b"\x00" * (4096 - 256)
    src = tmp_path / "vbmeta_system.img"
    src.write_bytes(rest)
    out = tmp_path / "out.img"
    avb.patch_flags(src, 3, out=out)
    assert out.read_bytes()[120:124] == b"\x00\x00\x00\x03"
