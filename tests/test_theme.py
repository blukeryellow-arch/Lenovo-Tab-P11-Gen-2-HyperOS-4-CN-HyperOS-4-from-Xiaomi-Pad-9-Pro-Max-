"""Android 13 base + Android 17 look.

The distinction that matters: copying *assets* (fonts, boot animation, sounds)
is safe and authentic; relabelling the framework as API 37 is a guaranteed
crash. These tests pin down both sides.
"""

import zipfile
from pathlib import Path

import pytest

from kx import theme


# --------------------------------------------------------------------------
# boot animation
# --------------------------------------------------------------------------

def test_generated_bootanimation_is_structurally_valid(tmp_path):
    tree = tmp_path / "system"
    info = theme.generate_bootanimation(tree, width=120, height=200, frames=4)
    assert info["ok"] is True
    assert info["generated"] is True
    assert info["width"] == 120 and info["height"] == 200
    assert info["parts"][0]["frames"] == 4
    assert (tree / "media" / "bootanimation.zip").exists()


def test_desc_txt_matches_bootanimation_spec(tmp_path):
    tree = tmp_path / "system"
    theme.generate_bootanimation(tree, width=300, height=500, fps=24, frames=3)
    with zipfile.ZipFile(tree / "media" / "bootanimation.zip") as zf:
        names = zf.namelist()
        desc = zf.read("desc.txt").decode()
        assert names[0] == "desc.txt"          # bootanimation reads it first
        first = desc.splitlines()[0]
        assert first.split() == ["300", "500", "24"]
        assert desc.splitlines()[1].startswith("p 1 0 part0")
        assert all(n.startswith("part0/") for n in names[1:])


def test_frames_are_real_png_files(tmp_path):
    tree = tmp_path / "system"
    theme.generate_bootanimation(tree, width=64, height=64, frames=2)
    with zipfile.ZipFile(tree / "media" / "bootanimation.zip") as zf:
        for name in zf.namelist():
            if name.endswith(".png"):
                assert zf.read(name)[:8] == b"\x89PNG\r\n\x1a\n"


def test_animation_is_animated_not_static(tmp_path):
    """Frames must differ, otherwise the 'animation' is a frozen logo."""
    tree = tmp_path / "system"
    theme.generate_bootanimation(tree, width=64, height=64, frames=5)
    with zipfile.ZipFile(tree / "media" / "bootanimation.zip") as zf:
        frames = [zf.read(n) for n in zf.namelist() if n.endswith(".png")]
    assert len(set(frames)) > 1


def test_zip_is_stored_not_deflated(tmp_path):
    """bootanimation mmaps frames; deflated PNGs can make it stutter."""
    tree = tmp_path / "system"
    theme.generate_bootanimation(tree, width=64, height=64, frames=2)
    with zipfile.ZipFile(tree / "media" / "bootanimation.zip") as zf:
        assert all(i.compress_type == zipfile.ZIP_STORED for i in zf.infolist())


def test_validator_rejects_broken_archives():
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("part0/0000.png", b"x")
    info = theme.validate_bootanimation_bytes(buf.getvalue())
    assert info["ok"] is False
    assert any("desc.txt" in p for p in info["problems"])


def test_validator_rejects_bad_desc(tmp_path):
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("desc.txt", "to nie jest poprawny desc\n")
        zf.writestr("part0/0000.png", b"x")
    info = theme.validate_bootanimation_bytes(buf.getvalue())
    assert info["ok"] is False


def test_validator_accepts_a_correct_archive(tmp_path):
    tree = tmp_path / "system"
    theme.generate_bootanimation(tree, width=32, height=32, frames=2)
    info = theme.validate_bootanimation_bytes(
        (tree / "media/bootanimation.zip").read_bytes())
    assert info["ok"] and info["fps"] == 30


# --------------------------------------------------------------------------
# assets from an AOSP 17 image
# --------------------------------------------------------------------------

def make_assets_zip(path: Path, font="RobotoFlex-Regular.ttf", sdk_props="37"):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"system/fonts/{font}", b"\x00\x01\x00\x00" + b"F" * 100)
        zf.writestr("system/fonts/Roboto-Regular.ttf", b"\x00\x01\x00\x00" + b"R" * 100)
        zf.writestr("system/media/bootanimation.zip", b"not a real zip")
        for sound in ("Effect_Tick.ogg", "KeypressStandard.ogg", "Unknown.ogg"):
            zf.writestr(f"system/media/audio/ui/{sound}", b"OggS")
        zf.writestr("system/media/wallpaper/wallpaper.png", b"\x89PNG")
    return path


