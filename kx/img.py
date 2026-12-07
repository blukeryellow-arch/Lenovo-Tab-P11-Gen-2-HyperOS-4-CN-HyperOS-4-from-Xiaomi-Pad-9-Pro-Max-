"""Android sparse image support, pure Python.

Google ships some GSI images as sparse files; fastboot accepts raw images for
`system`. Converting both ways in-process avoids depending on `simg2img`.
"""

from __future__ import annotations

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
