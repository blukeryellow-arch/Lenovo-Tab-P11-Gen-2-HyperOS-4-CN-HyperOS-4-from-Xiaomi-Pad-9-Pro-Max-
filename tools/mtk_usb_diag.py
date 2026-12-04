#!/usr/bin/env python3
"""
mtk_usb_diag.py — USB / libusb diagnostic for MTKClient (BROM flashing).

Run this when MTKClient fails with:
    NotImplementedError: Operation not supported or unimplemented on this platform
    ... at usblib.py -> libusb_open / get_active_configuration

It checks, in order:
  1. Python version and pyusb import.
  2. Whether the bundled libusb DLL exists (mtkclient/Windows/libusb-1.0.dll).
  3. Whether the libusb backend loads and what it is.
  4. Whether ANY MediaTek USB device (VID 0x0E8D/0x1004/0x22d9/0x0FCE) is
     enumerable — i.e. whether the device is actually visible to libusb.
  5. Whether it can open the device.

It prints a clear verdict and the exact fix steps. No device is written to.

Usage:
    py mtk_usb_diag.py
    py mtk_usb_diag.py --mtk-dir "C:\\path\\to\\mtkclient"
"""

import argparse
import os
import sys

MTK_VID = [0x0E8D, 0x1004, 0x22d9, 0x0FCE]


def _try_open(dev, result):
    """Attempt to open a device. On BROM, set_configuration() may block,
    so callers run this in a thread with a timeout."""
    try:
        dev.set_configuration()
        result["cfg"] = dev.get_active_configuration()
    except Exception as e:
        result["err"] = e


def banner(title):
    print("\n" + "=" * 68)
    print(title)
    print("=" * 68)


def find_mtk_dir(explicit=None):
    candidates = []
    if explicit:
        candidates.append(explicit)
    candidates.append(os.getcwd())
    home = os.path.expanduser("~")
    if os.path.isdir(home):
        for d in os.listdir(home):
            full = os.path.join(home, d)
            if os.path.isdir(full) and "mtkclient" in d.lower():
                candidates.append(full)
                candidates.append(os.path.join(full, d))
    for c in candidates:
        if c and os.path.isfile(os.path.join(c, "mtk.py")):
            return os.path.abspath(c)
    return os.getcwd()


