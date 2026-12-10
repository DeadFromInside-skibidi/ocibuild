# Changelog

## 0.1.0

Initial public open-source release.

### Added
- Reproducible PAX tar layer serializer (`ocibuild.tarlayer`) with Windows CRLF → LF normalization, `#!` / ELF auto-executable mode detection, symlinks, `.wh.*` whiteouts, and gzip/zstd/uncompressed support.
- OCI Image Layout v1.0 assembler and `docker load` archive exporter (`ocibuild.image`).
- Declarative `container.toml` build runner (`ocibuild.config`) supporting `base = "scratch"` or remote base images plus `[permissions]`, `[symlinks]`, `[env]`, `[labels]`, and `source_date_epoch`.
- Cryptographic layout verifier and inspector (`ocibuild.inspect`).
- Zero-daemon OCI Distribution v2 client (`ocibuild.registry`) with Bearer token auth, multi-arch image index selection, `HEAD` blob dedup, and `~/.docker/config.json` auth support.
- CLI entrypoint `ocibuild` (`init`, `build`, `inspect`, `verify`, `pull`, `push`, `export-docker`) and offline test suite including mock Bearer registry tests (`tests/test_ocibuild.py`).
