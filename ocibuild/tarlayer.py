"""
ocibuild.tarlayer — Deterministic POSIX Layer Builder (Windows-safe)
====================================================================
Builds reproducible uncompressed ``tar`` streams and compressed OCI layers
(gzip or zstd) from host files/directories while fixing Windows CRLF/BOM
issues on scripts and setting explicit POSIX ownership, modes, symlinks,
and whiteouts.
"""

from __future__ import annotations

import fnmatch
import gzip
import hashlib
import io
import os
import tarfile
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

TEXT_EXTENSIONS = {
    "sh", "bash", "zsh", "py", "js", "ts", "mjs", "json", "toml", "yaml",
    "yml", "ini", "conf", "cfg", "txt", "md", "html", "css", "svg", "xml",
    "env", "csv", "properties",
}

DEFAULT_EXCLUDES = ("__pycache__", "*.pyc", "*.pyo", ".git", ".DS_Store", "Thumbs.db")


def is_text_payload(filename: str, data: bytes) -> bool:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else filename.lower()
    if ext in TEXT_EXTENSIONS:
        return b"\x00" not in data[:8192]
    probe_shebang = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    if probe_shebang[:2] == b"#!":
        return True
    probe = data[:8192]
    if b"\x00" in probe:
        return False
    if probe and sum(1 for b in probe if b > 127) / len(probe) > 0.30:
        return False
    return True


def _normalize_text_bytes(fname: str, raw: bytes) -> bytes:
    if raw.startswith(b"\xef\xbb\xbf") and raw[3:5] == b"#!":
        raw = raw[3:]
    if is_text_payload(fname, raw):
        raw = raw.replace(b"\r\n", b"\n")
    return raw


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
    raw_parts = path.replace("\\", "/").split("/")
    parts: List[str] = []
    for p in raw_parts:
        if not p or p == ".":
            continue
        if p == "..":
            raise ValueError(f"Path traversal '..' is not allowed in container path: {path!r}")
        parts.append(p)
    return "/".join(parts)


def _is_excluded(rel_path: str, name: str, patterns: Sequence[str]) -> bool:
    for pat in patterns:
        if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel_path, pat):
            return True
    return False


def collect_host_tree(
    host_path: str,
    dest_path: str,
    uid: int = 0,
    gid: int = 0,
    file_mode: Optional[int] = None,
    dir_mode: int = 0o755,
    crlf_fix: bool = True,
    excludes: Sequence[str] = DEFAULT_EXCLUDES,
) -> List[LayerEntry]:
    """Collect a host file or directory tree into sorted ``LayerEntry`` objects."""
    entries: List[LayerEntry] = []
    dest = _norm_rel(dest_path)

    if dest:
        parts = dest.split("/")
        for i in range(1, len(parts) + (1 if os.path.isdir(host_path) else 0)):
            entries.append(LayerEntry(path="/".join(parts[:i]), kind="dir", mode=dir_mode, uid=uid, gid=gid))

    if os.path.islink(host_path):
        target = dest if dest else os.path.basename(os.path.normpath(host_path))
        entries.append(LayerEntry(path=target, kind="symlink", link_target=os.readlink(host_path), uid=uid, gid=gid))
        return entries

    if os.path.isfile(host_path):
        with open(host_path, "rb") as fh:
            raw = fh.read()
        fname = os.path.basename(host_path)
        if crlf_fix:
            raw = _normalize_text_bytes(fname, raw)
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
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        rel_dir = os.path.relpath(dirpath, base).replace("\\", "/")
        kept_dirs: List[str] = []
        for dn in sorted(dirnames):
            rel_sub = dn if rel_dir == "." else f"{rel_dir}/{dn}"
            if _is_excluded(rel_sub, dn, excludes):
                continue
            full_sub = os.path.join(dirpath, dn)
            if os.path.islink(full_sub):
                vlink = f"{dest}/{rel_sub}".strip("/")
                entries.append(LayerEntry(path=vlink, kind="symlink", link_target=os.readlink(full_sub), uid=uid, gid=gid))
            else:
                kept_dirs.append(dn)
        dirnames[:] = kept_dirs

        if rel_dir != ".":
            vdir = f"{dest}/{rel_dir}".strip("/")
            entries.append(LayerEntry(path=vdir, kind="dir", mode=dir_mode, uid=uid, gid=gid))
        for fn in sorted(filenames):
            rel_f = fn if rel_dir == "." else f"{rel_dir}/{fn}"
            if _is_excluded(rel_f, fn, excludes):
                continue
            hp = os.path.join(dirpath, fn)
            vfile = f"{dest}/{rel_f}".strip("/")
            if os.path.islink(hp):
                entries.append(LayerEntry(path=vfile, kind="symlink", link_target=os.readlink(hp), uid=uid, gid=gid))
                continue
            with open(hp, "rb") as fh:
                raw = fh.read()
            if crlf_fix:
                raw = _normalize_text_bytes(fn, raw)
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
        try:
            import zstandard
        except ImportError as exc:
            raise ValueError("zstd layer compression requires the optional 'zstandard' package") from exc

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
