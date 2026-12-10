"""Build pipeline for the AOSP 17 + microG image (TB350FU).

Stages are independent so CI can run and cache them separately:

    fetch     -> GSI zip (+ optional GMS dump to debloat)
    unpack    -> raw system image (sparse handling included)
    tree      -> mount/extract system.img into a directory tree
    debloat   -> remove GMS + vendor telemetry
    microg    -> install the three microG packages + permission allowlists
    identity  -> build.prop identity, strip GMS props
    package   -> rebuild system.img, patch vbmeta, checksums, manifest
    verify    -> structural verification of every produced artefact

Every stage writes JSON into work/reports/ so a failed build is diagnosable
without unpacking a 3 GB image again.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import (avb, debloat, gsi, img, lp, microg, props, theme, util,
               vndk_lite)

ROOT = Path(__file__).resolve().parent.parent
DEVICE_DIR = ROOT / "device"


@dataclass
class Plan:
    work: Path
    device: str = "tb350fu"
    gsi_zip: Path | None = None
    gsi_url: str = ""
    gms_dump: Path | None = None
    system_size: int = 3_437_420_544  # zweryfikowane w bugreportcie (6713712 sektorów)
    edition: str = "aosp17-microg"
    version: str = "1.0"
    allow_prune: bool = False
    keep_removed: bool = False
    offline_microg: Path | None = None
    microg_pins: dict = field(default_factory=dict)
    skip_debloat: bool = False
    dry_run: bool = False
    base_sdk: int = 33          # baza: Android 13 (sprawdzone, wstanie na vendorze 31)
    allow_api_mismatch: bool = False
    theme: bool = True          # wygląd AOSP 17 na bazie A13
    theme_assets: Path | None = None   # ZIP/dir z zasobami AOSP 17 (czcionki, animacja)
    theme_animation: bool = True
    overlays_dir: Path | None = None   # skompilowane przez aapt2 RRO

    @property
    def reports(self) -> Path:
        return util.ensure_dir(self.work / "reports")

    @property
    def out(self) -> Path:
        return util.ensure_dir(self.work / "out")

    @property
    def cache(self) -> Path:
        return util.ensure_dir(self.work / "cache")

    def report_path(self, stage: str) -> Path:
        return self.reports / f"{stage}.json"


class PipelineError(RuntimeError):
    pass


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def load_device(name: str) -> dict:
    path = DEVICE_DIR / f"{name.lower()}.json"
    if not path.exists():
        raise PipelineError(f"brak profilu urządzenia: {path}")
    return util.read_json(path)


def toolchain_report() -> dict:
    tools = {}
    for name, hint in (("mkfs.erofs", "apt install erofs-utils"),
                       ("e2fsck", "apt install e2fsprogs"),
                       ("resize2fs", "apt install e2fsprogs"),
                       ("debugfs", "apt install e2fsprogs"),
                       ("mke2fs", "apt install e2fsprogs"),
                       ("fuse2fs", "apt install fuse2fs"),
                       ("apksigner", "sdkmanager build-tools"),
                       ("zipalign", "sdkmanager build-tools"),
                       ("lpmake", "AOSP build or apt install android-sdk-libsparse-utils")):
        tools[name] = {"path": util.find_tool(name), "hint": hint}
    return {
        "tools": tools,
        "e2fsprogs": tools["mke2fs"]["path"] is not None,
        "erofs": tools["mkfs.erofs"]["path"] is not None,
        "sparse": True,  # implemented in kx.img
        "super": True,   # implemented in kx.lp
        "avb": True,     # implemented in kx.avb
        "python": os.sys.version.split()[0],
    }


# --------------------------------------------------------------------------
# stage: fetch
# --------------------------------------------------------------------------

def stage_fetch(plan: Plan) -> dict:
    util.step("fetch: pobieranie GSI")
    if plan.gsi_zip and Path(plan.gsi_zip).exists():
        local = Path(plan.gsi_zip)
        util.ok(f"używam lokalnego {local.name} ({util.human(local.stat().st_size)})")
        url = ""
    elif plan.gsi_url:
        # `a13-ponces` / `ci:<build>` / `ci:<build>@assets` -> prawdziwy URL
        plan.gsi_url = gsi.expand_ci(gsi.source_url(plan.gsi_url))
        local = plan.cache / Path(plan.gsi_url).name
        if local.exists():
            util.ok(f"już pobrane: {local.name}")
        else:
            util.step(f"  {plan.gsi_url}")
            _download(plan.gsi_url, local)
        url = plan.gsi_url
    else:
        raise PipelineError("brak --gsi (plik zip) ani --gsi-url")

    info = gsi.inspect(local, workdir=plan.cache)
    util.log(gsi.summary_text(info))
    if not plan.allow_api_mismatch:
        gsi.require_sdk(info, plan.base_sdk)
        util.ok(f"baza zgodna: {info.api_name}, bez GMS")
    else:
        util.warn("--allow-api-mismatch: pomijam kontrolę wersji bazy")

    report = {
        "source": str(local),
        "url": url,
        "size": local.stat().st_size,
        "sha256": util.sha256_file(local),
        "gsi": info.to_dict(),
        "baseSdk": plan.base_sdk,
    }
    if plan.gms_dump and Path(plan.gms_dump).exists():
        dump = Path(plan.gms_dump)
        report["gmsDump"] = {"path": str(dump), "size": dump.stat().st_size}
    util.write_json(plan.report_path("fetch"), report)
    return report


def _download(url: str, dest: Path) -> None:
    import urllib.request
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=120) as resp, open(tmp, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        t0 = time.time()
        while True:
            block = resp.read(1 << 20)
            if not block:
                break
            out.write(block)
            done += len(block)
            if total and done % (64 << 20) < (1 << 20):
                pct = done * 100 // total
                speed = done / max(time.time() - t0, 0.001) / (1 << 20)
                util.log(f"      {pct:3d}%  {util.human(done)}/{util.human(total)}  "
                         f"{speed:.1f} MiB/s")
    tmp.replace(dest)


# --------------------------------------------------------------------------
# stage: unpack
# --------------------------------------------------------------------------

def stage_unpack(plan: Plan) -> dict:
    util.step("unpack: rozpakowanie GSI")
    fetched = util.read_json(plan.report_path("fetch"))
    source = Path(fetched["source"])
    extract_dir = util.ensure_dir(plan.work / "gsi")
    wanted = ("system.img", "super.img", "vbmeta.img", "system_ext.img",
              "product.img", "vbmeta_system.img")
    # Community GSIs (TrebleDroid / ponces / phh) ship `system-*.img.xz`, not a
    # ZIP: decompress once, then treat it as a bare image.
    if img.compression_of(source):
        util.step(f"  kompresja {source.suffix} -> rozpakowuję")
        plain = source.name
        for suffix in (".xz", ".gz", ".bz2", ".lzma"):
            if plain.lower().endswith(suffix):
                plain = plain[: -len(suffix)]
                break
        source = img.decompress(source, extract_dir / plain)
    if source.suffix.lower() == ".zip":
        import zipfile
        with zipfile.ZipFile(source) as zf:
            names = [n for n in zf.namelist()
                     if Path(n).name in wanted or n.endswith((".img", ".txt"))]
            for name in names:
                target = extract_dir / Path(name).name
                if target.exists():
                    continue
                util.log(f"    wypakowuję {name}")
                with zf.open(name) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
        raw_candidates = [extract_dir / n for n in wanted if (extract_dir / n).exists()]
    else:
        # A bare image (no ZIP): either a `super` image or a plain `system` one.
        # Community GSIs hand us exactly this, and mislabelling a super as system
        # would end in a tree full of nothing.
        raw_candidates = [source]

    report: dict = {"images": {}}
    system_img = None
    for candidate in raw_candidates:
        if candidate.name == "super.img":
            util.step("super.img -> rozpakowuję partycje logiczne (kx.lp)")
            parts = lp.unpack(candidate, extract_dir / "super_parts")
            for part in parts:
                report["images"][part.name] = {"path": str(part),
                                               "size": part.stat().st_size}
            system_img = extract_dir / "super_parts" / "system.img"
        elif lp.looks_like_super(candidate):
            util.step("obraz to super.img -> rozpakowuję partycje logiczne (kx.lp)")
            parts = lp.unpack(candidate, extract_dir / "super_parts")
            for part in parts:
                report["images"][part.name] = {"path": str(part),
                                               "size": part.stat().st_size}
            system_img = extract_dir / "super_parts" / "system.img"
        else:
            report["images"][candidate.stem] = {"path": str(candidate),
                                                "size": candidate.stat().st_size}
            if system_img is None:
                # bare image without a telling name: it *is* the system image
                system_img = candidate

    if system_img is None or not system_img.exists():
        raise PipelineError("w archiwum nie ma system.img ani super.img — to nie jest GSI")

    raw = extract_dir / "system.raw.img"
    # Some builds ship a sparse image; `kx.img` converts it in-process, so the
    # tree step always gets plain bytes.
    if img.is_sparse(system_img):
        util.step("  obraz sparse -> surowy (kx.img)")
        size = img.unsparse(system_img, raw)
        report["sparse"] = {"source": system_img.name, "rawSize": size}
    else:
        util.copy_file(system_img, raw)
        report["sparse"] = {"source": system_img.name, "rawSize": raw.stat().st_size}

    report["systemRaw"] = str(raw)
    report["systemRawSize"] = raw.stat().st_size
    util.write_json(plan.report_path("unpack"), report)
    util.ok(f"system: {util.human(report['systemRawSize'])}")
    return report


# --------------------------------------------------------------------------
# stage: tree (mount or extract)
# --------------------------------------------------------------------------

def stage_tree(plan: Plan) -> dict:
    util.step("tree: montowanie system.img")
    unpacked = util.read_json(plan.report_path("unpack"))
    raw = Path(unpacked["systemRaw"])
    tree = util.ensure_dir(plan.work / "system")

    mounted = _try_mount(raw, tree)
    fs_type = "raw"
    if mounted:
        util.ok(f"zamontowane loop ({mounted}) — szybciej i bez kopiowania")
        util.write_json(plan.report_path("tree"), {
            "mode": "mount", "mountpoint": str(tree), "source": str(raw),
            "filesystem": mounted,
        })
        return {"mode": "mount", "mountpoint": str(tree), "filesystem": mounted}

    util.log("brak mount (bez przywilejów) — wypakowuję bez montowania")
    fs_type = _debugfs_extract(raw, tree)
    counts = sum(len(files) for _, _, files in os.walk(tree))
    report = {"mode": "debugfs", "tree": str(tree), "source": str(raw),
              "files": counts, "filesystem": fs_type}
    if counts == 0:
        raise PipelineError("drzewo systemu jest puste — ekstrakcja nie powiodła się")
    util.ok(f"{counts:,} plików wypakowanych")
    util.write_json(plan.report_path("tree"), report)
    return report


def _try_mount(raw: Path, tree: Path) -> str | None:
    if os.geteuid() != 0:
        return None
    for fs in ("ext4", "erofs"):
        try:
            proc = subprocess.run(["mount", "-o", f"loop,ro,{fs}", str(raw), str(tree)],
                                  capture_output=True, text=True)
            if proc.returncode == 0:
                return fs
        except FileNotFoundError:
            return None
    return None


def _debugfs_extract(raw: Path, tree: Path) -> str:
    """Extract a system image, preferring a dependency-free path.

    Order matters: the pure-Python ext4 reader needs no e2fsprogs, no mount and
    no root, so it is tried first. `debugfs` remains as a fallback for images
    where the reader refuses (e.g. unusual feature flags).
    """
    if tree.exists() and any(tree.iterdir()):
        util.ok("drzewo już wypakowane (cache)")
        return "ext4"
    report: dict = {}
    try:
        count = img.ext4_extract(raw, tree, report)
        if count > 0:
            if report.get("errors"):
                util.warn(f"{len(report['errors'])} wpisów pominiętych "
                          f"(np. {report['errors'][0]})")
            util.ok(f"ext4 czytany w Pythonie: {count:,} plików, bez mount i debugfs")
            return "ext4"
        util.warn("czysty Python nie znalazł plików (erofs?) — próbuję debugfs")
    except img.Ext4Error as exc:
        util.warn(f"parser ext4: {exc}")

    tool = util.find_tool("debugfs")
    if not tool:
        raise util.ToolError(
            "nie mogę wypakować system.img: to nie ext4 albo ext4 z nietypowymi "
            "flagami, a 'debugfs' (e2fsprogs) nie jest zainstalowany")
    script = plan_debugfs_script(raw, tree)
    proc = subprocess.run([tool, "-f", str(script)], capture_output=True, text=True)
    if proc.returncode != 0 and "File exists" not in proc.stderr:
        util.warn(f"debugfs zwrócił {proc.returncode}: {proc.stderr.strip()[:300]}")
    return "ext4"


def plan_debugfs_script(raw: Path, tree: Path) -> Path:
    """Build a debugfs script that rdumps every file of the filesystem."""
    script = tree.parent / "debugfs_rdump.txt"
    lines = [f'rdump / "{tree}"']
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return script


# --------------------------------------------------------------------------
# stage: debloat + microg + identity
# --------------------------------------------------------------------------

def stage_debloat(plan: Plan, tree: Path) -> dict:
    util.step("debloat: usuwanie GMS i telemetrii")
    if plan.skip_debloat:
        util.warn("pominięte (--skip-debloat)")
        report = {"skipped": True}
    else:
        result = debloat.run(tree, keep_copy=plan.keep_removed, dry_run=plan.dry_run)
        report = result.to_dict()
        util.log(debloat.summary_text(result))
    util.write_json(plan.report_path("debloat"), report)
    return report


def stage_microg(plan: Plan, tree: Path, device: dict) -> dict:
    util.step("microg: instalacja GmsCore + GsfProxy + FakeStore")
    packages = microg.fetch_all(plan.cache / "microg", plan.microg_pins,
                                plan.offline_microg)
    util.log(microg.summary_text(packages))
    # SDK bazy, nie „docelowego wyglądu”: ten ROM ma framework API 33.
    device_sdk = plan.base_sdk
    installed = microg.install(packages, tree, device_sdk=device_sdk,
                               grant_defaults=True)
    problems = microg.verify(tree, packages)
    installed["problems"] = problems
    installed["deviceSdk"] = device_sdk
    for problem in problems:
        util.warn(problem)
    util.write_json(plan.report_path("microg"), installed)
    util.ok(f"{len(packages)} pakietów microG zainstalowanych w priv-app")
    return installed


def stage_identity(plan: Plan, tree: Path, device: dict) -> dict:
    util.step(f"identity: build.prop (API {plan.base_sdk} + microG)")
    prop_files = []
    for rel in ("system/build.prop", "build.prop"):
        candidate = tree / rel
        if candidate.exists():
            prop_files.append(candidate)
    if not prop_files:
        raise PipelineError("nie znalazłem build.prop w drzewie systemu")

    changes = []
    for path in prop_files:
        prop = props.PropFile.load(path)
        gms_changes = props.strip_gms_props(prop)
        identity_changes = props.apply_identity(prop, plan.version)
        if not plan.dry_run:
            prop.save()
        changes.append({
            "file": str(path.relative_to(tree)),
            "changes": [c.__dict__ for c in gms_changes + identity_changes],
        })
        problems = props.validate_build_prop(prop)
        for problem in problems:
            util.warn(f"{path.name}: {problem}")

    report = {"files": changes,
              "sdk": props.PropFile.load(prop_files[0]).get("ro.build.version.sdk"),
              "release": props.PropFile.load(prop_files[0]).get("ro.build.version.release")}
    util.write_json(plan.report_path("identity"), report)
    util.ok(f"SDK={report['sdk']} release={report['release']} (nie kłamiemy w propsach)")
    return report


def stage_theme(plan: Plan, tree: Path, device: dict) -> dict:
    util.step("theme: wygląd AOSP 17 na bazie Android 13")
    if not plan.theme:
        util.warn("pominięte (--no-theme)")
        report = {"skipped": True}
        util.write_json(plan.report_path("theme"), report)
        return report

    assets = _asset_source(plan)
    result = theme.apply_assets(assets, tree,
                                generate_animation=plan.theme_animation)
    if plan.overlays_dir:
        theme.install_overlays(plan.overlays_dir, tree, result)
    else:
        # Bez aapt2 nie ma RRO: wygląd opiera się wtedy wyłącznie na plikach
        # (czcionki, animacja, dźwięki, tapety). Trzeba to powiedzieć wprost,
        # bo kolory i promienie zostają AOSP-owe z Androida 13.
        result.warnings.append(
            "nakładki RRO nie dołączone: brak --overlays (wymaga aapt2 w CI/lokalnie) "
            "— kolory i promienie pozostają z Android 13")
    util.log(theme.summary_text(result))
    report = result.to_dict()

    # the base must stay Android 13 — this is the point of the whole build
    from . import props
    for rel in ("system/build.prop", "build.prop"):
        candidate = tree / rel
        if candidate.exists():
            sdk = props.PropFile.load(candidate).get("ro.build.version.sdk")
            report["sdkInTree"] = sdk
            if sdk and sdk != str(plan.base_sdk):
                raise PipelineError(
                    f"{rel}: ro.build.version.sdk={sdk}, a baza ma być {plan.base_sdk}. "
                    "Podmiana SDK to nie wygląd — to gwarantowany crash frameworka.")
            break
    util.write_json(plan.report_path("theme"), report)
    return report


def _asset_source(plan: Plan) -> Path | None:
    """Local file/dir or a URL (also `ci:<build>@assets`) with AOSP 17 assets."""
    raw = plan.theme_assets
    if raw is None:
        return None
    text = str(raw)
    if text.startswith(("http://", "https://", "ci:")):
        url = gsi.expand_ci(text)
        local = plan.cache / Path(url).name
        if not local.exists():
            util.step(f"  zasoby wyglądu: {url}")
            _download(url, local)
        return local
    return Path(text)


# --------------------------------------------------------------------------
# stage: package
# --------------------------------------------------------------------------

def check_super_budget(plan: Plan, device: dict) -> str:
    """Can the new system fit into the device's logical-partition layout?

    Verified numbers (bugreport, TB350FU_EEA):
        super                     9 663 676 416 B
        group main_a / main_b     9 661 579 264 B each
        system_a (in use)         3 437 420 544 B
        all of main_a in use      6 867 942 912 B  -> 2 793 636 352 B free

    Three outcomes:
        fit      -> image is not bigger than the current system_a:
                    `fastboot flash system` works as-is
        resize   -> bigger, but the free space of group main_a covers it:
                    needs `fastboot delete-logical-partition` +
                    `fastboot create-logical-partition system <size>` first
        too-big  -> does not fit even after resizing: build smaller (erofs,
                    debloat more) or flash only to slot B

    Note: the whole super being large enough does *not* mean a rebuilt
    super.img is the right delivery method — product/vendor must stay Lenovo's.
    """
    parts = device.get("partitions", {})
    group = (parts.get("super") or {}).get("groupMaxBytes") or 0
    old_system = (parts.get("system") or {}).get("sizeBytes") or 0
    if not group or not old_system:
        return "unknown"

    a_used = sum((parts.get(name) or {}).get("sizeBytes", 0)
                 for name in ("system", "product", "vendor", "vendor_dlkm", "odm_dlkm"))
    free = group - a_used
    need = plan.system_size

    if need <= old_system:
        free_after = free - (old_system - need)
        util.log(f"  budżet: {util.human(need)} mieści się w obecnym system_a "
                 f"({util.human(old_system)}); wolne w grupie main_a: "
                 f"{util.human(free_after)}")
        return "fit"
    if need <= old_system + free:
        util.warn(
            f"system.img ({util.human(need)}) jest większy niż obecny system_a "
            f"({util.human(old_system)}) — wystarczy miejsca po zmianie rozmiaru, "
            "ale wymaga to delete/create-logical-partition (docs/WGRANIE.md, krok 3b)")
        return "resize"
    raise PipelineError(
        f"system.img ({util.human(need)}) NIE zmieści się nawet po zmianie rozmiaru: "
        f"limit grupy main_a {util.human(group)}, zajęte {util.human(a_used)}, "
        f"wolne {util.human(free)}. Zmniejsz obraz (erofs + debloat) albo wgraj GSI "
        "tylko na slot B.")


def stage_package(plan: Plan, tree: Path, device: dict) -> dict:
    util.step("package: budowa system.img + vbmeta")
    out = plan.out
    size = plan.system_size

    report: dict = {"systemSize": size, "filesystem": None, "images": {}}
    erofs_note = ""

    device_fs = (device.get("verified", {}).get("filesystem")
                 or device.get("partitions", {}).get("system", {}).get("filesystem")
                 or "erofs")
    if size % 4096:
        raise PipelineError(f"rozmiar system {size} nie jest wielokrotnością 4096")
    # Tylko gdy narzędzie NAPRAWDĘ jest: `device_fs == "erofs"` mówi, co ma
    # tablet, a nie czym dysponuje maszyna budująca. Bez mkfs.erofs lecimy
    # ext4 (jądro 5.10 montuje oba).
    if util.find_tool("mkfs.erofs"):
        target = out / "system.img"
        args = ["mkfs.erofs", "-zlz4hc", "-T", "0", "--all-root",
                "-b", "4096", str(target), str(tree)]
        try:
            util.run(args, capture=True)
            # erofs nie zna rozmiaru partycji — dopełniamy zerami do dokładnie
            # takiego rozmiaru, jaki ma system_a (inaczej verify i fastboot
            # dostają obraz innej długości niż partycja)
            _pad_to(target, size)
            report["filesystem"] = "erofs"
        except (util.ToolError, OSError) as exc:
            erofs_note = str(exc)
            util.warn(f"mkfs.erofs zawiódł, wracam do ext4: {exc}")
    if report["filesystem"] is None:
        target = out / "system.img"
        _build_ext4(tree, target, size)
        report["filesystem"] = "ext4"

    if erofs_note:
        report["erofsError"] = erofs_note
    report["images"]["system"] = {
        "path": str(target), "size": target.stat().st_size,
        "sha256": util.sha256_file(target),
        "filesystem": report["filesystem"],
    }

    # vbmeta: patch the stock one if provided, never invent keys
    stock_vbmeta = plan.work / "input" / "vbmeta.img"
    if stock_vbmeta.exists():
        disabled = out / "vbmeta_flags3.img"
        info = avb.patch_flags(stock_vbmeta, 3, out=disabled)
        report["vbmeta"] = {
            "path": str(disabled), "from": str(stock_vbmeta),
            "flags": info.flags, "endian": info.endian,
            "sha256": util.sha256_file(disabled),
        }
        util.ok(f"vbmeta: flags {info.flags} ({avb.describe(info)})")
    else:
        report["vbmeta"] = {"note": "brak work/input/vbmeta.img — użyj vbmeta ze stocka "
                                    "lub kx avb patch na vbmeta z release'u"}

    util.write_json(plan.report_path("package"), report)
    util.ok(f"system.img ({report['filesystem']}) "
            f"{util.human(report['images']['system']['size'])}")
    return report


def _pad_to(target: Path, size: int) -> None:
    """Pad a filesystem image with zeros up to the exact partition size."""
    current = target.stat().st_size
    if current > size:
        raise PipelineError(
            f"{target.name}: {util.human(current)} nie mieści się w partycji "
            f"{util.human(size)} — zmniejsz obraz (debloat) albo powiększ partycję")
    if current == size:
        return
    with open(target, "r+b") as fh:
        fh.truncate(size)
    util.log(f"    dopełniono do {util.human(size)} (było {util.human(current)})")


def _build_ext4(tree: Path, target: Path, size: int) -> None:
    mke2fs = util.require_tool("mke2fs", "apt install e2fsprogs")
    if size % 4096:
        raise PipelineError(f"rozmiar {size} nie jest wielokrotnością 4096")
    if target.exists():
        target.unlink()
    # -d fills the image from a directory in one pass (no mount needed)
    util.run([mke2fs, "-t", "ext4", "-b", "4096", "-O", "^metadata_csum,^64bit",
              "-L", "system", "-d", str(tree), str(target), f"{size // 4096}"],
             capture_output=True)
    _pad_to(target, size)


# --------------------------------------------------------------------------
# stage: verify
# --------------------------------------------------------------------------

def stage_verify(plan: Plan, device: dict) -> dict:
    util.step("verify: weryfikacja artefaktów")
    report: dict = {"problems": [], "checks": []}
    packaged = util.read_json(plan.report_path("package"))

    def check(name: str, ok: bool, detail: str = "") -> None:
        report["checks"].append({"check": name, "ok": ok, "detail": detail})
        if not ok:
            report["problems"].append(f"{name}: {detail}")

    system = Path(packaged["images"]["system"]["path"])
    check("system.img istnieje", system.exists(), str(system))
    if system.exists():
        expected = packaged["systemSize"]
        check("system.img ma dokładny rozmiar partycji",
              system.stat().st_size == expected,
              f"{system.stat().st_size} != {expected}")
        if packaged["filesystem"] == "ext4":
            e2fsck = util.find_tool("e2fsck")
            if e2fsck:
                proc = subprocess.run([e2fsck, "-fn", str(system)],
                                      capture_output=True, text=True)
                check("e2fsck -fn bez błędów", proc.returncode == 0,
                      proc.stdout.strip().splitlines()[-1] if proc.stdout else "")

    if "vbmeta" in packaged and "path" in packaged["vbmeta"]:
        vb = Path(packaged["vbmeta"]["path"])
        problems = avb.verify(vb)
        info = avb.read(vb)
        check("vbmeta flags=3", info.flags == 3, f"flags={info.flags}")
        check("vbmeta struktura", not problems, "; ".join(problems))

    # the look must be there, and the framework must not have been relabelled
    if plan.theme:
        theme_report = util.read_json_optional(plan.report_path("theme"))
        check("motyw: czcionka AOSP 17 lub wygenerowana animacja",
              bool(theme_report.get("fonts")) or bool(theme_report.get("bootAnimation")),
              "brak czcionek i animacji")
        sdk_in_tree = theme_report.get("sdkInTree")
        check("baza pozostała Android 13 (SDK 33)", sdk_in_tree in (None, "33"),
              f"ro.build.version.sdk={sdk_in_tree}")

    # microG must be present in the image that ships
    microg_report = util.read_json(plan.report_path("microg"))
    check("microG: brak problemów", not microg_report.get("problems"),
          "; ".join(microg_report.get("problems") or []))

    # manifest of produced files for the release page
    manifest = {}
    for path in sorted(plan.out.glob("*")):
        if path.is_file():
            manifest[path.name] = {"size": path.stat().st_size,
                                   "sha256": util.sha256_file(path)}
    util.write_json(plan.out / "SHA256SUMS.json", manifest)
    (plan.out / "SHA256SUMS.txt").write_text(
        "".join(f"{v['sha256']}  {k}\n" for k, v in manifest.items()), encoding="utf-8")
    report["manifest"] = manifest

    util.write_json(plan.report_path("verify"), report)
    if report["problems"]:
        for problem in report["problems"]:
            util.error(problem)
        raise PipelineError(f"weryfikacja nie przeszła: {len(report['problems'])} problemów")
    util.ok(f"wszystkie {len(report['checks'])} kontroli przeszły")
    return report


# --------------------------------------------------------------------------
# orchestration
# --------------------------------------------------------------------------

STAGES = ("fetch", "unpack", "tree", "debloat", "microg", "identity", "theme",
          "package", "verify")


def run(plan: Plan, stages: tuple[str, ...] = STAGES) -> dict:
    device = load_device(plan.device)
    summary = {"device": device["codename"], "stages": {}, "started": time.time()}
    util.step(f"profil: {device['codename']} ({device['soc']}), "
              f"system {util.human(plan.system_size)}")
    toolchain = toolchain_report()
    budget = check_super_budget(plan, device)
    summary["budget"] = budget

    try:
        if "fetch" in stages:
            summary["stages"]["fetch"] = stage_fetch(plan)
        if "unpack" in stages:
            summary["stages"]["unpack"] = stage_unpack(plan)
        tree = plan.work / "system"
        if "tree" in stages:
            summary["stages"]["tree"] = stage_tree(plan)
        if "debloat" in stages:
            summary["stages"]["debloat"] = stage_debloat(plan, tree)
        if "microg" in stages:
            summary["stages"]["microg"] = stage_microg(plan, tree, device)
        if "identity" in stages:
            summary["stages"]["identity"] = stage_identity(plan, tree, device)
        if "theme" in stages:
            summary["stages"]["theme"] = stage_theme(plan, tree, device)
        if "package" in stages:
            summary["stages"]["package"] = stage_package(plan, tree, device)
        if "verify" in stages:
            summary["stages"]["verify"] = stage_verify(plan, device)
    finally:
        if "mount" in util.read_json_optional(plan.report_path("tree")).get("mode", ""):
            subprocess.run(["umount", str(tree)], capture_output=True)

    summary["toolchain"] = toolchain
    summary["finished"] = time.time()
    summary["durationSeconds"] = round(summary["finished"] - summary["started"], 1)
    summary["ok"] = True
    util.write_json(plan.work / "build-summary.json", summary)
    return summary
