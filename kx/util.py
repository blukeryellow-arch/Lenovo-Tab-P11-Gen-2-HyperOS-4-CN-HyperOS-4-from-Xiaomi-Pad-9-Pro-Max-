"""Shared helpers for the kx toolkit.

Everything in this module is deliberately dependency-free (Python 3.9+ stdlib)
so the tools also run on a phone inside Termux and on minimal Linux boxes.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

EXIT_OK = 0
EXIT_USER = 1        # bad usage / missing file
EXIT_UNSAFE = 2      # safety gate refused to continue
EXIT_MISSING_TOOL = 3  # external tool (mkfs.erofs, lpmake, ...) not installed

CHUNK = 1 << 20


class ToolError(RuntimeError):
    """A required external helper is missing or failed."""


class UnsafeError(RuntimeError):
    """A safety gate refused to continue."""


_quiet = False


def set_quiet(value: bool) -> None:
    global _quiet
    _quiet = bool(value)


def _emit(msg: str) -> None:
    if _quiet:
        return
    print(msg, file=sys.stderr, flush=True)


def log(msg: str) -> None:
    _emit(msg)


def step(msg: str) -> None:
    _emit(f"\033[1;36m==>\033[0m {msg}")


def ok(msg: str) -> None:
    _emit(f"  \033[1;32mok\033[0m  {msg}")


def warn(msg: str) -> None:
    _emit(f"  \033[1;33m!! \033[0m {msg}")


def error(msg: str) -> None:
    _emit(f"  \033[1;31mxx \033[0m {msg}")


def die(msg: str, code: int = EXIT_USER) -> "None":
    error(msg)
    raise SystemExit(code)


def human(n: int | float) -> str:
    """1234567 -> '1.18 MiB'."""
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024.0 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024.0
    return f"{n:.2f} TiB"


def align_up(value: int, alignment: int) -> int:
    if alignment <= 0:
        raise ValueError("alignment must be positive")
    return (value + alignment - 1) // alignment * alignment


def ensure_dir(path: str | os.PathLike) -> Path:
    """Create a directory, replacing a colliding file or symlink.

    Extracted Android trees are full of self-referential links (`system/etc`
    pointing at `/system/etc`), and `mkdir(exist_ok=True)` blows up with
    FileExistsError on them. This is called on hot paths (microG, theme,
    package), so it must never be the thing that stops a build.
    """
    p = Path(path)
    try:
        p.mkdir(parents=True, exist_ok=True)
        return p
    except (FileExistsError, NotADirectoryError, FileNotFoundError):
        pass
    # somebody in the way: remove it (symlink or file), then retry once
    probe = p
    while not probe.exists() and not probe.is_symlink() and probe != probe.parent:
        probe = probe.parent
    if probe.is_symlink():
        probe.unlink()
    elif probe.is_file():
        probe.unlink()
    p.mkdir(parents=True, exist_ok=True)
    return p


def sha256_file(path: str | os.PathLike, chunk: int = CHUNK) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


# Android tools live in /sbin or /usr/sbin on some images (Termux, minimal
# containers, this sandbox). PATH often lacks those, so look explicitly.
_SBIN_DIRS = ("/sbin", "/usr/sbin", "/usr/local/sbin",
              "/system/bin", "/system/xbin", "/vendor/bin")


def find_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for directory in _SBIN_DIRS:
        candidate = Path(directory) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def require_tool(name: str, hint: str = "") -> str:
    path = shutil.which(name)
    if path:
        return path
    msg = f"brak narzędzia '{name}' w PATH"
    if hint:
        msg += f"\n    instalacja: {hint}"
    raise ToolError(msg)


def run(cmd: list[str], cwd: str | os.PathLike | None = None,
        check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    """Run a command, echoing it so logs are reproducible."""
    log("    $ " + " ".join(str(c) for c in cmd))
    proc = subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        text=True,
    )
    if check and proc.returncode != 0:
        detail = ""
        if capture and proc.stderr:
            detail = f"\n{proc.stderr.strip()}"
        raise ToolError(f"polecenie nie powiodło się ({proc.returncode}): "
                        f"{' '.join(map(str, cmd))}{detail}")
    return proc


def write_json(path: str | os.PathLike, obj) -> None:
    p = Path(path)
    ensure_dir(p.parent)
    p.write_text(json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=False) + "\n",
                 encoding="utf-8")


def read_json(path: str | os.PathLike):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_text(path: str | os.PathLike, text: str) -> None:
    p = Path(path)
    ensure_dir(p.parent)
    mode = None
    if p.exists():
        mode = p.stat().st_mode & 0o777
    p.write_text(text, encoding="utf-8")
    if mode is not None:
        os.chmod(p, mode)


def copy_file(src: str | os.PathLike, dst: str | os.PathLike) -> Path:
    d = Path(dst)
    ensure_dir(d.parent)
    shutil.copy2(src, d)
    return d


def iter_files(root: str | os.PathLike):
    """Deterministic recursive walk (sorted) so builds are reproducible."""
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            yield Path(dirpath) / name


def strip_prefix_line(text: str) -> str:
    return text.strip() if text else ""


def read_json_optional(path: str | os.PathLike) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
