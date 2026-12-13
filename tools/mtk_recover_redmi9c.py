#!/usr/bin/env python3
"""
mtk_recover_redmi9c.py — guided, robust recovery/flash tool for the
Redmi 9C (MT6765 / Helio P35/G35, hwcode 0x766) via MTKClient + BROM.

This tool bakes in the hard-won fixes from the recovery session so that the
flash actually works, instead of silently no-op'ing:

  1. Argument placement.  mtk.py uses argparse with a base parser shared by
     the main parser and subparsers.  Options placed BEFORE the subcommand
     (e.g. `mtk.py --loader X w ...`) are silently DROPPED (the subparser
     overwrites the namespace with defaults of None).  So --preloader,
     --loader AND --auth are appended AFTER the subcommand and its
     positionals.  This was the root cause of "No preloader given" and the
     loader being auto-detected (MTK_DA_V5.bin) instead of the user's DA.

  2. DAA / auth.  This device has DAA enabled (SBC/SLA/DAA enabled, mem
     read/write auth, cmd 0xC8 blocked).  SOME DA loaders need
     `--auth auth_sv5.auth` and then fail with:
       xread error: unpack requires a buffer of 12 bytes
       Error jumping to DA: -1
       Failed to upload da.
     BUT a "no-auth" DA (e.g. MTK_AllInOne_DA.bin from a community
     "NO AUTH" pack) does NOT need --auth — it is optional. The tool detects
     the loader name and only warns if a non-no-auth loader is used without
     auth. The DA+preloader+auth should come from ONE pack for this device.

  3. log_channel patch.  Auto-patches mtkclient's
     Library/DA/xflash/xflash_lib.py setup_env() log_channel = 1 -> 0, which
     stabilises the DA handshake on MT6765 (see bkerler/mtkclient #379).
     Idempotent: it only changes it if it is still 1.

  4. USB stability.  libusb-win32 is flaky on Windows and causes the
     intermittent "[Errno None] Other error" during enumeration.  The tool
     checks for a visible MediaTek device and, if absent, tells you to use
     Zadig -> libusbK (NOT WinUSB/UsbDk) and re-enter BROM.

  5. Enforced flash order: vbmeta -> dtbo -> boot -> vendor -> system ->
     odm -> product -> recovery (only those with an image present).  boot
     + dtbo are the critical pieces that get the phone OUT of BROM.

  6. Clear error detection: xread / auth / USB / EMI / DA-sync failures each
     print the exact fix instead of a cryptic traceback.

Usage examples:
    py mtk_recover_redmi9c.py --mtk-dir "C:\\mtkclient" \
        --preloader "C:\\mtkclient\\preloader_k65v1_64_bsp.bin" \
        --loader   "C:\\mtkclient\\mtkclient\\Loader\\MTK_DA_V5.bin" \
        --auth     "C:\\mtkclient\\auth_sv5.auth" \
        --images   "C:\\redmi9c_stock"

    # erase user data as well
    py mtk_recover_redmi9c.py ... --erase-data

    # dry run: print the plan, execute nothing
    py mtk_recover_redmi9c.py ... --dry-run
"""

import argparse
import os
import re
import subprocess
import sys

# Partitions flashed, in the enforced order.  boot/dtbo are what pull the
# phone out of BROM; vendor/system complete the system.  Only images that
# actually exist in --images are flashed.
FLASH_ORDER = ["vbmeta", "dtbo", "boot", "vendor", "system",
               "odm", "product", "recovery"]

# Markers that tell us a step actually worked vs. failed.
DA_SYNC_OK = "Successfully received DA sync"
XREAD_ERR = "xread error"
AUTH_REQ = "Auth file is required"
USB_ERR_MARKERS = ["[Errno None] Other error", "USBError",
                   "libusb_get_device_list", "Operation not supported",
                   "NotImplementedError"]
# mtkclient prints these when it could NOT establish a DA session
# (even though the exit code may be 0). They mean the operation did not run.
CONN_ERR_MARKERS = ["fuse library not installed",
                    "Please disconnect, start mtkclient and reconnect",
                    "DaHandler - Please disconnect"]


