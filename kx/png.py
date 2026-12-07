"""Tiny PNG writer — only what the boot-animation generator needs.

No Pillow in the build box (and none wanted: Termux builds should work too), so
RGBA frames are encoded by hand: one IDAT with filter type 0 per row.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _chunk(kind: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


def encode(width: int, height: int, rows: list[bytes], alpha: bool = True) -> bytes:
    """rows: height entries of width*channels bytes (RGBA or RGB)."""
    channels = 4 if alpha else 3
    color_type = 6 if alpha else 2
    if len(rows) != height:
        raise ValueError(f"oczekiwano {height} wierszy, jest {len(rows)}")
    expected = width * channels
    raw = bytearray()
    for row in rows:
        if len(row) != expected:
            raise ValueError("zły rozmiar wiersza")
        raw.append(0)           # filter type 0 (None)
        raw += row
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (PNG_MAGIC
            + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + _chunk(b"IEND", b""))


def write(path: str | Path, width: int, height: int, rows: list[bytes],
          alpha: bool = True) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(width, height, rows, alpha))
    return path


def solid(width: int, height: int, rgba: tuple[int, int, int, int]) -> list[bytes]:
    row = bytes(rgba) * width
    return [row for _ in range(height)]
