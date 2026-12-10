"""Treble compatibility math — including the user's own HAL inventory.

These tests encode the correct model of Project Treble: a newer system image
runs on an older vendor image because VNDK ships *inside* the system and the
vendor only has to provide stable, versioned HALs. The vendor's SDK number is
not a boot blocker; the kernel and HAL coverage are.
"""

from pathlib import Path

import pytest

from kx import pipeline, treble

FIXTURE = Path(__file__).parent / "fixtures" / "tb350fu_lshal.txt"


@pytest.fixture()
def device():
    return pipeline.load_device("tb350fu")


@pytest.fixture()
def lshal_lines():
    return FIXTURE.read_text(encoding="utf-8").splitlines()


def test_android_17_boots_on_vendor_31_per_treble(device, lshal_lines):
    """The user's claim: SDK 37 on a vendor-31 device is what Treble is for."""
    verdict = treble.check(device, lshal_lines, target_api=37)
    assert verdict.allowed is True
    assert verdict.reasons == []


def test_vndk_is_not_treated_as_a_blocker(device, lshal_lines):
    verdict = treble.check(device, lshal_lines, target_api=37)
    text = " ".join(verdict.notes)
    assert "VNDK to część systemu" in text
    # and it must not be listed as a reason to refuse
    assert not any("VNDK" in r for r in verdict.reasons)


def test_too_old_kernel_is_refused(device, lshal_lines):
    old = {**device, "kernel": "4.19.x"}
    verdict = treble.check(old, lshal_lines, target_api=37)
    assert verdict.allowed is False
    assert any("jądro 4.19" in r for r in verdict.reasons)


def test_device_kernel_5_10_passes_the_bar(device):
    assert treble._version_tuple(device["kernel"]) >= (5, 4)


def test_page_size_note_points_at_the_4k_gsi(device, lshal_lines):
    verdict = treble.check(device, lshal_lines, target_api=37)
    assert any("4 KiB" in n and "16 KiB" in n for n in verdict.notes)


def test_removed_hidl_is_a_warning_not_a_blocker(device, lshal_lines):
    verdict = treble.check(device, lshal_lines, target_api=37)
    warnings = " ".join(verdict.warnings)
    assert "android.hardware.bluetooth::IBluetoothHci@1.0" in warnings
    assert "AIDL bluetooth 1" in warnings
    assert verdict.allowed is True


def test_missing_core_hal_blocks_boot(device):
    verdict = treble.check(device, ["android.hardware.audio@7.0::IDevicesFactory/default"],
                           target_api=37)
    assert verdict.allowed is False
    assert any("brak wymaganych HAL" in r for r in verdict.reasons)


def test_full_inventory_has_no_missing_core_hals(device, lshal_lines):
    hals = treble.parse_lshal(lshal_lines)
    assert treble._missing_core_hals(hals) == []
    present = {h.package for h in hals}
    for pkg in ("android.hardware.graphics.composer", "android.hardware.audio",
                "android.hardware.sensors", "android.hardware.health",
                "android.hardware.boot", "android.hardware.gatekeeper",
                "android.hardware.drm"):
        assert pkg in present, f"brak {pkg} w inwentarzu — fixture uszkodzony?"


def test_boot_only_hardware_is_declared(device, lshal_lines):
    verdict = treble.check(device, lshal_lines, target_api=37)
    text = " ".join(verdict.notes)
    assert "USB gadget" in text
    assert "dotyk/rysik" in text  # Lenovo touchscreen HAL


def test_mediatek_picture_quality_is_reported(device, lshal_lines):
    verdict = treble.check(device, lshal_lines, target_api=37)
    assert any("pq@2" in n for n in verdict.notes)


def test_parse_handles_hidl_and_aidl_forms():
    hals = treble.parse_lshal([
        "android.hardware.audio@7.0::IDevicesFactory/default",
        "android.hardware.vibrator.IVibrator/default",
        "vendor.mediatek.hardware.pq@2.15::IPictureQuality/default",
        "android.hardware.bluetooth@1.1::IBluetoothHci/slot1",
        "# komentarz",
        "",
    ])
    assert len(hals) == 4
    hidl = hals[0]
    assert (hidl.package, hidl.major, hidl.minor, hidl.flavor) == \
           ("android.hardware.audio", 7, 0, "hidl")
    assert hals[1].flavor == "aidl"
    assert hals[2].domain == "vendor"
    assert hals[3].instance == "slot1"


def test_vendor_api_below_minimum_is_refused(device):
    ancient = {**device, "verified": {**device["verified"], "vendorSdk": 25}}
    verdict = treble.check(ancient, None, target_api=37)
    assert verdict.allowed is False
    assert any("brak VNDK" in r or "vendor API 25" in r for r in verdict.reasons)