def looks_like_connection_failure(out):
    return any(m in out for m in CONN_ERR_MARKERS)


def log(msg):
    print(msg, flush=True)


def hr(title):
    log("")
    log("=" * 72)
    log(title)
    log("=" * 72)


# --------------------------------------------------------------------------- #
#  MTKClient discovery & patching
# --------------------------------------------------------------------------- #
def find_mtk_dir(explicit=None):
    if explicit:
        return os.path.abspath(explicit)
    here = os.path.dirname(os.path.abspath(__file__))
    # tools/ -> repo root, look for a bundled mtkclient, else ask
    for cand in [here, os.path.dirname(here), os.getcwd()]:
        if os.path.isfile(os.path.join(cand, "mtk.py")):
            return cand
    return None


# --------------------------------------------------------------------------- #
#  Auto-discovery: so the user does not have to type every path.
#  Looks in mtk_dir (and a few subfolders) for known filenames.
# --------------------------------------------------------------------------- #
def _walk_bin_files(root, depth=3):
    """Yield (abspath, size) for *.bin files within `depth` levels of root."""
    root = os.path.abspath(root)
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        depth_levels = 0 if rel == "." else rel.count(os.sep) + 1
        if depth_levels >= depth:
            dirnames[:] = []
            continue
        for fn in filenames:
            if fn.lower().endswith((".bin", ".auth")):
                full = os.path.join(dirpath, fn)
                try:
                    out.append((full, os.path.getsize(full)))
                except OSError:
                    pass
    return out


def find_preloader(mtk_dir):
    """Find a preloader .bin. Returns (path, msg) or (None, reason).

    Prefers the largest plausible file (a real MT6765 preloader is ~240 KB).
    Warns about undersized/duplicate candidates so a bad preloader is not
    silently used.
    """
    cands = [p for p, s in _walk_bin_files(mtk_dir)
             if os.path.basename(p).lower().startswith("preloader")]
    if not cands:
        return None, "no preloader_*.bin found under the mtkclient folder"
    # dedupe by basename (same file copied into subfolders)
    by_name = {}
    for p in cands:
        by_name.setdefault(os.path.basename(p), []).append(p)
    valid = []
    tiny = []
    for name, paths in by_name.items():
        # pick the largest copy of each name
        best = max(paths, key=lambda x: _safe_size(x))
        sz = _safe_size(best)
        if sz < 100 * 1024:   # real preloader is ~240 KB; tiny = corrupt/wrong
            tiny.append((best, sz))
        else:
            valid.append((best, sz))
    if tiny:
        log("  [note] found undersized preloader(s) (likely wrong/corrupt),")
        log("         ignoring them:")
        for p, sz in tiny:
            log(f"         - {os.path.basename(p)} ({sz} B)")
    if not valid:
        return None, ("only undersized preloader(s) found — a real MT6765 "
                      "preloader is ~240 KB. Provide --preloader explicitly.")
    # if several valid, pick the largest and warn about the rest
    valid.sort(key=lambda x: x[1], reverse=True)
    chosen = valid[0][0]
    if len(valid) > 1:
        log("  [note] multiple valid preloaders found; using the largest:")
        log(f"         {os.path.basename(chosen)}")
        for p, sz in valid[1:]:
            log(f"         (other: {os.path.basename(p)} {sz} B)")
    return chosen, f"auto-found preloader: {chosen}"


def find_loader(mtk_dir):
    """Find a DA loader .bin. Returns (path, msg) or (None, reason)."""
    cands = [p for p, s in _walk_bin_files(mtk_dir)
             if os.path.basename(p).lower().endswith(".bin")]
    if not cands:
        return None, "no loader .bin found under the mtkclient folder"
    by_name = {os.path.basename(p): p for p in cands}
    # priority: AllInOne / noauth / DA_mt_6765 family first
    def rank(name):
        n = name.lower()
        for key, w in (("mtk_allinone_da", 0), ("noauth", 1), ("da_mt_", 2),
                       ("mtk_da", 3), ("da_", 4)):
            if key in n:
                return w
        return 5
    ranked = sorted(by_name.keys(), key=rank)
    if rank(ranked[0]) == 5:
        # nothing obviously a DA loader
        return None, ("found .bin files but none looks like a DA loader "
                      "(MTK_AllInOne_DA.bin / DA_mt_*.bin). "
                      "Provide --loader explicitly.")
    chosen = by_name[ranked[0]]
    return chosen, f"auto-found DA loader: {chosen}"


