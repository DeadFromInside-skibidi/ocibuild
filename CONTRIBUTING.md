# Contributing to OCIBuild

Thanks for helping improve **OCIBuild**! Our aim is straightforward: assemble valid, reproducible OCI & Docker images natively from Windows, Linux, or macOS without requiring Docker Desktop, WSL2, or root privileges.

---

## Local Development Setup

```powershell
git clone https://github.com/DeadFromInside-skibidi/ocibuild
cd ocibuild
python -m venv .venv
.venv\Scripts\activate
pip install -e .
python -m unittest discover -s tests -v
```

The offline test suite runs without network access using an in-process mock OCI Distribution v2 HTTP server (with Bearer auth) and temporary OCI layouts.

---

## CLI Smoke Check

```powershell
ocibuild init scratch_demo
ocibuild build scratch_demo\container.toml --dry-run
ocibuild build scratch_demo\container.toml
ocibuild verify scratch_demo\oci-out --json
ocibuild inspect scratch_demo\oci-out
ocibuild export-docker scratch_demo\oci-out -o scratch_demo\demo.tar --tag demo:latest
```

---

## Codebase Map

| Module | Responsibility |
|---|---|
| `ocibuild/tarlayer.py` | Reproducible PAX tar + gzip/zstd layer serializer, BOM/CRLF converter, excludes, symlinks & whiteouts |
| `ocibuild/image.py` | OCI Image Layout v1.0 writer (`oci-layout`, `blobs/sha256`, `index.json`, `commit_index`) & `docker load` exporter |
| `ocibuild/config.py` | Declarative `container.toml` loader, dry-run planner & permission/layer pipeline |
| `ocibuild/inspect.py` | Non-mutating structural & cryptographic verifier (`sha256` digests, `diff_ids`, layer tar verification) |
| `ocibuild/registry.py` | Pure-stdlib OCI Distribution v2 `pull`/`push` client with Bearer token auth & `~/.docker/config.json` lookup |
| `ocibuild/gui.py` | Windows-10-style Tkinter desktop GUI (`ocibuild gui` / `ocibuild-gui`) |
| `ocibuild/__main__.py` | `ocibuild` CLI (`init`, `build`, `inspect`, `verify`, `pull`, `push`, `export-docker`, `gui`) |

---

## Guidelines

- **Minimal dependencies:** Keep core gzip builds strictly pure-Python stdlib (`tomli` on Python `<3.11`; optional `zstandard` only when users select zstd compression).
- **Reproducibility:** Honor `source_date_epoch`, sorted tar paths, and canonical JSON (`separators=(",", ":")`, `sort_keys=True`).
- **Thread-safe GUI:** Snapshot Tk variables on the main thread before spawning worker threads, and return results through a `queue.Queue` drained by `root.after()`.
- **Line endings:** Keep `.py`, `.toml`, `.yml`, `.md` files with LF (`\n`) per `.gitattributes`.