def test_non_arm64_device_is_refused(device):
    verdict = treble.check({**device, "abi": "armeabi-v7a"}, None, target_api=37)
    assert verdict.allowed is False
    assert any("arm64" in r for r in verdict.reasons)


def test_unknown_target_api_is_refused(device):
    verdict = treble.check(device, None, target_api=99)
    assert verdict.allowed is False
    assert any("nie jest w tabeli" in r for r in verdict.reasons)


def test_cli_treble_exit_code_reflects_verdict(capsys):
    from kx import cli
    assert cli.main(["treble", "--target-api", "37"]) == 0
    out = capsys.readouterr().out
    assert "TAK — powinno wstać" in out


# --------------------------------------------------------------------------
# oficjalne kryterium cross-version (strona Google o GSI)
# --------------------------------------------------------------------------

LD_CONFIG = Path(__file__).parent / "fixtures" / "tb350fu_ldconfig_vendor.txt"


def test_reads_vendor_section_isolated_true():
    info = treble.read_ldconfig_vendor(LD_CONFIG)
    assert info["found"] is True
    assert info["defaultIsolated"] is True
    assert info["vndkIsolated"] is True
    assert info["vndkApexVersions"] == ["31"]


def test_isolated_true_allows_any_newer_gsi(device, lshal_lines):
    verdict = treble.check(device, lshal_lines, target_api=37, ldconfig_path=LD_CONFIG)
    text = " ".join(verdict.notes)
    assert "namespace.default.isolated=true" in text
    assert "DOWOLNEJ nowszej wersji" in text
    assert verdict.allowed is True


def test_isolated_false_restricts_to_same_release(device, tmp_path, lshal_lines):
    restricted = tmp_path / "ld.config.txt"
    restricted.write_text("[vendor]\nnamespace.default.isolated = false\n"
                          "namespace.vndk.isolated = true\n")
    verdict = treble.check(device, lshal_lines, target_api=37,
                           ldconfig_path=restricted)
    warnings = " ".join(verdict.warnings)
    assert "namespace.default.isolated=false" in warnings
    assert "tej samej wersji" in warnings


def test_profile_value_is_used_when_ldconfig_is_absent(device, lshal_lines):
    """Profil przechowuje zweryfikowany fakt, więc brak pliku nie jest blokerem."""
    verdict = treble.check(device, lshal_lines, target_api=37,
                           ldconfig_path="/nonexistent/ld.config.txt")
    assert not any("nie mogę potwierdzić" in w for w in verdict.warnings)


def test_no_ldconfig_and_no_profile_fact_is_flagged(device, lshal_lines):
    """Bez żadnego źródła trzeba to głośno powiedzieć, a nie zakładać."""
    bare = {**device, "verified": {k: v for k, v in device["verified"].items()
                                   if k != "vendorNamespaceIsolated"}}
    verdict = treble.check(bare, lshal_lines, target_api=37,
                           ldconfig_path="/nonexistent/ld.config.txt")
    assert any("nie mogę potwierdzić cross-version" in w for w in verdict.warnings)


def test_profile_records_the_verified_fact(device):
    assert device["verified"]["vendorNamespaceIsolated"] is True
    assert "ld.config.txt" in device["verified"]["vendorNamespaceSource"]


def test_official_flash_notes_cover_space_workaround():
    notes = " ".join(treble.official_flash_notes())
    assert "delete-logical-partition product_a" in notes
    assert "fastbootd" in notes or "reboot fastboot" in notes
    assert "rollback" in notes.lower() or "stock" in notes


def test_default_target_api_is_the_project_base(device, lshal_lines):
    """`kx treble` bez argumentów ma odpowiadać na pytanie o BAZĘ projektu (33),
    a nie o hipotetyczne API 37 — inaczej output mówi o czymś, czego nie budujemy."""
    from kx import cli

    parsed = cli.build_parser().parse_args(["treble"])
    assert parsed.target_api == device["verified"]["sdk"] == 33


def test_vndk_note_matches_the_target_api(device, lshal_lines):
    a13 = treble.check(device, lshal_lines, target_api=33, ldconfig_path=LD_CONFIG)
    a17 = treble.check(device, lshal_lines, target_api=37, ldconfig_path=LD_CONFIG)
    assert any("dla Androida 33" in n and "VNDK" in n for n in a13.notes)
    assert any("dla Androida 37" in n for n in a17.notes)
    # zdanie o "A14 wbudowany" nie może się pojawić przy pytaniu o A13
    assert not any("od A14" in n for n in a13.notes)