def find_auth(mtk_dir):
    """Find an auth file. Returns (path, msg) or (None, reason)."""
    cands = [p for p, s in _walk_bin_files(mtk_dir)
             if p.lower().endswith(".auth")]
    if not cands:
        return None, "no *.auth file found (only needed for DAA-locked DA)"
    by_name = {os.path.basename(p): p for p in cands}
    for prefer in ("auth_sv5.auth", "auth_sv2.auth", "auth.auth"):
        if prefer in by_name:
            return by_name[prefer], f"auto-found auth: {by_name[prefer]}"
    p = sorted(by_name.values())[0]
    return p, f"auto-found auth: {p}"


def find_images(mtk_dir, cwd):
    """Find a folder containing ROM .img files. Returns (path, msg) or (None, msg)."""
    roots = []
    for d in [cwd, mtk_dir, os.path.join(mtk_dir, "rom"),
              os.path.join(mtk_dir, "images"), os.path.join(mtk_dir, "stock"),
              os.path.join(mtk_dir, "firmware")]:
        if d and os.path.isdir(d) and d not in roots:
            roots.append(d)
    for d in roots:
        imgs = [f for f in os.listdir(d) if f.lower().endswith(".img")]
        if imgs:
            return d, f"auto-found images folder: {d} ({len(imgs)} .img)"
    return None, ("no folder with .img files found. Put boot.img/dtbo.img/"
                  "vbmeta.img/... in a folder and pass --images, or add it "
                  "into the mtkclient folder.")


def _safe_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def auto_patch_logchannel(mtk_dir):
    """Patch xflash_lib.py setup_env() log_channel = 1 -> 0 (idempotent).

    Returns (changed: bool, msg: str).
    """
    rel = os.path.join("mtkclient", "Library", "DA", "xflash", "xflash_lib.py")
    path = os.path.join(mtk_dir, rel)
    if not os.path.isfile(path):
        # maybe mtk.py is directly in mtk_dir (no mtkclient subfolder)
        alt = os.path.join(mtk_dir, "Library", "DA", "xflash", "xflash_lib.py")
        if os.path.isfile(alt):
            path = alt
        else:
            return False, f"xflash_lib.py not found under {mtk_dir} (skip patch)"
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            data = f.read()
    except OSError as e:
        return False, f"cannot read {path}: {e}"

    if "log_channel = 1" not in data:
        if "log_channel = 0" in data:
            return False, "already patched (log_channel = 0)"
        return False, "log_channel marker not found (skip patch)"

    data2 = data.replace("log_channel = 1", "log_channel = 0", 1)
    try:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(data2)
    except OSError as e:
        return False, f"cannot write {path}: {e}"
    return True, f"patched {path}: log_channel 1 -> 0"


# --------------------------------------------------------------------------- #
#  Command building (CRITICAL: options AFTER the subcommand)
# --------------------------------------------------------------------------- #
def build_cmd(mtk_dir, sub_args, preloader, loader, auth, py_exe=None):
    """Build a full mtk.py command.

    sub_args: list like ["w", "boot", "boot.img"] or ["printgpt"] or ["reset"].
    Options --preloader/--loader/--auth are appended AFTER sub_args so
    argparse actually keeps them (see module docstring point 1).
    """
    py = py_exe or (sys.executable or "py")
    cmd = [py, os.path.join(mtk_dir, "mtk.py")] + list(sub_args)
    if preloader and os.path.isfile(preloader):
        cmd += ["--preloader", os.path.abspath(preloader)]
    else:
        log(f"  [warn] preloader not found, omitting --preloader: {preloader}")
    if loader and os.path.isfile(loader):
        cmd += ["--loader", os.path.abspath(loader)]
    else:
        log(f"  [warn] DA loader not found, omitting --loader: {loader}")
    if auth and os.path.isfile(auth):
        cmd += ["--auth", os.path.abspath(auth)]
    elif auth:
        log(f"  [warn] auth file not found, omitting --auth: {auth}")
    return cmd


