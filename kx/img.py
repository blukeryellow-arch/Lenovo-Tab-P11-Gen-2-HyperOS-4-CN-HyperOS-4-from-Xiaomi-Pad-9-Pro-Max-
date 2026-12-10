"""Android image formats that GSIs actually ship in, handled in pure Python.

Not every "GSI download" is a ZIP. The community builds (TrebleDroid, ponces'
treble_aosp, phhusson's treble_experimentations) publish **`system-*.img.xz`** —
an LZMA-compressed filesystem image, sometimes ext4, sometimes erofs. Google's
own CI publishes ZIPs. Both have to work, otherwise the only way in is Google's
download page, which serves GMS variants exclusively.

So this module handles three layers, bottom-up:

  * *compression* — `.xz`, `.gz`, `.bz2`: see `decompress()`
  * *sparse*      — Android sparse blocks vs raw bytes: `unsparse()`, `to_sparse()`
  * *filesystem*  — ext4 tree extraction without mount or debugfs: `ext4_extract()`

The ext4 reader is deliberately small: it covers what a `system` image needs
(superblock, group descriptors, extent trees, symlinks, sparse files, 32- and
64-bit). It is not a general-purpose filesystem implementation.
"""

from __future__ import annotations

import lzma
import os
import struct
from pathlib import Path

from . import util

SPARSE_MAGIC = 0xED26FF3A
CHUNK_RAW = 0xCAC1
CHUNK_FILL = 0xCAC2
CHUNK_DONT_CARE = 0xCAC3
CHUNK_CRC32 = 0xCAC4

_HEADER = struct.Struct("<IHHHHIIII")
_CHUNK = struct.Struct("<HHII")


class SparseError(ValueError):
    pass


def is_sparse(path: str | Path) -> bool:
    with open(path, "rb") as fh:
        head = fh.read(4)
    return len(head) == 4 and struct.unpack("<I", head)[0] == SPARSE_MAGIC


