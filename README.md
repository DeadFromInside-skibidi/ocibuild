<div align="center">

# 📦 OCIBuild

### Daemonless, Rootless Pure-Python OCI Container Image Builder & Registry Pusher

*Build valid OCI & Docker images and push/pull to GHCR, Docker Hub, or private registries on Windows — without Docker Desktop, WSL2, or root*

[![CI](https://github.com/DeadFromInside-skibidi/ocibuild/actions/workflows/ci.yml/badge.svg)](https://github.com/DeadFromInside-skibidi/ocibuild/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://python.org)
[![Containers](https://img.shields.io/badge/Domain-OCI%20%2F%20Docker%20Images-2496ED?logo=docker&logoColor=white)](#)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Pure%20Stdlib-2ea44f)](#)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[Plain-English Guide](#-plain-english-guide) · [Why OCIBuild?](#-why-ocibuild) · [Architecture](#-architecture-explained) · [Core Logic](#-core-logic-explained) · [How to Use](#-how-to-use) · [container.toml Spec](#-containertoml-reference) · [CI Recipe](#-github-actions-ci-recipe) · [FAQ](#-troubleshooting--faq)

</div>

---

## 🌍 Plain-English Guide

Suppose you compiled a lightweight Go, Rust, Zig, or C Linux server binary (or static web bundle) on Windows, and now you want to package it into a Linux container (`FROM scratch` or on top of `alpine:latest`) and push it to GitHub Container Registry (GHCR) or Docker Hub. Normally, people tell you to install **Docker Desktop + WSL2** (gigabytes of VM overhead) — because raw Windows filesystems strip Linux `chmod +x` executable bits and save scripts with Windows CRLF (`\r\n`) endings that make Linux containers fail on launch.

**OCIBuild** skips Docker completely. It packs your files directly into Linux-clean PAX tarballs in RAM (fixing `\r\n` → `\n` and setting exact `uid:gid:mode` bits), wraps them in an official OCI Image Layout v1.0 (`blobs/sha256/*`, `index.json`, config JSON), optionally exports a `docker load` `.tar`, and talks directly to registries over HTTPS.

---

## 💡 Why OCIBuild?

| Traditional Docker on Windows | OCIBuild |
|---|---|
| Requires Docker Desktop / WSL2 virtual machine & daemon | Zero daemon, zero VM, zero root (`urllib` + `tarfile` + `gzip`) |
| Windows NTFS breaks `chmod +x` & adds `\r\n` CRLF in scripts | Auto-converts `\r\n` → `\n` on text/`#!` scripts and assigns `0755` on executables/ELF binaries |
| Variable mtimes / non-canonical JSON hurt reproducibility | Deterministic `source_date_epoch`, sorted tar paths & canonical JSON |
| Heavy binary footprint | Pure Python 3.10+ stdlib (`tomli` on `<3.11`; optional `zstandard` for zstd) |

---

## 🏗️ Architecture Explained

```mermaid
flowchart LR
    T["container.toml"] --> B{"base != scratch?"}
    B -->|Yes| PULL["ocibuild.registry<br/>Pull Base + Multi-Arch Select"]
    B -->|No| TAR
    PULL --> TAR["ocibuild.tarlayer<br/>Sorted PAX Tar, CRLF→LF,<br/>uid:gid:mode, .wh.* Whiteouts"]
    TAR --> LAY["ocibuild.image<br/>blobs/sha256/* + index.json"]
    LAY -->|ocibuild verify| V["ocibuild.inspect<br/>SHA-256 + diff_ids Check"]
    LAY -->|export-docker| D["docker load -i image.tar"]
    LAY -->|push| REG["OCI Distribution v2<br/>HEAD + POST/PUT + Bearer Auth"]
```

| Module | Responsibility |
|---|---|
| `ocibuild/tarlayer.py` | Deterministic PAX tar + gzip/zstd/raw serializer, Windows CRLF → LF normalization, `#!`/ELF auto-exec detection, symlinks & whiteouts |
| `ocibuild/image.py` | OCI Image Layout v1.0 writer (`oci-layout`, `blobs/sha256`, `index.json`), layer stacking onto base images & `docker load` tar exporter |
| `ocibuild/config.py` | Declarative `container.toml` runner applying `[permissions]`, `[symlinks]`, `remove` whiteouts, `env`, `labels` & `source_date_epoch` |
| `ocibuild/inspect.py` | Structural & cryptographic verifier checking manifest digests and decompressing layers (`tar`, `gzip`, `zstd`) to check `rootfs.diff_ids` |
| `ocibuild/registry.py` | Pure-stdlib OCI Distribution v2 `pull`/`push` client (`WWW-Authenticate: Bearer`, multi-arch index resolution, `~/.docker/config.json`) |
| `ocibuild/__main__.py` | CLI entrypoint (`init`, `build`, `inspect`, `verify`, `pull`, `push`, `export-docker`) |

---

## ⚙️ Core Logic Explained

1. **CRLF-Safe Layer Serialization (`ocibuild.tarlayer`)**: Scans payloads for text extensions or `#!` shebangs, replaces `\r\n` with `\n` cleanly (leaving binary blobs untouched), marks `#!` / `\x7fELF` binaries as `0755`, computes the uncompressed tar SHA-256 (`diff_id`) *before* gzip/zstd compression (`blob_digest`), and normalizes `mtime` with zeroed tar header drift (`gzip.compress(..., mtime=0)`).
2. **Content-Addressable OCI Layout (`ocibuild.image`)**: Every config JSON, compressed layer blob, and image manifest is written via canonical JSON (`sort_keys=True`, compact separators) under `blobs/sha256/<hex>` with exact media types (`application/vnd.oci.image.manifest.v1+json`, etc.) and referenced by `index.json`.
3. **Zero-Daemon Registry v2 Protocol (`ocibuild.registry`)**: Normalizes shorthand refs (`alpine:latest` → `registry-1.docker.io/library/alpine:latest`), parses `WWW-Authenticate: Bearer realm="...",service="...",scope="..."` headers cleanly to obtain scoped registry tokens, checks `HEAD /v2/<repo>/blobs/<digest>` to skip redundant uploads, and streams missing layers via monolithic/chunked `POST`/`PUT` before `PUT`ting the manifest.

> [!TIP]
> Pass `source_date_epoch = 1700000000` in `container.toml` so repeated builds from identical inputs produce the exact same manifest `sha256` digest across Windows, Linux, and macOS.

---

## 🚀 How to Use

```powershell
pip install git+https://github.com/DeadFromInside-skibidi/ocibuild

# 1. Scaffold starter container.toml + sample script
ocibuild init myservice

# 2. Build OCI Layout (and optional docker_tar)
ocibuild build myservice\container.toml

# 3. Verify cryptographic digests & diff_ids
ocibuild verify myservice\oci-out
ocibuild inspect myservice\oci-out

# 4. Export docker-loadable .tar or push directly to a Registry v2 host
ocibuild export-docker myservice\oci-out -o myservice.tar --tag myservice:1.0
ocibuild push myservice\oci-out ghcr.io/yourname/myservice:latest -u yourname -p $TOKEN
```

*(If `ocibuild` is not on Windows `PATH`, run `python -m ocibuild ...` instead.)*

<details>
<summary>📋 Sample Build, Verify &amp; Inspect Output</summary>

```text
✓ Created myservice\container.toml
✓ Built OCI image myapp:latest (sha256:c1c52146fa025a0f…)
  Layout: myservice\oci-out
✓ valid OCI layout
OCI Layout: myservice\oci-out
Manifest sha256:c1c52146fa025a0f… (linux/amd64) ref=myapp:latest
  Entrypoint: ['/app/run.sh']  Cmd: None  User: 1000:1000
  Layers (1):
    [0] sha256:a06274e6cd5017a7e…         184 B  (application/vnd.oci.image.layer.v1.tar+gzip)
Verification: ✓ valid OCI layout
✓ Exported Docker archive -> myservice.tar
```

</details>

---

## 📖 CLI & `container.toml` Reference

| Command | Options | Purpose |
|---|---|---|
| `ocibuild init <dir>` | — | Scaffold starter `<dir>/container.toml` & sample script |
| `ocibuild build <manifest>` | — | Build OCI Layout v1.0 directory (and optional `docker_tar`) |
| `ocibuild inspect <layout>` | — | Print manifest digest, platform, entrypoint, cmd, user, and layers |
| `ocibuild verify <layout>` | — | Recompute all blob SHA-256 digests and decompressed layer `diff_ids` (exits `1` on error) |
| `ocibuild pull <ref>` | `-o <dir>`, `--arch`, `--os`, `-u`, `-p` | Pull image from OCI Registry v2 without Docker |
| `ocibuild push <layout> <ref>` | `-u`, `-p` | Push OCI layout blobs + manifest to Registry v2 |
| `ocibuild export-docker <layout>` | `-o <tar>` *(req)*, `--tag` | Export `docker load -i image.tar` compatible tarball |

```toml
tag               = "myservice:1.0"
base              = "scratch"   # Or e.g. "docker.io/library/alpine:latest"
os                = "linux"
arch              = "amd64"
output            = "oci-out"
docker_tar        = "myservice.tar"
compression       = "gzip"      # "gzip" (stdlib) | "zstd" (optional zstandard) | "none"
source_date_epoch = 1700000000

entrypoint = ["/app/server"]
workdir    = "/app"
user       = "1000:1000"
expose     = ["8080/tcp"]

[env]
PORT = "8080"

[[copy]]
src  = "dist/server"
dest = "/app/server"

[permissions]
"/app/server" = "1000:1000:755"
```

---

## 🤖 GitHub Actions CI Recipe

```yaml
- name: Build & push daemonless OCI container
  run: |
    pip install git+https://github.com/DeadFromInside-skibidi/ocibuild
    ocibuild build container.toml
    ocibuild verify oci-out
    ocibuild push oci-out ghcr.io/${{ github.repository }}:latest -u ${{ github.actor }} -p ${{ secrets.GITHUB_TOKEN }}
```

---

## 🛠️ Troubleshooting & FAQ

<details>
<summary><strong>Does OCIBuild execute <code>RUN apt-get install</code> instructions?</strong></summary>

No — OCIBuild is a daemonless filesystem-layer assembler rather than a virtualized Linux VM runner. It excels at scratch/distroless containers, cross-compiled Go/Rust/Zig binaries, static frontends, or overlaying layers onto pulled base images.

</details>

<details>
<summary><strong>Verification Scope</strong></summary>

HTTP Registry v2 push/pull integration tests run offline against an in-process Bearer-authenticated mock OCI Registry server; test credentials against your target live registry before production rollouts.

</details>

---

## 🧪 Development & Testing

```powershell
git clone https://github.com/DeadFromInside-skibidi/ocibuild
cd ocibuild
pip install -e .
python -m unittest discover -s tests -v
```

## 📄 License

[MIT](LICENSE)
