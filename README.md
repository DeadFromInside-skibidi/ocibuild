<div align="center">

# 📦 OCIBuild

### Daemonless, Rootless Pure-Python OCI Container Image Builder & Registry Pusher

*Build valid OCI & Docker images and push/pull to GHCR, Docker Hub, or private registries on Windows — without Docker Desktop, WSL2, or root*

[![CI](https://github.com/DeadFromInside-skibidi/ocibuild/actions/workflows/ci.yml/badge.svg)](https://github.com/DeadFromInside-skibidi/ocibuild/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://python.org)
[![Platform: Windows | Linux | macOS](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-0078D6)](#)
[![Dependencies: Pure Stdlib](https://img.shields.io/badge/Dependencies-Pure%20Stdlib-2ea44f)](#)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[Why OCIBuild?](#-why-ocibuild) · [Pipeline](#-how-ocibuild-works) · [Quick Start](#-quick-start) · [CLI Reference](#-cli-reference) · [container.toml Spec](#-containertoml-reference) · [CI Integration](#-github-actions-ci-recipe) · [FAQ](#-troubleshooting--faq)

</div>

---

## 💡 Why OCIBuild?

You already compiled a static Go, Rust, Zig, or C Linux binary (or generated static web assets) on Windows, and you just want to ship it in a minimal container (`FROM scratch` or layered onto `alpine:latest`) pushed to GHCR or Docker Hub. Installing **Docker Desktop + WSL2** (or provisioning Linux VMs) just to tar up a binary wastes gigabytes — while hand-rolled Windows tarballs strip `+x` permissions and leave CRLF (`\r\n`) endings on scripts so Linux crashes with `no such file or directory`.

| Traditional Docker on Windows | OCIBuild |
|---|---|
| Requires Docker Desktop / WSL2 daemon | Zero daemon, zero VM, zero root (`urllib` + `tarfile` + `gzip`) |
| Windows NTFS copy strips `chmod +x` and keeps `\r\n` endings | Auto-converts `\r\n` → `\n` on text/`#!` scripts and sets `0755` on executables/ELF binaries |
| Random timestamps break reproducibility | Deterministic `source_date_epoch`, sorted PAX tar entries & canonical JSON |
| Heavy CLI dependency stack | Pure Python 3.10+ stdlib (`tomli` on `<3.11`; optional `zstandard` for zstd) |

### 🎯 Who Is OCIBuild For?
- **Windows developers** packaging scratch/distroless containers or static assets directly into GHCR/Docker Hub.
- **Locked-down CI sandboxes** building reproducible OCI layouts without privileged container runtimes (`docker.sock`).

---

## 🏗️ How OCIBuild Works

```mermaid
flowchart LR
    T["container.toml"] --> B{"base != scratch?"}
    B -->|Yes| PULL["RegistryClient.pull_image<br/>Multi-Arch Index Select"]
    B -->|No| TAR
    PULL --> TAR["ocibuild.tarlayer<br/>PAX Tar, CRLF→LF, uid:gid:mode,<br/>Symlinks, .wh.* Whiteouts"]
    TAR --> LAY["OciLayout v1.0<br/>blobs/sha256/* + index.json"]
    LAY -->|verify| V["SHA-256 + diff_ids Check"]
    LAY -->|export-docker| D["docker load -i image.tar"]
    LAY -->|push| REG["OCI Distribution v2<br/>HEAD + POST/PUT + Bearer Auth"]
```

### ✨ Key Capabilities

| Area | Details |
|---|---|
| 🧱 **Windows-Safe PAX Layer Assembler** | Generates sorted POSIX PAX layers with explicit `uid:gid:mode`, symlinks, and `.wh.*` whiteouts, fixing `\r\n` → `\n` line endings and restoring executable bits automatically. |
| 🔄 **Remote Base Layering** | Pulls remote base images (`alpine:latest`, `distroless`, …) directly to a local OCI layout (selecting `--os`/`--arch` from multi-arch image indexes) and stacks new layers cleanly. |
| 🌐 **Zero-Daemon Registry v2 Client** | Negotiates `WWW-Authenticate: Bearer` tokens, reads `~/.docker/config.json`, deduplicates blobs via `HEAD`, and uploads layers + manifest cleanly over HTTPS. |
| 🐳 **Docker Archive Export** | Exports any OCI layout to a `docker load`-compatible archive (`manifest.json` + layer tars). |
| 🔍 **Cryptographic Integrity Check** | `ocibuild verify` recomputes every blob SHA-256 and decompresses layers (`tar`, `tar+gzip`, or optional `zstandard` `tar+zstd`) to verify `rootfs.diff_ids`. |

---

## ⚡ Quick Start

```powershell
pip install git+https://github.com/DeadFromInside-skibidi/ocibuild

ocibuild init myservice
ocibuild build myservice\container.toml
ocibuild verify myservice\oci-out
ocibuild inspect myservice\oci-out
ocibuild export-docker myservice\oci-out -o myservice.tar --tag myservice:1.0
ocibuild push myservice\oci-out ghcr.io/yourname/myservice:latest -u yourname -p $TOKEN
```

*(Default gzip builds require stdlib only; `compression = "zstd"` optionally uses `zstandard`. If `ocibuild` isn't on `PATH`, run `python -m ocibuild`.)*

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

## 📖 CLI Reference

| Command | Options | Purpose |
|---|---|---|
| `ocibuild init <dir>` | — | Scaffold starter `<dir>/container.toml` and `app/run.sh` |
| `ocibuild build <manifest.toml>` | — | Assemble an OCI Image Layout v1.0 directory (and optional `docker_tar`) |
| `ocibuild inspect <layout>` | — | Print manifest digests, OS/arch, Entrypoint/Cmd/User, and layers |
| `ocibuild verify <layout>` | — | Recompute all blob SHA-256 digests and layer `diff_ids` (exits `1` on mismatch) |
| `ocibuild pull <ref>` | `-o <dir>`, `--arch <arch>`, `--os <os>`, `-u <user>`, `-p <pass>` | Pull an OCI/Docker image into a local OCI layout without Docker |
| `ocibuild push <layout> <ref>` | `-u <user>`, `-p <pass>` | Push blobs & manifest from an OCI layout to any Registry v2 endpoint |
| `ocibuild export-docker <layout>` | `-o <out.tar>` *(req)*, `--tag <repo:tag>` | Export a local OCI layout as a `docker load`-compatible `.tar` archive |

---

## 📝 `container.toml` Reference

```toml
tag               = "myservice:1.0"
base              = "scratch"   # Or e.g. "docker.io/library/alpine:latest"
os                = "linux"
arch              = "amd64"
variant           = ""          # e.g. "v8" for arm64
output            = "oci-out"
docker_tar        = "myservice.tar"
compression       = "gzip"      # "gzip" (stdlib) | "zstd" (optional zstandard) | "none"
source_date_epoch = 1700000000  # Reproducible layer/config timestamps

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

## 🤖 GitHub Actions CI Recipe

```yaml
- name: Build & verify daemonless OCI image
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

No — OCIBuild is a daemonless filesystem-layer assembler rather than a virtualized Linux runner. It excels at scratch/distroless containers, cross-compiled Go/Rust/Zig binaries, static frontends, or overlaying app artifacts onto pulled base images.

</details>

<details>
<summary><strong>How is Registry v2 authentication handled?</strong></summary>

Pass `-u` / `-p`, or log in normally so `~/.docker/config.json` contains registry credentials; `RegistryClient` also handles standard `WWW-Authenticate: Bearer` realm/service/scope challenges automatically. Note that unit tests run offline against a local mock Bearer Registry v2 server; test live registry uploads with your target host credentials before production rollouts.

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
