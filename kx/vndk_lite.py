"""Dependency pruning for a ROM tree ("VNDK lite").

Why this exists: pulling system/product from another device drags along every
framework library, including ones that bind to hardware this tablet does not
have (Goodix fingerprint HALs, Mali GPU blobs, Qualcomm sensors...). Keeping
them is usually harmless; the real problem is the opposite — the linker build
of another device *expects* libraries that Lenovo's vendor partition does not
ship, and the tablet hangs at the boot animation.

This tool builds the closure of what is actually needed, and reports:

  * biblioteki bez których nie zabootuje  (NEEDED, których nie ma nigdzie)
  * biblioteki osierocone                (nieosiągalne z żadnego binarium)
  * duplikaty SONAME                    (dwie wersje tej samej biblioteki)

It can also delete the orphans (`prune=True`), which typically frees tens of
megabytes and shortens linker64 start-up.
"""

from __future__ import annotations

import fnmatch
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import elf, util

# Libraries that are always kept: the dynamic linker itself, the C library and
# the first-tier dependencies of every Android process.
ALWAYS_KEEP = {
    "libc.so", "libm.so", "libdl.so", "liblog.so", "libutils.so", "libcutils.so",
    "libbase.so", "libprocessgroup.so", "libc++.so", "libstdc++.so", "libhardware.so",
    "libbinder.so", "libbinder_ndk.so", "libhwbinder.so", "libnativeloader.so",
    "libnativehelper.so", "libandroid_runtime.so", "libart.so", "libartbase.so",
    "libdexfile.so", "libprofiler.so", "libziparchive.so", "libz.so", "libunwindstack.so",
    "libbacktrace.so", "libion.so", "libdmabufheap.so", "libcgrouprc.so",
    "libnetd_client.so", "libjnigraphics.so", "libui.so", "libgui.so", "libEGL.so",
    "libGLESv2.so", "libGLESv3.so", "libvulkan.so", "libsync.so", "libnativewindow.so",
    "libcrypto.so", "libssl.so", "libsqlite.so", "libhwui.so", "libft2.so",
    "libmeminfo.so", "libsysutils.so", "libhidlbase.so", "libhidltransport.so",
    "libvndksupport.so", "libvendorsupport.so", "libselinux.so", "libpackagelistparser.so",
}

# Directory names that are scanned for executables (entry points).
BIN_DIRS = ("bin", "xbin")

# Where libraries are searched, relative to a partition root.
LIB_SUBDIRS = ("lib64", "lib", "lib64/hw", "lib/hw", "lib64/egl", "lib/egl",
               "lib64/soundfx", "lib/soundfx", "lib64/hw", "etc/...")

# Directories whose content is never considered an orphan (HALs are dlopen'ed
# by hwservicemanager using their manifest names, so static analysis cannot see
# the edge; removing them breaks cameras/sensors/radio).
PROTECTED_DIRS = ("lib64/hw", "lib/hw", "lib64/egl", "lib/egl", "lib64/soundfx",
                  "lib/soundfx", "lib64/apex", "lib/apex", "lib64/hw/", "etc/init")


@dataclass
class LibEntry:
    name: str
    path: Path          # real path inside the tree
    rel: str            # path relative to its partition root
    partition: str      # system / product / system_ext / vendor / odm
    size: int
    info: elf.ElfInfo | None = None
    soname: str = ""


@dataclass
class Report:
    keep: dict[str, str] = field(default_factory=dict)        # key -> reason
    orphans: list[LibEntry] = field(default_factory=list)
    missing: dict[str, list[str]] = field(default_factory=dict)
    duplicates: dict[str, list[str]] = field(default_factory=dict)
    broken_binaries: list[str] = field(default_factory=list)
    entry_points: int = 0
    libs_scanned: int = 0
    freed_bytes: int = 0
    removed: list[str] = field(default_factory=list)
    dlopen_hints: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "entry_points": self.entry_points,
            "libs_scanned": self.libs_scanned,
            "kept": len(self.keep),
            "orphans": [{"name": o.name, "partition": o.partition,
                         "rel": o.rel, "size": o.size} for o in self.orphans],
            "missing": {k: sorted(set(v)) for k, v in self.missing.items()},
            "duplicates": self.duplicates,
            "broken_binaries": self.broken_binaries,
            "dlopen_hints": self.dlopen_hints,
            "freed_bytes": self.freed_bytes,
            "removed": self.removed,
        }


def _partition_roots(tree: dict[str, Path]) -> dict[str, Path]:
    return {name: Path(root) for name, root in tree.items() if Path(root).is_dir()}


def index_libraries(roots: dict[str, Path], protected=True) -> dict[str, LibEntry]:
    """Map soname (and file name) -> LibEntry for every .so in the tree."""
    entries: dict[str, LibEntry] = {}
    by_soname: dict[str, list[LibEntry]] = defaultdict(list)
    for part, root in roots.items():
        for sub in ("lib64", "lib"):
            base = root / sub
            if not base.is_dir():
                continue
            for path in base.rglob("*.so*"):
                if not path.is_file():
                    continue
                rel = str(path.relative_to(root))
                entry = LibEntry(name=path.name, path=path, rel=rel, partition=part,
                                size=path.stat().st_size)
                key = path.name
                entries.setdefault(key, entry)
                # a soname that differs from the file name (libfoo.so.1) must also
                # be findable, because DT_NEEDED records the soname
                try:
                    info = elf.parse(path, read_symbols=False)
                    entry.info = info
                    entry.soname = info.soname or path.name
                except (elf.ElfError, OSError):
                    entry.soname = path.name
                by_soname[entry.soname].append(entry)
                entries.setdefault(entry.soname, entry)
    return entries


