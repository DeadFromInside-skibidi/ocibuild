"""
ocibuild.registry — Pure-Stdlib OCI Distribution Spec v1.0 Client
===================================================================
Pulls and pushes OCI/Docker images over HTTP/HTTPS directly from Windows,
Linux, or macOS with zero Docker daemon:

* Parses ``registry/repository:tag`` references (defaults to ``registry-1.docker.io`` / ``library/``)
* Negotiates ``WWW-Authenticate: Bearer`` tokens & reads ``~/.docker/config.json``
* Pulls manifests (resolving multi-arch index/manifest lists & skipping attestation stubs)
* Verifies SHA-256 digests on every pulled config, layer, and pinned manifest
* Pushes missing blobs via ``HEAD`` + ``POST`` / ``PUT``, then ``PUT`` manifest or index
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from .image import MEDIA_TYPE_INDEX, MEDIA_TYPE_MANIFEST, OciLayout, sha256_digest

_USER_AGENT = "ocibuild/0.2.0"

ACCEPT_MANIFESTS = ", ".join([
    MEDIA_TYPE_MANIFEST,
    MEDIA_TYPE_INDEX,
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
])


@dataclass
class ImageRef:
    registry: str
    repository: str
    reference: str  # tag or @sha256:...
    scheme: str = "https"


def parse_image_ref(ref: str) -> ImageRef:
    scheme = "https"
    raw = ref.strip()
    if not raw:
        raise ValueError("Image reference cannot be empty")
    if raw.startswith("http://"):
        scheme = "http"
        raw = raw[7:]
    elif raw.startswith("https://"):
        raw = raw[8:]

    digest_part = ""
    if "@" in raw:
        raw, digest_part = raw.split("@", 1)
    if ":" in raw and "/" in raw and raw.rfind(":") > raw.rfind("/"):
        name_part, tag_part = raw.rsplit(":", 1)
    elif ":" in raw and "/" not in raw:
        name_part, tag_part = raw.rsplit(":", 1)
    else:
        name_part, tag_part = raw, "latest"
    reference = digest_part or tag_part

    parts = [p for p in name_part.split("/") if p]
    if not parts:
        raise ValueError(f"Invalid image reference: {ref!r}")
    if len(parts) == 1:
        registry = "registry-1.docker.io"
        repo = f"library/{parts[0]}"
    elif "." in parts[0] or ":" in parts[0] or parts[0] == "localhost":
        registry = parts[0]
        repo = "/".join(parts[1:])
        if not repo:
            raise ValueError(f"Missing repository name in image reference: {ref!r}")
        if registry == "docker.io" and "/" not in repo:
            repo = f"library/{repo}"
        if registry == "docker.io":
            registry = "registry-1.docker.io"
    else:
        registry = "registry-1.docker.io"
        repo = "/".join(parts)

    if registry.startswith(("localhost", "127.0.0.1")) and not ref.startswith("https://"):
        scheme = "http"
    return ImageRef(registry=registry, repository=repo, reference=reference, scheme=scheme)


def _docker_config_creds(registry: str) -> Optional[Tuple[str, str]]:
    cfg_path = os.path.join(os.path.expanduser("~"), ".docker", "config.json")
    if not os.path.isfile(cfg_path):
        return None
    try:
        with open(cfg_path, "r", encoding="utf-8") as fh:
            data = json.loads(fh.read())
        auths = data.get("auths", {})
        keys = [registry, f"https://{registry}"]
        if registry == "registry-1.docker.io":
            keys += ["https://index.docker.io/v1/", "index.docker.io", "docker.io"]
        for k in keys:
            entry = auths.get(k)
            if isinstance(entry, dict) and entry.get("auth"):
                dec = base64.b64decode(entry["auth"]).decode("utf-8", "replace")
                if ":" in dec:
                    u, p = dec.split(":", 1)
                    return u, p
    except Exception:  # noqa: BLE001
        return None
    return None


def _parse_bearer_challenge(header: str) -> Optional[Dict[str, str]]:
    if not header.lower().startswith("bearer "):
        return None
    params: Dict[str, str] = {}
    for m in re.finditer(r'([a-zA-Z0-9_]+)="([^"]*)"', header[7:]):
        params[m.group(1).lower()] = m.group(2)
    return params if "realm" in params else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Strip Authorization on cross-host signed blob CDN redirects
        if code in (301, 302, 303, 307, 308):
            return urllib.request.Request(newurl, method="GET")
        return None


class RegistryClient:
    """Minimal OCI Distribution v2 HTTP client."""

    def __init__(
        self,
        username: Optional[str] = None,
        password: Optional[str] = None,
        timeout: float = 60.0,
    ) -> None:
        self.username = username
        self.password = password
        self.timeout = timeout
        self._tokens: Dict[Tuple[str, str], str] = {}

    def _creds(self, registry: str) -> Optional[Tuple[str, str]]:
        if self.username is not None and self.password is not None:
            return self.username, self.password
        return _docker_config_creds(registry)

    def _fetch_bearer(self, challenge: Dict[str, str], registry: str, scope: str) -> str:
        params = {}
        if "service" in challenge:
            params["service"] = challenge["service"]
        if scope or "scope" in challenge:
            params["scope"] = challenge.get("scope", scope)
        url = challenge["realm"]
        if params:
            sep = "&" if "?" in url else "?"
            url = url + sep + urllib.parse.urlencode(params)
        headers = {"User-Agent": _USER_AGENT}
        creds = self._creds(registry)
        if creds:
            b64 = base64.b64encode(f"{creds[0]}:{creds[1]}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {b64}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8"))
        tok = obj.get("token") or obj.get("access_token") or ""
        if not tok:
            raise RuntimeError(f"Token endpoint {challenge['realm']} returned no token")
        return tok

    def _request(
        self,
        ref: ImageRef,
        method: str,
        path_or_url: str,
        data: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        scope_action: str = "pull",
    ) -> Tuple[int, Dict[str, str], bytes]:
        url = path_or_url if path_or_url.startswith(("http://", "https://")) else f"{ref.scheme}://{ref.registry}{path_or_url}"
        hdrs = {"User-Agent": _USER_AGENT}
        if headers:
            hdrs.update(headers)
        scope = f"repository:{ref.repository}:{scope_action}"
        cache_key = (ref.registry, scope)
        if cache_key in self._tokens and "Authorization" not in hdrs:
            hdrs["Authorization"] = f"Bearer {self._tokens[cache_key]}"

        def send(req_hdrs: Dict[str, str]) -> Tuple[int, Dict[str, str], bytes]:
            req = urllib.request.Request(url, data=data, headers=req_hdrs, method=method)
            opener = urllib.request.build_opener(_NoRedirect())
            with opener.open(req, timeout=self.timeout) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()

        try:
            return send(hdrs)
        except urllib.error.HTTPError as err:
            if err.code != 401:
                raise
            auth_h = err.headers.get("WWW-Authenticate", "")
            challenge = _parse_bearer_challenge(auth_h)
            if challenge:
                tok = self._fetch_bearer(challenge, ref.registry, scope)
                self._tokens[cache_key] = tok
                hdrs["Authorization"] = f"Bearer {tok}"
                return send(hdrs)
            if auth_h.lower().startswith("basic"):
                creds = self._creds(ref.registry)
                if creds:
                    b64 = base64.b64encode(f"{creds[0]}:{creds[1]}".encode("utf-8")).decode("ascii")
                    hdrs["Authorization"] = f"Basic {b64}"
                    return send(hdrs)
            raise

    def pull_image(
        self,
        image_ref: str,
        layout_dir: str,
        arch: str = "amd64",
        os_name: str = "linux",
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Pull an image into *layout_dir*; returns ``(manifest, config)``."""
        ref = parse_image_ref(image_ref)
        layout = OciLayout(layout_dir)

        _st, _hdrs, raw = self._request(
            ref, "GET", f"/v2/{ref.repository}/manifests/{ref.reference}",
            headers={"Accept": ACCEPT_MANIFESTS}, scope_action="pull",
        )
        if ref.reference.startswith("sha256:") and sha256_digest(raw) != ref.reference:
            raise RuntimeError(f"Manifest digest mismatch pulling {ref.reference}")
        doc = json.loads(raw.decode("utf-8"))

        if "manifests" in doc:
            chosen = None
            real_entries = [
                m for m in doc["manifests"]
                if m.get("platform", {}).get("architecture") != "unknown"
                and m.get("platform", {}).get("os") != "unknown"
            ]
            for m in real_entries:
                plat = m.get("platform", {})
                if plat.get("architecture") == arch and plat.get("os") == os_name:
                    chosen = m
                    break
            if chosen is None:
                if not real_entries:
                    raise RuntimeError(f"Image index for {image_ref} contains no runnable platform manifests")
                chosen = real_entries[0]
            _st, _h2, raw = self._request(
                ref, "GET", f"/v2/{ref.repository}/manifests/{chosen['digest']}",
                headers={"Accept": ACCEPT_MANIFESTS}, scope_action="pull",
            )
            if chosen.get("digest", "").startswith("sha256:") and sha256_digest(raw) != chosen["digest"]:
                raise RuntimeError(f"Child manifest digest mismatch pulling {chosen['digest']}")
            doc = json.loads(raw.decode("utf-8"))

        cfg_dig = doc["config"]["digest"]
        if not layout.has_blob(cfg_dig):
            _s, _h, cfg_raw = self._request(ref, "GET", f"/v2/{ref.repository}/blobs/{cfg_dig}", scope_action="pull")
            if sha256_digest(cfg_raw) != cfg_dig:
                raise RuntimeError(f"Config digest mismatch pulling {cfg_dig}")
            layout.put_blob(cfg_raw)
        cfg_obj = json.loads(layout.get_blob(cfg_dig).decode("utf-8"))

        for lyr in doc.get("layers", []):
            dig = lyr["digest"]
            if not layout.has_blob(dig):
                _s, _h, lraw = self._request(ref, "GET", f"/v2/{ref.repository}/blobs/{dig}", scope_action="pull")
                if sha256_digest(lraw) != dig:
                    raise RuntimeError(f"Layer digest mismatch pulling {dig}")
                layout.put_blob(lraw)

        man_bytes = json.dumps(doc, separators=(",", ":"), sort_keys=True).encode("utf-8")
        man_dig, man_sz = layout.put_blob(man_bytes)
        idx = layout.read_index()
        manifests = [
            m for m in idx.get("manifests", [])
            if m.get("annotations", {}).get("org.opencontainers.image.ref.name") != image_ref
        ]
        manifests.append({
            "mediaType": doc.get("mediaType", MEDIA_TYPE_MANIFEST),
            "digest": man_dig,
            "size": man_sz,
            "platform": {"architecture": cfg_obj.get("architecture", arch), "os": cfg_obj.get("os", os_name)},
            "annotations": {"org.opencontainers.image.ref.name": image_ref},
        })
        idx["manifests"] = manifests
        layout.write_index(idx)
        return doc, cfg_obj

    def _upload_blob(self, ref: ImageRef, digest: str, data: bytes) -> None:
        try:
            st, _h, _b = self._request(ref, "HEAD", f"/v2/{ref.repository}/blobs/{digest}", scope_action="pull,push")
            if st == 200:
                return
        except urllib.error.HTTPError as err:
            if err.code != 404:
                raise

        upload_init = f"/v2/{ref.repository}/blobs/uploads/"
        _st, hdrs, _b = self._request(
            ref, "POST", upload_init,
            data=b"", headers={"Content-Length": "0"}, scope_action="pull,push",
        )
        loc = hdrs.get("location", "")
        if not loc:
            raise RuntimeError("Registry upload initiation returned no Location header")
        loc = urllib.parse.urljoin(f"{ref.scheme}://{ref.registry}{upload_init}", loc)

        sep = "&" if "?" in loc else "?"
        put_url = f"{loc}{sep}digest={urllib.parse.quote(digest, safe=':')}"
        self._request(
            ref, "PUT", put_url, data=data,
            headers={"Content-Type": "application/octet-stream", "Content-Length": str(len(data))},
            scope_action="pull,push",
        )

    def _push_manifest_obj(self, layout: OciLayout, ref: ImageRef, man_digest: str, target_ref: str) -> None:
        man_bytes = layout.get_blob(man_digest)
        man_obj = json.loads(man_bytes.decode("utf-8"))
        if "manifests" in man_obj and "config" not in man_obj:
            for child in man_obj.get("manifests", []):
                self._push_manifest_obj(layout, ref, child["digest"], child["digest"])
            mtype = man_obj.get("mediaType", MEDIA_TYPE_INDEX)
        else:
            if "config" in man_obj:
                cfg_dig = man_obj["config"]["digest"]
                self._upload_blob(ref, cfg_dig, layout.get_blob(cfg_dig))
            for lyr in man_obj.get("layers", []):
                ldig = lyr["digest"]
                self._upload_blob(ref, ldig, layout.get_blob(ldig))
            mtype = man_obj.get("mediaType", MEDIA_TYPE_MANIFEST)

        self._request(
            ref, "PUT", f"/v2/{ref.repository}/manifests/{target_ref}",
            data=man_bytes,
            headers={"Content-Type": mtype},
            scope_action="pull,push",
        )

    def push_image(self, layout_dir: str, image_ref: str, manifest_digest: Optional[str] = None) -> str:
        """Push an OCI layout image (or multi-arch index) to *image_ref*. Returns manifest digest."""
        ref = parse_image_ref(image_ref)
        layout = OciLayout(layout_dir, create=False)
        idx = layout.read_index()
        manifests = idx.get("manifests", [])
        if not manifests:
            raise ValueError("OCI layout contains no manifests")
        desc = next((m for m in manifests if manifest_digest and m["digest"] == manifest_digest), manifests[0])
        self._push_manifest_obj(layout, ref, desc["digest"], ref.reference)
        return desc["digest"]