def run_cmd(label, cmd, timeout=300):
    """Run a command, capture output, return (rc, output)."""
    log(f"\n>>> {label}")
    log("$ " + " ".join(cmd))
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True,
                              timeout=timeout)
        out = proc.stdout or ""
        log(out.rstrip() if out else "(no output)")
        log(f"[{label} exit code {proc.returncode}]")
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        log(f"!! TIMEOUT after {timeout}s — {label} did not finish.")
        log("   The DA/EMI handshake hung. Disconnect USB, re-enter BROM, retry.")
        return -999, ""
    except OSError as e:
        log(f"!! could not run command: {e}")
        return -1, str(e)


def classify_error(out):
    """Return a human-readable diagnosis + fix for known failures."""
    if looks_like_connection_failure(out):
        return ("mtkclient did not establish a DA session. It printed the\n"
                "  'fuse library not installed' (a harmless FUSE warning) and\n"
                "  'Please disconnect, start mtkclient and reconnect' banner.\n"
                "  The operation did NOT run, even though exit code was 0.\n"
                "  Root cause (v2.1.4.1): when the device is ALREADY plugged in\n"
                "  when mtkclient starts, cdc.connect() returns True, so\n"
                "  preloader.init() (the BROM handshake) is SKIPPED and\n"
                "  target_config stays None.\n"
                "  Fix:\n"
                "   1. UNPLUG the device before starting mtkclient.\n"
                "   2. Start mtkclient (this tool). cdc.connect() returns False\n"
                "      and preloader.init() enters its wait loop.\n"
                "   3. PLUG the USB / re-enter BROM (vol+/vol- held, insert USB,\n"
                "      release on detection) DURING the DA sync step, while\n"
                "      mtkclient waits. It will catch the handshake.\n"
                "  The libusb driver (libusbK or libusb-win32) is NOT the cause")
    if XREAD_ERR in out or "Failed to upload da" in out:
        return ("DA did not complete the xflash handshake (xread error).\n"
                "  Causes to check, in order:\n"
                "   1. USB/link instability -> Zadig -> libusbK, re-enter BROM.\n"
                "   2. If your DA loader is DAA-locked (not a no-auth DA),\n"
                "      it needs auth -> add --auth <path>\\auth_sv5.auth.\n"
                "   3. Preloader and DA must come from the SAME pack\n"
                "      (mixed retail/other source -> EMI mismatch).\n"
                "  If you already use MTK_AllInOne_DA.bin (no-auth) and still\n"
                "  fail, it is almost always USB or a preloader/DA mismatch.")
    if AUTH_REQ in out:
        return ("MTKClient reports an auth file is required (DAA enabled).\n"
                "  Fix: pass --auth <path to auth_sv5.auth> for MT6765.")
    for m in USB_ERR_MARKERS:
        if m in out:
            return ("USB/libusb error — the device was not enumerated/opened.\n"
                    "  Fix: Zadig -> Options -> List All Devices -> MediaTek BROM\n"
                    "  (VID 0xE8D) -> Driver: libusbK -> Replace Driver. Re-enter\n"
                    "  BROM (testpoint / vol+vol-) and retry. libusb-win32 is flaky\n"
                    "  and causes intermittent '[Errno None] Other error'.")
    if "Emi data NOT accepted" in out or "No preloader given" in out:
        return ("EMI/DRAM rejection — the preloader's EMI does not match the DA.\n"
                "  Fix: use the preloader from the SAME pack as the DA (Redmi 9C\n"
                "  engineering/service firmware), not a mixed retail/other source.")
    return None


