"""
ocibuild — Daemonless Pure-Python OCI Container Image Builder
=============================================================
"""

from __future__ import annotations

__version__ = "0.2.0"

from .config import BuildSummary, build_from_manifest
from .image import ImageConfigSpec, OciLayout
from .inspect import inspect_layout_data, inspect_oci_layout, verify_oci_layout
from .registry import ImageRef, RegistryClient, parse_image_ref
from .tarlayer import BuiltLayer, LayerEntry, build_layer, collect_host_tree

__all__ = [
    "__version__",
    "BuildSummary",
    "build_from_manifest",
    "OciLayout",
    "ImageConfigSpec",
    "verify_oci_layout",
    "inspect_layout_data",
    "inspect_oci_layout",
    "RegistryClient",
    "ImageRef",
    "parse_image_ref",
    "LayerEntry",
    "BuiltLayer",
    "build_layer",
    "collect_host_tree",
]
