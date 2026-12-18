"""Helpers for discovering georeferenced rasters and adding them to ArcGIS Pro maps."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from china_cities_esri.explore import resolve_target_folder

RASTER_EXTENSIONS = {".tif", ".tiff", ".png", ".jpg", ".jpeg", ".jp2", ".img"}


@dataclass(frozen=True)
class GeorefRaster:
    path: Path
    rel_path: str
    spatial_ref: str
    epsg: int | None


@dataclass
class AddMapResult:
    map_name: str
    created_map: bool
    added: list[GeorefRaster] = field(default_factory=list)
    skipped_existing: list[GeorefRaster] = field(default_factory=list)
    failed: list[tuple[GeorefRaster, str]] = field(default_factory=list)
    saved: bool = False
    warnings: list[str] = field(default_factory=list)


def has_defined_spatial_reference(desc: Any) -> tuple[bool, str, int | None]:
    """Return `(is_defined, sr_name, epsg)` for an `arcpy.Describe` object."""
    sr = getattr(desc, "spatialReference", None)
    if sr is None:
        return False, "", None
    name = (getattr(sr, "name", "") or "").strip()
    code = getattr(sr, "factoryCode", None)
    epsg = int(code) if isinstance(code, int) and code > 0 else None
    is_defined = bool((name and name.lower() != "unknown") or epsg is not None)
    return is_defined, name, epsg


def find_georeferenced_rasters(scan_dir: Path, arcpy: Any) -> list[GeorefRaster]:
    """Walk `scan_dir` and return all image/raster files with a defined spatial reference."""
    scan_dir = scan_dir.resolve()
    arcpy_err = getattr(arcpy, "ExecuteError", RuntimeError)
    handled = (arcpy_err, OSError, RuntimeError, ValueError, TypeError)
    found: list[GeorefRaster] = []

    for dirpath, dirnames, filenames in os.walk(scan_dir):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fname in sorted(filenames, key=str.lower):
            full_path = Path(dirpath) / fname
            if full_path.suffix.lower() not in RASTER_EXTENSIONS:
                continue
            try:
                if full_path.stat().st_size == 0:
                    continue
                desc = arcpy.Describe(str(full_path))
            except handled:
                continue

            if getattr(desc, "dataType", "") != "RasterDataset":
                continue

            ok, sr_name, epsg = has_defined_spatial_reference(desc)
            if not ok:
                continue

            found.append(
                GeorefRaster(
                    path=full_path,
                    rel_path=full_path.relative_to(scan_dir).as_posix(),
                    spatial_ref=sr_name,
                    epsg=epsg,
                )
            )

    found.sort(key=lambda r: r.rel_path.lower())
    return found


def resolve_agsl_scans_dir(aprx_path: Path, explicit_dir: Path | None = None) -> Path:
    """Locate `urban_form/agsl_scans` from an explicit path or `.aprx` location."""
    if explicit_dir is not None:
        return explicit_dir.resolve()
    urban_form = resolve_target_folder(None, aprx_path=aprx_path, target_name="urban_form")
    return (urban_form / "agsl_scans").resolve()


def add_rasters_to_map(
    aprx: Any,
    rasters: list[GeorefRaster],
    *,
    map_name: str = "agsl_scans_georeferenced",
    open_view: bool = True,
    save_if_disk: bool = True,
    arcpy: Any = None,
) -> AddMapResult:
    """Create (or reuse) `map_name` in `aprx` and add each georeferenced raster."""
    arcpy_err = getattr(arcpy, "ExecuteError", RuntimeError) if arcpy is not None else RuntimeError
    handled = (arcpy_err, AttributeError, RuntimeError, OSError, ValueError)
    existing_maps = list(aprx.listMaps(map_name) or [])
    if existing_maps:
        target_map = existing_maps[0]
        created = False
    else:
        target_map = aprx.createMap(map_name, "Map")
        created = True

    existing_sources: set[str] = set()
    for lyr in target_map.listLayers() or []:
        try:
            if lyr.supports("DATASOURCE") and lyr.dataSource:
                existing_sources.add(os.path.normcase(os.path.abspath(lyr.dataSource)))
        except (AttributeError, RuntimeError, OSError, ValueError):
            continue

    result = AddMapResult(map_name=target_map.name, created_map=created)

    for raster in rasters:
        norm = os.path.normcase(os.path.abspath(str(raster.path)))
        if norm in existing_sources:
            result.skipped_existing.append(raster)
            continue
        try:
            target_map.addDataFromPath(str(raster.path))
            existing_sources.add(norm)
            result.added.append(raster)
        except handled as exc:
            result.failed.append((raster, str(exc)))

    if open_view and hasattr(target_map, "openView"):
        try:
            target_map.openView()
        except handled as exc:
            result.warnings.append(f"Could not open map view automatically: {exc}")

    if save_if_disk and not getattr(aprx, "isReadOnly", False):
        try:
            aprx.save()
            result.saved = True
        except handled as exc:
            result.warnings.append(f"Could not auto-save APRX: {exc}")

    return result
