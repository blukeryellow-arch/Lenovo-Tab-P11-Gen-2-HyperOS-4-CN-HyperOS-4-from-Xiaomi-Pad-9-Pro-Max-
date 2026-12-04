#!/usr/bin/env python3
"""
mtk_flash_gui.py — robust GUI wrapper around MTKClient (mtk.py) for flashing
a bricked MediaTek device (e.g. Redmi 9C / MT6765) from BROM.

This tool fixes the common failure modes that make naive MTKClient runs fail:

  1. PRELOADER / EMI REJECTION
     MTKClient only accepts EMI if the supplied preloader contains the
     device's flash CID. If the preloader is missing, has a wrong path, or
     lacks a matching CID, you get "No preloader given" / "Emi data NOT
     accepted" and every write fails. This tool validates the preloader,
     reads the device CID, and auto-matches a preloader that fits.

  2. SIZE MISMATCH (dtbo/boot exit-code failures)
     Writing an image larger than its GPT partition fails. This tool reads
     the on-device GPT (printgpt) and verifies every image fits BEFORE
     writing anything.

  3. SILENT CONTINUATION AFTER FAILURE
     A failed write must not continue to the next partition. This tool stops
     the whole plan on the first non-zero exit code.

Usage:
    py mtk_flash_gui.py
    py mtk_flash_gui.py --mtk-dir "C:\\path\\to\\mtkclient"

Requirements:
  - Python 3.8+ with tkinter (bundled with CPython on Windows).
  - MTKClient (mtk.py) and its requirements installed.
  - Device in BROM (testpoint / key combo), connected via USB.

The tool NEVER writes to the device until you press "FLASH".
"""

import argparse
import os
import queue
import re
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
def find_mtk_dir(explicit: str = None) -> str:
    """Locate the directory that contains mtk.py."""
    candidates = []
    if explicit:
        candidates.append(explicit)
    candidates.append(os.getcwd())
    candidates.append(os.path.dirname(os.path.abspath(__file__)))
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


def find_files(directory: str, patterns):
    found = []
    if not directory or not os.path.isdir(directory):
        return found
    try:
        entries = os.listdir(directory)
    except OSError:
        return found
    for name in entries:
        if any(p in name for p in patterns):
            found.append(os.path.join(directory, name))
    return sorted(found)


def default_preloader(mtk_dir: str) -> str:
    """Pick the best preloader for MT6765 from the Loader/Preloader folder."""
    base = os.path.join(mtk_dir, "mtkclient", "Loader", "Preloader")
    prefs = [
        "preloader_k65v1_64_bsp.bin",
        "0766_preloader_k65v1_64_bsp_titan_rat_DD91307C1E.bin",
    ]
    for name in prefs:
        p = os.path.join(base, name)
        if os.path.isfile(p):
            return p
    hits = find_files(base, ["k65v1", "6765"])
    return hits[0] if hits else ""


def default_da(mtk_dir: str) -> str:
    """Pick a DA loader from the Loader folder."""
    base = os.path.join(mtk_dir, "mtkclient", "Loader")
    prefs = [
        "MTK_DA_V5.bin",
        "MTK_DA_V6.bin",
        "MTK_AllInOne_DA_7687.bin",
        "MTK_AllInOne_DA_2625.bin",
    ]
    for name in prefs:
        p = os.path.join(base, name)
        if os.path.isfile(p):
            return p
    hits = find_files(base, ["MTK_DA", "MTK_AllInOne_DA"])
    return hits[0] if hits else ""


# --------------------------------------------------------------------------- #
#  Preloader / EMI validation
# --------------------------------------------------------------------------- #
# MTKClient extracts EMI from a preloader by finding these markers.
_BLOADER_MARKER = b"MTK_BLOADER_INFO_v"
_BIN_MARKER = b"MTK_BIN"


