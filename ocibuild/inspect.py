"""
ocibuild.inspect — OCI Image Layout Inspector & Digest Verifier
===============================================================
Reads back an OCI Image Layout (without creating or mutating files) and
verifies every structural invariant: ``oci-layout`` version, ``index.json``
schema, nested image indexes, blob SHA-256 digests and sizes, config JSON,
uncompressed ``rootfs.diff_ids``, and tar readability.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import tarfile
from typing import Any, Dict, List

from .image import MEDIA_TYPE_INDEX, OciLayout, sha256_digest


def _decompress_layer(raw: bytes, media_type: str) -> bytes:
    if media_type.endswith("+gzip") or raw[:2] == b"\x1f\x8b":
        return gzip.decompress(raw)
    if media_type.endswith("+zstd") or raw[:4] == b"\x28\xb5\x2f\xfd":
        try:
            import zstandard
        except ImportError as exc:
            raise ValueError("Decompressing zstd layers requires the optional 'zstandard' package") from exc

        return zstandard.ZstdDecompressor(max_window_size=1 << 31).stream_reader(
            io.BytesIO(raw), read_across_frames=True
        ).read()
    return raw


def _verify_manifest_desc(layout: OciLayout, mdesc: Dict[str, Any], problems: List[str], depth: int = 0) -> None:
    if depth > 4:
        problems.append("OCI index nesting exceeds depth limit")
        return
    dig = mdesc.get("digest", "")
    if not layout.has_blob(dig):
        problems.append(f"missing manifest blob {dig}")
        return
    mraw = layout.get_blob(dig)
    if sha256_digest(mraw) != dig:
        problems.append(f"manifest blob digest mismatch for {dig}")
        return
    if "size" in mdesc and len(mraw) != mdesc["size"]:
        problems.append(f"manifest blob size mismatch for {dig}")
    try:
        man = json.loads(mraw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        problems.append(f"invalid manifest JSON in {dig}: {exc}")
        return

    if mdesc.get("mediaType") == MEDIA_TYPE_INDEX or ("manifests" in man and "config" not in man):
        for child in man.get("manifests", []):
            _verify_manifest_desc(layout, child, problems, depth + 1)
        return

    cfg_desc = man.get("config", {})
    cdig = cfg_desc.get("digest", "")
    if not layout.has_blob(cdig):
        problems.append(f"missing config blob {cdig}")
        return
    craw = layout.get_blob(cdig)
    if sha256_digest(craw) != cdig:
        problems.append(f"config blob digest mismatch for {cdig}")
        return
    if "size" in cfg_desc and len(craw) != cfg_desc["size"]:
        problems.append(f"config blob size mismatch for {cdig}")
    try:
        cfg = json.loads(craw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        problems.append(f"invalid config JSON in {cdig}: {exc}")
        return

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
        if "size" in ldesc and len(lraw) != ldesc["size"]:
            problems.append(f"layer blob size mismatch for {ldig}")
        try:
            tar_raw = _decompress_layer(lraw, ldesc.get("mediaType", ""))
        except Exception as exc:  # noqa: BLE001
            problems.append(f"layer {i} decompression failed ({ldig}): {exc}")
            continue
        actual_diff = "sha256:" + hashlib.sha256(tar_raw).hexdigest()
        if i < len(diff_ids) and actual_diff != diff_ids[i]:
            problems.append(f"layer {i} diff_id mismatch: {actual_diff} != {diff_ids[i]}")
        try:
            with tarfile.open(fileobj=io.BytesIO(tar_raw), mode="r:*") as tf:
                _ = tf.getmembers()
        except tarfile.TarError as exc:
            problems.append(f"layer {i} tar archive corrupt ({ldig}): {exc}")


def verify_oci_layout(layout_dir: str) -> List[str]:
    problems: List[str] = []
    if not os.path.isdir(layout_dir):
        return [f"OCI layout directory not found: {layout_dir}"]
    lfile = os.path.join(layout_dir, "oci-layout")
    if not os.path.isfile(lfile):
        return ["missing oci-layout file"]
    try:
        with open(lfile, "r", encoding="utf-8") as fh:
            lobj = json.loads(fh.read())
        if lobj.get("imageLayoutVersion") != "1.0.0":
            problems.append(f"unexpected imageLayoutVersion: {lobj.get('imageLayoutVersion')!r}")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"invalid oci-layout JSON: {exc}")

    idx_file = os.path.join(layout_dir, "index.json")
    if not os.path.isfile(idx_file):
        return problems + ["missing index.json"]

    layout = OciLayout(layout_dir, create=False)
    try:
        idx = layout.read_index()
    except Exception as exc:  # noqa: BLE001
        return problems + [f"invalid index.json: {exc}"]

    if idx.get("schemaVersion") != 2:
        problems.append(f"unexpected index.json schemaVersion: {idx.get('schemaVersion')!r}")

    manifests = idx.get("manifests", [])
    if not manifests:
        problems.append("index.json lists zero manifests")
        return problems

    for mdesc in manifests:
        _verify_manifest_desc(layout, mdesc, problems)
    return problems


def inspect_layout_data(layout_dir: str) -> Dict[str, Any]:
    """Return structured metadata and verification status for an OCI layout directory."""
    layout = OciLayout(layout_dir, create=False)
    idx = layout.read_index()
    manifests_out: List[Dict[str, Any]] = []
    for mdesc in idx.get("manifests", []):
        ref = mdesc.get("annotations", {}).get("org.opencontainers.image.ref.name", "-")
        plat = mdesc.get("platform", {})
        entry: Dict[str, Any] = {
            "digest": mdesc.get("digest"),
            "mediaType": mdesc.get("mediaType"),
            "ref": ref,
            "os": plat.get("os", "?"),
            "architecture": plat.get("architecture", "?"),
            "layers": [],
        }
        if layout.has_blob(mdesc.get("digest", "")):
            man = json.loads(layout.get_blob(mdesc["digest"]).decode("utf-8"))
            if "config" in man and layout.has_blob(man["config"].get("digest", "")):
                cfg = json.loads(layout.get_blob(man["config"]["digest"]).decode("utf-8"))
                c = cfg.get("config", {})
                entry["entrypoint"] = c.get("Entrypoint")
                entry["cmd"] = c.get("Cmd")
                entry["user"] = c.get("User") or "0:0"
                entry["env"] = c.get("Env", [])
                entry["layers"] = list(man.get("layers", []))
            elif "manifests" in man:
                entry["child_manifests"] = list(man["manifests"])
        manifests_out.append(entry)
    probs = verify_oci_layout(layout_dir)
    return {
        "layout_dir": layout.path,
        "ok": len(probs) == 0,
        "problems": probs,
        "manifests": manifests_out,
    }


def inspect_oci_layout(layout_dir: str) -> None:
    data = inspect_layout_data(layout_dir)
    print(f"OCI Layout: {data['layout_dir']}")
    for m in data["manifests"]:
        print(f"Manifest {m['digest']} ({m['os']}/{m['architecture']}) ref={m['ref']}")
        if "child_manifests" in m:
            print(f"  Image Index ({len(m['child_manifests'])} child manifest(s))")
            continue
        print(f"  Entrypoint: {m.get('entrypoint')}  Cmd: {m.get('cmd')}  User: {m.get('user')}")
        layers = m.get("layers", [])
        print(f"  Layers ({len(layers)}):")
        for i, ldesc in enumerate(layers):
            print(f"    [{i}] {ldesc['digest'][:24]}…  {ldesc['size']:>10,} B  ({ldesc['mediaType']})")
    probs = data["problems"]
    print("Verification:", "✓ valid OCI layout" if not probs else f"✗ {len(probs)} issue(s)")
    for p in probs:
        print(f"  ✗ {p}")
