"""microG installation tests (offline, no network)."""

import zipfile
from pathlib import Path

import pytest

from kx import microg
from tests import axmlfix

GMS_PERMS = [
    "android.permission.ACCESS_FINE_LOCATION",
    "android.permission.ACCESS_COARSE_LOCATION",
    "android.permission.INTERNET",
    "android.permission.RECEIVE_BOOT_COMPLETED",
    "com.google.android.gms.permission.AD_ID",
    "android.permission.READ_PHONE_STATE",
]


def make_apk(path: Path, package: str, perms=None, min_sdk=34, version="0.3.18"):
    raw = axmlfix.manifest(package=package, min_sdk=min_sdk, target_sdk=37,
                           version_name=version, version_code=252432036,
                           permissions=perms if perms is not None else GMS_PERMS)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("AndroidManifest.xml", raw)
        zf.writestr("classes.dex", b"dex\n035\x00")
    return path


@pytest.fixture()
def offline_dir(tmp_path):
    src = tmp_path / "offline"
    make_apk(src / "GmsCore.apk", "com.google.android.gms")
    make_apk(src / "GsfProxy.apk", "com.google.android.gsf", perms=[])
    make_apk(src / "FakeStore.apk", "com.android.vending", perms=[])
    return src


@pytest.fixture()
def system_tree(tmp_path):
    root = tmp_path / "system"
    (root / "etc").mkdir(parents=True)
    return root


def test_offline_fetch_reports_real_metadata(offline_dir):
    packages = microg.fetch_all(offline_dir.parent / "cache", offline_dir=str(offline_dir))
    assert set(packages) == {"com.google.android.gms", "com.google.android.gsf",
                             "com.android.vending"}
    gms = packages["com.google.android.gms"]
    assert gms.version_name == "0.3.18"
    assert gms.min_sdk == 34
    assert len(gms.permissions) == len(GMS_PERMS)
    assert len(gms.sha256) == 64


def test_install_places_apks_in_priv_app(offline_dir, system_tree):
    packages = microg.fetch_all(offline_dir.parent / "cache", offline_dir=str(offline_dir))
    report = microg.install(packages, system_tree, device_sdk=37)
    assert (system_tree / "priv-app/GmsCore/GmsCore.apk").exists()
    assert (system_tree / "priv-app/GsfProxy/GsfProxy.apk").exists()
    assert (system_tree / "priv-app/FakeStore/FakeStore.apk").exists()
    assert report["privappXml"] == "etc/permissions/privapp-permissions-microg.xml"


def test_privapp_allowlist_contains_every_permission(offline_dir, system_tree):
    packages = microg.fetch_all(offline_dir.parent / "cache", offline_dir=str(offline_dir))
    microg.install(packages, system_tree, device_sdk=37)
    xml = (system_tree / "etc/permissions/privapp-permissions-microg.xml").read_text()
    for perm in GMS_PERMS:
        assert perm in xml
    assert 'package="com.google.android.gms"' in xml


def test_default_permissions_only_for_runtime_perms(offline_dir, system_tree):
    packages = microg.fetch_all(offline_dir.parent / "cache", offline_dir=str(offline_dir))
    microg.install(packages, system_tree, device_sdk=37)
    xml = (system_tree / "etc/default-permissions/microg-permissions.xml").read_text()
    # location and phone state are runtime permissions -> granted by default
    assert "ACCESS_FINE_LOCATION" in xml
    assert "READ_PHONE_STATE" in xml
    # INTERNET is install-time, it must never show up as a default grant
    assert "android.permission.INTERNET" not in xml


def test_install_refuses_too_new_apk(offline_dir, system_tree, tmp_path):
    src = tmp_path / "newer"
    make_apk(src / "GmsCore.apk", "com.google.android.gms", min_sdk=40)
    make_apk(src / "GsfProxy.apk", "com.google.android.gsf", perms=[])
    make_apk(src / "FakeStore.apk", "com.android.vending", perms=[])
    packages = microg.fetch_all(tmp_path / "cache2", offline_dir=str(src))
    with pytest.raises(microg.MicrogError, match="minSdk 40"):
        microg.install(packages, system_tree, device_sdk=37)


def test_fetch_rejects_wrong_package(offline_dir, tmp_path):
    src = tmp_path / "wrong"
    make_apk(src / "GmsCore.apk", "com.example.notgms")
    make_apk(src / "GsfProxy.apk", "com.google.android.gsf", perms=[])
    make_apk(src / "FakeStore.apk", "com.android.vending", perms=[])
    with pytest.raises(microg.MicrogError, match="zawiera pakiet"):
        microg.fetch_all(tmp_path / "cache3", offline_dir=str(src))


def test_verify_flags_missing_package(offline_dir, system_tree):
    packages = microg.fetch_all(offline_dir.parent / "cache", offline_dir=str(offline_dir))
    microg.install(packages, system_tree, device_sdk=37)
    assert microg.verify(system_tree, packages) == []
    (system_tree / "priv-app/FakeStore/FakeStore.apk").unlink()
    problems = microg.verify(system_tree, packages)
    assert any("FakeStore" in p for p in problems)


def test_verify_flags_missing_allowlist(offline_dir, system_tree):
    packages = microg.fetch_all(offline_dir.parent / "cache", offline_dir=str(offline_dir))
    microg.install(packages, system_tree, device_sdk=37)
    (system_tree / "etc/permissions/privapp-permissions-microg.xml").unlink()
    assert any("privapp-permissions" in p
               for p in microg.verify(system_tree, packages))


def test_marker_file_records_provenance(offline_dir, system_tree):
    import json
    packages = microg.fetch_all(offline_dir.parent / "cache", offline_dir=str(offline_dir))
    microg.install(packages, system_tree, device_sdk=37)
    marker = json.loads((system_tree / "etc/mystical/microg.json").read_text())
    assert marker["edition"] == "aosp17-microg"
    assert len(marker["packages"]) == 3
    assert all(len(p["sha256"]) == 64 for p in marker["packages"])