def main():
    ap = argparse.ArgumentParser(description="MTKClient USB/libusb diagnostic")
    ap.add_argument("--mtk-dir", help="Folder containing mtk.py")
    args = ap.parse_args()
    mtk_dir = find_mtk_dir(args.mtk_dir)
    print(f"MTKClient folder: {mtk_dir}")

    # ---- 1. Python ----
    banner("[1] Python environment")
    print(f"Python: {sys.version.split()[0]}  ({sys.executable})")
    print(f"Platform: {sys.platform}")

    # ---- 2. pyusb import ----
    banner("[2] pyusb import")
    try:
        import usb.core
        import usb.backend.libusb1
        import usb.backend.libusb0
        print("pyusb: OK (imported)")
    except ImportError as e:
        print(f"pyusb: MISSING — {e}")
        print("FIX: pip install pyusb   (then re-run)")
        return

    # ---- 3. Bundled libusb DLL ----
    banner("[3] Bundled libusb DLL (mtkclient/Windows)")
    is64 = (sys.maxsize > 2**32)
    dll_name = "libusb-1.0.dll" if is64 else "libusb32-1.0.dll"
    dll_dir = os.path.join(mtk_dir, "mtkclient", "Windows")
    dll_path = os.path.join(dll_dir, dll_name)
    if os.path.isfile(dll_path):
        print(f"FOUND: {dll_path}  ({os.path.getsize(dll_path)} B)")
    else:
        print(f"MISSING: {dll_path}")
        alt = os.path.join(dll_dir, "libusb32-1.0.dll")
        if os.path.isfile(alt):
            print(f"  (but found 32-bit: {alt})")
        print("FIX: the bundled libusb DLL is missing from mtkclient/Windows.")
        print("     Copy libusb-1.0.dll (64-bit) there from a working MTKClient,")
        print("     or reinstall MTKClient cleanly.")

    # ---- 4. libusb backend load ----
    banner("[4] libusb backend load")
    backend = usb.backend.libusb1.get_backend(find_library=lambda x: dll_path
                                              if os.path.isfile(dll_path)
                                              else dll_name)
    if backend is not None:
        print(f"libusb1 backend: OK  ({backend.lib})")
    else:
        print("libusb1 backend: FAILED to load")
        print("FIX: libusb-1.0.dll is missing or incompatible. See step 3.")

    # ---- 5. Enumerate MTK devices ----
    banner("[5] MediaTek USB device enumeration")
    if backend is None:
        print("Cannot enumerate — backend did not load. Fix step 3/4 first.")
    else:
        print("Scanning for MediaTek devices (VID 0x0E8D/0x1004/0x22d9/0x0FCE)...")
        try:
            devices = usb.core.find(find_all=True, backend=backend)
        except usb.core.USBError as exc:
            # Enumeration itself failed (e.g. "[Errno None] Other error").
            # This is almost always a broken/missing driver binding after a
            # reconnect — libusb cannot list devices at all.
            print(f"ENUMERATION FAILED: {type(exc).__name__}: {exc}")
            print("libusb could not even list USB devices. On Windows this "
                  "means the")
            print("Zadig libusb-win32 driver binding was lost (Windows "
                  "re-bound the")
            print("BROM device after a reconnect) or the libusb DLL is "
                  "broken.")
            print("FIX:")
            print("  1) Disconnect the phone's USB cable.")
            print("  2) Run Zadig: Options -> List All Devices -> select the "
                  "MediaTek")
            print("     BROM device (VID 0xE8D) -> Driver: libusbK -> "
                  "Replace Driver.")
            print("     (libusbK is the MOST STABLE choice here. libusb-win32 is")
            print("      notably flaky on Windows and a common cause of this")
            print("      intermittent '[Errno None] Other error'. libusbK is NOT")
            print("      WinUSB or UsbDk. Zadig installs the libusbk.dll it needs.)")
            print("  3) Reconnect the phone, re-enter BROM (testpoint), "
                  "and re-run this diagnostic.")
            print("Expected: FOUND 1 MediaTek device(s): VID:0xe8d PID:0x3")
            devices = None
        found = []
        if devices is None:
            print("No USB devices enumerable via libusb.")
        else:
            for dev in devices:
                if dev.idVendor in MTK_VID:
                    found.append(dev)
        if not found:
            print("NO MediaTek device found.")
            print("This means the phone is NOT visible to libusb in BROM.")
            print("CAUSES / FIXES:")
            print("  a) Phone not in BROM — press testpoint, wait 2-3s, retry.")
            print("  b) Wrong USB cable/port — use a direct, good cable.")
            print("  c) BROM device has no libusb driver — install it with Zadig:")
            print("       Options -> List All Devices -> select the MediaTek BROM")
            print("       device -> Driver: libusbK (preferred) or libusb-win32")
            print("       -> Replace Driver. libusbK is the most stable option.")
            print("  d) Driver bound to a kernel driver — Zadig replace resolves it.")
        else:
            print(f"FOUND {len(found)} MediaTek device(s):")
            for dev in found:
                print(f"  VID:{hex(dev.idVendor)} PID:{hex(dev.idProduct)} "
                      f"bus:{dev.bus} dev:{dev.address}")
                # Try to open it. On BROM devices set_configuration() can
                # BLOCK indefinitely, so run it in a thread with a timeout
                # and report the outcome without hanging the diagnostic.
                import threading

                result = {"cfg": None, "err": None}
                t = threading.Thread(target=_try_open, args=(dev, result),
                                     daemon=True)
                t.start()
                t.join(timeout=8)
                if t.is_alive():
                    print("    open: UNKNOWN — device open call BLOCKED "
                          "(common on BROM; MTKClient handles this).")
                    print("    -> Device IS visible; test with MTKClient printgpt.")
                elif result["err"] is not None:
                    print(f"    open: FAILED — {type(result['err']).__name__}: "
                          f"{result['err']}")
                    print("    FIX: install libusbK (preferred) or libusb-win32")
                    print("         driver via Zadig on this exact device")
                    print("         on this exact device (see above).")
                else:
                    cfg = result["cfg"]
                    print(f"    open: OK  (configuration {cfg.bConfigurationValue})")

    # ---- Verdict ----
    banner("VERDICT")
    print("If any step above shows MISSING/FAILED/NO device, follow the FIX")
    print("lines printed next to it. The typical root cause for 'Operation not")
    print("supported' is a missing libusb DLL or a BROM device without a")
    print("libusbK (preferred) or libusb-win32/WinUSB driver (fix with Zadig).")
    print("Re-run this diagnostic after each fix until every step is OK.")


if __name__ == "__main__":
    main()
