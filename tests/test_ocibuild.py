"""Offline & local mock-registry end-to-end tests for ocibuild."""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import os
import shutil
import tarfile
import tempfile
import threading
import unittest

from ocibuild.config import build_from_manifest
from ocibuild.image import MEDIA_TYPE_MANIFEST, OciLayout
from ocibuild.inspect import verify_oci_layout
from ocibuild.registry import RegistryClient, parse_image_ref
from ocibuild.tarlayer import LayerEntry, build_layer


class TestOciBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ocibuild_test_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ref_parsing(self):
        r1 = parse_image_ref("alpine")
        self.assertEqual((r1.registry, r1.repository, r1.reference), ("registry-1.docker.io", "library/alpine", "latest"))
        r2 = parse_image_ref("ghcr.io/user/app:v2.1")
        self.assertEqual((r2.registry, r2.repository, r2.reference), ("ghcr.io", "user/app", "v2.1"))
        r3 = parse_image_ref("localhost:5000/org/svc:dev")
        self.assertEqual((r3.scheme, r3.registry, r3.repository, r3.reference), ("http", "localhost:5000", "org/svc", "dev"))

    def test_build_from_manifest_docker_export_and_verify(self):
        app_dir = os.path.join(self.tmp, "src")
        os.makedirs(app_dir)
        with open(os.path.join(app_dir, "run.sh"), "wb") as fh:
            fh.write(b"#!/bin/sh\r\necho hi\r\n")
        with open(os.path.join(app_dir, "cfg.json"), "wb") as fh:
            fh.write(b'{"ok":true}\r\n')

        out_layout = os.path.join(self.tmp, "oci")
        docker_tar = os.path.join(self.tmp, "img.tar")
        manifest = os.path.join(self.tmp, "container.toml")
        with open(manifest, "w", encoding="utf-8") as fh:
            fh.write(f"""
tag = "demo:1.0"
base = "scratch"
output = "{out_layout.replace(os.sep, '/')}"
docker_tar = "{docker_tar.replace(os.sep, '/')}"
source_date_epoch = 1700000000
entrypoint = ["/app/run.sh"]
user = "1000:1000"
expose = ["8080"]
[env]
APP_ENV = "prod"
[[copy]]
src = "{app_dir.replace(os.sep, '/')}"
dest = "/app"
[permissions]
"/app/run.sh" = "1000:1000:755"
""")
        summary = build_from_manifest(manifest)
        self.assertEqual(verify_oci_layout(out_layout), [])
        self.assertTrue(os.path.isfile(docker_tar))

        # Check CRLF -> LF conversion & permissions inside built layer tar
        layout = OciLayout(out_layout)
        idx = layout.read_index()
        man = json.loads(layout.get_blob(idx["manifests"][0]["digest"]).decode("utf-8"))
        cfg = json.loads(layout.get_blob(man["config"]["digest"]).decode("utf-8"))
        self.assertEqual(cfg["config"]["Entrypoint"], ["/app/run.sh"])
        self.assertIn("8080/tcp", cfg["config"]["ExposedPorts"])

        with tarfile.open(docker_tar, "r") as tf:
            names = tf.getnames()
            self.assertIn("manifest.json", names)
            dm = json.loads(tf.extractfile("manifest.json").read().decode("utf-8"))
            layer_tar = tf.extractfile(dm[0]["Layers"][0]).read()
            with tarfile.open(fileobj=io.BytesIO(layer_tar), mode="r") as ltf:
                run_mem = ltf.getmember("app/run.sh")
                self.assertEqual((run_mem.uid, run_mem.gid, run_mem.mode & 0o777), (1000, 1000, 0o755))
                self.assertEqual(ltf.extractfile(run_mem).read(), b"#!/bin/sh\necho hi\n")

    def test_mock_oci_registry_bearer_push_and_pull(self):
        store_blobs: dict[str, bytes] = {}
        store_manifests: dict[tuple[str, str], tuple[str, bytes]] = {}
        uploads: dict[str, bytearray] = {}
        expected_token = "tok-secret-123"

        class Handler(http.server.BaseHTTPRequestHandler):
            def _auth_ok(self) -> bool:
                return self.headers.get("Authorization") == f"Bearer {expected_token}"

            def _send_401(self, scope: str) -> None:
                port = self.server.server_address[1]
                self.send_response(401)
                self.send_header(
                    "WWW-Authenticate",
                    f'Bearer realm="http://127.0.0.1:{port}/token",service="mock",scope="{scope}"',
                )
                self.end_headers()

            def do_GET(self):
                if self.path.startswith("/token"):
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"token": expected_token}).encode("utf-8"))
                    return
                if not self._auth_ok():
                    self._send_401("repository:org/app:pull")
                    return
                if "/manifests/" in self.path:
                    repo, ref = self.path[len("/v2/"):].split("/manifests/", 1)
                    if (repo, ref) not in store_manifests:
                        self.send_response(404)
                        self.end_headers()
                        return
                    mtype, raw = store_manifests[(repo, ref)]
                    self.send_response(200)
                    self.send_header("Content-Type", mtype)
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if "/blobs/" in self.path:
                    dig = self.path.split("/blobs/", 1)[1]
                    if dig not in store_blobs:
                        self.send_response(404)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(store_blobs[dig])

            def do_HEAD(self):
                if not self._auth_ok():
                    self._send_401("repository:org/app:pull,push")
                    return
                if "/blobs/" in self.path:
                    dig = self.path.split("/blobs/", 1)[1]
                    self.send_response(200 if dig in store_blobs else 404)
                    self.end_headers()

            def do_POST(self):
                if not self._auth_ok():
                    self._send_401("repository:org/app:pull,push")
                    return
                uid = "up-1"
                uploads[uid] = bytearray()
                self.send_response(202)
                self.send_header("Location", f"/v2/org/app/blobs/uploads/{uid}")
                self.end_headers()

            def do_PUT(self):
                if not self._auth_ok():
                    self._send_401("repository:org/app:pull,push")
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                if "/blobs/uploads/" in self.path:
                    dig = self.path.split("digest=", 1)[1].replace("%3A", ":")
                    if hashlib.sha256(body).hexdigest() != dig.split(":", 1)[1]:
                        self.send_response(400)
                        self.end_headers()
                        return
                    store_blobs[dig] = body
                    self.send_response(201)
                    self.end_headers()
                    return
                if "/manifests/" in self.path:
                    repo, ref = self.path[len("/v2/"):].split("/manifests/", 1)
                    mtype = self.headers.get("Content-Type", MEDIA_TYPE_MANIFEST)
                    dig = "sha256:" + hashlib.sha256(body).hexdigest()
                    store_manifests[(repo, ref)] = (mtype, body)
                    store_manifests[(repo, dig)] = (mtype, body)
                    self.send_response(201)
                    self.end_headers()

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            src_layout = os.path.join(self.tmp, "push_layout")
            lay = OciLayout(src_layout)
            lyr = build_layer([LayerEntry(path="etc/hello", kind="file", data=b"world\n", mode=0o644)])
            from ocibuild.image import ImageConfigSpec

            lay.commit_manifest(ImageConfigSpec(cmd=["/bin/sh"]), [lyr], ref_name="org/app:v1", epoch=1700000000)

            client = RegistryClient(username="u", password="p")
            pushed_dig = client.push_image(src_layout, f"http://127.0.0.1:{port}/org/app:v1")
            self.assertTrue(pushed_dig.startswith("sha256:"))

            pulled_layout = os.path.join(self.tmp, "pull_layout")
            client.pull_image(f"http://127.0.0.1:{port}/org/app:v1", pulled_layout)
            self.assertEqual(verify_oci_layout(pulled_layout), [])

            # Build a derived image layered on top of the pulled base image!
            extra = os.path.join(self.tmp, "extra.txt")
            with open(extra, "wb") as fh:
                fh.write(b"derived\n")
            m2 = os.path.join(self.tmp, "derived.toml")
            derived_out = os.path.join(self.tmp, "derived_layout")
            with open(m2, "w", encoding="utf-8") as fh:
                fh.write(f"""
tag = "derived:v2"
base = "http://127.0.0.1:{port}/org/app:v1"
output = "{derived_out.replace(os.sep, '/')}"
[[copy]]
src = "{extra.replace(os.sep, '/')}"
dest = "/extra.txt"
""")
            build_from_manifest(m2, client=client)
            self.assertEqual(verify_oci_layout(derived_out), [])
            dl = OciLayout(derived_out)
            didx = dl.read_index()
            derived_desc = [m for m in didx["manifests"] if m.get("annotations", {}).get("org.opencontainers.image.ref.name") == "derived:v2"][0]
            dman = json.loads(dl.get_blob(derived_desc["digest"]).decode("utf-8"))
            self.assertEqual(len(dman["layers"]), 2)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
