#!/usr/bin/env python3
"""
mtk_flash_gui.py — GUI wrapper around MTKClient (mtk.py) for flashing a
bricked MediaTek device (e.g. Redmi 9C / MT6765) from BROM.

Why this exists:
  MTKClient's own GUI (mtk_gui.py) is buggy and its CLI requires you to
  remember flag order and exact partition/file names. This tool lets you
  PICK the files to flash with checkboxes, auto-detects the preloader and
  DA loader, and runs the correct `mtk.py` commands with proper flags.

Usage (from the folder containing mtk.py, or point it at that folder):
    py mtk_flash_gui.py
    py mtk_flash_gui.py --mtk-dir "C:\\Users\\Brajan\\Downloads\\mtkclient-2.1.4.1\\mtkclient-2.1.4.1"

Requirements:
  - Python 3.8+ with tkinter (bundled with CPython on Windows).
  - MTKClient (mtk.py) and Python with its requirements installed.
  - Device in BROM (testpoint / key combo), connected via USB.

The tool NEVER writes to the device until you press "FLASH". It first runs
printgpt to confirm the device is reachable.
"""

import argparse
import os
import queue
import re
import subprocess
import sys
import threading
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
    # Default: current working directory and a few common spots.
    candidates.append(os.getcwd())
    candidates.append(os.path.dirname(os.path.abspath(__file__)))
    for base in list(os.environ.get("PATH", "").split(os.pathsep))[:0]:
        pass
    # Common download locations on Windows.
    home = os.path.expanduser("~")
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
    """Return absolute paths of files in `directory` matching any pattern."""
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
    # Prefer k65v1 (MT6765) generic preloader.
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


