"""
ocibuild.inspect — OCI Image Layout Inspector & Digest Verifier
===============================================================
Reads back an OCI Image Layout and verifies every structural invariant:
``oci-layout`` version, ``index.json`` manifest entries, blob SHA-256 digests
and sizes, config JSON schema, and uncompressed ``rootfs.diff_ids`` vs
decompressed layer tars.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
from typing import Any, Dict, List

from .image import OciLayout, sha256_digest


def _decompress_layer(raw: bytes, media_type: str) -> bytes:
    if media_type.endswith("+gzip") or raw[:2] == b"\x1f\x8b":
        return gzip.decompress(raw)
    if media_type.endswith("+zstd") or raw[:4] == b"\x28\xb5\x2f\xfd":
        import zstandard

        return zstandard.ZstdDecompressor(max_window_size=1 << 31).stream_reader(
            io.BytesIO(raw), read_across_frames=True
        ).read()
    return raw


def verify_oci_layout(layout_dir: str) -> List[str]:
    problems: List[str] = []
    lfile = os.path.join(layout_dir, "oci-layout")
    if not os.path.isfile(lfile):
        return ["missing oci-layout file"]
    try:
        with open(lfile, "r", encoding="utf-8") as fh:
            lobj = json.loads(fh.read())
        if lobj.get("imageLayoutVersion") != "1.0.0":
            problems.append(f"unexpected imageLayoutVersion: {lobj.get('imageLayoutVersion')!r}")
    except Exception as exc:
        problems.append(f"invalid oci-layout JSON: {exc}")

    idx_file = os.path.join(layout_dir, "index.json")
    if not os.path.isfile(idx_file):
        return problems + ["missing index.json"]

    layout = OciLayout(layout_dir)
    idx = layout.read_index()
    manifests = idx.get("manifests", [])
    if not manifests:
        problems.append("index.json lists zero manifests")
        return problems

    for mdesc in manifests:
        dig = mdesc.get("digest", "")
        if not layout.has_blob(dig):
            problems.append(f"missing manifest blob {dig}")
            continue
        mraw = layout.get_blob(dig)
        if sha256_digest(mraw) != dig:
            problems.append(f"manifest blob digest mismatch for {dig}")
            continue
        if len(mraw) != mdesc.get("size", -1):
            problems.append(f"manifest blob size mismatch for {dig}")
        man = json.loads(mraw.decode("utf-8"))

        cfg_desc = man.get("config", {})
        cdig = cfg_desc.get("digest", "")
        if not layout.has_blob(cdig):
            problems.append(f"missing config blob {cdig}")
            continue
        craw = layout.get_blob(cdig)
        if sha256_digest(craw) != cdig:
            problems.append(f"config blob digest mismatch for {cdig}")
            continue
        cfg = json.loads(craw.decode("utf-8"))
        diff_ids = cfg.get("rootfs", {}).get("diff_ids", [])
        layers = man.get("layers", [])
        if len(diff_ids) != len(layers):
            problems.append(f"rootfs.diff_ids count ({len(diff_ids)}) != layers count ({len(layers)})")

        for i, ldesc in enumerate(layers):
            ldig = ldesc.get("digest", "")
            if not layout.has_blob(ldig):
                problems.append(f"missing layer blob {ldig}")
                continue
            lraw = layout.get_blob(ldig)
            if sha256_digest(lraw) != ldig:
                problems.append(f"layer blob digest mismatch for {ldig}")
                continue
            if len(lraw) != ldesc.get("size", -1):
                problems.append(f"layer blob size mismatch for {ldig}")
            tar_raw = _decompress_layer(lraw, ldesc.get("mediaType", ""))
            actual_diff = "sha256:" + hashlib.sha256(tar_raw).hexdigest()
            if i < len(diff_ids) and actual_diff != diff_ids[i]:
                problems.append(f"layer {i} diff_id mismatch: {actual_diff} != {diff_ids[i]}")

    return problems


def inspect_oci_layout(layout_dir: str) -> None:
    layout = OciLayout(layout_dir)
    idx = layout.read_index()
    print(f"OCI Layout: {layout.path}")
    for mdesc in idx.get("manifests", []):
        ref = mdesc.get("annotations", {}).get("org.opencontainers.image.ref.name", "-")
        plat = mdesc.get("platform", {})
        print(f"Manifest {mdesc['digest']} ({plat.get('os', '?')}/{plat.get('architecture', '?')}) ref={ref}")
        man = json.loads(layout.get_blob(mdesc["digest"]).decode("utf-8"))
        cfg = json.loads(layout.get_blob(man["config"]["digest"]).decode("utf-8"))
        c = cfg.get("config", {})
        print(f"  Entrypoint: {c.get('Entrypoint')}  Cmd: {c.get('Cmd')}  User: {c.get('User') or '0:0'}")
        print(f"  Layers ({len(man.get('layers', []))}):")
        for i, ldesc in enumerate(man.get("layers", [])):
            print(f"    [{i}] {ldesc['digest'][:24]}…  {ldesc['size']:>10,} B  ({ldesc['mediaType']})")
    probs = verify_oci_layout(layout_dir)
    print("Verification:", "✓ valid OCI layout" if not probs else f"✗ {len(probs)} issue(s)")
    for p in probs:
        print(f"  ✗ {p}")
