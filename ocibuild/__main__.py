"""
ocibuild.__main__ — Command-Line Interface
==========================================
    ocibuild init DIR                         scaffold a container.toml project
    ocibuild build container.toml             build OCI layout (and optional docker tar)
    ocibuild inspect oci-out                  print manifests, config & layers
    ocibuild verify oci-out                   verify SHA-256 digests & diff_ids
    ocibuild pull IMAGE -o oci-out            pull an OCI image without Docker
    ocibuild push oci-out ghcr.io/user/app    push an OCI image to any Registry v2
    ocibuild export-docker oci-out -o app.tar export docker-loadable tarball
    ocibuild gui                              launch the Windows-10-style Tkinter GUI
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List

from . import __version__
from .config import build_from_manifest
from .image import OciLayout
from .inspect import inspect_layout_data, inspect_oci_layout, verify_oci_layout
from .registry import RegistryClient


def _utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


_STARTER = """tag        = "myapp:latest"
base       = "scratch"
os         = "linux"
arch       = "amd64"
output     = "oci-out"
# docker_tar = "myapp.tar"
source_date_epoch = 1700000000

entrypoint = ["/app/run.sh"]
workdir    = "/app"
user       = "1000:1000"

[env]
PATH = "/usr/local/bin:/usr/bin:/bin"

[labels]
"org.opencontainers.image.title" = "MyApp"

[[copy]]
src  = "app"
dest = "/app"

[permissions]
"/app/run.sh" = "1000:1000:755"
"""


def main(argv: List[str] | None = None) -> int:
    _utf8_console()
    parser = argparse.ArgumentParser(prog="ocibuild", description="Daemonless pure-Python OCI container builder & pusher")
    parser.add_argument("--version", action="version", version=f"ocibuild {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="scaffold a starter container.toml project")
    p_init.add_argument("dir")
    p_init.add_argument("--json", action="store_true", help="output machine-readable JSON")

    p_bld = sub.add_parser("build", help="build an OCI layout from container.toml")
    p_bld.add_argument("manifest")
    p_bld.add_argument("--dry-run", action="store_true", help="build layer in memory without writing OCI layout")
    p_bld.add_argument("--json", action="store_true", help="output machine-readable JSON")

    p_ins = sub.add_parser("inspect", help="inspect an OCI layout directory")
    p_ins.add_argument("layout")
    p_ins.add_argument("--json", action="store_true", help="output machine-readable JSON")

    p_ver = sub.add_parser("verify", help="verify digests & diff_ids in an OCI layout")
    p_ver.add_argument("layout")
    p_ver.add_argument("--json", action="store_true", help="output machine-readable JSON")

    p_pull = sub.add_parser("pull", help="pull an image from an OCI registry into a layout")
    p_pull.add_argument("ref")
    p_pull.add_argument("-o", "--output", default="oci-out")
    p_pull.add_argument("--arch", default="amd64")
    p_pull.add_argument("--os", dest="os_name", default="linux")
    p_pull.add_argument("-u", "--username")
    p_pull.add_argument("-p", "--password")
    p_pull.add_argument("--json", action="store_true", help="output machine-readable JSON")

    p_push = sub.add_parser("push", help="push an OCI layout to a remote registry")
    p_push.add_argument("layout")
    p_push.add_argument("ref")
    p_push.add_argument("-u", "--username")
    p_push.add_argument("-p", "--password")
    p_push.add_argument("--json", action="store_true", help="output machine-readable JSON")

    p_exp = sub.add_parser("export-docker", help="export an OCI layout as a docker-loadable tarball")
    p_exp.add_argument("layout")
    p_exp.add_argument("-o", "--output", required=True)
    p_exp.add_argument("--tag", default="app:latest")
    p_exp.add_argument("--json", action="store_true", help="output machine-readable JSON")

    sub.add_parser("gui", help="launch the OCIBuild Tkinter desktop GUI")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "gui":
            from .gui import launch_gui

            launch_gui()
            return 0

        if args.cmd == "init":
            os.makedirs(os.path.join(args.dir, "app"), exist_ok=True)
            mp = os.path.join(args.dir, "container.toml")
            if os.path.exists(mp):
                raise FileExistsError(f"{mp} already exists")
            with open(mp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(_STARTER)
            with open(os.path.join(args.dir, "app", "run.sh"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("#!/bin/sh\necho 'Hello from ocibuild!'\n")
            if args.json:
                print(json.dumps({"created": os.path.abspath(mp)}, indent=2))
            else:
                print(f"✓ Created {mp}")
            return 0

        if args.cmd == "build":
            res = build_from_manifest(args.manifest, dry_run=args.dry_run)
            if args.json:
                print(json.dumps(res.to_dict(), indent=2))
            else:
                verb = "Dry-run plan" if res.dry_run else "Built OCI image"
                print(f"✓ {verb} {res.ref_name} ({res.manifest_digest})")
                print(f"  Layout: {res.layout_dir} ({res.layer_count} layer(s))")
                if res.docker_tar:
                    print(f"  Docker tar: {res.docker_tar}")
                for w in res.warnings:
                    print(f"  ! warning: {w}")
            return 0

        if args.cmd == "inspect":
            if args.json:
                print(json.dumps(inspect_layout_data(args.layout), indent=2))
            else:
                inspect_oci_layout(args.layout)
            return 0

        if args.cmd == "verify":
            probs = verify_oci_layout(args.layout)
            if args.json:
                print(json.dumps({"ok": len(probs) == 0, "layout_dir": os.path.abspath(args.layout), "problems": probs}, indent=2))
            else:
                for p in probs:
                    print(f"✗ {p}", file=sys.stderr)
                if not probs:
                    print("✓ valid OCI layout")
            return 1 if probs else 0

        if args.cmd == "pull":
            c = RegistryClient(username=args.username, password=args.password)
            man, cfg = c.pull_image(args.ref, args.output, arch=args.arch, os_name=args.os_name)
            if args.json:
                print(json.dumps({
                    "ref": args.ref,
                    "output": os.path.abspath(args.output),
                    "os": cfg.get("os"),
                    "architecture": cfg.get("architecture"),
                    "layers": len(man.get("layers", [])),
                }, indent=2))
            else:
                print(
                    f"✓ Pulled {args.ref} ({cfg.get('os')}/{cfg.get('architecture')}, "
                    f"{len(man.get('layers', []))} layers) -> {args.output}"
                )
            return 0

        if args.cmd == "push":
            c = RegistryClient(username=args.username, password=args.password)
            dig = c.push_image(args.layout, args.ref)
            if args.json:
                print(json.dumps({"ref": args.ref, "digest": dig}, indent=2))
            else:
                print(f"✓ Pushed {args.ref} ({dig})")
            return 0

        if args.cmd == "export-docker":
            out = OciLayout(args.layout, create=False).export_docker_archive(args.output, repo_tag=args.tag)
            if args.json:
                print(json.dumps({"output": out, "tag": args.tag}, indent=2))
            else:
                print(f"✓ Exported Docker archive -> {out}")
            return 0
        return 1
    except KeyboardInterrupt:
        print("✗ Interrupted", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
