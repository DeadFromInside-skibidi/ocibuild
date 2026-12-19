"""
ocibuild.gui — Windows-10-Style Tkinter OCI Container Builder & Registry UI
=========================================================================
"""

from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any, Callable, Optional, Tuple

from . import __version__
from .__main__ import _STARTER
from .config import build_from_manifest
from .image import OciLayout
from .inspect import inspect_layout_data, verify_oci_layout
from .registry import RegistryClient


def _apply_win10_style(root: tk.Tk) -> None:
    style = ttk.Style(root)
    for theme in ("vista", "winnative", "clam"):
        if theme in style.theme_names():
            style.theme_use(theme)
            break
    root.configure(bg="#F0F0F0")
    style.configure("TFrame", background="#F0F0F0")
    style.configure("TLabel", background="#F0F0F0", font=("Segoe UI", 9))
    style.configure("Header.TLabel", background="#F0F0F0", font=("Segoe UI", 10, "bold"))
    style.configure("TButton", font=("Segoe UI", 9), padding=(10, 4))


class OciBuildApp:
    """Tkinter desktop window for OCIBuild."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"OCIBuild {__version__} — Daemonless OCI Container Builder")
        self.root.geometry("840x580")
        self.root.minsize(720, 480)
        _apply_win10_style(self.root)

        self._queue: queue.Queue[Tuple[str, bool, Any]] = queue.Queue()
        self._busy = False
        self._after_id: Optional[str] = None
        self.status_var = tk.StringVar(value="Ready.")
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._after_id = self.root.after(60, self._poll_queue)

    def _on_close(self) -> None:
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        self.root.destroy()

    @staticmethod
    def _make_log(parent: tk.Widget, height: int) -> tk.Text:
        frame = ttk.Frame(parent)
        frame.pack(fill=tk.BOTH, expand=True)
        box = tk.Text(frame, height=height, font=("Consolas", 9), wrap=tk.NONE)
        ysb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=box.yview)
        xsb = ttk.Scrollbar(frame, orient=tk.HORIZONTAL, command=box.xview)
        box.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        box.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return box

    def _build_ui(self) -> None:
        nb = ttk.Notebook(self.root)
        nb.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 4))

        self._build_tab_build(nb)
        self._build_tab_inspect(nb)
        self._build_tab_registry(nb)

        bar = ttk.Frame(self.root)
        bar.pack(fill=tk.X, padx=10, pady=(0, 8))
        ttk.Label(bar, textvariable=self.status_var).pack(side=tk.LEFT)

    def _build_tab_build(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, padding=10)
        nb.add(tab, text="Build (container.toml)")

        row = ttk.Frame(tab)
        row.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(row, text="Manifest:").pack(side=tk.LEFT)
        self.manifest_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.manifest_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        ttk.Button(row, text="Browse…", command=self._pick_manifest).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="Init Starter…", command=self._init_starter).pack(side=tk.LEFT)

        btns = ttk.Frame(tab)
        btns.pack(fill=tk.X, pady=(0, 8))
        ttk.Button(btns, text="Dry-Run Plan", command=lambda: self._run_build(True)).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Build OCI Image", command=lambda: self._run_build(False)).pack(side=tk.LEFT)

        self.build_log = self._make_log(tab, 20)

    def _build_tab_inspect(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, padding=10)
        nb.add(tab, text="Inspect, Verify & Export")

        row = ttk.Frame(tab)
        row.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(row, text="OCI Layout Dir:").pack(side=tk.LEFT)
        self.layout_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.layout_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        ttk.Button(row, text="Browse…", command=self._pick_layout).pack(side=tk.LEFT)

        opts = ttk.Frame(tab)
        opts.pack(fill=tk.X, pady=(0, 8))
        ttk.Button(opts, text="Inspect", command=self._run_inspect).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(opts, text="Verify Digests", command=self._run_verify).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Label(opts, text="Docker Tag:").pack(side=tk.LEFT)
        self.tag_var = tk.StringVar(value="app:latest")
        ttk.Entry(opts, textvariable=self.tag_var, width=18).pack(side=tk.LEFT, padx=(4, 6))
        ttk.Button(opts, text="Export Docker .tar…", command=self._run_export).pack(side=tk.LEFT)

        self.inspect_log = self._make_log(tab, 20)

    def _build_tab_registry(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, padding=10)
        nb.add(tab, text="Registry (Pull / Push)")

        grid = ttk.Frame(tab)
        grid.pack(fill=tk.X, pady=(0, 8))
        grid.columnconfigure(1, weight=1)

        ttk.Label(grid, text="Image Ref:").grid(row=0, column=0, sticky=tk.W, pady=3)
        self.reg_ref_var = tk.StringVar(value="ghcr.io/user/app:latest")
        ttk.Entry(grid, textvariable=self.reg_ref_var).grid(row=0, column=1, sticky=tk.EW, padx=6, pady=3)

        ttk.Label(grid, text="Layout Dir:").grid(row=1, column=0, sticky=tk.W, pady=3)
        self.reg_dir_var = tk.StringVar(value="oci-out")
        ttk.Entry(grid, textvariable=self.reg_dir_var).grid(row=1, column=1, sticky=tk.EW, padx=6, pady=3)
        ttk.Button(grid, text="Browse…", command=self._pick_reg_dir).grid(row=1, column=2, pady=3)

        opts = ttk.Frame(tab)
        opts.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(opts, text="OS:").pack(side=tk.LEFT)
        self.os_var = tk.StringVar(value="linux")
        ttk.Entry(opts, textvariable=self.os_var, width=8).pack(side=tk.LEFT, padx=(4, 10))
        ttk.Label(opts, text="Arch:").pack(side=tk.LEFT)
        self.arch_var = tk.StringVar(value="amd64")
        ttk.Entry(opts, textvariable=self.arch_var, width=8).pack(side=tk.LEFT, padx=(4, 10))
        ttk.Label(opts, text="User:").pack(side=tk.LEFT)
        self.user_var = tk.StringVar()
        ttk.Entry(opts, textvariable=self.user_var, width=14).pack(side=tk.LEFT, padx=(4, 10))
        ttk.Label(opts, text="Token/Pass:").pack(side=tk.LEFT)
        self.pass_var = tk.StringVar()
        ttk.Entry(opts, textvariable=self.pass_var, show="*", width=16).pack(side=tk.LEFT, padx=4)

        btns = ttk.Frame(tab)
        btns.pack(fill=tk.X, pady=(0, 8))
        ttk.Button(btns, text="Pull Image", command=self._run_pull).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Push Layout", command=self._run_push).pack(side=tk.LEFT)

        self.reg_log = self._make_log(tab, 16)

    # ------------------------------------------------------------------
    # Dialogs & Thread Plumbing
    # ------------------------------------------------------------------
    def _pick_manifest(self) -> None:
        p = filedialog.askopenfilename(parent=self.root, title="Select container.toml", filetypes=[("TOML", "*.toml"), ("All", "*.*")])
        if p:
            self.manifest_var.set(p)

    def _init_starter(self) -> None:
        d = filedialog.askdirectory(parent=self.root, title="Select project directory")
        if not d:
            return
        mp = os.path.join(d, "container.toml")
        if os.path.exists(mp):
            messagebox.showerror("Already exists", f"{mp} already exists.", parent=self.root)
            return
        try:
            os.makedirs(os.path.join(d, "app"), exist_ok=True)
            with open(mp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(_STARTER)
            with open(os.path.join(d, "app", "run.sh"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("#!/bin/sh\necho 'Hello from ocibuild!'\n")
        except OSError as exc:
            messagebox.showerror("Init Failed", str(exc), parent=self.root)
            return
        self.manifest_var.set(mp)
        self.status_var.set(f"Created {mp}")

    def _pick_layout(self) -> None:
        d = filedialog.askdirectory(parent=self.root, title="Select OCI Layout directory")
        if d:
            self.layout_var.set(d)

    def _pick_reg_dir(self) -> None:
        d = filedialog.askdirectory(parent=self.root, title="Select OCI Layout directory")
        if d:
            self.reg_dir_var.set(d)

    def _start_worker(self, tag: str, fn: Callable[[], str]) -> None:
        if self._busy:
            messagebox.showinfo("Busy", "An operation is already running.", parent=self.root)
            return
        self._busy = True
        self.status_var.set("Working…")

        def worker() -> None:
            try:
                out = fn()
                self._queue.put((tag, True, out))
            except Exception as exc:  # noqa: BLE001
                self._queue.put((tag, False, str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_queue(self) -> None:
        try:
            while True:
                tag, ok, payload = self._queue.get_nowait()
                self._busy = False
                widget = {
                    "build": self.build_log,
                    "inspect": self.inspect_log,
                    "registry": self.reg_log,
                }.get(tag, self.build_log)
                widget.delete("1.0", tk.END)
                widget.insert("1.0", payload if ok else f"ERROR: {payload}")
                self.status_var.set("Done." if ok else f"Error: {payload}")
        except queue.Empty:
            pass
        self._after_id = self.root.after(60, self._poll_queue)

    def _run_build(self, dry_run: bool) -> None:
        mp = self.manifest_var.get().strip()
        if not mp:
            messagebox.showwarning("Missing manifest", "Select a container.toml file first.")
            return

        def task() -> str:
            res = build_from_manifest(mp, dry_run=dry_run)
            lines = [
                f"✓ {'Dry-run plan' if res.dry_run else 'Built OCI image'}: {res.ref_name}",
                f"  Manifest: {res.manifest_digest}",
                f"  Layout  : {res.layout_dir} ({res.layer_count} layer(s), {res.size:,} B)",
            ]
            if res.docker_tar:
                lines.append(f"  Docker  : {res.docker_tar}")
            for w in res.warnings:
                lines.append(f"  ! warning: {w}")
            return "\n".join(lines)

        self._start_worker("build", task)

    def _run_inspect(self) -> None:
        ld = self.layout_var.get().strip()
        if not ld:
            messagebox.showwarning("Missing directory", "Select an OCI layout directory.")
            return

        def task() -> str:
            data = inspect_layout_data(ld)
            lines = [f"OCI Layout: {data['layout_dir']} ({'VALID' if data['ok'] else 'INVALID'})"]
            for m in data["manifests"]:
                lines.append(f"  Manifest {m['digest']} ({m['os']}/{m['architecture']}) ref={m['ref']}")
                if "child_manifests" in m:
                    lines.append(f"    Index children: {len(m['child_manifests'])}")
                else:
                    lines.append(f"    Entrypoint: {m.get('entrypoint')}  Cmd: {m.get('cmd')}  User: {m.get('user')}")
                    for i, lyr in enumerate(m.get("layers", [])):
                        lines.append(f"    Layer [{i}] {lyr['digest'][:24]}… {lyr['size']:,} B ({lyr['mediaType']})")
            for p in data["problems"]:
                lines.append(f"  - PROBLEM: {p}")
            return "\n".join(lines)

        self._start_worker("inspect", task)

    def _run_verify(self) -> None:
        ld = self.layout_var.get().strip()
        if not ld:
            messagebox.showwarning("Missing directory", "Select an OCI layout directory.")
            return

        def task() -> str:
            probs = verify_oci_layout(ld)
            if not probs:
                return f"✓ valid OCI layout: {os.path.abspath(ld)}"
            return "✗ OCI layout verification failed:\n" + "\n".join(f"  - {p}" for p in probs)

        self._start_worker("inspect", task)

    def _run_export(self) -> None:
        ld = self.layout_var.get().strip()
        if not ld:
            messagebox.showwarning("Missing directory", "Select an OCI layout directory.")
            return
        out = filedialog.asksaveasfilename(title="Save Docker Archive", defaultextension=".tar", filetypes=[("Tarball", "*.tar")])
        if not out:
            return
        tag = self.tag_var.get().strip() or "app:latest"

        def task() -> str:
            dest = OciLayout(ld, create=False).export_docker_archive(out, repo_tag=tag)
            return f"✓ Exported Docker archive ({tag}) -> {dest}"

        self._start_worker("inspect", task)

    def _run_pull(self) -> None:
        ref = self.reg_ref_var.get().strip()
        ld = self.reg_dir_var.get().strip()
        if not ref or not ld:
            messagebox.showwarning("Missing fields", "Specify an image ref and layout directory.")
            return
        os_name = self.os_var.get().strip() or "linux"
        arch = self.arch_var.get().strip() or "amd64"
        u = self.user_var.get().strip() or None
        p = self.pass_var.get() or None

        def task() -> str:
            c = RegistryClient(username=u, password=p)
            man, cfg = c.pull_image(ref, ld, arch=arch, os_name=os_name)
            return (
                f"✓ Pulled {ref} -> {os.path.abspath(ld)}\n"
                f"  Platform: {cfg.get('os')}/{cfg.get('architecture')}\n"
                f"  Layers  : {len(man.get('layers', []))}"
            )

        self._start_worker("registry", task)

    def _run_push(self) -> None:
        ref = self.reg_ref_var.get().strip()
        ld = self.reg_dir_var.get().strip()
        if not ref or not ld:
            messagebox.showwarning("Missing fields", "Specify a layout directory and target image ref.")
            return
        u = self.user_var.get().strip() or None
        p = self.pass_var.get() or None

        def task() -> str:
            c = RegistryClient(username=u, password=p)
            dig = c.push_image(ld, ref)
            return f"✓ Pushed {os.path.abspath(ld)} -> {ref}\n  Digest: {dig}"

        self._start_worker("registry", task)


def launch_gui() -> None:
    root = tk.Tk()
    OciBuildApp(root)
    root.mainloop()
