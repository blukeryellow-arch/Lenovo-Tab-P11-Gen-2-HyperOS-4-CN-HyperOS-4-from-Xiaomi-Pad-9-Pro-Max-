"""GSI inspection: the guard that keeps "looks like A17" from becoming "lies about A17".

A build for this project is *Android 13 framework + Android 17 visual assets*.
If someone feeds in an Android 17 GSI by mistake, the ROM would ship a framework
whose SDK does not match the vendor and the tablet would not boot. These tests
make that mistake impossible to miss.
"""

import zipfile

import pytest

from kx import gsi


def make_zip(path, sdk=33, release="13", gms=False, font="RobotoFlex-Regular.ttf",
             bootani=True, props_name="system/build.prop"):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(props_name,
                    f"ro.build.version.sdk={sdk}\n"
                    f"ro.build.version.release={release}\n"
                    "ro.build.id=TQ3A.230901.001\n"
                    "ro.build.type=userdebug\n"
                    "ro.build.fingerprint=google/aosp_arm64/aosp_arm64:"
                    f"{release}/TQ3A/eng.test:userdebug/test-keys\n"
                    "ro.build.version.security_patch=2026-11-05\n")
        if font:
            zf.writestr(f"system/fonts/{font}", b"\x00\x01\x00\x00font")
        if bootani:
            zf.writestr("system/media/bootanimation.zip", b"PK\x03\x04")
        if gms:
            zf.writestr("system/system_ext/priv-app/Phonesky/Phonesky.apk", b"x")
            zf.writestr("system/priv-app/PrebuiltGmsCore/PrebuiltGmsCore.apk", b"x")
    return path


def test_reads_api_level_and_release(tmp_path):
    info = gsi.inspect(make_zip(tmp_path / "a13.zip"))
    assert info.sdk == 33
    assert info.release == "13"
    assert info.api_name == "API 33 (Android 13)"
    assert info.build_id == "TQ3A.230901.001"


def test_detects_a17_font(tmp_path):
    info = gsi.inspect(make_zip(tmp_path / "a.zip"))
    assert info.font == "RobotoFlex-Regular.ttf"


def test_detects_gms_variant(tmp_path):
    info = gsi.inspect(make_zip(tmp_path / "gms.zip", gms=True))
    assert info.has_gms is True
    assert any("Phonesky" in m for m in info.gms_markers)


def test_aosp_variant_has_no_gms(tmp_path):
    info = gsi.inspect(make_zip(tmp_path / "aosp.zip"))
    assert info.has_gms is False
    assert info.gms_markers == []


def test_require_sdk_accepts_the_configured_base(tmp_path):
    gsi.require_sdk(gsi.inspect(make_zip(tmp_path / "a13.zip")), 33)  # must not raise


def test_require_sdk_rejects_a17_gsi(tmp_path):
    info = gsi.inspect(make_zip(tmp_path / "a17.zip", sdk=37, release="17"))
    with pytest.raises(gsi.GsiError, match="API 37"):
        gsi.require_sdk(info, 33)
    # the message must say what to do instead
    with pytest.raises(gsi.GsiError, match="Android 13"):
        gsi.require_sdk(info, 33)


def test_require_sdk_rejects_gms_build(tmp_path):
    info = gsi.inspect(make_zip(tmp_path / "a13gms.zip", gms=True))
    with pytest.raises(gsi.GsiError, match="GMS"):
        gsi.require_sdk(info, 33)


def test_non_zip_is_rejected(tmp_path):
    path = tmp_path / "system.img"
    path.write_bytes(b"\x00" * 100)
    with pytest.raises(gsi.GsiError, match="nie jest ZIP"):
        gsi.inspect(path)


def test_zip_without_build_prop_is_rejected(tmp_path):
    path = tmp_path / "random.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("hello.txt", "hi")
    with pytest.raises(gsi.GsiError, match="build.prop"):
        gsi.inspect(path)


def test_alternate_prop_locations_are_found(tmp_path):
    info = gsi.inspect(make_zip(tmp_path / "a.zip", props_name="system/system/build.prop"))
    assert info.sdk == 33


