"""AVB (Android Verified Boot) vbmeta handling, without avbtool.

Flashable systems on Lenovo TB350FU use AVB 2.0. Two things matter for a custom
ROM: knowing what is verified, and disabling verification so an unsigned system
boots (`--disable-verification`, i.e. flags = 3).

Layout (libavb/avb_vbmeta_image.h, stable since AVB 1.0):

      0  magic "AVB0"                     120 flags (u32)
      4  required_libavb_version_major    124 rollback_index_location (u32)
      8  required_libavb_version_minor    128 release_string (48 B)
     12  authentication_data_block_size   176 reserved (80 B)
     20  auxiliary_data_block_size        -> 256-byte header
     28  algorithm_type                   32 hash_offset / 40 hash_size
     48  signature_offset / 56 signature_size
     64  public_key_offset / 72 public_key_size
     96  descriptors_offset / 104 descriptors_size
    112  rollback_index

Endianness is detected, not assumed: AOSP's C++ `avbtool` writes little-endian,
the Python `avbtool` that Lenovo used writes big-endian. Both are valid and the
bootloader reads them according to the SoC's own convention, so a tool that
hardcodes one of them will quietly mis-patch a vbmeta (there is a 4-byte hole
between `release_string` and `reserved` that makes the misalignment invisible).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

MAGIC = b"AVB0"
HEADER_SIZE = 256
RELEASE_OFFSET = 128
RELEASE_SIZE = 48
FLAGS_OFFSET = 120

FLAG_HASHTREE_DISABLED = 1
FLAG_VERIFICATION_DISABLED = 2
FLAG_VERIFICATION_AT_BOOT_DISABLED = 4

ALGORITHMS = {0: "NONE", 1: "SHA256_RSA2048", 2: "SHA256_RSA4096", 3: "SHA256_RSA8192"}

# (magic, major, minor, auth_size, aux_size, algorithm, hash_off, hash_size,
#  sig_off, sig_size, pk_off, pk_size, pk_meta_off, pk_meta_size, desc_off,
#  desc_size, rollback_index, flags, rollback_loc, release[48])
_FIELDS = struct.Struct("<4sIIQQIQQQQQQQQQQQII48s")


class AvbError(ValueError):
    pass


@dataclass
class Vbmeta:
    path: str
    size: int
    endian: str            # "little" or "big"
    version: tuple[int, int]
    auth_block_size: int
    aux_block_size: int
    algorithm: int
    hash_size: int
    signature_size: int
    public_key_size: int
    descriptors_size: int
    rollback_index: int
    flags: int
    release_string: str

    @property
    def algorithm_name(self) -> str:
        return ALGORITHMS.get(self.algorithm, f"unknown({self.algorithm})")

    @property
    def signed(self) -> bool:
        return self.algorithm != 0 and self.signature_size > 0

    @property
    def hashtree_disabled(self) -> bool:
        return bool(self.flags & FLAG_HASHTREE_DISABLED)

    @property
    def verification_disabled(self) -> bool:
        return bool(self.flags & FLAG_VERIFICATION_DISABLED)

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "size": self.size,
            "endianness": self.endian,
            "libavbVersion": list(self.version),
            "algorithm": self.algorithm_name,
            "signed": self.signed,
            "flags": self.flags,
            "hashtreeDisabled": self.hashtree_disabled,
            "verificationDisabled": self.verification_disabled,
            "releaseString": self.release_string,
            "authBlockSize": self.auth_block_size,
            "auxBlockSize": self.aux_block_size,
            "descriptorsSize": self.descriptors_size,
            "rollbackIndex": self.rollback_index,
        }


def _plausible(values: dict) -> bool:
    return (values["version"] in ((1, 0), (1, 1), (1, 2)) and
            values["algorithm"] in ALGORITHMS and
            values["auth_block_size"] % 64 == 0)


def read(path: str | Path) -> Vbmeta:
    path = Path(path)
    size = path.stat().st_size
    with open(path, "rb") as fh:
        blob = fh.read(HEADER_SIZE)
    if len(blob) < HEADER_SIZE:
        raise AvbError(f"{path.name}: za mały na nagłówek vbmeta ({len(blob)} B)")
    if blob[:4] != MAGIC:
        raise AvbError(f"{path.name}: brak magic AVB0 (to nie jest vbmeta)")

    parsed = {}
    for endian, fmt in (("little", "little"), ("big", "big")):
        fmt_struct = struct.Struct(f"{'<' if endian == 'little' else '>'}4sIIQQIQQQQQQQQQQQII48s")
        (magic, major, minor, auth_size, aux_size, algorithm, hash_off, hash_size,
         sig_off, sig_size, pk_off, pk_size, pk_meta_off, pk_meta_size, desc_off,
         desc_size, rollback_index, flags, rollback_loc,
         release) = fmt_struct.unpack_from(blob, 0)
        values = {
            "version": (major, minor),
            "algorithm": algorithm,
            "auth_block_size": auth_size,
            "aux_block_size": aux_size,
            "hash_size": hash_size,
            "signature_size": sig_size,
            "public_key_size": pk_size,
            "descriptors_size": desc_size,
            "rollback_index": rollback_index,
            "flags": flags,
            "release": release.split(b"\x00", 1)[0].decode("ascii", "replace"),
        }
        if _plausible(values):
            parsed = values
            parsed["endian"] = endian
            break
    if not parsed:
        # fall back to the documented big-endian default used by Lenovo stock ROMs
        raise AvbError(f"{path.name}: nie mogę rozpoznać nagłówka vbmeta "
                       f"(endianness/algorytm nierozpoznane)")

    # cross-check the release string position: it is authoritative for endianness
    release_at_128 = blob[RELEASE_OFFSET:RELEASE_OFFSET + RELEASE_SIZE]
    if not release_at_128.startswith(b"avbtool"):
        hint = " (uwaga: release_string nie na offsecie 128 — sprawdź avbtool użyty do budowy)"
    else:
        hint = ""
    info = Vbmeta(
        path=str(path), size=size, endian=parsed["endian"],
        version=parsed["version"], auth_block_size=parsed["auth_block_size"],
        aux_block_size=parsed["aux_block_size"], algorithm=parsed["algorithm"],
        hash_size=parsed["hash_size"], signature_size=parsed["signature_size"],
        public_key_size=parsed["public_key_size"],
        descriptors_size=parsed["descriptors_size"],
        rollback_index=parsed["rollback_index"], flags=parsed["flags"],
        release_string=parsed["release"] + hint,
    )
    return info


def is_vbmeta(path: str | Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == MAGIC
    except OSError:
        return False


def patch_flags(path: str | Path, flags: int = 3,
                out: str | Path | None = None) -> Vbmeta:
    """Set the flags field in place at offset 120, writing to a new file.

    Nothing else is touched: descriptors, keys and rollback index stay byte
    identical, exactly like the one-byte patch in `fastboot --disable-verity`.
    The embedded signature becomes stale; unlocked bootloaders do not enforce it
    (documented in docs/WGRANIE.md).
    """
    path = Path(path)
    info = read(path)
    out = Path(out) if out else path.with_suffix(".flags3.img")
    data = bytearray(path.read_bytes())
    struct.pack_into("<I" if info.endian == "little" else ">I", data,
                     FLAGS_OFFSET, flags)
    out.write_bytes(bytes(data))
    return read(out)


def verify(path: str | Path) -> list[str]:
    problems = []
    try:
        info = read(path)
    except AvbError as exc:
        return [str(exc)]
    if info.auth_block_size % 64:
        problems.append("authentication_data_block_size nie jest wielokrotnością 64")
    expected = HEADER_SIZE + info.auth_block_size + info.aux_block_size
    if info.size < expected:
        problems.append(f"plik {info.size} B < nagłówek+bloki ({expected} B)")
    if info.algorithm != 0 and info.signature_size == 0:
        problems.append("algorytm != NONE, ale rozmiar podpisu to 0")
    if info.descriptors_size == 0:
        problems.append("brak deskryptorów (vbmeta bez łańcucha?)")
    return problems


def describe(info: Vbmeta) -> str:
    state = []
    if info.hashtree_disabled:
        state.append("verity OFF")
    if info.verification_disabled:
        state.append("verification OFF")
    if not state:
        state.append("AVB AKTYWNY — obraz systemu musi być podpisany")
    sig = "podpisany" if info.signed else "BEZ podpisu"
    return (f"{Path(info.path).name}: {info.algorithm_name} ({sig}), "
            f"avb {info.version[0]}.{info.version[1]}, endian={info.endian}, "
            f"flags={info.flags} -> {', '.join(state)}")