# --------------------------------------------------------------------------- #
#  USB pre-check
# --------------------------------------------------------------------------- #
def check_usb(mtk_dir):
    """Quick check whether a MediaTek BROM device is enumerable via libusb.

    Returns True if found (and prints the device), False otherwise.
    Never raises — on any error it prints guidance and returns False.
    """
    hr("[USB] Checking for a visible MediaTek device")
    dll = None
    dll_dir = os.path.join(mtk_dir, "mtkclient", "Windows")
    if not os.path.isdir(dll_dir):
        dll_dir = os.path.join(mtk_dir, "Windows")
    for name in ("libusb-1.0.dll", "libusb32-1.0.dll"):
        p = os.path.join(dll_dir, name)
        if os.path.isfile(p):
            dll = p
            break
    try:
        import usb.core  # type: ignore
        import usb.backend.libusb1  # type: ignore
    except ImportError:
        log("pyusb not importable here — run the check inside the mtkclient env.")
        log("  (or just run mtk_usb_diag.py)")
        return False

    try:
        if dll and os.path.isfile(dll):
            backend = usb.backend.libusb1.get_backend(
                find_library=lambda x: dll)
        else:
            backend = usb.backend.libusb1.get_backend()
        if backend is None:
            log("libusb backend failed to load (missing libusb-1.0.dll?).")
            return False
        devs = usb.core.find(find_all=True, backend=backend)
        if devs is None:
            log("No USB devices enumerable via libusb.")
            return False
        found = [d for d in devs
                 if getattr(d, "idVendor", None) in
                 (0x0E8D, 0x1004, 0x22d9, 0x0FCE)]
        if not found:
            log("NO MediaTek device found.")
            log("  -> Phone not in BROM, bad cable/port, or driver issue.")
            log("  -> Zadig -> List All Devices -> MediaTek BROM (0xE8D) ->")
            log("     Driver: libusbK -> Replace Driver; then re-enter BROM.")
            return False
        for d in found:
            log(f"  FOUND MediaTek device VID:{hex(d.idVendor)} "
                f"PID:{hex(d.idProduct)}")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"Enumeration failed: {type(e).__name__}: {e}")
        log("  -> This is the intermittent libusb-win32 error. Use Zadig and")
        log("     install libusbK (NOT WinUSB/UsbDk), then re-enter BROM.")
        return False