# Matches lines printed by MTKClient's GPT table, e.g.:
#   "vbmeta:             Offset 0x00000000, Length 0x00000200, Flags 0x00000000"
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

        root.title("MTKClient Flash GUI — Redmi 9C / MT6765 (BROM)")
        root.geometry("820x640")
        root.minsize(720, 560)

        self._build_ui()
        self._poll_queue()

    # -- UI construction ---------------------------------------------------- #
    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        # --- MTK directory ---
        frm_dir = ttk.LabelFrame(self.root, text="MTKClient folder (contains mtk.py)")
        frm_dir.pack(fill="x", **pad)
        self.dir_var = tk.StringVar(value=self.mtk_dir)
        ttk.Entry(frm_dir, textvariable=self.dir_var).pack(
            side="left", fill="x", expand=True, padx=6, pady=6)
        ttk.Button(frm_dir, text="Browse…", command=self._browse_dir).pack(
            side="left", padx=(0, 6), pady=6)

        # --- Preloader & DA ---
        frm_pl = ttk.LabelFrame(self.root, text="Bootloader files (auto-detected)")
        frm_pl.pack(fill="x", **pad)

        self.preloader_var = tk.StringVar()
        self.da_var = tk.StringVar()
        self._row(frm_pl, "Preloader (--preloader):", self.preloader_var, self._browse_preloader)
        self._row(frm_pl, "DA loader (--loader):", self.da_var, self._browse_da)
        ttk.Button(frm_pl, text="Auto-detect", command=self._autodetect).pack(
            side="left", padx=6, pady=(2, 6))

        # --- Partitions to flash ---
        frm_part = ttk.LabelFrame(
            self.root, text="Select what to FLASH  (order is enforced)")
        frm_part.pack(fill="x", **pad)
        self.file_vars = {}
        self.chk_vars = {}
        for i, part in enumerate(self.PARTITIONS):
            row = ttk.Frame(frm_part)
            row.pack(fill="x", padx=6, pady=3)
            var = tk.BooleanVar(value=part in ("boot", "super"))
            self.chk_vars[part] = var
            ttk.Checkbutton(row, text=part, variable=var).pack(side="left")
            fvar = tk.StringVar()
            self.file_vars[part] = fvar
            ttk.Entry(row, textvariable=fvar, width=58).pack(
                side="left", fill="x", expand=True, padx=4)
            ttk.Button(row, text="Browse…", width=8,
                       command=lambda p=part: self._browse_image(p)).pack(side="left")

        # --- Erase / reset ---
        frm_er = ttk.LabelFrame(self.root, text="Erase & reset")
        frm_er.pack(fill="x", **pad)
        self.erase_vars = {p: tk.BooleanVar(value=False) for p in ("userdata", "cache")}
        er_row = ttk.Frame(frm_er)
        er_row.pack(fill="x", padx=6, pady=3)
        for p in ("userdata", "cache"):
            ttk.Checkbutton(er_row, text=f"erase {p}",
                            variable=self.erase_vars[p]).pack(side="left", padx=6)
        self.reset_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(er_row, text="reset after", variable=self.reset_var).pack(
            side="left", padx=6)

        # --- Buttons ---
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

        # --- Output ---
        frm_out = ttk.LabelFrame(self.root, text="Output")
        frm_out.pack(fill="both", expand=True, **pad)
        self.txt = tk.Text(frm_out, height=18, wrap="word", font=("Consolas", 9))
        sb = ttk.Scrollbar(frm_out, command=self.txt.yview)
        self.txt.configure(yscrollcommand=sb.set)
        self.txt.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        sb.pack(side="right", fill="y")

        self._log(f"MTKClient folder: {self.mtk_dir}")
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
        elif d:
            messagebox.showwarning("Not an MTKClient folder",
                                   "No mtk.py found in the selected folder.", parent=self.root)

    def _browse_preloader(self):
        initial = self.preloader_var.get() or os.path.join(
            self.mtk_dir, "mtkclient", "Loader", "Preloader")
        f = filedialog.askopenfilename(
            initialdir=initial, title="Select preloader .bin")
        if f:
            self.preloader_var.set(os.path.abspath(f))

    def _browse_da(self):
        initial = self.da_var.get() or os.path.join(
            self.mtk_dir, "mtkclient", "Loader")
        f = filedialog.askopenfilename(
            initialdir=initial, title="Select DA loader .bin")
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

    # -- command building -------------------------------------------------- #
    def _base_cmd(self):
        py = sys.executable or "py"
        cmd = [py, os.path.join(self.mtk_dir, "mtk.py")]
        pl = self.preloader_var.get().strip()
        da = self.da_var.get().strip()
        if pl and os.path.isfile(pl):
            cmd += ["--preloader", pl]
        if da and os.path.isfile(da):
            cmd += ["--loader", da]
        return cmd

    def _build_flash_plan(self):
        """Return list of (label, argv) for the selected partitions + erases."""
        plan = []
        for part in self.PARTITIONS:  # order enforced: vbmeta, dtbo, boot, super
            if not self.chk_vars[part].get():
                continue
            img = self.file_vars[part].get().strip()
            if not img:
                raise ValueError(f"{part} is selected but no image file was chosen.")
            if not os.path.isfile(img):
                raise ValueError(f"{part} image not found: {img}")
            argv = self._base_cmd() + ["w", part, img]
            plan.append((f"WRITE {part}", argv))
        for part in ("userdata", "cache"):
            if self.erase_vars[part].get():
                argv = self._base_cmd() + ["e", part]
                plan.append((f"ERASE {part}", argv))
        if self.reset_var.get():
            plan.append(("RESET", self._base_cmd() + ["reset"]))
        return plan

    # -- size validation -------------------------------------------------- #
    def _read_partition_sizes(self):
        """Run printgpt and return {partition: bytes} from the device GPT."""
        cmd = self._base_cmd() + ["printgpt"]
        try:
            proc = subprocess.run(cmd, cwd=self.mtk_dir,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            self._log(f"[error reading GPT]: {e}")
            return None
        self._log(f"\n>>> READ GPT (printgpt)\n$ " + " ".join(cmd))
        for line in proc.stdout.splitlines():
            self._log(line)
        if proc.returncode != 0:
            self._log(f"\n[printgpt exit code {proc.returncode}]")
            return None
        return parse_gpt_output(proc.stdout)

    def _validate_sizes(self, plan):
        """Compare each selected image's size to its on-device partition size.

        Returns a list of human-readable warning strings (empty if all ok).
        Never writes to the device — this is a pre-flight check.
        """
        # Partition -> selected image file, from the plan.
        img_for = {}
        for label, argv in plan:
            if label.startswith("WRITE "):
                part = label.split(" ", 1)[1]
                img_for[part] = argv[-1]

        self._log("\n=== Pre-flight size check ===")
        sizes = self._read_partition_sizes()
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
                warnings.append(
                    f"{part}: partition not found in GPT — cannot verify size.")
        if not warnings:
            self._log("All image sizes fit within their partitions. ✓")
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
        self.stop_btn.configure(state="normal" if busy else "disabled")

    def _stop(self):
        if self.proc and self.proc.poll() is None:
            self._log("\n[stopping…]")
            try:
                self.proc.terminate()
            except Exception:
                pass

    def _run_worker(self, plan, is_test):
        for label, argv in plan:
            if self.proc and self.proc.poll() is not None:
                self._log(f"\n[stopped before: {label}]")
                return
            self._log(f"\n>>> {label}\n$ " + " ".join(argv))
            try:
                self.proc = subprocess.Popen(
                    argv, cwd=self.mtk_dir,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, bufsize=1)
            except OSError as e:
                self._log(f"[error launching]: {e}")
                self.output_queue.put(("finished", None))
                return
            assert self.proc.stdout is not None
            for line in self.proc.stdout:
                self.output_queue.put(("out", line))
            rc = self.proc.wait()
            self.output_queue.put(("done", (label, rc)))
            # Stop the whole plan on any failed command — flashing must not
            # continue after a failed write (e.g. dtbo size mismatch).
            if rc != 0:
                self._log(f"\n[FAILED: {label} exit code {rc} — stopping plan]")
                self.output_queue.put(("failed", (label, rc)))
                return
        self.output_queue.put(("finished", None))

    def _run_test(self):
        if self.busy:
            return
        self._log("\n=== Connection test (printgpt) ===")
        self._set_busy(True)
        threading.Thread(target=self._run_worker,
                         args=([("TEST printgpt", self._base_cmd() + ["printgpt"])],
                                True), daemon=True).start()

    def _run_size_check(self):
        """Standalone pre-flight: read GPT and compare image sizes."""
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
            self._log("\nSize check: all images fit their partitions. ✓")
        else:
            self._log("\nSize check: " + str(len(warnings)) + " issue(s) found.")

    def _run_flash(self):
        if self.busy:
            return
        try:
            plan = self._build_flash_plan()
        except ValueError as e:
            messagebox.showerror("Configuration error", str(e), parent=self.root)
            return
        if not plan:
            messagebox.showinfo("Nothing to do",
                                "Select at least one partition to flash.", parent=self.root)
            return
        self._log("\n=== FLASH PLAN ===")
        for label, _ in plan:
            self._log("  - " + label)

        # Pre-flight: read the device GPT and verify each image fits its
        # partition. This catches the dtbo/boot "exit code" failure BEFORE
        # anything is written.
        warnings = self._validate_sizes(plan)
        if warnings:
            if not messagebox.askyesno(
                    "Size check found problems",
                    "The pre-flight size check reported:\n\n" +
                    "\n".join("• " + w for w in warnings) +
                    "\n\nFlash anyway? (likely to fail on the flagged partition)",
                    parent=self.root):
                self._log("\n[flash aborted by user after size check]")
                return
        else:
            if not messagebox.askyesno(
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
                    label, rc = payload
                    self._log(f"\n[{label} finished, exit code {rc}]")
                elif kind == "failed":
                    label, rc = payload
                    self._set_busy(False)
                    self._log(f"\n=== ABORTED: {label} failed (exit {rc}) ===")
                elif kind == "finished":
                    self._set_busy(False)
                    self._log("\n=== DONE ===")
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
