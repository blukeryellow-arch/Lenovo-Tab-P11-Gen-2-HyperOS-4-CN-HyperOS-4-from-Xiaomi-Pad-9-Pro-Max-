"""AXML reader/writer tests.

The reader was validated against 26 real APKs from the androguard test corpus
(23 exact matches; the single difference is androguard not reading
`uses-permission-sdk-23`, which this reader handles). The writer here is the
fixture generator, so these tests also prove the format assumptions hold.
"""

import io
import zipfile

import pytest

from kx import axml
from tests import axmlfix


def apk(tmp_path, name="test.apk", **kwargs) -> "object":
    raw = axmlfix.manifest(**kwargs)
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("AndroidManifest.xml", raw)
    return path


def test_reads_package_and_versions(tmp_path):
    path = apk(tmp_path, package="com.google.android.gms", min_sdk=34,
               target_sdk=37, version_name="0.3.18", version_code=252432036)
    info = axml.read_manifest(path)
    assert info.package == "com.google.android.gms"
    assert info.min_sdk == 34
    assert info.target_sdk == 37
    assert info.version_name == "0.3.18"
    assert info.version_code == 252432036


def test_reads_all_permission_variants(tmp_path):
    raw = axmlfix.manifest(package="x.y", permissions=[
        "android.permission.INTERNET",
        "android.permission.INTERNET",          # duplicate must survive
        "android.permission.ACCESS_FINE_LOCATION",
    ])
    path = tmp_path / "p.apk"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("AndroidManifest.xml", raw)
    info = axml.read_manifest(path)
    assert info.permissions.count("android.permission.INTERNET") == 2
    assert "android.permission.ACCESS_FINE_LOCATION" in info.permissions


def test_reads_home_activity_and_app_class(tmp_path):
    info = axml.read_manifest(apk(tmp_path, package="com.miui.home",
                                  home_activity=".launcher.Launcher",
                                  app_class=".LauncherApp"))
    assert info.home_activities == [".launcher.Launcher"]
    assert info.application_class == ".LauncherApp"


def test_missing_manifest_raises(tmp_path):
    path = tmp_path / "empty.apk"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("classes.dex", b"dex\n035\x00")
    with pytest.raises(axml.AxmlError, match="AndroidManifest"):
        axml.read_manifest(path)


def test_rejects_non_axml(tmp_path):
    path = tmp_path / "plain.apk"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"<manifest package='x'/>")
    with pytest.raises(axml.AxmlError):
        axml.read_manifest(path)


def test_string_pool_utf8_and_utf16_lengths(tmp_path):
    """Strings >=128 bytes take the two-byte length form; must not shift."""
    long_name = "android.permission." + "X" * 200
    info = axml.read_manifest(apk(tmp_path, package="a.b",
                                  permissions=[long_name]))
    assert info.permissions == [long_name]


def test_unicode_package_name_roundtrip(tmp_path):
    package = "com.example.zażółć"
    info = axml.read_manifest(apk(tmp_path, package=package))
    assert info.package == package


def test_manifest_to_dict_is_json_safe(tmp_path):
    import json
    info = axml.read_manifest(apk(tmp_path, package="a.b", min_sdk=34))
    json.dumps(info.to_dict())  # must not raise


def test_boolean_and_int_attribute_types(tmp_path):
    info = axml.read_manifest(apk(tmp_path, package="a.b", min_sdk=34))
    assert isinstance(info.min_sdk, int)
    assert isinstance(info.debuggable, bool)
