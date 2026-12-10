"""
ocibuild.config — Declarative ``container.toml`` Image Builder
==============================================================
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .image import ImageConfigSpec, OciLayout
from .registry import RegistryClient
from .tarlayer import LayerEntry, build_layer, collect_host_tree


def _load_toml(path: str) -> Dict[str, Any]:
    try:
        import tomllib
    except ImportError:  # pragma: no cover
        import tomli as tomllib  # type: ignore[no-redef]
    with open(path, "rb") as fh:
        return tomllib.loads(fh.read().decode("utf-8-sig"))


def _parse_perm(spec: str) -> tuple[int, int, int]:
    parts = spec.split(":")
    if len(parts) != 3:
        raise ValueError(f"Permission spec must be 'uid:gid:octal_mode', got {spec!r}")
    return int(parts[0]), int(parts[1]), int(parts[2], 8)


@dataclass
class BuildSummary:
    layout_dir: str
    manifest_digest: str
    size: int
    ref_name: str
    docker_tar: Optional[str] = None


def build_from_manifest(manifest_path: str, client: Optional[RegistryClient] = None) -> BuildSummary:
    abs_path = os.path.abspath(manifest_path)
    proj_dir = os.path.dirname(abs_path)
    d = _load_toml(abs_path)

    def absp(p: str) -> str:
        return p if (not p or os.path.isabs(p)) else os.path.join(proj_dir, p)

    ref_name = str(d.get("tag", d.get("name", "app:latest")))
    os_name = str(d.get("os", "linux"))
    arch = str(d.get("arch", "amd64"))
    variant = str(d.get("variant", ""))
    base_ref = str(d.get("base", "scratch"))
    out_dir = absp(str(d.get("output", "oci-out")))
    comp = str(d.get("compression", "gzip"))
    epoch = int(d["source_date_epoch"]) if d.get("source_date_epoch") is not None else 0

    layout = OciLayout(out_dir)
    base_manifest: Optional[Dict[str, Any]] = None
    base_config: Optional[Dict[str, Any]] = None
    if base_ref and base_ref != "scratch":
        reg = client or RegistryClient()
        base_manifest, base_config = reg.pull_image(base_ref, out_dir, arch=arch, os_name=os_name)

    perm_overrides = {
        "/" + k.replace("\\", "/").lstrip("/"): _parse_perm(str(v))
        for k, v in dict(d.get("permissions", {})).items()
    }

    layers = []
    copies = d.get("copy", [])
    if copies or d.get("symlinks") or d.get("remove"):
        entries: List[LayerEntry] = []
        for cp in copies:
            src = absp(str(cp["src"]))
            dest = str(cp["dest"])
            uid = int(cp.get("uid", 0))
            gid = int(cp.get("gid", 0))
            mode = int(str(cp["mode"]), 8) if "mode" in cp else None
            crlf = bool(cp.get("crlf_fix", True))
            entries.extend(collect_host_tree(src, dest, uid=uid, gid=gid, file_mode=mode, crlf_fix=crlf))

        for link_path, target in dict(d.get("symlinks", {})).items():
            entries.append(LayerEntry(path=link_path.lstrip("/"), kind="symlink", link_target=str(target)))

        for rm_path in d.get("remove", []):
            norm = "/" + str(rm_path).replace("\\", "/").lstrip("/")
            parent = os.path.dirname(norm).lstrip("/")
            base = os.path.basename(norm)
            wh = f"{parent}/.wh.{base}".lstrip("/") if parent else f".wh.{base}"
            entries.append(LayerEntry(path=wh, kind="whiteout"))

        # Apply explicit permissions overrides
        for e in entries:
            key = "/" + e.path.lstrip("/")
            if key in perm_overrides:
                u, g, m = perm_overrides[key]
                e.uid, e.gid, e.mode = u, g, m

        layers.append(build_layer(entries, mtime=epoch, compression=comp))

    env_list = [f"{k}={v}" for k, v in dict(d.get("env", {})).items()]
    spec = ImageConfigSpec(
        os=os_name,
        arch=arch,
        variant=variant,
        entrypoint=[str(x) for x in d.get("entrypoint", [])],
        cmd=[str(x) for x in d.get("cmd", [])],
        env=env_list or ImageConfigSpec().env,
        workdir=str(d.get("workdir", "")),
        user=str(d.get("user", "")),
        exposed_ports=[str(x) for x in d.get("expose", [])],
        labels={str(k): str(v) for k, v in dict(d.get("labels", {})).items()},
    )
    desc = layout.commit_manifest(
        spec, layers, base_manifest=base_manifest, base_config=base_config, ref_name=ref_name, epoch=epoch
    )

    docker_tar: Optional[str] = None
    if d.get("docker_tar"):
        docker_tar = layout.export_docker_archive(absp(str(d["docker_tar"])), repo_tag=ref_name, manifest_digest=desc["digest"])

    return BuildSummary(
        layout_dir=out_dir,
        manifest_digest=desc["digest"],
        size=desc["size"],
        ref_name=ref_name,
        docker_tar=docker_tar,
    )
