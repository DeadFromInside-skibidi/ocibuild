"""
ocibuild.tarlayer — Deterministic POSIX Layer Builder (Windows-safe)
====================================================================
Builds reproducible uncompressed ``tar`` streams and compressed OCI layers
(gzip or zstd) from host files/directories while fixing Windows CRLF line
endings and setting explicit POSIX ownership, modes, symlinks, and whiteouts.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import os
import tarfile
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

TEXT_EXTENSIONS = {
    "sh", "bash", "zsh", "py", "js", "ts", "mjs", "json", "toml", "yaml",
    "yml", "ini", "conf", "cfg", "txt", "md", "html", "css", "svg", "xml",
    "env", "csv", "properties",
}


def is_text_payload(filename: str, data: bytes) -> bool:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else filename.lower()
    if ext in TEXT_EXTENSIONS:
        return b"\x00" not in data[:8192]
    if data[:2] == b"#!":
        return True
    probe = data[:8192]
    if b"\x00" in probe:
        return False
    if probe and sum(1 for b in probe if b > 127) / len(probe) > 0.30:
        return False
    return True


@dataclass
class LayerEntry:
    path: str  # POSIX path without leading slash
    kind: str  # 'dir' | 'file' | 'symlink' | 'whiteout'
    data: bytes = b""
    link_target: str = ""
    mode: int = 0o644
    uid: int = 0
    gid: int = 0
    uname: str = "root"
    gname: str = "root"


@dataclass
class BuiltLayer:
    diff_id: str          # "sha256:..." of uncompressed tar
    blob_digest: str      # "sha256:..." of compressed blob
    blob_bytes: bytes
    media_type: str
    tar_bytes: bytes


def _norm_rel(path: str) -> str:
    parts = [p for p in path.replace("\\", "/").split("/") if p and p != "."]
    return "/".join(parts)


def collect_host_tree(
    host_path: str,
    dest_path: str,
    uid: int = 0,
    gid: int = 0,
    file_mode: Optional[int] = None,
    dir_mode: int = 0o755,
    crlf_fix: bool = True,
) -> List[LayerEntry]:
    """Collect a host file or directory tree into sorted ``LayerEntry`` objects."""
    entries: List[LayerEntry] = []
    dest = _norm_rel(dest_path)

    # Ensure parent directories exist cleanly
    if dest:
        parts = dest.split("/")
        for i in range(1, len(parts) + (1 if os.path.isdir(host_path) else 0)):
            entries.append(LayerEntry(path="/".join(parts[:i]), kind="dir", mode=dir_mode, uid=uid, gid=gid))

    if os.path.isfile(host_path):
        with open(host_path, "rb") as fh:
            raw = fh.read()
        fname = os.path.basename(host_path)
        if crlf_fix and is_text_payload(fname, raw):
            raw = raw.replace(b"\r\n", b"\n")
        if file_mode is not None:
            mode = file_mode
        elif raw[:2] == b"#!" or raw[:4] == b"\x7fELF":
            mode = 0o755
        else:
            mode = 0o644
        target = dest if dest else fname
        entries.append(LayerEntry(path=target, kind="file", data=raw, mode=mode, uid=uid, gid=gid))
        return entries

    if not os.path.isdir(host_path):
        raise FileNotFoundError(f"COPY source not found: {host_path}")

    base = os.path.normpath(host_path)
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, base).replace("\\", "/")
        if rel_dir != ".":
            vdir = f"{dest}/{rel_dir}".strip("/")
            entries.append(LayerEntry(path=vdir, kind="dir", mode=dir_mode, uid=uid, gid=gid))
        for fn in sorted(filenames):
            hp = os.path.join(dirpath, fn)
            rel_f = fn if rel_dir == "." else f"{rel_dir}/{fn}"
            vfile = f"{dest}/{rel_f}".strip("/")
            with open(hp, "rb") as fh:
                raw = fh.read()
            if crlf_fix and is_text_payload(fn, raw):
                raw = raw.replace(b"\r\n", b"\n")
            if file_mode is not None:
                mode = file_mode
            elif raw[:2] == b"#!" or raw[:4] == b"\x7fELF":
                mode = 0o755
            else:
                mode = 0o644
            entries.append(LayerEntry(path=vfile, kind="file", data=raw, mode=mode, uid=uid, gid=gid))
    return entries


def build_layer(
    entries: List[LayerEntry],
    mtime: int = 0,
    compression: str = "gzip",
) -> BuiltLayer:
    """Serialize *entries* into a deterministic tar + compressed OCI layer."""
    by_path: Dict[str, LayerEntry] = {}
    for e in entries:
        norm = _norm_rel(e.path)
        if not norm:
            continue
        # Ensure parent directories exist in layer
        parts = norm.split("/")
        for i in range(1, len(parts)):
            pdir = "/".join(parts[:i])
            if pdir not in by_path:
                by_path[pdir] = LayerEntry(path=pdir, kind="dir", mode=0o755, uid=e.uid, gid=e.gid)
        by_path[norm] = LayerEntry(
            path=norm, kind=e.kind, data=e.data, link_target=e.link_target,
            mode=e.mode, uid=e.uid, gid=e.gid, uname=e.uname, gname=e.gname,
        )

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for path in sorted(by_path):
            e = by_path[path]
            ti = tarfile.TarInfo(path)
            ti.mtime = mtime
            ti.uid = e.uid
            ti.gid = e.gid
            ti.uname = e.uname
            ti.gname = e.gname
            if e.kind == "dir":
                ti.type = tarfile.DIRTYPE
                ti.mode = e.mode or 0o755
                tf.addfile(ti)
            elif e.kind == "symlink":
                ti.type = tarfile.SYMTYPE
                ti.linkname = e.link_target
                ti.mode = 0o777
                tf.addfile(ti)
            elif e.kind == "whiteout":
                ti.type = tarfile.REGTYPE
                ti.size = 0
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(b""))
            else:
                ti.type = tarfile.REGTYPE
                ti.size = len(e.data)
                ti.mode = e.mode
                tf.addfile(ti, io.BytesIO(e.data))

    tar_bytes = buf.getvalue()
    diff_id = "sha256:" + hashlib.sha256(tar_bytes).hexdigest()

    comp = compression.lower().strip()
    if comp in ("gzip", "gz"):
        blob = gzip.compress(tar_bytes, compresslevel=6, mtime=0)
        mtype = "application/vnd.oci.image.layer.v1.tar+gzip"
    elif comp in ("zstd", "zstandard"):
        import zstandard

        blob = zstandard.ZstdCompressor(level=9).compress(tar_bytes)
        mtype = "application/vnd.oci.image.layer.v1.tar+zstd"
    elif comp in ("none", "raw", "tar"):
        blob = tar_bytes
        mtype = "application/vnd.oci.image.layer.v1.tar"
    else:
        raise ValueError(f"Unsupported layer compression: {compression!r}")

    blob_digest = "sha256:" + hashlib.sha256(blob).hexdigest()
    return BuiltLayer(
        diff_id=diff_id,
        blob_digest=blob_digest,
        blob_bytes=blob,
        media_type=mtype,
        tar_bytes=tar_bytes,
    )