def test_apply_assets_copies_fonts(tmp_path):
    assets = make_assets_zip(tmp_path / "a17.zip")
    tree = tmp_path / "system"
    (tree / "etc").mkdir(parents=True)
    report = theme.apply_assets(assets, tree, generate_animation=True)
    assert (tree / "fonts/RobotoFlex-Regular.ttf").exists()
    assert any(f["file"] == "fonts/RobotoFlex-Regular.ttf" for f in report.fonts)


def test_broken_animation_from_assets_falls_back_to_generated(tmp_path):
    assets = make_assets_zip(tmp_path / "a17.zip")
    tree = tmp_path / "system"
    report = theme.apply_assets(assets, tree, generate_animation=True)
    assert report.boot_animation.get("generated") is True
    assert any("nieprawidłowy" in w for w in report.warnings)


def test_good_animation_from_assets_is_kept_verbatim(tmp_path):
    good = tmp_path / "good" / "system" / "media"
    theme.generate_bootanimation(tmp_path / "good" / "system", width=48, height=48,
                                 frames=3)
    assets = tmp_path / "a17.zip"
    with zipfile.ZipFile(assets, "w") as zf:
        zf.writestr("system/fonts/RobotoFlex-Regular.ttf", b"\x00\x01\x00\x00font")
        zf.writestr("system/media/bootanimation.zip",
                    (good / "bootanimation.zip").read_bytes())
    tree = tmp_path / "system"
    report = theme.apply_assets(assets, tree, generate_animation=True)
    assert report.boot_animation.get("generated") is not True
    assert (tree / "media/bootanimation.zip").read_bytes() == \
           (good / "bootanimation.zip").read_bytes()


def test_only_known_ui_sounds_are_copied(tmp_path):
    assets = make_assets_zip(tmp_path / "a17.zip")
    tree = tmp_path / "system"
    report = theme.apply_assets(assets, tree, generate_animation=False)
    assert "Effect_Tick.ogg" in report.sounds
    assert "Unknown.ogg" not in report.sounds
    assert not (tree / "media/audio/ui/Unknown.ogg").exists()


def test_fonts_xml_is_patched_to_new_font(tmp_path):
    assets = make_assets_zip(tmp_path / "a17.zip")
    tree = tmp_path / "system"
    (tree / "etc").mkdir(parents=True)
    (tree / "etc/fonts.xml").write_text(
        '<?xml version="1.0"?>\n<familyset version="23">\n'
        '  <family name="sans-serif">\n'
        '    <font weight="400" style="normal">Roboto-Regular.ttf</font>\n'
        '  </family>\n'
        '  <family name="serif">\n'
        '    <font weight="400" style="normal">NotoSerif-Regular.ttf</font>\n'
        '  </family>\n</familyset>\n', encoding="utf-8")
    report = theme.apply_assets(assets, tree, generate_animation=False)
    assert report.fonts_xml_patched is True
    text = (tree / "etc/fonts.xml").read_text()
    assert "RobotoFlex-Regular.ttf" in text
    # the serif family must be untouched
    assert "NotoSerif-Regular.ttf" in text


def test_without_assets_it_still_produces_a_look(tmp_path):
    tree = tmp_path / "system"
    report = theme.apply_assets(None, tree, generate_animation=True)
    assert report.boot_animation.get("generated") is True
    assert any("--assets-from" in w for w in report.warnings)


# --------------------------------------------------------------------------
# overlays
# --------------------------------------------------------------------------

def test_overlay_sources_are_written(tmp_path):
    dest = tmp_path / "overlay"
    theme.write_overlay_sources(dest)
    manifest = (dest / "AndroidManifest.xml").read_text()
    assert 'android:targetPackage="android"' in manifest
    assert 'android:isStatic="true"' in manifest
    colors = (dest / "res/values/colors.xml").read_text()
    assert "system_accent1_500" in colors
    dimens = (dest / "res/values/dimens.xml").read_text()
    assert "config_roundedCornerRadius" in dimens


def test_install_overlays_requires_compiled_apks(tmp_path):
    tree = tmp_path / "system"
    report = theme.ThemeReport()
    theme.install_overlays(tmp_path / "missing", tree, report)
    assert any("aapt2" in w for w in report.warnings)
    assert report.overlays == []


def test_install_overlays_copies_apks(tmp_path):
    compiled = tmp_path / "compiled"
    compiled.mkdir()
    (compiled / "MysticalAosp17.apk").write_bytes(b"PK\x03\x04")
    tree = tmp_path / "system"
    report = theme.ThemeReport()
    theme.install_overlays(compiled, tree, report)
    assert (tree / "overlay/MysticalAosp17.apk").exists()
    assert report.overlays[0]["file"] == "overlay/MysticalAosp17.apk"