def scan(tree: dict[str, Path], always_keep: set[str] | None = None,
         prune: bool = False, protect_hw: bool = True) -> Report:
    roots = _partition_roots(tree)
    report = Report()
    keep_names = set(ALWAYS_KEEP) | set(always_keep or [])

    libs = index_libraries(roots)
    report.libs_scanned = len({e.path for e in libs.values()})

    # ---- 1. entry points: everything executable under */bin and */xbin ----
    queue: list[tuple[str, str]] = []   # (soname/needed, required-by)
    for part, root in roots.items():
        for bindir in BIN_DIRS:
            bdir = root / bindir
            if not bdir.is_dir():
                continue
            for exe in bdir.rglob("*"):
                if not exe.is_file() or exe.is_symlink():
                    continue
                report.entry_points += 1
                if not elf.is_elf(exe):
                    continue
                try:
                    info = elf.parse(exe, read_symbols=False)
                except (elf.ElfError, OSError) as exc:
                    report.broken_binaries.append(f"{exe}: {exc}")
                    continue
                for needed in info.needed:
                    queue.append((needed, str(exe.name)))

    for name in keep_names:
        if name in libs:
            report.keep[name] = "always-keep"

    # ---- 2. transitive closure over DT_NEEDED ----
    seen = set()
    while queue:
        name, parent = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        entry = libs.get(name)
        if entry is None:
            report.missing.setdefault(name, []).append(parent)
            continue
        report.keep.setdefault(entry.soname, f"needed by {parent}")
        if entry.info is None:
            try:
                entry.info = elf.parse(entry.path, read_symbols=False)
            except (elf.ElfError, OSError):
                entry.info = None
        if entry.info:
            for needed in entry.info.needed:
                if needed not in seen:
                    queue.append((needed, entry.name))

    # ---- 3. duplicates: same soname under several partitions ----
    by_soname: dict[str, list[LibEntry]] = defaultdict(list)
    for entry in {e.path: e for e in libs.values()}.values():
        by_soname[entry.soname].append(entry)
    for soname, group in by_soname.items():
        parts = {e.partition for e in group}
        if len(group) > 1 and len(parts) > 1:
            report.duplicates[soname] = [f"{e.partition}:{e.rel}" for e in group]

    # ---- 4. orphans ----
    keep_paths = {e.path for e in libs.values() if e.soname in report.keep}

    for entry in {e.path: e for e in libs.values()}.values():
        if entry.path in keep_paths:
            continue
        if entry.soname in keep_names or entry.name in keep_names:
            report.keep[entry.soname] = "always-keep"
            continue
        if protect_hw and _protected(entry.rel, roots):
            report.keep[entry.soname] = "protected-hal"
            continue
        report.orphans.append(entry)
        report.freed_bytes += entry.size

    # ---- 5. optional deletion ----
    if prune:
        for entry in report.orphans:
            try:
                with open(entry.path, "rb") as fh:
                    head = fh.read(4096)
                if head[4:5] == b"\x01" or not head:
                    pass
                entry.path.unlink()
                report.removed.append(str(entry.path))
            except OSError as exc:
                util.warn(f"nie udało się usunąć {entry.path}: {exc}")
        # remove now-dangling symlinks that pointed at deleted libs
        for part, root in roots.items():
            for sub in ("lib64", "lib"):
                base = root / sub
                if base.is_dir():
                    for link in base.rglob("*.so*"):
                        if link.is_symlink() and not link.exists():
                            try:
                                link.unlink()
                            except OSError:
                                pass

    report.orphans.sort(key=lambda e: (-e.size, str(e.path)))
    return report


def _protected(rel: str, roots: dict[str, Path]) -> bool:
    normalized = rel.replace(os.sep, "/")
    return any(normalized.startswith(p.rstrip("/") + "/") or normalized.startswith(p + "/")
               for p in PROTECTED_DIRS)


def dlopen_hints(tree: dict[str, Path], names: set[str]) -> dict[str, list[str]]:
    """Rough `strings`-like scan for libraries loaded with dlopen at runtime.

    Only binary paths containing the literal library name are reported; this is
    a hint, never a deletion criterion.
    """
    hints: dict[str, list[str]] = {}
    for part, root in _partition_roots(tree).items():
        for bindir in BIN_DIRS:
            bdir = root / bindir
            if not bdir.is_dir():
                continue
            for exe in bdir.rglob("*"):
                if not exe.is_file():
                    continue
                try:
                    blob = exe.read_bytes()
                except OSError:
                    continue
                for name in names:
                    if name.encode() in blob:
                        hints.setdefault(name, []).append(f"{part}:bin/{exe.name}")
    return hints


def summary_text(report: Report) -> str:
    lines = []
    lines.append(f"punkty wejścia: {report.entry_points}, "
                 f"biblioteki: {report.libs_scanned}")
    lines.append(f"zatrzymane:     {len(report.keep):>6}")
    lines.append(f"osierocone:     {len(report.orphans):>6}  "
                 f"({util.human(report.freed_bytes)})")
    if report.missing:
        lines.append(f"BRAKUJĄCE:      {len(report.missing):>6}  "
                     f"(<-- to blokuje boot)")
        for name, parents in sorted(report.missing.items())[:25]:
            lines.append(f"    {name:<32} wymagana przez {', '.join(sorted(set(parents))[:4])}")
    if report.duplicates:
        lines.append(f"duplikaty:      {len(report.duplicates):>6}")
    if report.broken_binaries:
        lines.append(f"uszkodzone:     {len(report.broken_binaries):>6}")
    return "\n".join(lines)