def test_cli_require_sdk_exit_code(tmp_path, capsys):
    from kx import cli
    bad = make_zip(tmp_path / "a17.zip", sdk=37, release="17")
    assert cli.main(["gsi", str(bad), "--require-sdk", "33"]) == 2
    good = make_zip(tmp_path / "a13.zip")
    assert cli.main(["gsi", str(good), "--require-sdk", "33"]) == 0


# --------------------------------------------------------------------------
# gdzie wziąć GSI bez GMS (dokumentacja Google kieruje na CI, nie na stronę z GMS)
# --------------------------------------------------------------------------

def test_ci_hint_points_at_the_release_branch():
    hint = gsi.ci_hint(33)
    assert hint["branch"] == "aosp-android13-gsi"
    assert hint["download"].startswith("https://ci.android.com/builds/branches/")
    assert "aosp_arm64-img" in hint["artifacts"]


def test_hint_text_mentions_img_and_apps_artifacts():
    text = gsi.hint_text(33)
    assert "aosp_arm64-img" in text
    assert "aosp_arm64-apps" in text
    assert "GMS" in text


def test_ci_hint_for_unknown_api_is_explicit():
    hint = gsi.ci_hint(99)
    assert hint["branch"] is None
    assert "brak znanej gałęzi" in hint["note"]


def test_cli_where_does_not_need_a_zip(capsys):
    from kx import cli

    assert cli.main(["gsi", "--where", "33"]) == 0
    out = capsys.readouterr().out
    assert "aosp-android13-gsi" in out


# --------------------------------------------------------------------------
# skrót `ci:<build>` — pełny URL bez kopiowania z dashboardu
# --------------------------------------------------------------------------

def test_ci_artifact_url_is_the_documented_layout():
    url = gsi.ci_artifact_url(17127869)
    assert url == ("https://ci.android.com/builds/submitted/17127869/"
                   "aosp_arm64-userdebug/latest/aosp_arm64-img-17127869.zip")
    assets = gsi.ci_artifact_url(17127869, "apps")
    assert assets.endswith("aosp_arm64-apps-17127869.zip")


def test_expand_ci_shortcuts():
    assert gsi.expand_ci("ci:17127869").endswith("-img-17127869.zip")
    assert gsi.expand_ci("ci:17127869@assets").endswith("-apps-17127869.zip")
    assert gsi.expand_ci("ci:/17127869/").endswith("-img-17127869.zip")


def test_expand_ci_leaves_plain_urls_alone():
    url = "https://example.com/gsis/a13.zip"
    assert gsi.expand_ci(url) == url
    assert gsi.expand_ci("") == ""


def test_expand_ci_rejects_a_non_numeric_build():
    with pytest.raises(gsi.GsiError, match="numer builda"):
        gsi.expand_ci("ci:latest")


def test_ci_artifact_url_rejects_unknown_kind():
    with pytest.raises(ValueError, match="nieznany rodzaj"):
        gsi.ci_artifact_url(1, "symbols")


def test_missing_file_says_so_instead_of_blaming_the_format(tmp_path):
    with pytest.raises(gsi.GsiError, match="nie ma takiego pliku"):
        gsi.inspect(tmp_path / "a13.zip")


def test_materialize_passes_local_paths_through(tmp_path):
    local = make_zip(tmp_path / "a13.zip")
    assert gsi.materialize(str(local), tmp_path / "cache") == local


def test_materialize_reuses_a_cached_download(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    cached = cache / "aosp_arm64-img-17127869.zip"
    cached.write_bytes(b"PK\x03\x04cached")

    def boom(*a, **k):
        raise AssertionError("nie powinno pobierać drugi raz")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert gsi.materialize("ci:17127869", cache) == cached


def test_inspect_accepts_a_ci_shortcut(tmp_path, monkeypatch):
    """`kx gsi ci:<build> --require-sdk 33` ma działać bez ręcznego pobierania."""
    import io

    payload = make_zip(tmp_path / "src.zip").read_bytes()

    class FakeResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda url, timeout=0: FakeResponse(payload))
    spec = gsi.materialize("ci:17127869", tmp_path / "cache")
    info = gsi.inspect(spec)
    assert info.sdk == 33