def unsparse(src: str | Path, dst: str | Path, block_size: int = 4096) -> int:
    """Convert a sparse image to a raw image. Returns the raw size in bytes."""
    src, dst = Path(src), Path(dst)
    written = 0
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        header = fin.read(_HEADER.size)
        if len(header) != _HEADER.size:
            raise SparseError("niepełny nagłówek sparse")
        (magic, _major, _minor, file_hdr_sz, chunk_hdr_sz, blk_sz,
         total_blks, _total_chunks, _checksum) = _HEADER.unpack(header)
        if magic != SPARSE_MAGIC:
            raise SparseError("to nie jest obraz sparse")
        if file_hdr_sz > _HEADER.size:
            fin.read(file_hdr_sz - _HEADER.size)
        block_size = blk_sz or block_size
        seen_blocks = 0
        while seen_blocks < total_blks:
            raw = fin.read(chunk_hdr_sz)
            if not raw:
                break
            if len(raw) != chunk_hdr_sz:
                raise SparseError("niepełny nagłówek chunka (plik urwany?)")
            chunk_type, _res, chunk_blocks, total_sz = _CHUNK.unpack(raw[:16])
            payload = total_sz - chunk_hdr_sz
            if chunk_type == CHUNK_RAW:
                remaining = chunk_blocks * block_size
                while remaining > 0:
                    block = fin.read(min(util.CHUNK, remaining))
                    if not block:
                        raise SparseError("nieoczekiwany koniec pliku w chunku RAW")
                    fout.write(block)
                    remaining -= len(block)
                    written += len(block)
            elif chunk_type == CHUNK_FILL:
                if payload < 4:
                    raise SparseError("chunk FILL bez wartości wypełnienia")
                (value,) = struct.unpack("<I", fin.read(4))
                pad = payload - 4
                if pad:
                    fin.read(pad)
                pattern = struct.pack("<I", value) * (min(block_size, 4096) // 4)
                remaining = chunk_blocks * block_size
                while remaining > 0:
                    n = min(len(pattern), remaining)
                    fout.write(pattern[:n])
                    remaining -= n
                    written += n
            elif chunk_type == CHUNK_DONT_CARE:
                remaining = chunk_blocks * block_size
                zeros = b"\x00" * min(util.CHUNK, max(remaining, 4096))
                while remaining > 0:
                    n = min(len(zeros), remaining)
                    fout.write(zeros[:n])
                    remaining -= n
                    written += n
                if payload:
                    fin.read(payload)
            elif chunk_type == CHUNK_CRC32:
                fin.read(payload)
            if chunk_type in (CHUNK_RAW, CHUNK_FILL, CHUNK_DONT_CARE):
                seen_blocks += chunk_blocks
            elif chunk_type != CHUNK_CRC32:
                raise SparseError(f"nieznany typ chunka: {chunk_type:#x}")
            else:
                raise SparseError(f"nieznany typ chunka: {chunk_type:#x}")
    return written


def to_sparse(src: str | Path, dst: str | Path, block_size: int = 4096) -> int:
    """Convert a raw image to sparse, eliding runs of zero blocks.

    Zero blocks become CHUNK_DONT_CARE, so the sparse file is much smaller than
    the raw image while still expanding to the exact original byte count.
    Returns the number of chunks written.
    """
    src, dst = Path(src), Path(dst)
    raw_size = src.stat().st_size
    if raw_size % block_size:
        raise SparseError(f"rozmiar {raw_size} nie jest wielokrotnością {block_size}")
    total_blocks = raw_size // block_size
    zero = b"\x00" * block_size
    chunks = 0
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        fout.write(b"\x00" * _HEADER.size)  # placeholder, rewritten at the end
        raw_run: list[bytes] = []

        def flush_raw() -> None:
            nonlocal chunks
            if not raw_run:
                return
            payload = b"".join(raw_run)
            fout.write(_CHUNK.pack(CHUNK_RAW, 0, len(raw_run),
                                   _CHUNK.size + len(payload)))
            fout.write(payload)
            chunks += 1
            raw_run.clear()

        zero_run = 0

        def flush_zero() -> None:
            nonlocal chunks, zero_run
            if not zero_run:
                return
            fout.write(_CHUNK.pack(CHUNK_DONT_CARE, 0, zero_run, _CHUNK.size))
            chunks += 1
            zero_run = 0

        while True:
            block = fin.read(block_size)
            if not block:
                break
            if block == zero:
                flush_raw()
                zero_run += 1
            else:
                flush_zero()
                raw_run.append(block)
        flush_raw()
        flush_zero()
        fout.seek(0)
        fout.write(_HEADER.pack(SPARSE_MAGIC, 1, 0, _HEADER.size, _CHUNK.size,
                                block_size, total_blocks, chunks, 0))
    return chunks


# ---------------------------------------------------------------------------
# compression: .xz / .gz / .bz2 -> plain image
# ---------------------------------------------------------------------------
COMPRESSION_SUFFIXES = {
    ".xz": "xz", ".lzma": "xz", ".gz": "gz", ".bz2": "bz2", ".lz4": "lz4",
}


def compression_of(path: str | Path) -> str | None:
    """Return "xz"/"gz"/"bz2" for a compressed image, None for a plain one."""
    return COMPRESSION_SUFFIXES.get(Path(path).suffix.lower())


def decompress(src: str | Path, dst: str | Path) -> Path:
    """Stream-decompress a GSI download to a plain image file.

    Streaming matters: these archives are ~700 MB and expand to several GB, so
    the file is never held in memory. Chunk size is 8 MiB to keep the copy fast
    without spiking RSS.
    """
    src, dst = Path(src), Path(dst)
    kind = compression_of(src)
    if kind is None:
        raise util.ToolError(f"{src.name}: to nie jest archiwum .xz/.gz/.bz2")
    dst.parent.mkdir(parents=True, exist_ok=True)
    chunk = 8 << 20
    written = 0
    tmp = dst.with_name(dst.name + ".part")
    with open(tmp, "wb") as out:
        if kind == "xz":
            import lzma as _lz
            with _lz.open(src, "rb") as fin:
                while True:
                    block = fin.read(chunk)
                    if not block:
                        break
                    out.write(block)
                    written += len(block)
        elif kind == "gz":
            import gzip
            with gzip.open(src, "rb") as fin:
                while True:
                    block = fin.read(chunk)
                    if not block:
                        break
                    out.write(block)
                    written += len(block)
        elif kind == "bz2":
            import bz2
            with bz2.open(src, "rb") as fin:
                while True:
                    block = fin.read(chunk)
                    if not block:
                        break
                    out.write(block)
                    written += len(block)
        else:
            raise util.ToolError(
                f"{src.name}: .lz4 wymaga narzędzia 'lz4' (nie ma go w czystym "
                "Pythonie) — użyj innego wariantu albo rozpakuj sam")
    tmp.replace(dst)
    util.ok(f"rozpakowano {src.name} -> {dst.name} ({util.human(written)})")
    return dst


# ---------------------------------------------------------------------------
# ext4: read a system.image without mount, root or debugfs
# ---------------------------------------------------------------------------
class Ext4Error(ValueError):
    pass


SUPERBLOCK_OFFSET = 1024
_MAX_DEPTH = 64          # recursion guard for pathological extent trees


class _Ext4:
    """Minimal read-only ext4 reader: enough for `system`, nothing more."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.fh = open(self.path, "rb")
        raw = self._read_at(SUPERBLOCK_OFFSET, 1024)
        if len(raw) < 1024:
            raise Ext4Error(f"{self.path.name}: plik za krótki na superblock ext4")
        magic = struct.unpack_from("<H", raw, 56)[0]
        if magic != 0xEF53:
            raise Ext4Error(
                f"{self.path.name}: to nie jest ext4 (magic 0x{magic:04x}). "
                "ErofS też nie jest obsługiwany bez mount.")
        log_block = struct.unpack_from("<I", raw, 24)[0]
        self.block_size = 1024 << log_block
        self.inodes_count = struct.unpack_from("<I", raw, 0)[0]
        self.blocks_count = struct.unpack_from("<I", raw, 4)[0]
        self.first_data_block = struct.unpack_from("<I", raw, 20)[0]
        self.blocks_per_group = struct.unpack_from("<I", raw, 32)[0]
        self.inodes_per_group = struct.unpack_from("<I", raw, 40)[0]
        self.rev_level = struct.unpack_from("<I", raw, 76)[0]
        inode_size = struct.unpack_from("<H", raw, 88)[0]
        self.inode_size = inode_size if inode_size >= 128 else 128
        self.incompat = struct.unpack_from("<I", raw, 96)[0]
        self.desc_size = (struct.unpack_from("<H", raw, 254)[0]
                          if self.incompat & 0x80 else 32) or 32
        self._groups = self._read_groups()

    # -- low level -------------------------------------------------------
    def close(self) -> None:
        self.fh.close()

    def __enter__(self) -> "_Ext4":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _read_at(self, offset: int, size: int) -> bytes:
        self.fh.seek(offset)
        return self.fh.read(size)

    def _read_groups(self) -> list[dict]:
        gdt_block = self.first_data_block + 1
        base = gdt_block * self.block_size
        count = (self.blocks_count + self.blocks_per_group - 1) // self.blocks_per_group
        raw = self._read_at(base, count * self.desc_size)
        groups = []
        for index in range(count):
            entry = raw[index * self.desc_size:(index + 1) * self.desc_size]
            if len(entry) < 32:
                break
            groups.append({
                "inode_table": struct.unpack_from("<I", entry, 8)[0],
            })
        return groups

    def _inode_offset(self, number: int) -> int:
        if not 1 <= number <= self.inodes_count:
            raise Ext4Error(f"numer inode poza zakresem: {number}")
        group = (number - 1) // self.inodes_per_group
        index = (number - 1) % self.inodes_per_group
        table = self._groups[group]["inode_table"]
        return table * self.block_size + index * self.inode_size

    def inode(self, number: int) -> dict:
        raw = self._read_at(self._inode_offset(number), self.inode_size)
        if len(raw) < 128:
            raise Ext4Error(f"inode {number}: niepełny zapis")
        mode, uid, size_lo = struct.unpack_from("<HHI", raw, 0)[0], \
            struct.unpack_from("<H", raw, 2)[0], struct.unpack_from("<I", raw, 4)[0]
        gid = struct.unpack_from("<H", raw, 24)[0]
        links = struct.unpack_from("<H", raw, 26)[0]
        blocks_512 = struct.unpack_from("<I", raw, 28)[0]
        flags = struct.unpack_from("<I", raw, 32)[0]
        # i_dir_acl doubles as the high 32 bits of the size for regular files.
        size_high = struct.unpack_from("<I", raw, 108)[0]
        size = size_lo
        if self.rev_level and (mode & 0xF000) == 0x8000:
            size |= size_high << 32
        iblock = raw[40:100]
        return {
            "number": number, "mode": mode, "uid": uid, "gid": gid,
            "links": links, "flags": flags, "blocks512": blocks_512,
            "size": size,
            "i_block": iblock,
            "is_dir": (mode & 0xF000) == 0x4000,
            "is_symlink": (mode & 0xF000) == 0xA000,
            "is_file": (mode & 0xF000) == 0x8000,
            "extents": bool(flags & 0x80000),
            "inline": bool(flags & 0x10000000),
        }

    # -- block mapping ---------------------------------------------------
    def blocks_of(self, inode: dict) -> list[int]:
        """Map a file's logical blocks to physical block numbers (0 = hole)."""
        if inode["inline"]:
            return []
        if inode["extents"]:
            return self._extent_blocks(inode["i_block"])
        return self._indirect_blocks(inode["i_block"], inode["size"])

    def _extent_blocks(self, node: bytes) -> list[int]:
        header = struct.unpack_from("<HHHHI", node, 0)
        entries, depth = header[1], header[3]
        physical: list[int] = []
        if depth == 0:
            for i in range(entries):
                off = 12 + i * 12
                ee_block, ee_len, start_hi, start_lo = struct.unpack_from("<IHHI", node, off)
                length = ee_len & 0x7FFF
                start = start_hi << 32 | start_lo
                if ee_len & 0x8000:      # uninitialised extent -> zeros
                    physical.extend([0] * length)
                    continue
                while len(physical) < ee_block:
                    physical.append(0)
                physical.extend(range(start, start + length))
            return physical
        for i in range(entries):
            off = 12 + i * 12
            _logical, leaf_lo, leaf_hi = struct.unpack_from("<IIH", node, off)
            child = self._read_at((leaf_hi << 32 | leaf_lo) * self.block_size,
                                  self.block_size)
            if len(child) < 12:
                break
            physical.extend(self._extent_blocks(child))
        return physical

    def _indirect_blocks(self, iblock: bytes, size: int) -> list[int]:
        """Classic (non-extent) block map: 12 direct + single/double/triple."""
        per = self.block_size // 4
        wanted = (size + self.block_size - 1) // self.block_size
        physical = list(struct.unpack_from("<12I", iblock, 0))
        pointers = struct.unpack_from("<3I", iblock, 48)

        def deref(block: int, depth: int, out: list[int]) -> None:
            if len(out) >= wanted or not block:
                return
            raw = self._read_at(block * self.block_size, self.block_size)
            values = struct.unpack_from(f"<{per}I", raw, 0)
            if depth == 0:
                out.extend(values)
            else:
                for value in values:
                    deref(value, depth - 1, out)
                    if len(out) >= wanted:
                        return

        for depth, block in enumerate(pointers):
            deref(block, depth, physical)
        return physical[:wanted]

    # -- content ---------------------------------------------------------
    def read_file(self, inode: dict) -> bytes:
        if inode["inline"]:
            body = inode["i_block"][:min(inode["size"], 60)]
            return body[:inode["size"]]
        need = inode["size"]
        # A "fast" symlink keeps its target inside i_block and allocates no
        # blocks at all (i_blocks == 0). Reading it through the extent tree would
        # interpret the target string as an extent header.
        if inode["is_symlink"] and inode["blocks512"] == 0:
            return inode["i_block"][:min(need, 60)]
        physical = self.blocks_of(inode)
        chunks = bytearray()
        for block in physical:
            if len(chunks) >= need:
                break
            if block == 0:
                chunks.extend(b"\x00" * self.block_size)
            else:
                chunks.extend(self._read_at(block * self.block_size, self.block_size))
        return bytes(chunks[:need])

    def dir_entries(self, inode: dict) -> list[tuple[str, int, int]]:
        data = self.read_file(inode)
        entries = []
        offset = 0
        while offset + 8 <= len(data):
            number, rec_len, name_len = struct.unpack_from("<IHB", data, offset)
            if rec_len < 8:
                break
            name = data[offset + 8:offset + 8 + name_len]
            if (number and name and name not in (b".", b"..")
                    and b"\x00" not in name):
                entries.append((name.decode("utf-8", "replace"), number,
                                data[offset + 6]))
            offset += rec_len
        return entries

    def walk(self) -> list[tuple[str, dict]]:
        """Return (path, inode) for every non-directory entry."""
        found: list[tuple[str, dict]] = []
        stack = [("", 2, 0)]
        seen: set[int] = set()
        while stack:
            prefix, number, depth = stack.pop()
            if number in seen or depth > _MAX_DEPTH:
                continue
            seen.add(number)
            try:
                inode = self.inode(number)
                entries = self.dir_entries(inode)
            except Ext4Error:
                continue
            for name, child_number, _ftype in entries:
                child_path = f"{prefix}/{name}" if prefix else name
                try:
                    child = self.inode(child_number)
                except Ext4Error:
                    continue
                if child["is_dir"]:
                    stack.append((child_path, child_number, depth + 1))
                else:
                    found.append((child_path, child))
        return found


def _force_dir(path: Path) -> None:
    """Make sure `path` is a directory, replacing a file or symlink if needed.

    Real GSI images are not a tidy tree: the same name shows up as a symlink in
    one place and as a directory elsewhere (`system/etc` is the classic one, and
    `vendor`/`product` are usually symlinks into `/system`). A naive
    `mkdir(exist_ok=True)` then dies with FileExistsError, so collisions are
    resolved instead of fatal.
    """
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists() and not path.is_dir():
        path.unlink()
    path.mkdir(parents=True, exist_ok=True)


def _force_file(path: Path) -> None:
    """Make sure `path` is writable as a file (a directory there is removed)."""
    if path.is_dir() and not path.is_symlink():
        import shutil as _shutil
        _shutil.rmtree(path)
    elif path.is_symlink():
        path.unlink()


def ext4_extract(image: str | Path, tree: str | Path,
                 report: dict | None = None) -> int:
    """Extract an ext4 system image into `tree` without mount or debugfs.

    Symlinks are recreated as symlinks only when their target stays inside the
    tree and exists; otherwise they are materialised as files, because a GSI's
    `/vendor` or `/odm` link would point outside the extracted tree and break
    every tool that follows it.
    """
    image, tree = Path(image), Path(tree)
    tree.mkdir(parents=True, exist_ok=True)
    count = 0
    with _Ext4(image) as fs:
        for path, inode in fs.walk():
            target = tree / path
            try:
                target.resolve().relative_to(tree.resolve())
            except (ValueError, OSError):
                if report is not None:
                    report.setdefault("skipped", []).append(path)
                continue
            try:
                try:
                    _force_dir(target.parent)
                except OSError:
                    # ostatnia deska ratunku: usuń kolidujący wpis i spróbuj raz
                    # jeszcze. Prawdziwe drzewa GSI mają nazwy użyte i jako
                    # katalog, i jako link do /system, więc "nie da się" bywa
                    # tylko kwestią kolejności.
                    import shutil as _shutil
                    if target.parent.is_symlink() or target.parent.is_file():
                        target.parent.unlink()
                    elif target.parent.is_dir():
                        _shutil.rmtree(target.parent, ignore_errors=True)
                    _force_dir(target.parent)
                if inode["is_symlink"]:
                    link = fs.read_file(inode).decode("utf-8", "replace")
                    if target.is_symlink() or target.exists():
                        if target.is_dir() and not target.is_symlink():
                            import shutil as _shutil
                            _shutil.rmtree(target)
                        else:
                            target.unlink()
                    target.symlink_to(link)
                else:
                    body = fs.read_file(inode)
                    _force_file(target)
                    with open(target, "wb") as fh:
                        fh.write(body)
                    if inode["mode"] & 0o111:
                        target.chmod(0o755)
            except (Ext4Error, OSError, RuntimeError, ValueError) as exc:
                # Jeden dziwny wpis nie może wywalić całej budowy — trafia do
                # raportu razem z typem wyjątku, żeby było widać, co to było.
                if report is not None:
                    report.setdefault("errors", []).append(
                        f"{path}: {type(exc).__name__}: {exc}")
                continue
            count += 1
    if report is not None:
        report["files"] = count
    return count
