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
from contextlib import redirect_stdout

from ocibuild.__main__ import main as cli_main
from ocibuild.config import build_from_manifest
from ocibuild.image import MEDIA_TYPE_MANIFEST, ImageConfigSpec, OciLayout
from ocibuild.inspect import inspect_layout_data, verify_oci_layout
from ocibuild.registry import RegistryClient, parse_image_ref
from ocibuild.tarlayer import LayerEntry, build_layer, collect_host_tree


class TestOciBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ocibuild_test_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ref_parsing_and_validation(self):
        r1 = parse_image_ref("alpine")
        self.assertEqual((r1.registry, r1.repository, r1.reference), ("registry-1.docker.io", "library/alpine", "latest"))
        r2 = parse_image_ref("ghcr.io/user/app:v2.1")
        self.assertEqual((r2.registry, r2.repository, r2.reference), ("ghcr.io", "user/app", "v2.1"))
        r3 = parse_image_ref("localhost:5000/org/svc:dev")
        self.assertEqual((r3.scheme, r3.registry, r3.repository, r3.reference), ("http", "localhost:5000", "org/svc", "dev"))
        with self.assertRaises(ValueError):
            parse_image_ref("   ")

    def test_tarlayer_bom_excludes_traversal_and_verify_non_mutating(self):
        src = os.path.join(self.tmp, "tree")
        os.makedirs(os.path.join(src, "__pycache__"))
        with open(os.path.join(src, "run.sh"), "wb") as fh:
            fh.write(b"\xef\xbb\xbf#!/bin/sh\r\necho ok\r\n")
        with open(os.path.join(src, "__pycache__", "m.pyc"), "wb") as fh:
            fh.write(b"junk")
        with open(os.path.join(src, ".DS_Store"), "wb") as fh:
            fh.write(b"junk")

        entries = collect_host_tree(src, "/app")
        paths = [e.path for e in entries]
        self.assertIn("app/run.sh", paths)
        self.assertFalse(any("__pycache__" in p or ".DS_Store" in p for p in paths))
        run_e = [e for e in entries if e.path == "app/run.sh"][0]
        self.assertEqual(run_e.data, b"#!/bin/sh\necho ok\n")
        self.assertEqual(run_e.mode, 0o755)

        with self.assertRaises(ValueError):
            collect_host_tree(src, "../../escape")

        # verify_oci_layout must NOT create directories on missing path
        missing_dir = os.path.join(self.tmp, "does_not_exist")
        probs = verify_oci_layout(missing_dir)
        self.assertTrue(probs)
        self.assertFalse(os.path.exists(missing_dir))

    def test_build_from_manifest_dryrun_docker_export_and_multiarch_index(self):
        app_dir = os.path.join(self.tmp, "src")
        os.makedirs(app_dir)
        with open(os.path.join(app_dir, "run.sh"), "wb") as fh:
            fh.write(b"\xef\xbb\xbf#!/bin/sh\r\necho hi\r\n")
        with open(os.path.join(app_dir, "cfg.json"), "wb") as fh:
            fh.write(b'{"ok":true}\r\n')

        out_layout = os.path.join(self.tmp, "oci")
        docker_tar = os.path.join(self.tmp, "img.tar")
        manifest = os.path.join(self.tmp, "container.toml")
        with open(manifest, "w", encoding="utf-8") as fh:
            fh.write(f"""
tag = "localhost:5000/demo"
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
        plan = build_from_manifest(manifest, dry_run=True)
        self.assertTrue(plan.dry_run)
        self.assertFalse(os.path.exists(out_layout))

        summary = build_from_manifest(manifest)
        self.assertEqual(verify_oci_layout(out_layout), [])
        self.assertTrue(os.path.isfile(docker_tar))

        # Check CRLF/BOM removal, permissions & localhost:5000/demo repo tag split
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
            self.assertEqual(dm[0]["RepoTags"], ["localhost:5000/demo:latest"])
            layer_tar = tf.extractfile(dm[0]["Layers"][0]).read()
            with tarfile.open(fileobj=io.BytesIO(layer_tar), mode="r") as ltf:
                run_mem = ltf.getmember("app/run.sh")
                self.assertEqual((run_mem.uid, run_mem.gid, run_mem.mode & 0o777), (1000, 1000, 0o755))
                self.assertEqual(ltf.extractfile(run_mem).read(), b"#!/bin/sh\necho hi\n")

        # Multi-arch image index commit & verification
        d_arm = layout.commit_manifest(
            ImageConfigSpec(os="linux", arch="arm64", cmd=["/app/run.sh"]),
            [build_layer([LayerEntry(path="etc/arch", kind="file", data=b"arm64\n")])],
            ref_name="demo:arm64",
            epoch=1700000000,
        )
        layout.commit_index([idx["manifests"][0], d_arm], ref_name="demo:multi")
        self.assertEqual(verify_oci_layout(out_layout), [])
        data = inspect_layout_data(out_layout)
        self.assertTrue(data["ok"])

    def test_mock_oci_registry_bearer_push_pull_and_base_env(self):
        store_blobs: dict[str, bytes] = {}
        store_manifests: dict[tuple[str, str], tuple[str, bytes]] = {}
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
                self.send_response(202)
                self.send_header("Location", "/v2/org/app/blobs/uploads/up-1")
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
            lay.commit_manifest(
                ImageConfigSpec(cmd=["/bin/sh"], env=["PATH=/custom/bin:/bin"]),
                [lyr],
                ref_name="org/app:v1",
                epoch=1700000000,
            )

            client = RegistryClient(username="u", password="p")
            pushed_dig = client.push_image(src_layout, f"http://127.0.0.1:{port}/org/app:v1")
            self.assertTrue(pushed_dig.startswith("sha256:"))

            pulled_layout = os.path.join(self.tmp, "pull_layout")
            client.pull_image(f"http://127.0.0.1:{port}/org/app:v1", pulled_layout)
            self.assertEqual(verify_oci_layout(pulled_layout), [])

            # Derived image without [env] must preserve base image's custom PATH!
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
            derived_desc = [
                m for m in didx["manifests"] if m.get("annotations", {}).get("org.opencontainers.image.ref.name") == "derived:v2"
            ][0]
            dman = json.loads(dl.get_blob(derived_desc["digest"]).decode("utf-8"))
            dcfg = json.loads(dl.get_blob(dman["config"]["digest"]).decode("utf-8"))
            self.assertEqual(len(dman["layers"]), 2)
            self.assertIn("PATH=/custom/bin:/bin", dcfg["config"]["Env"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cli_json_and_gui_import(self):
        proj = os.path.join(self.tmp, "cli_proj")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli_main(["init", proj, "--json"]), 0)
        toml = os.path.join(proj, "container.toml")

        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(cli_main(["build", toml, "--json"]), 0)
        built = json.loads(buf.getvalue())
        layout_dir = built["layout_dir"]

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            self.assertEqual(cli_main(["verify", layout_dir, "--json"]), 0)
        self.assertTrue(json.loads(buf2.getvalue())["ok"])

        buf3 = io.StringIO()
        with redirect_stdout(buf3):
            self.assertEqual(cli_main(["inspect", layout_dir, "--json"]), 0)
        self.assertEqual(len(json.loads(buf3.getvalue())["manifests"]), 1)

        import ocibuild.gui as gui_mod

        self.assertTrue(callable(gui_mod.launch_gui))


if __name__ == "__main__":
    unittest.main()