def validate_preloader(path: str):
    """Validate a preloader file by checking for MTK markers.

    Returns (ok: bool, message: str). Does NOT attempt CID extraction —
    MTKClient matches preloaders by searching for the device CID anywhere in
    the file (substring), so CID matching is done separately by
    match_preloader_to_cid().
    """
    if not path or not os.path.isfile(path):
        return False, "File not found."
    try:
        with open(path, "rb") as rf:
            data = rf.read()
    except OSError as e:
        return False, f"Cannot read file: {e}"

    if _BLOADER_MARKER not in data and _BIN_MARKER not in data:
        return False, "Not a valid MTK preloader (missing MTK_BLOADER_INFO / MTK_BIN)."
    size = os.path.getsize(path)
    return True, f"Valid preloader ({size} B)."


def preloader_contains_cid(path: str, cid: bytes) -> bool:
    """True if the device CID appears anywhere in the preloader file.

    This mirrors MTKClient's own matching logic in xflash_lib.py:
    ``if emmc_info.cid[:8] in data``.
    """
    if not cid or not os.path.isfile(path):
        return False
    try:
        with open(path, "rb") as rf:
            return cid in rf.read()
    except OSError:
        return False


def match_preloader_to_cid(mtk_dir: str, cid: bytes):
    """Search the Preloader folder for files whose bytes contain the CID.

    Returns a list of matching preloader paths (possibly empty).
    """
    if not cid:
        return []
    base = os.path.join(mtk_dir, "mtkclient", "Loader", "Preloader")
    matches = []
    for p in find_files(base, [""]):
        if preloader_contains_cid(p, cid):
            matches.append(p)
    return matches


# --------------------------------------------------------------------------- #
#  GPT parsing
# --------------------------------------------------------------------------- #
_GPT_LINE_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9_]+):\s*"
    r"Offset 0x(?P<off>[0-9a-fA-F]+),\s*"
    r"Length 0x(?P<len>[0-9a-fA-F]+),\s*"
    r"Flags 0x(?P<flags>[0-9a-fA-F]+)\s*$"
)


def parse_gpt_output(text):
    """Return {partition_name: size_in_bytes} parsed from printgpt output."""
    sizes = {}
    for line in text.splitlines():
        m = _GPT_LINE_RE.match(line)
        if m:
            name = m.group("name").lower()
            sizes[name] = int(m.group("len"), 16)
    return sizes


# CID line as printed by MTKClient, e.g.:
#   EMMC CID:        352b2c1438c85678
_CID_RE = re.compile(
    r"(?:EMMC CID|UFS CID)\s*:\s*([0-9a-fA-F]+)", re.IGNORECASE)


def parse_cid(text):
    """Extract the device flash CID (hex) from MTKClient output."""
    m = _CID_RE.search(text)
    if m:
        return bytes.fromhex(m.group(1))
    return None


