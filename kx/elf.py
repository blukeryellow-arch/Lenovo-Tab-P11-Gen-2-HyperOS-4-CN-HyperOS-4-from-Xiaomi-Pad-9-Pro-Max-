"""Minimal ARM64 ELF reader: needed by the dependency pruner.

We deliberately do *not* attempt a full link (that is what bionic/linker64 does
at runtime). We only need the dynamic section: NEEDED entries, DT_SONAME and
symbol tables, which is enough to build an accurate dependency graph of the
frameworks in a ROM.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

EM_AARCH64 = 183
EM_ARM = 40
EM_X86_64 = 62

SHT_DYNAMIC = 6
SHT_DYNSYM = 11
SHT_SYMTAB = 2
SHT_NOBITS = 8

DT_NULL = 0
DT_NEEDED = 1
DT_STRTAB = 5
DT_STRSZ = 10
DT_SONAME = 14
DT_RPATH = 15
DT_RUNPATH = 29
DT_FLAGS_1 = 0x6FFFFFFB

PT_LOAD = 1
PT_DYNAMIC = 2

_ELF_MAGIC = b"\x7fELF"


class ElfError(ValueError):
    pass


@dataclass
class ElfInfo:
    path: str
    class_bits: int
    machine: int
    elf_type: int
    needed: list[str] = field(default_factory=list)
    soname: str | None = None
    runpath: list[str] = field(default_factory=list)
    exported: set[str] = field(default_factory=set)
    undefined: set[str] = field(default_factory=set)
    imports_complete: bool = False
    dynsym_available: bool = False

    @property
    def is_arm64(self) -> bool:
        return self.machine == EM_AARCH64 and self.class_bits == 64


def is_elf(path: str | Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == _ELF_MAGIC
    except OSError:
        return False


def parse(path: str | Path, read_symbols: bool = True) -> ElfInfo:
    path = Path(path)
    data = path.read_bytes()
    if data[:4] != _ELF_MAGIC:
        raise ElfError(f"{path}: to nie jest plik ELF")
    class_bits = 32 if data[4] == 1 else 64
    endian = "<" if data[5] == 1 else ">"
    if class_bits != 64:
        raise ElfError(f"{path}: obsługiwane są tylko 64-bitowe pliki ELF")

    (e_type, e_machine, _ver, _entry, e_phoff, e_shoff, _flags, _ehsize,
     e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx) = struct.unpack_from(
        endian + "HHIQQQIHHHHHH", data, 16)

    info = ElfInfo(path=str(path), class_bits=class_bits, machine=e_machine,
                   elf_type=e_type)

    # --- section headers (symbol tables) ---
    sections = []
    if e_shoff and e_shnum:
        for i in range(e_shnum):
            off = e_shoff + i * e_shentsize
            (sh_name, sh_type, _sh_flags, _sh_addr, sh_offset, sh_size, sh_link,
             _sh_info, _sh_addralign, sh_entsize) = struct.unpack_from(
                endian + "IIQQQQIIQQ", data, off)
            sections.append({"name_off": sh_name, "type": sh_type, "offset": sh_offset,
                             "size": sh_size, "link": sh_link, "entsize": sh_entsize})

    dynsym = None
    for sec in sections:
            pass
    strtab = b""

    # find .dynstr via dynsym's sh_link below; do a first pass over dynamic

    # --- program headers: DT_NEEDED can be read without sections ---
    dynamic: list[tuple[int, int]] = []
    if e_phoff and e_phnum:
        for i in range(e_phnum):
            off = e_phoff + i * e_phentsize
            (p_type, _p_flags, p_offset, _p_vaddr, _p_paddr, p_filesz, _p_memsz,
             _p_align) = struct.unpack_from(endian + "IIQQQQQQ", data, off)
            if p_type == PT_DYNAMIC:
                dynamic = _read_dynamic(data, endian, p_offset, p_filesz)

    if not dynamic:
        # fall back to SHT_DYNAMIC section
        for sec in sections:
            if sec["type"] == SHT_DYNAMIC:
                dynamic = _read_dynamic(data, endian, sec["offset"], sec["size"])
                break

    if dynamic:
        strtab_off = None
        strtab_size = 0
        for tag, val in dynamic:
            if tag == DT_STRTAB:
                strtab_off = _vaddr_to_offset(data, endian, e_phoff, e_phnum, e_phentsize,
                                              val)
            elif tag == DT_STRSZ:
                strtab_size = val
        if strtab_off is not None:
            strtab = data[strtab_off:strtab_off + strtab_size]
        for tag, val in dynamic:
            if tag == DT_NEEDED:
                info.needed.append(_cstr(strtab, val))
            elif tag == DT_SONAME:
                info.soname = _cstr(strtab, val)
            elif tag in (DT_RPATH, DT_RUNPATH):
                for entry in _cstr(strtab, val).split(":"):
                    if entry:
                        info.runpath.append(entry)

    if read_symbols:
        _read_symbols(data, endian, sections, info, strtab)
    return info


def _read_dynamic(data: bytes, endian: str, offset: int, size: int) -> list[tuple[int, int]]:
    out = []
    step = 16
    pos = offset
    end = min(offset + size, len(data))
    while pos + step <= end:
        tag, val = struct.unpack_from(endian + "qQ", data, pos)
        if tag == DT_NULL:
            break
        out.append((tag, val))
        pos += step
    return out


def _vaddr_to_offset(data: bytes, endian: str, phoff: int, phnum: int,
                     phentsize: int, vaddr: int) -> int | None:
    for i in range(phnum):
        off = phoff + i * phentsize
        (p_type, _f, p_offset, p_vaddr, _pa, p_filesz, _m, _a) = struct.unpack_from(
            endian + "IIQQQQQQ", data, off)
        if p_type != PT_LOAD:
            continue
        if p_vaddr <= vaddr < p_vaddr + p_filesz:
            return p_offset + (vaddr - p_vaddr)
    return None


def _cstr(blob: bytes, offset: int) -> str:
    if offset >= len(blob):
        return ""
    end = blob.find(b"\x00", offset)
    if end < 0:
        end = len(blob)
    return blob[offset:end].decode("utf-8", "replace")


def _read_symbols(data: bytes, endian: str, sections: list[dict], info: ElfInfo,
                  fallback_strtab: bytes) -> None:
    dynsym = next((s for s in sections if s["type"] == SHT_DYNSYM), None)
    if not dynsym:
        return
    info.dynsym_available = True
    strtab = fallback_strtab
    if dynsym["link"] < len(sections):
        link = sections[dynsym["link"]]
        strtab = data[link["offset"]:link["offset"] + link["size"]]
    entsize = dynsym["entsize"] or 24
    count = dynsym["size"] // entsize
    base = dynsym["offset"]
    for i in range(count):
        pos = base + i * entsize
        if pos + 24 > len(data):
            break
        st_name, st_info, st_other, st_shndx, st_value, st_size = struct.unpack_from(
            endian + "IBBHQQ", data, pos)
        if st_name == 0:
            continue
        name = _cstr(strtab, st_name)
        if not name:
            continue
        bind = st_info >> 4
        if st_shndx == 0:  # SHN_UNDEF -> import
            info.undefined.add(name)
        elif bind in (1, 2):  # GLOBAL / WEAK
            info.exported.add(name)
    info.imports_complete = True


def has_dt_needed(path: str | Path) -> bool:
    return bool(parse(path, read_symbols=False).needed)


def soname_of(path: str | Path) -> str | None:
    info = parse(path, read_symbols=False)
    return info.soname or Path(path).name


def check_arm64(path: str | Path) -> tuple[bool, str]:
    """Quick guard: reject 32-bit / non-ARM ELF binaries in an arm64-only tree."""
    info = parse(path, read_symbols=False)
    if info.machine == EM_AARCH64:
        return True, "arm64"
    if info.machine == EM_ARM:
        return False, "arm (32-bit)"
    if info.machine == EM_X86_64:
        return False, "x86_64"
    return False, f"machine={info.machine}"
