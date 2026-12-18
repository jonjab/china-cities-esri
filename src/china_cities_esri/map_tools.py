"""Helpers for discovering georeferenced rasters and adding them to ArcGIS Pro maps."""

from __future__ import annotations

import math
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


@dataclass
class SortResult:
    map_name: str
    sorted_layers: list[tuple[str, float]] = field(default_factory=list)
    skipped_layers: list[str] = field(default_factory=list)
    saved: bool = False
    warnings: list[str] = field(default_factory=list)


def _extent_area_deg2(ext: Any, arcpy: Any = None) -> float:
    """Compute a latitude-corrected area metric comparable across CRSs."""
    wgs_ext = ext
    if arcpy is not None and hasattr(ext, "projectAs"):
        try:
            sr_4326 = arcpy.SpatialReference(4326)
            wgs_ext = ext.projectAs(sr_4326)
        except (AttributeError, RuntimeError, ValueError, TypeError):
            wgs_ext = ext

    dx = abs(float(wgs_ext.XMax) - float(wgs_ext.XMin))
    dy = abs(float(wgs_ext.YMax) - float(wgs_ext.YMin))

    # If still in projected meters (large values), convert rough m -> deg equivalent
    if max(dx, dy) > 360.0:
        return (dx / 111_320.0) * (dy / 111_320.0)

    mid_lat = math.radians((float(wgs_ext.YMin) + float(wgs_ext.YMax)) / 2.0)
    return dx * max(math.cos(mid_lat), 0.01) * dy


def _is_basemap_or_web_layer(lyr: Any) -> bool:
    if getattr(lyr, "isBasemapLayer", False):
        return True
    if getattr(lyr, "isWebLayer", False):
        return True
    try:
        if lyr.supports("DATASOURCE") and str(lyr.dataSource).startswith(("http://", "https://")):
            return True
    except (AttributeError, RuntimeError, OSError, ValueError):
        pass
    return False


def _layer_extent_area(lyr: Any, arcpy: Any) -> float | None:
    """Return comparable extent area for a raster layer, or None if unavailable."""
    arcpy_err = getattr(arcpy, "ExecuteError", RuntimeError) if arcpy is not None else RuntimeError
    handled = (arcpy_err, AttributeError, RuntimeError, OSError, ValueError, TypeError)

    ds = None
    try:
        if lyr.supports("DATASOURCE"):
            ds = lyr.dataSource
    except handled:
        ds = None

    if ds and arcpy is not None and hasattr(arcpy, "Describe"):
        try:
            desc = arcpy.Describe(str(ds))
            ext = getattr(desc, "extent", None)
            if ext is not None:
                return _extent_area_deg2(ext, arcpy=arcpy)
        except handled:
            pass

    if hasattr(lyr, "getExtent"):
        try:
            ext = lyr.getExtent()
            if ext is not None:
                return _extent_area_deg2(ext, arcpy=arcpy)
        except handled:
            pass

    return None


def sort_map_rasters_by_extent(
    aprx: Any,
    *,
    map_name: str | None = None,
    save_if_disk: bool = True,
    arcpy: Any = None,
) -> SortResult:
    """Sort raster layers so smallest extents are on top and largest on bottom."""
    arcpy_err = getattr(arcpy, "ExecuteError", RuntimeError) if arcpy is not None else RuntimeError
    handled = (arcpy_err, AttributeError, RuntimeError, OSError, ValueError)

    if map_name:
        matches = list(aprx.listMaps(map_name) or [])
        if not matches:
            raise ValueError(f"Map '{map_name}' not found in project.")
        target_map = matches[0]
    else:
        target_map = getattr(aprx, "activeMap", None)
        if target_map is None:
            maps = list(aprx.listMaps() or [])
            if not maps:
                raise ValueError("No maps found in project.")
            target_map = maps[0]

    all_layers = list(target_map.listLayers() or [])
    result = SortResult(map_name=target_map.name)

    sortable: list[tuple[float, int, Any]] = []
    for idx, lyr in enumerate(all_layers):
        if _is_basemap_or_web_layer(lyr) or getattr(lyr, "isGroupLayer", False):
            continue
        lyr_name = str(getattr(lyr, "name", "(unnamed)"))
        is_raster = getattr(lyr, "isRasterLayer", None)
        if is_raster is False:
            result.skipped_layers.append(lyr_name)
            continue
        area = _layer_extent_area(lyr, arcpy)
        if area is None:
            result.skipped_layers.append(lyr_name)
            continue
        sortable.append((area, idx, lyr))

    if not sortable:
        return result

    # Smallest area first (top of TOC), largest area last (bottom above basemaps)
    sortable.sort(key=lambda item: (item[0], item[1]))
    ordered_layers = [item[2] for item in sortable]
    result.sorted_layers = [
        (str(getattr(item[2], "name", "(unnamed)")), item[0]) for item in sortable
    ]

    live = list(all_layers)
    first = ordered_layers[0]
    if _layer_id(live[0]) != _layer_id(first):
        target_map.moveLayer(live[0], first, "BEFORE")
        live.remove(first)
        live.insert(0, first)

    for i in range(1, len(ordered_layers)):
        ref_lyr = ordered_layers[i - 1]
        mov_lyr = ordered_layers[i]
        ref_idx = live.index(ref_lyr)
        mov_idx = live.index(mov_lyr)
        if mov_idx != ref_idx + 1:
            target_map.moveLayer(ref_lyr, mov_lyr, "AFTER")
            live.remove(mov_lyr)
            new_ref_idx = live.index(ref_lyr)
            live.insert(new_ref_idx + 1, mov_lyr)

    if save_if_disk and not getattr(aprx, "isReadOnly", False):
        try:
            aprx.save()
            result.saved = True
        except handled as exc:
            result.warnings.append(f"Could not auto-save APRX: {exc}")

    return result


def _layer_id(lyr: Any) -> str:
    long_name = getattr(lyr, "longName", None)
    if long_name:
        return str(long_name)
    return str(getattr(lyr, "name", id(lyr)))


def add_rasters_to_map(
    aprx: Any,
    rasters: list[GeorefRaster],
    *,
    map_name: str = "agsl_scans_georeferenced",
    open_view: bool = True,
    save_if_disk: bool = True,
    sort_by_extent: bool = True,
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

    if sort_by_extent:
        sort_res = sort_map_rasters_by_extent(
            aprx,
            map_name=target_map.name,
            save_if_disk=False,
            arcpy=arcpy,
        )
        result.warnings.extend(sort_res.warnings)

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
