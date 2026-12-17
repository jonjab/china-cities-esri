"""Safe ArcPy import helper with clear diagnostics outside ArcGIS Pro."""

from __future__ import annotations

from typing import Any


def require_arcpy() -> Any:
    """Import and return `arcpy`, raising a helpful error if unavailable."""
    try:
        import arcpy  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "arcpy is not available in this Python environment. "
            "Run this script on Windows using ArcGIS Pro's Python "
            "(e.g. windows\\run_pro.bat scripts\\inspect_aprx.py)."
        ) from exc
    return arcpy
