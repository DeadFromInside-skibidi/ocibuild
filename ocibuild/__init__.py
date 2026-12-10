"""
ocibuild — Daemonless Pure-Python OCI Container Image Builder
=============================================================
"""

__version__ = "0.1.0"

from .config import build_from_manifest
from .image import OciLayout
from .inspect import verify_oci_layout
from .registry import RegistryClient, parse_image_ref

__all__ = [
    "build_from_manifest",
    "OciLayout",
    "verify_oci_layout",
    "RegistryClient",
    "parse_image_ref",
]
