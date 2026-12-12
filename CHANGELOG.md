# Changelog

## 0.2.0

### Fixed
- **Non-mutating verification & nested index checks (`ocibuild.inspect`, `ocibuild.image`)**: Stopped `verify_oci_layout()` from instantiating `OciLayout(create=True)` (which previously created empty directories on missing paths), added `create=False`, validated `sha256:<hex64>` digests against path traversal in `OciLayout._blob_path()`, verified config blob sizes, nested `MEDIA_TYPE_INDEX` manifests, `schemaVersion`, and tar archive readability (`tarfile.open`).
- **Docker archive tag parsing (`ocibuild.image`)**: Fixed `export_docker_archive()` splitting registry port numbers like `localhost:5000/demo` at `:5000` instead of keeping `:latest` (`_split_repo_tag`).
- **Base image `PATH` preservation (`ocibuild.config`)**: Stopped overwriting a pulled base image's `PATH` when `container.toml` omits `[env]`; added warnings when `[permissions]` keys match no layer entry.
- **Windows BOM, excludes & traversal (`ocibuild.tarlayer`)**: Stripped UTF-8 BOMs before `#!` shebangs alongside CRLF → LF conversion, added default excludes (`__pycache__`, `*.pyc`, `*.pyo`, `.git`, `.DS_Store`, `Thumbs.db`) + configurable `[[copy]].exclude`, preserved host symlinks (`followlinks=False`), and blocked `..` path traversal.
- **Registry index & upload edge cases (`ocibuild.registry`)**: Skipped `unknown/unknown` BuildKit attestation entries when selecting multi-arch platform manifests, verified pinned `@sha256:...` manifest digests on pull, resolved relative `Location` upload URLs via `urljoin()`, and supported pushing multi-arch `MEDIA_TYPE_INDEX` layouts.

### Added
- **Multi-arch index & dry-run planning (`ocibuild.image`, `ocibuild.config`)**: Added `OciLayout.commit_index()`, `build_from_manifest(..., dry_run=True)`, and `BuildSummary.to_dict()`.
- **Structured inspection & CLI upgrades (`ocibuild.inspect`, `ocibuild.__main__`)**: Added `inspect_layout_data()`, `--dry-run` on `build`, and `--json` across `init`, `build`, `inspect`, `verify`, `pull`, `push`, and `export-docker`.
- **Desktop Tkinter GUI (`ocibuild.gui`)**: Added `ocibuild gui` / `ocibuild-gui` (Build, Inspect/Verify/Export, and Registry Pull/Push tabs).

## 0.1.0

Initial public open-source release.

### Added
- Reproducible PAX tar layer serializer (`ocibuild.tarlayer`) with Windows CRLF → LF normalization, `#!` / ELF auto-executable mode detection, symlinks, `.wh.*` whiteouts, and gzip/zstd/uncompressed support.
- OCI Image Layout v1.0 assembler and `docker load` archive exporter (`ocibuild.image`).
- Declarative `container.toml` build runner (`ocibuild.config`) supporting `base = "scratch"` or remote base images plus `[permissions]`, `[symlinks]`, `[env]`, `[labels]`, and `source_date_epoch`.
- Cryptographic layout verifier and inspector (`ocibuild.inspect`).
- Zero-daemon OCI Distribution v2 client (`ocibuild.registry`) with Bearer token auth, multi-arch image index selection, `HEAD` blob dedup, and `~/.docker/config.json` auth support.
- CLI entrypoint `ocibuild` (`init`, `build`, `inspect`, `verify`, `pull`, `push`, `export-docker`) and offline test suite including mock Bearer registry tests (`tests/test_ocibuild.py`).
