"""
ocibuild.image — OCI Image Layout v1.0 & Docker Archive Writer
==============================================================
Assembles valid OCI Image Layouts (``oci-layout``, ``blobs/sha256/*``,
``index.json``, OCI config & manifest JSONs), layers new filesystem layers
onto existing OCI base images, creates multi-architecture OCI indexes, and
exports ``docker load``-compatible tarballs.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import tarfile
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .tarlayer import BuiltLayer

OCI_LAYOUT_VERSION = "1.0.0"
MEDIA_TYPE_INDEX = "application/vnd.oci.image.index.v1+json"
MEDIA_TYPE_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
MEDIA_TYPE_CONFIG = "application/vnd.oci.image.config.v1+json"
MEDIA_TYPE_LAYER_GZIP = "application/vnd.oci.image.layer.v1.tar+gzip"
MEDIA_TYPE_LAYER_ZSTD = "application/vnd.oci.image.layer.v1.tar+zstd"
MEDIA_TYPE_LAYER_TAR = "application/vnd.oci.image.layer.v1.tar"
MEDIA_TYPE_EMPTY = "application/vnd.oci.empty.v1+json"

_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def sha256_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _split_repo_tag(repo_tag: str) -> Tuple[str, str]:
    raw = repo_tag.strip() or "app:latest"
    if "@" in raw:
        raw = raw.split("@", 1)[0]
    last_slash = raw.rfind("/")
    last_colon = raw.rfind(":")
    if last_colon > last_slash:
        return raw[:last_colon], raw[last_colon + 1:] or "latest"
    return raw, "latest"


@dataclass
class ImageConfigSpec:
    os: str = "linux"
    arch: str = "amd64"
    variant: str = ""
    entrypoint: List[str] = field(default_factory=list)
    cmd: List[str] = field(default_factory=list)
    env: List[str] = field(default_factory=lambda: ["PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"])
    workdir: str = ""
    user: str = ""
    exposed_ports: List[str] = field(default_factory=list)
    labels: Dict[str, str] = field(default_factory=dict)
    created: Optional[str] = None
    author: str = "ocibuild"


def _iso_timestamp(epoch: Optional[int]) -> str:
    ts = int(epoch if epoch is not None else time.time())
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


class OciLayout:
    """Manages an OCI Image Layout directory on disk."""

    def __init__(self, path: str, create: bool = True) -> None:
        self.path = os.path.abspath(path)
        self.blobs_dir = os.path.join(self.path, "blobs", "sha256")
        if create:
            os.makedirs(self.blobs_dir, exist_ok=True)
            layout_file = os.path.join(self.path, "oci-layout")
            if not os.path.exists(layout_file):
                with open(layout_file, "wb") as fh:
                    fh.write(canonical_json({"imageLayoutVersion": OCI_LAYOUT_VERSION}))
            index_file = os.path.join(self.path, "index.json")
            if not os.path.exists(index_file):
                with open(index_file, "wb") as fh:
                    fh.write(canonical_json({"schemaVersion": 2, "mediaType": MEDIA_TYPE_INDEX, "manifests": []}))

    def _blob_path(self, digest: str) -> str:
        if not _SHA256_RE.match(digest):
            raise ValueError(f"Invalid sha256 digest: {digest!r}")
        return os.path.join(self.blobs_dir, digest.split(":", 1)[1])

    def put_blob(self, data: bytes) -> Tuple[str, int]:
        digest = sha256_digest(data)
        dest = self._blob_path(digest)
        if not os.path.exists(dest):
            tmp = dest + ".part"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, dest)
        return digest, len(data)

    def get_blob(self, digest: str) -> bytes:
        with open(self._blob_path(digest), "rb") as fh:
            return fh.read()

    def has_blob(self, digest: str) -> bool:
        if not _SHA256_RE.match(digest):
            return False
        return os.path.isfile(self._blob_path(digest))

    def read_index(self) -> Dict[str, Any]:
        with open(os.path.join(self.path, "index.json"), "rb") as fh:
            return json.loads(fh.read().decode("utf-8"))

    def write_index(self, index_obj: Dict[str, Any]) -> None:
        with open(os.path.join(self.path, "index.json"), "wb") as fh:
            fh.write(canonical_json(index_obj))

    def commit_manifest(
        self,
        spec: ImageConfigSpec,
        layers: List[BuiltLayer],
        base_manifest: Optional[Dict[str, Any]] = None,
        base_config: Optional[Dict[str, Any]] = None,
        ref_name: Optional[str] = None,
        epoch: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Write layers, config JSON, manifest JSON, and update ``index.json``."""
        created = spec.created or _iso_timestamp(epoch)

        layer_descriptors: List[Dict[str, Any]] = []
        diff_ids: List[str] = []
        history: List[Dict[str, Any]] = []

        if base_manifest is not None and base_config is not None:
            layer_descriptors.extend(list(base_manifest.get("layers", [])))
            diff_ids.extend(list(base_config.get("rootfs", {}).get("diff_ids", [])))
            history.extend(list(base_config.get("history", [])))

        for lyr in layers:
            dig, sz = self.put_blob(lyr.blob_bytes)
            layer_descriptors.append({"mediaType": lyr.media_type, "digest": dig, "size": sz})
            diff_ids.append(lyr.diff_id)
            history.append({"created": created, "created_by": "ocibuild COPY/layer"})

        base_c = dict(base_config.get("config", {})) if base_config else {}
        merged_env = list(base_c.get("Env") or [])
        existing_keys = {e.split("=", 1)[0]: i for i, e in enumerate(merged_env) if "=" in e}
        for e in spec.env:
            k = e.split("=", 1)[0]
            if k in existing_keys:
                merged_env[existing_keys[k]] = e
            else:
                existing_keys[k] = len(merged_env)
                merged_env.append(e)

        merged_labels = dict(base_c.get("Labels") or {})
        merged_labels.update(spec.labels)

        merged_ports = dict(base_c.get("ExposedPorts") or {})
        for p in spec.exposed_ports:
            port_key = p if "/" in p else f"{p}/tcp"
            merged_ports[port_key] = {}

        cfg_section: Dict[str, Any] = {}
        if merged_env:
            cfg_section["Env"] = merged_env
        if spec.entrypoint:
            cfg_section["Entrypoint"] = spec.entrypoint
        elif base_c.get("Entrypoint"):
            cfg_section["Entrypoint"] = base_c["Entrypoint"]
        if spec.cmd:
            cfg_section["Cmd"] = spec.cmd
        elif not spec.entrypoint and base_c.get("Cmd"):
            cfg_section["Cmd"] = base_c["Cmd"]
        if spec.workdir or base_c.get("WorkingDir"):
            cfg_section["WorkingDir"] = spec.workdir or base_c["WorkingDir"]
        if spec.user or base_c.get("User"):
            cfg_section["User"] = spec.user or base_c["User"]
        if merged_ports:
            cfg_section["ExposedPorts"] = merged_ports
        if merged_labels:
            cfg_section["Labels"] = merged_labels
        for passthrough in ("Volumes", "StopSignal"):
            if base_c.get(passthrough):
                cfg_section[passthrough] = base_c[passthrough]

        config_obj: Dict[str, Any] = {
            "created": created,
            "author": spec.author,
            "architecture": spec.arch,
            "os": spec.os,
            "config": cfg_section,
            "rootfs": {"type": "layers", "diff_ids": diff_ids},
            "history": history,
        }
        if spec.variant:
            config_obj["variant"] = spec.variant

        cfg_bytes = canonical_json(config_obj)
        cfg_digest, cfg_size = self.put_blob(cfg_bytes)

        manifest_obj: Dict[str, Any] = {
            "schemaVersion": 2,
            "mediaType": MEDIA_TYPE_MANIFEST,
            "config": {
                "mediaType": MEDIA_TYPE_CONFIG,
                "digest": cfg_digest,
                "size": cfg_size,
            },
            "layers": layer_descriptors,
        }
        if ref_name:
            manifest_obj["annotations"] = {"org.opencontainers.image.ref.name": ref_name}

        man_bytes = canonical_json(manifest_obj)
        man_digest, man_size = self.put_blob(man_bytes)

        desc: Dict[str, Any] = {
            "mediaType": MEDIA_TYPE_MANIFEST,
            "digest": man_digest,
            "size": man_size,
            "platform": {"architecture": spec.arch, "os": spec.os},
        }
        if spec.variant:
            desc["platform"]["variant"] = spec.variant
        if ref_name:
            desc["annotations"] = {"org.opencontainers.image.ref.name": ref_name}

        idx = self.read_index()
        manifests = [
            m for m in idx.get("manifests", [])
            if not (ref_name and m.get("annotations", {}).get("org.opencontainers.image.ref.name") == ref_name)
        ]
        manifests.append(desc)
        idx["manifests"] = manifests
        self.write_index(idx)
        return desc

    def commit_index(
        self,
        descriptors: List[Dict[str, Any]],
        ref_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Write a multi-platform OCI Image Index blob and register it in ``index.json``."""
        if not descriptors:
            raise ValueError("Cannot create an empty OCI image index")
        index_blob_obj: Dict[str, Any] = {
            "schemaVersion": 2,
            "mediaType": MEDIA_TYPE_INDEX,
            "manifests": list(descriptors),
        }
        if ref_name:
            index_blob_obj["annotations"] = {"org.opencontainers.image.ref.name": ref_name}
        raw = canonical_json(index_blob_obj)
        dig, sz = self.put_blob(raw)
        desc: Dict[str, Any] = {"mediaType": MEDIA_TYPE_INDEX, "digest": dig, "size": sz}
        if ref_name:
            desc["annotations"] = {"org.opencontainers.image.ref.name": ref_name}
        idx = self.read_index()
        manifests = [
            m for m in idx.get("manifests", [])
            if not (ref_name and m.get("annotations", {}).get("org.opencontainers.image.ref.name") == ref_name)
        ]
        manifests.append(desc)
        idx["manifests"] = manifests
        self.write_index(idx)
        return desc

    def export_docker_archive(
        self,
        out_tar_path: str,
        repo_tag: str = "app:latest",
        manifest_digest: Optional[str] = None,
    ) -> str:
        """Export an image from this OCI layout into a ``docker load``-compatible tarball."""
        idx = self.read_index()
        manifests = idx.get("manifests", [])
        if not manifests:
            raise ValueError("OCI layout has no manifests to export")
        desc = next((m for m in manifests if manifest_digest and m["digest"] == manifest_digest), manifests[0])
        if desc.get("mediaType") == MEDIA_TYPE_INDEX or "manifests" in json.loads(self.get_blob(desc["digest"]).decode("utf-8")):
            sub_idx = json.loads(self.get_blob(desc["digest"]).decode("utf-8"))
            sub_list = sub_idx.get("manifests", [])
            if not sub_list:
                raise ValueError("OCI image index has no child manifests")
            desc = sub_list[0]

        manifest = json.loads(self.get_blob(desc["digest"]).decode("utf-8"))
        cfg_digest = manifest["config"]["digest"]
        cfg_bytes = self.get_blob(cfg_digest)
        cfg_hex = cfg_digest.split(":", 1)[1]

        repo, tag = _split_repo_tag(repo_tag)
        layer_files: List[str] = []

        os.makedirs(os.path.dirname(os.path.abspath(out_tar_path)) or ".", exist_ok=True)
        with tarfile.open(out_tar_path, "w") as tf:
            ti_cfg = tarfile.TarInfo(f"{cfg_hex}.json")
            ti_cfg.size = len(cfg_bytes)
            ti_cfg.mode = 0o644
            tf.addfile(ti_cfg, io.BytesIO(cfg_bytes))

            for ldesc in manifest.get("layers", []):
                blob = self.get_blob(ldesc["digest"])
                mtype = ldesc.get("mediaType", "")
                if mtype.endswith("+gzip") or blob[:2] == b"\x1f\x8b":
                    raw_tar = gzip.decompress(blob)
                elif mtype.endswith("+zstd") or blob[:4] == b"\x28\xb5\x2f\xfd":
                    try:
                        import zstandard
                    except ImportError as exc:
                        raise ValueError("Decompressing zstd layers requires the optional 'zstandard' package") from exc

                    raw_tar = zstandard.ZstdDecompressor(max_window_size=1 << 31).stream_reader(
                        io.BytesIO(blob), read_across_frames=True
                    ).read()
                else:
                    raw_tar = blob
                lhex = hashlib.sha256(raw_tar).hexdigest()
                lname = f"blobs/sha256/{lhex}"
                if lname not in layer_files:
                    ti_l = tarfile.TarInfo(lname)
                    ti_l.size = len(raw_tar)
                    ti_l.mode = 0o644
                    tf.addfile(ti_l, io.BytesIO(raw_tar))
                layer_files.append(lname)

            doc_manifest = canonical_json([{
                "Config": f"{cfg_hex}.json",
                "RepoTags": [f"{repo}:{tag}"],
                "Layers": layer_files,
            }])
            ti_m = tarfile.TarInfo("manifest.json")
            ti_m.size = len(doc_manifest)
            ti_m.mode = 0o644
            tf.addfile(ti_m, io.BytesIO(doc_manifest))

            if layer_files:
                repos_json = canonical_json({repo: {tag: cfg_hex}})
                ti_r = tarfile.TarInfo("repositories")
                ti_r.size = len(repos_json)
                ti_r.mode = 0o644
                tf.addfile(ti_r, io.BytesIO(repos_json))

        return os.path.abspath(out_tar_path)
