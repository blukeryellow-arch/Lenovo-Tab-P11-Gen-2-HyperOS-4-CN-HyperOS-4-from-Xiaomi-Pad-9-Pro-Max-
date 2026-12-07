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