# --------------------------------------------------------------------------- #
#  GUI
# --------------------------------------------------------------------------- #
class MtkFlashApp:
    PARTITIONS = ["vbmeta", "dtbo", "boot", "super"]

    def __init__(self, root: tk.Tk, mtk_dir: str):
        self.root = root
        self.mtk_dir = mtk_dir
        self.output_queue = queue.Queue()
        self.proc = None
        self.busy = False
        self.device_cid = None
        self._last_was_flash = False
        self.write_preloader_var = tk.BooleanVar(value=True)
        # Per-command timeout (seconds). A hung mtk.py (DA/EMI stuck) must
        # not freeze the GUI — kill it after this and report.
        self.cmd_timeout = 300

        root.title("MTKClient Flash GUI — Redmi 9C / MT6765 (BROM)")
        root.geometry("860x680")
        root.minsize(740, 580)

        self._build_ui()
        self._poll_queue()

    # -- UI construction ---------------------------------------------------- #
    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        frm_dir = ttk.LabelFrame(self.root, text="MTKClient folder (contains mtk.py)")
        frm_dir.pack(fill="x", **pad)
        self.dir_var = tk.StringVar(value=self.mtk_dir)
        ttk.Entry(frm_dir, textvariable=self.dir_var).pack(
            side="left", fill="x", expand=True, padx=6, pady=6)
        ttk.Button(frm_dir, text="Browse…", command=self._browse_dir).pack(
            side="left", padx=(0, 6), pady=6)

        frm_pl = ttk.LabelFrame(self.root, text="Bootloader files (auto-detected)")
        frm_pl.pack(fill="x", **pad)
        self.preloader_var = tk.StringVar()
        self.da_var = tk.StringVar()
        self._row(frm_pl, "Preloader (--preloader):", self.preloader_var,
                  self._browse_preloader)
        self._row(frm_pl, "DA loader (--loader):", self.da_var, self._browse_da)
        ttk.Button(frm_pl, text="Auto-detect", command=self._autodetect).pack(
            side="left", padx=6, pady=(2, 6))
        ttk.Button(frm_pl, text="Find matching preloader (CID)",
                   command=self._find_matching_preloader).pack(
            side="left", padx=6, pady=(2, 6))

        frm_plinfo = ttk.LabelFrame(self.root, text="Preloader status")
        frm_plinfo.pack(fill="x", **pad)
        self.preloader_status_var = tk.StringVar(value="(not checked yet)")
        ttk.Label(frm_plinfo, textvariable=self.preloader_status_var,
                  wraplength=820, justify="left").pack(padx=6, pady=4)
        self.cid_var = tk.StringVar(value="Device CID: (not read yet)")
        ttk.Label(frm_plinfo, textvariable=self.cid_var,
                  wraplength=820, justify="left").pack(padx=6, pady=(0, 4))

        frm_part = ttk.LabelFrame(
            self.root, text="Select what to FLASH  (order is enforced)")
        frm_part.pack(fill="x", **pad)
        self.file_vars = {}
        self.chk_vars = {}
        for part in self.PARTITIONS:
            row = ttk.Frame(frm_part)
            row.pack(fill="x", padx=6, pady=3)
            var = tk.BooleanVar(value=part in ("boot", "super"))
            self.chk_vars[part] = var
            ttk.Checkbutton(row, text=part, variable=var).pack(side="left")
            fvar = tk.StringVar()
            self.file_vars[part] = fvar
            ttk.Entry(row, textvariable=fvar, width=56).pack(
                side="left", fill="x", expand=True, padx=4)
            ttk.Button(row, text="Browse…", width=8,
                       command=lambda p=part: self._browse_image(p)).pack(side="left")

        frm_er = ttk.LabelFrame(self.root, text="Erase & reset")
        frm_er.pack(fill="x", **pad)
        pl_row = ttk.Frame(frm_er)
        pl_row.pack(fill="x", padx=6, pady=3)
        ttk.Checkbutton(pl_row, text="write preloader to eMMC (persistent boot)",
                        variable=self.write_preloader_var).pack(side="left", padx=6)
        self.erase_vars = {p: tk.BooleanVar(value=False) for p in ("userdata", "cache")}
        er_row = ttk.Frame(frm_er)
        er_row.pack(fill="x", padx=6, pady=3)
        for p in ("userdata", "cache"):
            ttk.Checkbutton(er_row, text=f"erase {p}",
                            variable=self.erase_vars[p]).pack(side="left", padx=6)
        self.reset_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(er_row, text="reset after", variable=self.reset_var).pack(
            side="left", padx=6)

        btns = ttk.Frame(self.root)
        btns.pack(fill="x", **pad)
        self.test_btn = ttk.Button(btns, text="1) Test connection (printgpt)",
                                   command=self._run_test)
        self.test_btn.pack(side="left", padx=4)
        self.size_btn = ttk.Button(btns, text="2) Check sizes (GPT)",
                                   command=self._run_size_check)
        self.size_btn.pack(side="left", padx=4)
        self.flash_btn = ttk.Button(btns, text="3) FLASH selected",
                                    command=self._run_flash)
        self.flash_btn.pack(side="left", padx=4)
        self.stop_btn = ttk.Button(btns, text="Stop", command=self._stop, state="disabled")
        self.stop_btn.pack(side="left", padx=4)

        frm_out = ttk.LabelFrame(self.root, text="Output")
        frm_out.pack(fill="both", expand=True, **pad)
        self.txt = tk.Text(frm_out, height=18, wrap="word", font=("Consolas", 9))
        sb = ttk.Scrollbar(frm_out, command=self.txt.yview)
        self.txt.configure(yscrollcommand=sb.set)
        self.txt.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        sb.pack(side="right", fill="y")

        self._log(f"MTKClient folder: {self.mtk_dir}")
        self._check_preloader()
        self._autodetect()

    def _row(self, parent, label, var, browse_cmd):
        r = ttk.Frame(parent)
        r.pack(fill="x", padx=6, pady=3)
        ttk.Label(r, text=label, width=22).pack(side="left")
        ttk.Entry(r, textvariable=var, width=60).pack(
            side="left", fill="x", expand=True)
        ttk.Button(r, text="Browse…", width=8, command=browse_cmd).pack(side="left")

    # -- file browsers ----------------------------------------------------- #
    def _browse_dir(self):
        d = filedialog.askdirectory(initialdir=self.mtk_dir)
        if d and os.path.isfile(os.path.join(d, "mtk.py")):
            self.mtk_dir = os.path.abspath(d)
            self.dir_var.set(self.mtk_dir)
            self._autodetect()
            self._check_preloader()
        elif d:
            messagebox.showwarning("Not an MTKClient folder",
                                   "No mtk.py found in the selected folder.",
                                   parent=self.root)

    def _browse_preloader(self):
        initial = self.preloader_var.get() or os.path.join(
            self.mtk_dir, "mtkclient", "Loader", "Preloader")
        f = filedialog.askopenfilename(initialdir=initial, title="Select preloader .bin")
        if f:
            self.preloader_var.set(os.path.abspath(f))
            self._check_preloader()

    def _browse_da(self):
        initial = self.da_var.get() or os.path.join(self.mtk_dir, "mtkclient", "Loader")
        f = filedialog.askopenfilename(initialdir=initial, title="Select DA loader .bin")
        if f:
            self.da_var.set(os.path.abspath(f))

    def _browse_image(self, part):
        f = filedialog.askopenfilename(title=f"Select {part} image")
        if f:
            self.file_vars[part].set(os.path.abspath(f))

    def _autodetect(self):
        pl = default_preloader(self.mtk_dir)
        da = default_da(self.mtk_dir)
        if pl:
            self.preloader_var.set(pl)
        if da:
            self.da_var.set(da)
        self._log(f"Auto-detected preloader: {pl or '(none)'}")
        self._log(f"Auto-detected DA:       {da or '(none)'}")
        self._check_preloader()

    def _check_preloader(self):
        """Validate the current preloader and update the status label."""
        pl = self.preloader_var.get().strip()
        if not pl:
            self.preloader_status_var.set("(no preloader selected)")
            return
        ok, msg = validate_preloader(pl)
        if ok:
            self.preloader_status_var.set("OK — " + msg)
        else:
            self.preloader_status_var.set("PROBLEM — " + msg)

    def _find_matching_preloader(self):
        """Read the device CID and pick a preloader whose bytes contain it.

        This is the direct fix for the EMI/DRAM rejection: MTKClient only
        accepts EMI when the preloader's CID matches the device's flash CID.
        """
        if self.busy:
            return
        self._log("\n=== Finding matching preloader ===")
        # Read the GPT (also captures the device CID).
        sizes, cid = self._read_partition_sizes()
        if cid is None:
            messagebox.showwarning(
                "CID not found",
                "Could not read the device CID from printgpt output.\n"
                "Check the device is connected in BROM and the preloader "
                "produces valid output.", parent=self.root)
            return
        self._log(f"Device CID: {cid.hex()}")

        matches = match_preloader_to_cid(self.mtk_dir, cid)
        if matches:
            # Prefer a k65v1/6765 preloader if multiple match.
            matches.sort(key=lambda p: (
                0 if ("k65v1" in os.path.basename(p) or "6765" in os.path.basename(p))
                else 1, p))
            chosen = matches[0]
            self.preloader_var.set(chosen)
            self._check_preloader()
            self._log(f"Selected matching preloader: {chosen}")
            if len(matches) > 1:
                self._log(f"({len(matches)} preloaders matched; picked the MT6765 one)")
            messagebox.showinfo(
                "Preloader matched",
                f"Found {len(matches)} preloader(s) matching CID {cid.hex()}.\n"
                f"Selected:\n{chosen}", parent=self.root)
        else:
            self._log("No preloader in the folder contains this CID.")
            messagebox.showwarning(
                "No matching preloader",
                f"No preloader in the Preloader folder contains CID "
                f"{cid.hex()}.\n\nYou must supply the ORIGINAL preloader for "
                "this specific device (the one from the stock ROM / server). "
                "Click 'Browse…' next to Preloader to pick it manually.",
                parent=self.root)

    # -- command building -------------------------------------------------- #
    def _base_cmd(self):
        """Just [python, mtk.py]. Options are NOT included here."""
        py = sys.executable or "py"
        return [py, os.path.join(self.mtk_dir, "mtk.py")]

    def _full_cmd(self, sub_args):
        """Build a full mtk.py command: [python, mtk.py] + subcommand args,
        then --preloader/--loader APPENDED AFTER the subcommand.

        IMPORTANT: mtk.py uses argparse with a base parser shared between the
        main parser and subparsers. Options placed BEFORE the subcommand
        (e.g. `mtk.py --loader X w ...`) are silently DROPPED (the subparser
        overwrites the namespace with its own defaults of None), so the loader
        and preloader never reach config. They MUST be placed AFTER the
        subcommand: `mtk.py w ... --loader X`. This was the root cause of the
        loader being auto-detected (MTK_DA_V5.bin) and the preloader being
        ignored ("No preloader given"), producing "Failed to upload da".
        """
        cmd = self._base_cmd() + list(sub_args)
        pl = self.preloader_var.get().strip()
        da = self.da_var.get().strip()
        # Always pass ABSOLUTE paths so config.preloader is actually loaded
        # (mtk.py only loads --preloader when os.path.exists resolves).
        if pl and os.path.isfile(pl):
            cmd += ["--preloader", os.path.abspath(pl)]
        if da and os.path.isfile(da):
            cmd += ["--loader", os.path.abspath(da)]
        return cmd

    def _build_flash_plan(self):
        plan = []
        # 1. Write the preloader to the eMMC 'preloader' partition so it
        #    persists across power cycles. Without this the device stays in
        #    BROM after reboot (the --preloader only lives in RAM during the
        #    session, so BROM has nothing to boot from on the next power-on).
        if self.write_preloader_var.get():
            pl = self.preloader_var.get().strip()
            if pl and os.path.isfile(pl):
                plan.append(("WRITE preloader (eMMC)",
                             self._full_cmd(["w", "preloader",
                                             os.path.abspath(pl)])))
            elif not pl:
                raise ValueError("Preloader write to eMMC is selected, but no "
                                 "preloader file was chosen.")
        for part in self.PARTITIONS:
            if not self.chk_vars[part].get():
                continue
            img = self.file_vars[part].get().strip()
            if not img:
                raise ValueError(f"{part} is selected but no image file was chosen.")
            if not os.path.isfile(img):
                raise ValueError(f"{part} image not found: {img}")
            plan.append((f"WRITE {part}", self._full_cmd(["w", part, img])))
        for part in ("userdata", "cache"):
            if self.erase_vars[part].get():
                plan.append((f"ERASE {part}", self._full_cmd(["e", part])))
        if self.reset_var.get():
            plan.append(("RESET", self._full_cmd(["reset"])))
        return plan

    # -- size validation -------------------------------------------------- #
    def _read_partition_sizes(self):
        cmd = self._full_cmd(["printgpt"])
        try:
            proc = subprocess.run(cmd, cwd=self.mtk_dir,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, timeout=150)
        except (OSError, subprocess.TimeoutExpired) as e:
            self._log(f"[error reading GPT]: {e}")
            return None, None
        self._log(f"\n>>> READ GPT (printgpt)\n$ " + " ".join(cmd))
        for line in proc.stdout.splitlines():
            self._log(line)
        # Capture device CID if present in the output.
        cid = parse_cid(proc.stdout)
        if cid is not None:
            self.device_cid = cid
            self.cid_var.set(f"Device CID: {cid.hex()}")
        if proc.returncode != 0:
            self._log(f"\n[printgpt exit code {proc.returncode}]")
            return None, cid
        return parse_gpt_output(proc.stdout), cid

    def _validate_sizes(self, plan):
        img_for = {}
        for label, argv in plan:
            if label.startswith("WRITE ") and "preloader" not in label.lower():
                part = label.split(" ", 1)[1]
                img_for[part] = argv[-1]

        self._log("\n=== Pre-flight size check ===")
        sizes, _ = self._read_partition_sizes()
        if sizes is None:
            return ["Could not read GPT — cannot verify sizes. "
                    "Proceed with caution (especially dtbo/boot)."]

        warnings = []
        for part, img in img_for.items():
            fsize = os.path.getsize(img)
            if part in sizes:
                psize = sizes[part]
                self._log(f"{part:10} partition={psize:>12} B  file={fsize:>12} B")
                if fsize > psize:
                    warnings.append(
                        f"{part}: image ({fsize} B) is LARGER than partition "
                        f"({psize} B) — write will likely fail.")
            else:
                warnings.append(f"{part}: partition not found in GPT — cannot verify size.")
        if not warnings:
            self._log("All image sizes fit within their partitions. OK")
        else:
            self._log("SIZE ISSUES DETECTED:")
            for w in warnings:
                self._log("  ! " + w)
        return warnings

    # -- execution --------------------------------------------------------- #
    def _set_busy(self, busy):
        self.busy = busy
        self.flash_btn.configure(state="disabled")
        self.test_btn.configure(state="disabled")
        self.size_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal" if busy else "disabled")

    def _stop(self):
        if self.proc and self.proc.poll() is None:
            self._log("\n[stopping…]")
            try:
                self.proc.terminate()
            except Exception:
                pass

    def _run_worker(self, plan, is_test):
        self._last_was_flash = not is_test
        for label, argv in plan:
            if self.proc and self.proc.poll() is not None:
                self._log(f"\n[stopped before: {label}]")
                self.proc = None
                return
            self._log(f"\n>>> {label}\n$ " + " ".join(argv))
            try:
                self.proc = subprocess.Popen(
                    argv, cwd=self.mtk_dir,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, bufsize=1)
            except OSError as e:
                self._log(f"[error launching]: {e}")
                self.proc = None
                self.output_queue.put(("finished", None))
                return
            assert self.proc.stdout is not None

            # Read output in a dedicated thread so we can enforce a timeout
            # and detect EMI rejection live — otherwise mtk.py can hang
            # forever (e.g. DA stuck after "Jumping to 0x200000") and the
            # GUI freezes.
            output_lines = []
            emi_seen = {"v": False}

            def _reader():
                try:
                    for line in self.proc.stdout:
                        output_lines.append(line)
                        self.output_queue.put(("out", line))
                        if ("Failed to dump preloader from ram" in line or
                                "Emi data NOT accepted" in line):
                            emi_seen["v"] = True
                except Exception:
                    pass
                try:
                    self.proc.wait()
                except Exception:
                    pass

            reader = threading.Thread(target=_reader, daemon=True)
            reader.start()
            reader.join(timeout=self.cmd_timeout)
            timed_out = reader.is_alive()

            if timed_out:
                # Process did not finish within the timeout — kill it.
                self._log(f"\n[TIMEOUT: {label} exceeded {self.cmd_timeout}s — "
                          f"killing process]")
                self._terminate_proc()
                reader.join(timeout=5)
                joined = "".join(output_lines)
                self.output_queue.put(("done", (label, -1, joined)))
                self.output_queue.put(
                    ("failed", (label,
                                f"timeout after {self.cmd_timeout}s "
                                "(process was still running — likely DA/EMI hang)")))
                self.proc = None
                return

            rc = self.proc.poll() if self.proc else -1
            joined = "".join(output_lines)
            self.output_queue.put(("done", (label, rc, joined)))
            # Reset the handle so a completed (even successful) process is not
            # mistaken for a stopped one on the next loop iteration.
            self.proc = None

            if emi_seen["v"] or ("Emi data NOT accepted" in joined):
                self._log(
                    "\n!! EMI/DRAM REJECTION — DA could not read the preloader. "
                    "The preloader is missing/invalid or its CID does not match "
                    "the device. Stopping plan; fix the preloader and retry.")
                self.output_queue.put(
                    ("failed", (label, "EMI rejection — bad/missing preloader")))
                return
            if rc != 0:
                self._log(f"\n[FAILED: {label} exit code {rc} — stopping plan]")
                self.output_queue.put(("failed", (label, rc)))
                return
        self.output_queue.put(("finished", None))

    def _terminate_proc(self):
        """Best-effort kill of the running mtk.py process."""
        p = self.proc
        if p is None:
            return
        try:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
        self.proc = None

    def _run_test(self):
        if self.busy:
            return
        self._log("\n=== Connection test (printgpt) ===")
        self._set_busy(True)
        threading.Thread(
            target=self._run_worker,
            args=([("TEST printgpt", self._full_cmd(["printgpt"]))], True),
            daemon=True).start()

    def _run_size_check(self):
        if self.busy:
            return
        try:
            plan = self._build_flash_plan()
        except ValueError as e:
            messagebox.showerror("Configuration error", str(e), parent=self.root)
            return
        if not plan:
            messagebox.showinfo("Nothing to check",
                                "Select at least one partition image first.",
                                parent=self.root)
            return
        self._set_busy(True)
        warnings = self._validate_sizes(plan)
        self._set_busy(False)
        if not warnings:
            self._log("\nSize check: all images fit their partitions. OK")
        else:
            self._log("\nSize check: " + str(len(warnings)) + " issue(s) found.")

    def _run_flash(self):
        if self.busy:
            return
        # 1. Validate preloader first — a bad preloader blocks everything.
        pl = self.preloader_var.get().strip()
        if pl:
            ok, msg = validate_preloader(pl)
            if not ok:
                messagebox.showerror(
                    "Preloader invalid",
                    "The selected preloader is not valid:\n\n" + msg +
                    "\n\nFlashing will fail with EMI/DRAM rejection. "
                    "Select a valid MT6765 preloader first.", parent=self.root)
                return
        try:
            plan = self._build_flash_plan()
        except ValueError as e:
            messagebox.showerror("Configuration error", str(e), parent=self.root)
            return
        if not plan:
            messagebox.showinfo("Nothing to do",
                                "Select at least one partition to flash.",
                                parent=self.root)
            return

        self._log("\n=== FLASH PLAN ===")
        for label, _ in plan:
            self._log("  - " + label)

        # 2. Pre-flight size check.
        warnings = self._validate_sizes(plan)
        if warnings:
            if not messagebox.askyesno(
                    "Size check found problems",
                    "The pre-flight size check reported:\n\n" +
                    "\n".join("• " + w for w in warnings) +
                    "\n\nFlash anyway? (likely to fail on flagged partitions)",
                    parent=self.root):
                self._log("\n[flash aborted by user after size check]")
                return
        elif not messagebox.askyesno(
                "Confirm FLASH",
                "Pre-flight size check passed.\nThis will WRITE to the device.\nContinue?",
                parent=self.root):
            return

        self._set_busy(True)
        threading.Thread(target=self._run_worker, args=(plan, False), daemon=True).start()

    # -- output handling -------------------------------------------------- #
    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.output_queue.get_nowait()
                if kind == "out":
                    self.txt.insert("end", payload)
                    self.txt.see("end")
                elif kind == "done":
                    label, rc, joined = payload
                    self._log(f"\n[{label} finished, exit code {rc}]")
                    # Detect EMI rejection in the output.
                    if ("Emi data NOT accepted" in joined or
                            "No preloader given" in joined or
                            "Failed to dump preloader from ram" in joined):
                        self._log(
                            "!! EMI/DRAM rejection detected — the preloader's CID "
                            "does not match the device. Flashing cannot proceed "
                            "until a correct preloader is supplied.")
                    # Detect USB/libusb backend failure — not a flash issue.
                    if ("Operation not supported or unimplemented" in joined or
                            "NotImplementedError" in joined or
                            "Couldn't get device configuration" in joined or
                            "[Errno None] Other error" in joined or
                            "USBError" in joined or
                            "libusb_get_device_list" in joined):
                        self._log(
                            "!! USB/LIBUSB ERROR — MTKClient cannot see or open "
                            "the device. This is a DRIVER issue, not a flash "
                            "issue. Most common cause: the Zadig driver got "
                            "removed/rebound by Windows, or libusb-win32 is "
                            "flaky (a known cause of intermittent '[Errno "
                            "None] Other error'). Fix: (1) re-run Zadig "
                            "(Options -> List All Devices), select the "
                            "MediaTek BROM device (VID 0xE8D), Driver: "
                            "libusbK (PREFERRED, most stable) -> Replace "
                            "Driver; (2) run tools/mtk_usb_diag.py and "
                            "confirm FOUND 1 MediaTek device VID:0xe8d; "
                            "(3) re-enter BROM via testpoint and retry.")
                elif kind == "failed":
                    label, rc = payload
                    self._set_busy(False)
                    self._log(f"\n=== ABORTED: {label} failed (exit {rc}) ===")
                elif kind == "finished":
                    self._set_busy(False)
                    self._log("\n=== DONE ===")
                    if self._last_was_flash:
                        self._log("")
                        self._log(">>> IMPORTANT: The device is still in BROM after 'reset'.")
                        self._log("Disconnect USB, power off the phone (hold power 10-15s),")
                        self._log("then power it on to boot the freshly flashed system.")
                        self._log("First boot can take 30-60s.")
        except queue.Empty:
            pass
        self.root.after(80, self._poll_queue)

    def _log(self, msg):
        self.txt.insert("end", msg + "\n")
        self.txt.see("end")


# --------------------------------------------------------------------------- #
#  Entry point
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="MTKClient flash GUI (Redmi 9C / MT6765)")
    ap.add_argument("--mtk-dir", help="Folder containing mtk.py")
    args = ap.parse_args()

    mtk_dir = find_mtk_dir(args.mtk_dir)
    if not os.path.isfile(os.path.join(mtk_dir, "mtk.py")):
        print(f"WARNING: mtk.py not found in {mtk_dir}. "
              f"Point --mtk-dir at your MTKClient folder.")

    root = tk.Tk()
    app = MtkFlashApp(root, mtk_dir)
    root.mainloop()


if __name__ == "__main__":
    main()