# --------------------------------------------------------------------------- #
#  Main
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(
        description="Guided Redmi 9C (MT6765) BROM recovery/flash via MTKClient")
    ap.add_argument("--mtk-dir", help="Folder containing mtk.py")
    ap.add_argument("--preloader", help="preloader_*.bin path")
    ap.add_argument("--loader", help="DA loader .bin path (MTK_DA_V5.bin or pack DA)")
    ap.add_argument("--auth", help="auth_sv5.auth path (REQUIRED for DAA devices)")
    ap.add_argument("--images", help="Folder containing the image files")
    ap.add_argument("--parts", help="Comma-separated partitions to flash "
                                     "(default: full set in order)")
    ap.add_argument("--erase-data", action="store_true",
                    help="Erase userdata and cache before flashing")
    ap.add_argument("--reset", action="store_true", default=True,
                    help="Run 'reset' at the end (default: on)")
    ap.add_argument("--no-reset", dest="reset", action="store_false")
    ap.add_argument("--skip-usb-check", action="store_true")
    ap.add_argument("--skip-patch", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="Print the plan and exit without executing")
    ap.add_argument("--timeout", type=int, default=300,
                    help="Per-command timeout seconds (default 300)")
    args = ap.parse_args()

    hr("Redmi 9C (MT6765) BROM recovery — MTKClient")

    # ---- locate mtkclient ----
    mtk_dir = find_mtk_dir(args.mtk_dir)
    if not mtk_dir or not os.path.isfile(os.path.join(mtk_dir, "mtk.py")):
        log("ERROR: could not find mtk.py. Pass --mtk-dir pointing to the folder")
        log("       that contains mtk.py (the mtkclient root).")
        return 2
    log(f"MTKClient folder: {mtk_dir}")

    # ---- auto-discover files if not given explicitly ----
    if not args.preloader or not args.loader or not args.auth or not args.images:
        hr("[auto] Looking for files in the mtkclient folder")
    if not args.preloader:
        args.preloader, msg = find_preloader(mtk_dir)
        log(msg if args.preloader else "WARNING: " + msg)
    if not args.loader:
        args.loader, msg = find_loader(mtk_dir)
        log(msg if args.loader else "WARNING: " + msg)
    if not args.auth:
        args.auth, msg = find_auth(mtk_dir)
        log(msg if args.auth else "  (no auth found — ok if DA is no-auth)")
    if not args.images:
        args.images, msg = find_images(mtk_dir, os.getcwd())
        log(msg if args.images else "WARNING: " + msg)

    # ---- validate inputs ----
    for name, path in (("preloader", args.preloader), ("loader", args.loader),
                       ("auth", args.auth), ("images", args.images)):
        if path and not os.path.exists(path):
            log(f"WARNING: {name} path does not exist: {path}")

    # A "no-auth" DA (e.g. MTK_AllInOne_DA.bin / *_noauth*.bin / DA_mt_*.bin
    # from community "NO AUTH" packs) does NOT require --auth. Only DAA-locked
    # loaders need it. Detect from the loader name so warnings are accurate.
    loader_name = os.path.basename(args.loader).lower() if args.loader else ""
    is_noauth_da = ("noauth" in loader_name or "allinone" in loader_name
                    or "no_auth" in loader_name)

    if not args.preloader:
        log("WARNING: no --preloader found. DAA/EMI devices usually need it.")
    if not args.loader:
        log("WARNING: no --loader found. Auto-detection will pick a DA, but a")
        log("         matching pack DA is preferred.")
    if not args.auth:
        if is_noauth_da:
            log(f"loader is a no-auth DA ({loader_name}) — --auth NOT required.")
        else:
            log("NOTE: no --auth found. Some DA loaders need auth_sv5.auth")
            log("      and will fail with 'xread error'. Add it only if needed.")

    # ---- 1. log_channel patch ----
    if not args.skip_patch:
        hr("[1/5] log_channel handshake patch")
        changed, msg = auto_patch_logchannel(mtk_dir)
        log(msg)
        if changed and not args.dry_run:
            log("  Patch applied. (Re-runs are idempotent.)")

    # ---- 2. USB check (informational — does NOT hard-block) ----
    # mtkclient itself waits for the device and catches the enumeration
    # window, so a missing device here is fine: the user plugs the USB during
    # the DA sync step below. We only WARN, never abort on a missing device.
    if not args.skip_usb_check:
        usb_ok = check_usb(mtk_dir)
        if not usb_ok and not args.dry_run:
            log("")
            log("No device visible at check time — that's OK. Plug the USB /")
            log("re-enter BROM during the DA sync step below so mtkclient catches")
            log("the enumeration. (Zadig -> libusbK or libusb-win32 both work;")
            log("the failure below is timing, not the driver.)")
    elif args.dry_run:
        log("[dry-run] skipping USB check")

    # ---- 3. build flash plan ----
    hr("[3/5] Flash plan")
    if args.parts:
        order = [p.strip() for p in args.parts.split(",") if p.strip()]
    else:
        order = list(FLASH_ORDER)

    plan = []
    if args.images:
        for part in order:
            img = os.path.join(args.images, part + ".img")
            if os.path.isfile(img):
                plan.append((f"WRITE {part}", ["w", part, img]))
            elif os.path.isfile(os.path.join(args.images, part + ".bin")):
                img2 = os.path.join(args.images, part + ".bin")
                plan.append((f"WRITE {part}", ["w", part, img2]))
            else:
                log(f"  (skip {part}: no {part}.img in {args.images})")
    else:
        log("No --images folder given — nothing to flash.")
        log("Provide --images with boot.img/dtbo.img/vbmeta.img/vendor.img/etc.")

    if args.erase_data:
        plan.append(("ERASE userdata", ["e", "userdata"]))
        plan.append(("ERASE cache", ["e", "cache"]))
    if args.reset:
        plan.append(("RESET", ["reset"]))

    if not plan:
        log("ERROR: empty plan. Nothing to do.")
        return 4

    log("Planned steps (executed in this order):")
    for label, _ in plan:
        log("  - " + label)

    if args.dry_run:
        hr("[dry-run] done — no commands executed")
        for label, sub in plan:
            log("  would run: " + " ".join(build_cmd(
                mtk_dir, sub, args.preloader, args.loader, args.auth)))
        return 0

    # ---- 4. DA sync test (printgpt) ----
    hr("[4/5] DA sync test (printgpt)")
    log("HOW mtkclient connects (v2.1.4.1):")
    log("  - cdc.connect() enumerates the device. If the device is ALREADY")
    log("    plugged when mtkclient starts, it returns True and preloader.init()")
    log("    (the BROM handshake) is SKIPPED -> 'Please disconnect'.")
    log("  - So the device MUST be UNPLUGGED when mtkclient starts, so cdc.connect()")
    log("    returns False and preloader.init() enters its wait loop. You then")
    log("    PLUG the USB during that wait loop and mtkclient catches the handshake.")
    log("")
    log("ACTION: make sure the phone is UNPLUGGED now. mtkclient will wait for it.")
    log("Then PLUG the USB (hold vol+/vol-, insert, release on detection) while")
    log("this step runs. It can wait several minutes — plug in calmly.")
    log("")

    sync_ok = False
    out = ""
    for attempt in range(1, 4):
        # Run mtkclient with the device UNPLUGGED so cdc.connect() returns
        # False and preloader.init() waits for the enumeration. The user plugs
        # during this call. Do NOT plug before pressing Enter / before the call.
        rc, out = run_cmd(f"TEST printgpt (attempt {attempt})",
                          build_cmd(mtk_dir, ["printgpt"], args.preloader,
                                    args.loader, args.auth), args.timeout)
        if DA_SYNC_OK in out or "Device detected" in out or "Handshake successful" in out:
            log("DA sync OK — flashing can proceed.")
            sync_ok = True
            break
        if looks_like_connection_failure(out):
            log("\n!! DA session NOT established. The device was likely plugged in")
            log("   when mtkclient started (cdc.connect() returned True, handshake")
            log("   skipped), or the plug did not land inside the wait loop.")
            log("")
            if attempt < 3:
                try:
                    input(">>> UNPLUG the device. Press Enter to start mtkclient")
                    input(">>> (it will WAIT). Then PLUG the USB during the wait... ")
                except EOFError:
                    log("   (non-interactive run — keep the device unplugged, run")
                    log("    the tool, and plug the USB during the DA sync step.)")
            else:
                log("   Retries exhausted.")
        else:
            err = classify_error(out)
            if err:
                log("\n!! DA did not reach a successful sync.")
                log(err)
                log("\nFix the issue above, then re-run this tool.")
                return 5
            log("!! DA sync test did not clearly succeed. Review the output above.")
    if not sync_ok:
        err = classify_error(out)
        if err:
            log("\n" + err)
        log("\nFlashing cannot proceed without a DA session. The key: keep the")
        log("device UNPLUGGED when mtkclient starts, and plug it DURING the DA")
        log("sync step while mtkclient is waiting for the handshake.")
        return 5

    # ---- 5. execute plan ----
    hr("[5/5] Flashing")
    for label, sub in plan:
        rc, out = run_cmd(label,
                          build_cmd(mtk_dir, sub, args.preloader,
                                    args.loader, args.auth), args.timeout)
        err = classify_error(out)
        # Connection failure counts as failure even with exit code 0.
        conn_fail = looks_like_connection_failure(out)
        if err and (rc != 0 or conn_fail):
            log("\n!! Step failed: " + label)
            log(err)
            log("Stopping. Fix and re-run. (Already-written partitions are fine.)")
            return 6
        if rc == 0 and not conn_fail:
            log(f"OK: {label}")
        else:
            log(f"WARNING: {label} returned non-zero ({rc}). Continuing, but")
            log("         check the output above.")

    hr("DONE")
    if args.reset:
        log("Flashing finished. The phone is still in BROM after 'reset'.")
        log("NOW: disconnect USB, power off the phone (hold power 10-15s),")
        log("wait 5s, then power it on. First boot can take 30-60s.")
    else:
        log("Flashing finished (no reset issued). Power-cycle the phone.")
    log("If it still enters BROM, the boot chain (boot/dtbo/vbmeta) did not")
    log("take — re-run with a complete, consistent image set from ONE ROM.")
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
