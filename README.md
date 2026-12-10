<div align="center">

# 📦 OCIBuild

### Daemonless, Rootless Pure-Python OCI Container Image Builder & Registry Pusher

*Build valid OCI & Docker images and push/pull to GHCR, Docker Hub, or private registries on Windows — without Docker Desktop, WSL2, or root*

[![CI](https://github.com/DeadFromInside-skibidi/ocibuild/actions/workflows/ci.yml/badge.svg)](https://github.com/DeadFromInside-skibidi/ocibuild/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://python.org)
[![Platform: Windows | Linux | macOS](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-0078D6)](#)
[![Dependencies: Pure Stdlib](https://img.shields.io/badge/Dependencies-Pure%20Stdlib-2ea44f)](#)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

</div>

---

## 💡 What Problem Does OCIBuild Solve?

You already cross-compiled a static Go, Rust, Zig, or C Linux binary (or bundled static site assets) on Windows, and you just want to ship it as a clean Linux container (`scratch` or layered onto `alpine:latest`) pushed to GHCR or Docker Hub. Normally, that requires installing **Docker Desktop + WSL2** or renting a Linux CI runner — otherwise Windows strips POSIX `+x` permissions and saves shell scripts with CRLF (`\r\n`) endings that break inside Linux with `exec format error` / `no such file or directory`.

**OCIBuild** builds deterministic OCI Image Layout v1.0 directories (`oci-layout`, `blobs/sha256/*`, `index.json`), converts Windows CRLF → LF in text/script files automatically, assigns exact in-memory POSIX ownership and executable bits, exports `docker load` tarballs, and pushes/pulls directly over HTTPS via the **OCI Distribution Spec v1.0**.

### 🎯 Who Is OCIBuild For?
- **Windows developers** publishing Linux microservice or CLI containers from scratch/distroless/base images without running Docker Desktop.
- **Minimalist CI pipelines** building reproducible images (`source_date_epoch`) in constrained sandboxes where privileged container daemons aren't available.

---

## ✨ Key Capabilities

| Area | How OCIBuild Solves It |
|---|---|
| 🧱 **Deterministic PAX Layer Builder** | Writes sorted PAX tar layers (`uid`/`gid`/`mode`/symlinks/`.wh.*` whiteouts) without touching host permissions, automatically normalizes Windows `\r\n` → `\n` in text & `#!` scripts, and marks `#!` / ELF payloads `0755`. |
| 🔄 **Base Image Layering** | Pulls remote base images (`alpine:latest`, `distroless`, …) straight to a local OCI layout (selecting the target `--os`/`--arch` from multi-arch image indexes) and stacks new layers + config diffs cleanly on top. |
| 🌐 **Zero-Daemon Registry v2 Client** | Handles `pull` and `push` (blob existence checks via `HEAD`, `POST` + `PUT` monolithic or chunked `PATCH`+`PUT` uploads, `WWW-Authenticate: Bearer` token negotiation, and `~/.docker/config.json` credentials). |
| 🐳 **Docker Archive Export** | Exports any OCI layout to a classic `docker load -i image.tar` archive (`manifest.json` + layer tars). |
| 🔍 **Cryptographic Verifier** | `ocibuild verify` recomputes every blob digest and decompresses every layer (`tar`, `tar+gzip`, or optional `zstandard` `tar+zstd`) to validate `rootfs.diff_ids`. |

---

## ⚡ Quick Start

### 1. Install

```powershell
pip install git+https://github.com/DeadFromInside-skibidi/ocibuild
```

*(Default gzip layers use pure Python stdlib; install optional `zstandard` if using `compression = "zstd"`.)*

> 💡 If `ocibuild` isn't recognized on Windows, your Python `Scripts` folder is not on `PATH`; run `python -m ocibuild` instead.

### 2. Scaffold, Build, Verify & Push

```powershell
ocibuild init myservice
ocibuild build myservice\container.toml
ocibuild verify myservice\oci-out
ocibuild inspect myservice\oci-out
ocibuild export-docker myservice\oci-out -o myservice.tar --tag myservice:1.0
ocibuild push myservice\oci-out ghcr.io/yourname/myservice:latest -u yourname -p $TOKEN
```

---

## 📖 CLI Reference

| Command | Options | Purpose |
|---|---|---|
| `ocibuild init <dir>` | — | Scaffold a starter `<dir>/container.toml` and sample `app/run.sh` |
| `ocibuild build <manifest.toml>` | — | Build an OCI Image Layout v1.0 directory (and optional `docker_tar`) |
| `ocibuild inspect <layout>` | — | Print manifest digests, OS/arch, Entrypoint/Cmd/User, and layer list |
| `ocibuild verify <layout>` | — | Recompute all blob SHA-256 digests and layer `diff_ids` (exits `1` on error) |
| `ocibuild pull <ref>` | `-o <dir>`, `--arch <arch>`, `--os <os>`, `-u <user>`, `-p <pass>` | Pull an OCI/Docker image into a local OCI layout without Docker |
| `ocibuild push <layout> <ref>` | `-u <user>`, `-p <pass>` | Push blobs & manifest from a local OCI layout to a Registry v2 endpoint |
| `ocibuild export-docker <layout>` | `-o <out.tar>` *(required)*, `--tag <repo:tag>` | Convert a local OCI layout into a `docker load`-compatible `.tar` archive |

---

## 📝 `container.toml` Reference

```toml
tag               = "myservice:1.0"
base              = "scratch"   # or e.g. "docker.io/library/alpine:latest"
os                = "linux"
arch              = "amd64"
variant           = ""          # e.g. "v8" for arm64
output            = "oci-out"
docker_tar        = "myservice.tar"
compression       = "gzip"      # "gzip" (stdlib) | "zstd" (requires zstandard) | "none"
source_date_epoch = 1700000000  # deterministic timestamps across builds

entrypoint = ["/app/server"]
cmd        = ["--port", "8080"]
workdir    = "/app"
user       = "1000:1000"
expose     = ["8080/tcp"]

[env]
PORT = "8080"

[labels]
"org.opencontainers.image.title" = "MyService"

[[copy]]
src      = "dist/server"
dest     = "/app/server"
uid      = 1000
gid      = 1000
mode     = "755"
crlf_fix = true

[symlinks]
"/usr/local/bin/srv" = "/app/server"

[permissions]
"/app/server" = "1000:1000:755"
```

---

## 🧪 Development & Testing

```powershell
git clone https://github.com/DeadFromInside-skibidi/ocibuild
cd ocibuild
pip install -e .
python -m unittest discover -s tests -v
```

Tests verify image reference parsing, reproducible `container.toml` builds (`gzip` layers, CRLF → LF normalization, symlinks, permissions, `docker load` export, cryptographic `verify_oci_layout`), and full multi-arch `pull` + derived layering + `push` against an in-process Bearer-authenticated HTTP mock OCI Registry v2 server.

---

## ⚠️ Limitations & Verification Scope

- Does not run interactive `RUN apt-get ...` commands inside a container VM (it is a daemonless filesystem-layer assembler designed for static binaries, distroless/scratch images, or adding asset/app layers onto pulled base images).
- HTTP registry client tests run offline against an in-process mock Bearer-authenticated OCI Registry v2 server; test credentials and registry quirks (`push`/`pull`) against your target host registry before production rollouts.

---

## 📄 License

[MIT](LICENSE)
