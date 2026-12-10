"""Pipeline tests that do not need a real 3 GB GSI.

Covered: device profile truthfulness, the super budget preflight, build.prop
identity/stripping, debloat rules, and library pruning bookkeeping.
"""

import json
import lzma
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

from kx import debloat, img, lp, pipeline, props, util, vndk_lite
from tests import axmlfix


def apk(path: Path, package: str, perms=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = axmlfix.manifest(package=package, min_sdk=33, permissions=perms or [])
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("AndroidManifest.xml", raw)
    return path


# --------------------------------------------------------------------------
# device profile
# --------------------------------------------------------------------------

def test_device_profile_matches_bugreport_values():
    device = pipeline.load_device("tb350fu")
    assert device["codename"] == "TB350FU"
    assert device["verified"]["sdk"] == 33
    assert device["verified"]["vendorSdk"] == 31
    assert device["verified"]["filesystem"] == "erofs"
    assert device["verified"]["dynamicPartitions"] is True
    assert device["partitions"]["super"]["sizeBytes"] == 9663676416
    # 6713712 sectors * 512
    assert device["partitions"]["system"]["sizeBytes"] == 6713712 * 512
    assert device["partitions"]["system"]["sizeBytes"] == 3437420544


def test_profile_declares_slot_b_is_not_empty():
    device = pipeline.load_device("tb350fu")
    assert device["partitions"]["system_b"]["sizeBytes"] > 0


def test_system_size_default_matches_profile(tmp_path):
    device = pipeline.load_device("tb350fu")
    plan = pipeline.Plan(work=tmp_path)
    assert plan.system_size == device["partitions"]["system"]["sizeBytes"]


def test_same_size_image_fits_in_place(tmp_path):
    """An image no larger than the current system_a needs no resize at all."""
    device = pipeline.load_device("tb350fu")
    plan = pipeline.Plan(work=tmp_path,
                         system_size=device["partitions"]["system"]["sizeBytes"])
    assert pipeline.check_super_budget(plan, device) == "fit"


def test_larger_image_needs_resize_but_is_possible(tmp_path, capsys):
    """+1 GiB still fits: group main_a has ~2.6 GiB free, but needs a resize."""
    device = pipeline.load_device("tb350fu")
    bigger = device["partitions"]["system"]["sizeBytes"] + (1 << 30)
    plan = pipeline.Plan(work=tmp_path, system_size=bigger)
    assert pipeline.check_super_budget(plan, device) == "resize"
    assert "delete/create-logical-partition" in capsys.readouterr().err


def test_image_beyond_group_is_refused(tmp_path):
    device = pipeline.load_device("tb350fu")
    plan = pipeline.Plan(work=tmp_path, system_size=12 << 30)
    with pytest.raises(pipeline.PipelineError, match="NIE zmieści"):
        pipeline.check_super_budget(plan, device)


def test_cli_system_size_defaults_to_profile(tmp_path):
    """Regression: parser miał wpisane 3 489 660 928 B, czyli więcej niż realny
    system_a (3 437 420 544 B) — nadpisywał profil i wymuszał resize bez potrzeby."""
    from kx import cli

    device = pipeline.load_device("tb350fu")
    parsed = cli.build_parser().parse_args(["build", "--work", str(tmp_path)])
    assert parsed.system_size is None
    size = parsed.system_size or device["partitions"]["system"]["sizeBytes"]
    assert size == device["partitions"]["system"]["sizeBytes"]
    assert pipeline.Plan(work=tmp_path, system_size=size).system_size == 3_437_420_544


def test_cli_system_size_can_still_be_overridden(tmp_path):
    from kx import cli

    parsed = cli.build_parser().parse_args(["build", "--system-size", "4000000000"])
    assert parsed.system_size == 4_000_000_000


# --------------------------------------------------------------------------
# build.prop identity
# --------------------------------------------------------------------------

SAMPLE_PROP = """\
ro.build.version.sdk=37
ro.build.version.release=17
ro.build.version.security_patch=2026-11-05
ro.build.fingerprint=google/GSI/aosp_arm64:17/CP2A.1/1:userdebug/test-keys
ro.com.google.clientidbase=android-google
ro.com.google.gmsversion=17_202611
ro.product.name=aosp_arm64
"""


def test_identity_props_are_added(tmp_path):
    path = tmp_path / "build.prop"
    path.write_text(SAMPLE_PROP)
    prop = props.PropFile.load(path)
    props.apply_identity(prop, "1.0")
    prop.save()
    back = props.PropFile.load(path)
    assert back.get("ro.mysticalos.edition") == "aosp17-microg"
    assert back.get("persist.sys.microg.enabled") == "true"
    assert back.get("ro.mysticalos.version") == "1.0"


def test_gms_props_are_stripped(tmp_path):
    path = tmp_path / "build.prop"
    path.write_text(SAMPLE_PROP)
    prop = props.PropFile.load(path)
    props.strip_gms_props(prop)
    prop.save()
    text = path.read_text()
    assert "ro.com.google.clientidbase" not in text
    assert "ro.com.google.gmsversion" not in text


def test_sdk_and_release_are_never_rewritten(tmp_path):
    """A refused temptation: faking the SDK level breaks every app's targeting."""
    path = tmp_path / "build.prop"
    path.write_text(SAMPLE_PROP)
    prop = props.PropFile.load(path)
    props.apply_identity(prop, "1.0")
    prop.save()
    back = props.PropFile.load(path)
    assert back.get("ro.build.version.sdk") == "37"
    assert back.get("ro.build.version.release") == "17"


def test_validation_catches_bad_sdk(tmp_path):
    path = tmp_path / "build.prop"
    path.write_text("ro.build.version.sdk=thirty-seven\n")
    problems = props.validate_build_prop(props.PropFile.load(path))
    assert any("nie jest liczbą" in p for p in problems)


def test_validation_catches_system_vendor_sdk_mismatch(tmp_path):
    path = tmp_path / "build.prop"
    path.write_text("ro.build.version.sdk=37\nro.system.build.version.sdk=33\n")
    problems = props.validate_build_prop(props.PropFile.load(path))
    assert any("ro.system.build.version.sdk" in p for p in problems)


def test_set_is_idempotent(tmp_path):
    path = tmp_path / "build.prop"
    path.write_text(SAMPLE_PROP)
    prop = props.PropFile.load(path)
    prop.set("ro.test.key", "v")
    prop.set("ro.test.key", "v")
    assert len([c for c in prop.changes if c.key == "ro.test.key"]) == 1


# --------------------------------------------------------------------------
# debloat
# --------------------------------------------------------------------------

def test_debloat_removes_gms_and_keeps_critical_apps(tmp_path):
    root = tmp_path / "system"
    apk(root / "priv-app/GmsCore/GmsCore.apk", "com.google.android.gms")
    apk(root / "priv-app/Phonesky/Phonesky.apk", "com.android.vending")
    apk(root / "app/Gmail/Gmail.apk", "com.google.android.gm")
    apk(root / "priv-app/SystemUI/SystemUI.apk", "com.android.systemui")
    apk(root / "priv-app/Settings/Settings.apk", "com.android.settings")
    apk(root / "app/WebView/WebView.apk", "com.google.android.webview")
    apk(root / "app/Velvet/Velvet.apk", "com.google.android.googlequicksearchbox")

    findings = debloat.scan(root)
    names = {f.package for f in findings}
    assert "com.google.android.gms" in names
    assert "com.android.vending" in names
    assert "com.google.android.gm" in names
    assert "com.android.systemui" not in names
    assert "com.android.settings" not in names
    assert "com.google.android.webview" not in names  # kept on purpose


def test_debloat_apply_moves_to_removed_dir(tmp_path):
    root = tmp_path / "system"
    apk(root / "priv-app/GmsCore/GmsCore.apk", "com.google.android.gms")
    report = debloat.run(root, keep_copy=True)
    assert report.freed_bytes > 0
    assert not (root / "priv-app/GmsCore").exists()
    assert (root / ".removed/GmsCore").exists()


def test_debloat_never_touches_protected_packages(tmp_path):
    root = tmp_path / "system"
    for name in ("com.android.systemui", "com.android.phone", "com.android.settings"):
        apk(root / f"priv-app/{name}/{name}.apk", name)
    assert debloat.scan(root) == []


# --------------------------------------------------------------------------
# library pruning bookkeeping (no real ELF needed for the index logic)
# --------------------------------------------------------------------------

def test_library_index_and_orphans(tmp_path):
    root = tmp_path / "system"
    (root / "lib64").mkdir(parents=True)
    (root / "lib64/libc.so").write_bytes(b"\x7fELF" + b"\x00" * 60)
    (root / "lib64/libunused.so").write_bytes(b"\x7fELF" + b"\x00" * 60)
    report = vndk_lite.scan({"system": root})
    orphans = {o.name for o in report.orphans}
    assert "libunused.so" in orphans
    assert "libc.so" not in orphans      # always-keep list
    assert report.freed_bytes > 0


def test_prune_deletes_orphans(tmp_path):
    root = tmp_path / "system"
    (root / "lib64").mkdir(parents=True)
    (root / "lib64/libunused.so").write_bytes(b"\x7fELF" + b"\x00" * 60)
    vndk_lite.scan({"system": root}, prune=True)
    assert not (root / "lib64/libunused.so").exists()


def test_hardware_hal_dirs_are_protected(tmp_path):
    root = tmp_path / "system"
    (root / "lib64/hw").mkdir(parents=True)
    (root / "lib64/hw/android.hardware.sensors@2.0.so").write_bytes(b"\x7fELF" + b"\x00" * 60)
    report = vndk_lite.scan({"system": root})
    assert report.orphans == []


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------

def test_cli_doctor_runs(capsys):
    from kx import cli
    assert cli.main(["-q", "doctor"]) == 0
    out = capsys.readouterr().out
    assert "wbudowane" in out


def test_cli_rejects_unknown_stage(tmp_path):
    from kx import cli
    code = cli.main(["build", "--work", str(tmp_path), "--stages", "nonsense"])
    assert code == 1


def test_cli_avb_on_real_header(tmp_path, capsys):
    from kx import avb, cli
    from tests.test_avb import lenovo_stock_flags0
    src = tmp_path / "vbmeta.img"
    src.write_bytes(lenovo_stock_flags0())
    assert cli.main(["avb", str(src), "--patch", str(tmp_path / "out.img")]) == 0
    assert avb.read(tmp_path / "out.img").flags == 3


def test_microg_min_sdk_uses_base_sdk_not_a_hardcoded_17(tmp_path):
    """Regression: etap microG sprawdzał minSdk wobec API 37 (Android 17),
    choć budujemy framework API 33 — pakiet wymagający 34 przeszedłby cicho."""
    plan = pipeline.Plan(work=tmp_path, base_sdk=33)
    assert plan.base_sdk == 33
    import inspect

    source = inspect.getsource(pipeline.stage_microg)
    assert "plan.base_sdk" in source
    assert "device_sdk = 37" not in source


# --------------------------------------------------------------------------
# system.img must be exactly as long as system_a
# --------------------------------------------------------------------------

def test_pad_to_exact_partition_size(tmp_path):
    img_path = tmp_path / "system.img"
    img_path.write_bytes(b"\x00" * 4096)
    pipeline._pad_to(img_path, 16384)
    assert img_path.stat().st_size == 16384
    assert img_path.read_bytes()[4096:] == b"\x00" * 12288


def test_pad_to_is_a_noop_at_exact_size(tmp_path):
    img_path = tmp_path / "system.img"
    img_path.write_bytes(b"x" * 8192)
    pipeline._pad_to(img_path, 8192)
    assert img_path.stat().st_size == 8192


def test_pad_to_refuses_an_oversized_image(tmp_path):
    """Lepszy błąd w buildzie niż obraz, który fastboot odrzuci po 20 minutach."""
    img_path = tmp_path / "system.img"
    img_path.write_bytes(b"\x00" * 8192)
    with pytest.raises(pipeline.PipelineError, match="nie mieści się w partycji"):
        pipeline._pad_to(img_path, 4096)


def test_erofs_blocksize_is_pinned():
    """mkfs.erofs musi dostać -b 4096: tablet ma 4 KiB strony, a domyślne
    zachowanie narzędzia zmieniało się między wersjami erofs-utils."""
    import inspect

    source = inspect.getsource(pipeline.stage_package)
    assert '"-b", "4096"' in source


def test_fetch_expands_the_ci_shortcut(tmp_path, monkeypatch):
    """`--gsi-url ci:17127869` musi stać się prawdziwym URL-em zanim cokolwiek
    pójdzie do sieci (inaczej zbudowany URL to cache/ci:17127869)."""
    from kx import gsi

    seen = {}

    def fake_download(url, dest):
        seen["url"] = url
        raise pipeline.PipelineError("stop-test")

    monkeypatch.setattr(pipeline, "_download", fake_download)
    plan = pipeline.Plan(work=tmp_path, gsi_url="ci:17127869")
    with pytest.raises(pipeline.PipelineError):
        pipeline.stage_fetch(plan)
    assert seen["url"] == gsi.ci_artifact_url(17127869)
    assert plan.gsi_url == gsi.ci_artifact_url(17127869)


def test_asset_source_accepts_ci_assets(tmp_path, monkeypatch):
    from kx import gsi

    monkeypatch.setattr(pipeline, "_download",
                        lambda url, dest: (dest.parent.mkdir(parents=True, exist_ok=True),
                                           dest.write_bytes(b"PK\x03\x04")))
    plan = pipeline.Plan(work=tmp_path, theme_assets="ci:17127869@assets")
    path = pipeline._asset_source(plan)
    assert path.name == "aosp_arm64-apps-17127869.zip"
    assert path.read_bytes() == b"PK\x03\x04"


def test_asset_source_passes_a_plain_path_through(tmp_path):
    plan = pipeline.Plan(work=tmp_path, theme_assets=tmp_path / "a17.zip")
    assert pipeline._asset_source(plan) == tmp_path / "a17.zip"


# --------------------------------------------------------------------------
# ext4 reader: the pipeline must not need mount, root or e2fsprogs
# --------------------------------------------------------------------------

def _ext4_image(tmp_path: Path, files: dict[str, bytes]) -> Path:
    """Build a real ext4 image from a dict, or skip when mke2fs is absent."""
    import shutil

    mke2fs = shutil.which("mke2fs") or "/sbin/mke2fs"
    if not Path(mke2fs).exists():
        pytest.skip("brak mke2fs — test buduje prawdziwy ext4")
    tree = tmp_path / "src"
    for rel, body in files.items():
        target = tree / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    image = tmp_path / "system.img"
    subprocess.run([mke2fs, "-q", "-F", "-t", "ext4", "-b", "4096",
                    "-O", "^metadata_csum,^64bit", "-d", str(tree),
                    str(image), "8000"], check=True, capture_output=True)
    return image


def test_ext4_extract_needs_no_mount_and_no_debugfs(tmp_path):
    """The whole point: CI runners and this sandbox are not root."""
    files = {
        "build.prop": b"ro.build.version.sdk=33\n",
        "priv-app/Foo/Foo.apk": b"PK\x03\x04apk",
        "frameworks/big.bin": bytes(range(256)) * 4000,
    }
    image = _ext4_image(tmp_path, files)
    out = tmp_path / "out"
    report: dict = {}
    count = img.ext4_extract(image, out, report)
    assert count == 3
    assert not report.get("errors")
    for rel, body in files.items():
        assert (out / rel).read_bytes() == body


def test_ext4_extract_keeps_symlinks_as_symlinks(tmp_path):
    image = _ext4_image(tmp_path, {"build.prop": b"x=1\n"})
    tree = tmp_path / "src2"
    (tree / "etc").mkdir(parents=True)
    (tree / "link").symlink_to("/system/etc")
    image2 = tmp_path / "system2.img"
    mke2fs = "/sbin/mke2fs"
    if not Path(mke2fs).exists():
        pytest.skip("brak mke2fs")
    subprocess.run([mke2fs, "-q", "-F", "-t", "ext4", "-b", "4096",
                    "-O", "^metadata_csum,^64bit", "-d", str(tree),
                    str(image2), "8000"], check=True, capture_output=True)
    out = tmp_path / "out2"
    img.ext4_extract(image2, out, {})
    assert (out / "link").is_symlink()
    assert os.readlink(out / "link") == "/system/etc"


def test_ext4_reader_rejects_a_non_ext4_file(tmp_path):
    bogus = tmp_path / "system.img"
    bogus.write_bytes(b"\x00" * 8192)
    with pytest.raises(img.Ext4Error, match="nie jest ext4"):
        img.ext4_extract(bogus, tmp_path / "out", {})


def test_debugfs_extract_prefers_the_python_reader(tmp_path, monkeypatch):
    files = {"build.prop": b"ro.build.version.sdk=33\n"}
    image = _ext4_image(tmp_path, files)
    called = {"debugfs": False}
    monkeypatch.setattr(pipeline, "plan_debugfs_script",
                        lambda *a, **k: called.__setitem__("debugfs", True))
    pipeline._debugfs_extract(image, tmp_path / "tree")
    assert called["debugfs"] is False
    assert (tmp_path / "tree" / "build.prop").exists()


def test_unpack_accepts_xz_and_detects_a_bare_system_image(tmp_path):
    """Community GSIs are `system-*.img.xz`, not ZIPs (TrebleDroid, ponces)."""
    files = {"build.prop": b"ro.build.version.sdk=33\nro.build.id=TQ3A\n"}
    image = _ext4_image(tmp_path, files)
    packed = tmp_path / "aosp-arm64-ab-vanilla-13.0.img.xz"
    packed.write_bytes(lzma.compress(image.read_bytes()))

    plan = pipeline.Plan(work=tmp_path / "work")
    util.write_json(plan.report_path("fetch"),
                    {"source": str(packed), "gsi": {"sdk": 33}})
    report = pipeline.stage_unpack(plan)
    assert Path(report["systemRaw"]).exists()
    assert report["systemRawSize"] > 0


def test_unpack_detects_a_super_image(tmp_path):
    """A bare `super.img` must be unpacked by kx.lp, not mistaken for system."""
    parts = tmp_path / "parts"
    parts.mkdir()
    (parts / "system.img").write_bytes(b"\x00" * 4096)
    (parts / "vendor.img").write_bytes(b"\x00" * 2048)
    super_img = tmp_path / "super.img"
    lp.build_super(super_img, [
        lp.BuildPartition("system", parts / "system.img"),
        lp.BuildPartition("vendor", parts / "vendor.img"),
    ], total_size=8 << 20)
    assert lp.looks_like_super(super_img)

    plan = pipeline.Plan(work=tmp_path / "work2")
    util.write_json(plan.report_path("fetch"), {"source": str(super_img)})
    report = pipeline.stage_unpack(plan)
    assert report["systemRawSize"] == 4096


def test_looks_like_super_is_false_for_a_filesystem_image(tmp_path):
    image = _ext4_image(tmp_path, {"build.prop": b"a=1\n"})
    assert lp.looks_like_super(image) is False


# --------------------------------------------------------------------------
# kolaizje w prawdziwych drzewach GSI
# --------------------------------------------------------------------------

def test_ext4_extract_survives_name_collisions(tmp_path):
    """Zgłoszone przez CI: `FileExistsError: File exists: 'work/system/etc'`.

    Prawdziwe GSI mają ten sam wpis raz jako katalog, raz jako link/katalog
    nadrzędny — ekstraktor musi to rozstrzygać, a nie przerywać.
    """
    src = tmp_path / "src"
    (src / "etc" / "system").mkdir(parents=True)
    (src / "etc" / "system" / "f.txt").write_text("x")
    (src / "product" / "app").mkdir(parents=True)
    (src / "vendor").symlink_to("/system/vendor")
    image = tmp_path / "sys.img"
    subprocess.run(["/sbin/mke2fs", "-q", "-F", "-t", "ext4", "-b", "4096",
                    "-O", "^metadata_csum,^64bit", "-d", str(src),
                    str(image), "8000"], check=True, capture_output=True)

    out = tmp_path / "out"
    report: dict = {}
    img.ext4_extract(image, out, report)
    assert not report.get("errors"), report["errors"]
    assert (out / "etc" / "system" / "f.txt").read_text() == "x"
    assert (out / "vendor").is_symlink()


def test_ext4_extract_replaces_a_file_with_a_needed_directory(tmp_path):
    src = tmp_path / "src2"
    (src / "etc").mkdir(parents=True)
    (src / "etc" / "hosts").write_text("127.0.0.1 localhost\n")
    image = tmp_path / "sys2.img"
    subprocess.run(["/sbin/mke2fs", "-q", "-F", "-t", "ext4", "-b", "4096",
                    "-O", "^metadata_csum,^64bit", "-d", str(src),
                    str(image), "8000"], check=True, capture_output=True)
    out = tmp_path / "out2"
    out.mkdir(parents=True)
    (out / "etc").write_text("kolizja")           # plik tam, gdzie ma być katalog
    img.ext4_extract(image, out, {})
    assert (out / "etc" / "hosts").exists()


def test_ensure_dir_replaces_a_symlink_pointing_nowhere(tmp_path):
    link = tmp_path / "etc"
    link.symlink_to("/system/etc")
    made = util.ensure_dir(link / "permissions")
    assert made.is_dir() and not link.is_symlink()


def test_no_kwargs_unknown_to_util_run(tmp_path, monkeypatch):
    """`util.run` przyjmuje `capture`, nie `capture_output` — literówka w
    pipeline.stage_package wywaliła całą budowę w CI, więc pilnujemy tego
    statycznie: żadne wywołanie `util.run(` nie może użyć obcej nazwy."""
    import inspect
    import re as _re
    allowed = set(inspect.signature(util.run).parameters)
    bad = []
    for path in Path("kx").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for m in _re.finditer(r"util\.run\([^)]*?(\w+)\s*=\s*", text, _re.S):
            name = m.group(1)
            if name not in allowed:
                bad.append(f"{path.name}: util.run({name}=...)")
    assert not bad, bad


def test_ci_summary_emits_gha_notices(tmp_path):
    """Kanał diagnostyki: blob storage bywa nieosiągalny, adnotacje wracają API."""
    (tmp_path / "out").mkdir()
    (tmp_path / "reports").mkdir()
    (tmp_path / "out" / "SHA256SUMS.json").write_text(json.dumps({
        "system.img": {"size": 3437420544, "sha256": "a" * 64},
    }))
    (tmp_path / "build-summary.json").write_text(json.dumps({
        "stages": {"package": {"filesystem": "erofs"},
                   "theme": {"fonts": ["RobotoFlex.ttf"], "overlays": []},
                   "microg": {"packages": [1, 2, 3], "problems": []}},
        "durationSeconds": 41,
    }))
    from kx import cli
    out = cli.ci_summary(tmp_path, "gha")
    assert "::notice title=OBRAZ GOTOWY::" in out
    assert "3437420544" in out and "a" * 64 in out
    assert "fs=erofs" in out and "microg=3" in out

    md = cli.ci_summary(tmp_path, "md")
    assert "| `system.img` | 3437420544 B |" in md


def test_ci_summary_without_artifacts_is_a_warning(tmp_path):
    from kx import cli
    out = cli.ci_summary(tmp_path, "gha")
    assert "::warning title=BRAK OBRAZU::" in out


def test_apply_assets_from_real_aosp_zip_layout(tmp_path):
    """Zasoby AOSP (prawdziwy układ: system/fonts, system/media/...) trafiają
    do drzewa systemu, a nazwa czcionki z osiami zmiennymi jest normalizowana."""
    from kx import theme
    zpath = tmp_path / "a17.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("system/fonts/RobotoFlex-Regular.ttf", b"ttf-bytes")
        zf.writestr("system/media/audio/ui/Effect_Tick.ogg", b"OggS-sound")
        zf.writestr("core/res/res/drawable-nodpi/default_wallpaper.png", b"png-bytes")
    tree = tmp_path / "system"
    (tree / "etc").mkdir(parents=True)
    (tree / "etc" / "fonts.xml").write_text(
        '<families><family name="sans-serif">'
        '<font weight="400" style="normal">Roboto-Regular.ttf</font></family></families>')

    report = theme.apply_assets(zpath, tree)
    assert (tree / "fonts" / "RobotoFlex-Regular.ttf").read_bytes() == b"ttf-bytes"
    assert (tree / "media" / "audio" / "ui" / "Effect_Tick.ogg").exists()
    assert (tree / "media" / "wallpaper" / "default_wallpaper.png").exists()
    copied = [f for f in report.fonts if f["file"].endswith(".ttf")]
    assert [f["file"] for f in copied] == ["fonts/RobotoFlex-Regular.ttf"]
    assert "Effect_Tick.ogg" in report.sounds
    assert "default_wallpaper.png" in report.wallpapers
