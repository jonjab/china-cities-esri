"""Helpers for discovering georeferenced rasters and adding them to ArcGIS Pro maps."""

from __future__ import annotations

import math
import os
import re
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


@dataclass
class BBoxResult:
    map_name: str
    fc_path: str
    layer_name: str
    feature_count: int
    skipped_layers: list[str] = field(default_factory=list)
    saved: bool = False
    warnings: list[str] = field(default_factory=list)


@dataclass
class YearSortResult:
    map_name: str
    renamed: list[tuple[str, str]] = field(default_factory=list)
    no_year_layers: list[str] = field(default_factory=list)
    dated_layers: list[tuple[str, str]] = field(default_factory=list)
    saved: bool = False
    warnings: list[str] = field(default_factory=list)


_YEAR_PATTERN = re.compile(r"(?<!\d)(1[89]\d{2}|20\d{2}|1[89]\dx|20\dx)(?!\d)", re.IGNORECASE)


def extract_year_from_name(name: str) -> tuple[str, int] | None:
    """Extract `(year_label, sort_value)` from a layer name, or None if no year exists.

    Handles 4-digit years (`1800`–`2099`) even before scale suffixes like `1989x1.5`,
    plus decade placeholders such as `199x` (sorted at `1990`).
    """
    matches = _YEAR_PATTERN.findall(name)
    if not matches:
        return None
    raw = matches[0].lower()
    if raw.endswith("x"):
        return raw, int(raw[:-1] + "0")
    return raw, int(raw)


def _reorder_layers(target_map: Any, all_layers: list[Any], ordered_layers: list[Any]) -> None:
    """Reorder `ordered_layers` to the top of `target_map`, leaving others below."""
    if not ordered_layers:
        return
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


def rename_and_sort_layers_by_year(
    aprx: Any,
    *,
    map_name: str | None = None,
    save_if_disk: bool = True,
    arcpy: Any = None,
) -> YearSortResult:
    """Prefix layer names with their embedded year and sort no-year on top, then latest-to-earliest."""
    arcpy_err = getattr(arcpy, "ExecuteError", RuntimeError) if arcpy is not None else RuntimeError
    handled = (arcpy_err, AttributeError, RuntimeError, OSError, ValueError)

    target_map = _resolve_target_map(aprx, map_name)
    all_layers = list(target_map.listLayers() or [])
    result = YearSortResult(map_name=target_map.name)

    no_year: list[tuple[int, Any]] = []
    dated: list[tuple[int, str, int, Any]] = []

    for idx, lyr in enumerate(all_layers):
        # Leave basemap layers at the bottom and skip nested group-child layers
        if getattr(lyr, "isBasemapLayer", False):
            continue
        lyr_name = str(getattr(lyr, "name", "(unnamed)"))
        long_name = str(getattr(lyr, "longName", lyr_name) or lyr_name)
        if "\\" in long_name and long_name != lyr_name:
            continue

        parsed = extract_year_from_name(lyr_name)
        if parsed is None:
            no_year.append((idx, lyr))
            result.no_year_layers.append(lyr_name)
            continue

        year_label, sort_year = parsed
        prefix = f"{year_label}_"
        if lyr_name.lower().startswith(prefix) or lyr_name.lower().startswith(f"{year_label} "):
            new_name = lyr_name
        else:
            new_name = f"{prefix}{lyr_name}"
            try:
                lyr.name = new_name
                result.renamed.append((lyr_name, new_name))
            except handled as exc:
                result.warnings.append(f"Could not rename '{lyr_name}': {exc}")
                new_name = lyr_name

        dated.append((sort_year, new_name.lower(), idx, lyr))

    # Dated layers sorted latest -> earliest, tie-broken alphabetically
    dated.sort(key=lambda item: (-item[0], item[1], item[2]))
    result.dated_layers = [(str(getattr(item[3], "name", "")), item[1]) for item in dated]

    ordered_layers = [item[1] for item in no_year] + [item[3] for item in dated]
    _reorder_layers(target_map, all_layers, ordered_layers)

    if save_if_disk and not getattr(aprx, "isReadOnly", False):
        try:
            aprx.save()
            result.saved = True
        except handled as exc:
            result.warnings.append(f"Could not auto-save APRX: {exc}")

    return result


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


def _resolve_target_map(aprx: Any, map_name: str | None = None) -> Any:
    if map_name:
        matches = list(aprx.listMaps(map_name) or [])
        if not matches:
            raise ValueError(f"Map '{map_name}' not found in project.")
        return matches[0]
    active = getattr(aprx, "activeMap", None)
    if active is not None:
        return active
    maps = list(aprx.listMaps() or [])
    if not maps:
        raise ValueError("No maps found in project.")
    return maps[0]


def create_raster_bounding_boxes(
    aprx: Any,
    *,
    map_name: str | None = None,
    fc_name: str = "agsl_scans_bboxes",
    layer_name: str | None = None,
    outline_width_pt: float = 10.0,
    outline_rgb: tuple[int, int, int, int] = (0, 255, 0, 100),
    save_if_disk: bool = True,
    arcpy: Any = None,
) -> BBoxResult:
    """Create a polygon FC of raster bounding boxes in default GDB and add it to the map."""
    if arcpy is None:
        raise RuntimeError("arcpy is required to create bounding box feature classes.")

    arcpy_err = getattr(arcpy, "ExecuteError", RuntimeError)
    handled = (arcpy_err, AttributeError, RuntimeError, OSError, ValueError, TypeError)

    target_map = _resolve_target_map(aprx, map_name)
    default_gdb = getattr(aprx, "defaultGeodatabase", None)
    if not default_gdb:
        raise ValueError("Project has no default geodatabase configured.")

    fc_path = os.path.join(str(default_gdb), fc_name)
    sr_4326 = arcpy.SpatialReference(4326)
    warnings: list[str] = []
    recreate = True

    if arcpy.Exists(fc_path):
        try:
            arcpy.management.Delete(fc_path)
        except handled:
            recreate = False
            arcpy.management.DeleteRows(fc_path)

    if recreate:
        created = arcpy.management.CreateFeatureclass(
            str(default_gdb),
            fc_name,
            "POLYGON",
            spatial_reference=sr_4326,
        )
        fc_out = str(created.getOutput(0)) if hasattr(created, "getOutput") else str(created)
        arcpy.management.AddField(fc_out, "layer_name", "TEXT", field_length=255)
        arcpy.management.AddField(fc_out, "source_path", "TEXT", field_length=500)
        arcpy.management.AddField(fc_out, "crs_name", "TEXT", field_length=255)
        arcpy.management.AddField(fc_out, "epsg", "LONG")
        arcpy.management.AddField(fc_out, "area_deg2", "DOUBLE")
    else:
        fc_out = fc_path

    skipped: list[str] = []
    rows_to_insert: list[tuple[Any, str, str, str, int | None, float]] = []

    for lyr in list(target_map.listLayers() or []):
        if _is_basemap_or_web_layer(lyr) or getattr(lyr, "isGroupLayer", False):
            continue
        lyr_name = str(getattr(lyr, "name", "(unnamed)"))
        if getattr(lyr, "isRasterLayer", None) is False:
            skipped.append(lyr_name)
            continue

        ds = None
        try:
            if lyr.supports("DATASOURCE"):
                ds = lyr.dataSource
        except handled:
            ds = None
        if not ds:
            skipped.append(lyr_name)
            continue

        try:
            desc = arcpy.Describe(str(ds))
            ext = getattr(desc, "extent", None)
            if ext is None:
                skipped.append(lyr_name)
                continue
            raster_sr = getattr(desc, "spatialReference", None)
            has_sr, sr_name, epsg = has_defined_spatial_reference(desc)
            if not has_sr or raster_sr is None:
                skipped.append(lyr_name)
                warnings.append(f"Skipped '{lyr_name}': spatial reference is Unknown/undefined.")
                continue

            xmin, ymin = float(ext.XMin), float(ext.YMin)
            xmax, ymax = float(ext.XMax), float(ext.YMax)
            if not all(math.isfinite(v) for v in (xmin, ymin, xmax, ymax)):
                skipped.append(lyr_name)
                warnings.append(f"Skipped '{lyr_name}': non-finite extent coordinates.")
                continue

            pt = getattr(arcpy, "Point", None)
            pts = (
                [
                    pt(xmin, ymin),
                    pt(xmax, ymin),
                    pt(xmax, ymax),
                    pt(xmin, ymax),
                    pt(xmin, ymin),
                ]
                if pt is not None
                else [
                    ext.lowerLeft,
                    ext.lowerRight,
                    ext.upperRight,
                    ext.upperLeft,
                    ext.lowerLeft,
                ]
            )
            ring = arcpy.Array(pts)
            poly = arcpy.Polygon(ring, raster_sr)
            if getattr(raster_sr, "factoryCode", None) != 4326:
                poly = poly.projectAs(sr_4326)

            pext = getattr(poly, "extent", None)
            if pext is not None:
                px0, py0 = float(pext.XMin), float(pext.YMin)
                px1, py1 = float(pext.XMax), float(pext.YMax)
                if not (
                    all(math.isfinite(v) for v in (px0, py0, px1, py1))
                    and -180.001 <= px0 <= 180.001
                    and -180.001 <= px1 <= 180.001
                    and -90.001 <= py0 <= 90.001
                    and -90.001 <= py1 <= 90.001
                ):
                    skipped.append(lyr_name)
                    warnings.append(
                        f"Skipped '{lyr_name}': projected bounds out of WGS84 range "
                        f"({px0:.4f}, {py0:.4f}, {px1:.4f}, {py1:.4f})."
                    )
                    continue

            area = _extent_area_deg2(ext, arcpy=arcpy)
            rows_to_insert.append(
                (poly, lyr_name[:255], str(ds)[:500], sr_name[:255], epsg, float(area))
            )
        except handled as exc:
            skipped.append(lyr_name)
            warnings.append(f"Skipped '{lyr_name}': {exc}")

    inserted_count = 0
    with arcpy.da.InsertCursor(
        fc_out,
        ["SHAPE@", "layer_name", "source_path", "crs_name", "epsg", "area_deg2"],
    ) as cursor:
        for row in rows_to_insert:
            try:
                cursor.insertRow(row)
                inserted_count += 1
            except handled as exc:
                skipped.append(row[1])
                warnings.append(f"Failed to insert bounding box for '{row[1]}': {exc}")

    # Reuse existing layer pointing to fc_out if present, else add it
    bbox_layer = None
    norm_fc = os.path.normcase(os.path.abspath(fc_out))
    for existing in list(target_map.listLayers() or []):
        try:
            if (
                existing.supports("DATASOURCE")
                and existing.dataSource
                and os.path.normcase(os.path.abspath(str(existing.dataSource))) == norm_fc
            ):
                bbox_layer = existing
                break
        except handled:
            continue

    if bbox_layer is None:
        added = target_map.addDataFromPath(fc_out)
        bbox_layer = added[0] if isinstance(added, list) else added

    if layer_name:
        bbox_layer.name = layer_name

    # Put bounding boxes on top of all layers in the map
    current_layers = list(target_map.listLayers() or [])
    if (
        current_layers
        and bbox_layer is not None
        and _layer_id(current_layers[0]) != _layer_id(bbox_layer)
    ):
        target_map.moveLayer(current_layers[0], bbox_layer, "BEFORE")

    try:
        sym = bbox_layer.symbology
        if hasattr(sym, "updateRenderer"):
            sym.updateRenderer("SimpleRenderer")
        sym.renderer.symbol.color = {"RGB": [0, 0, 0, 0]}
        sym.renderer.symbol.outlineColor = {"RGB": list(outline_rgb)}
        sym.renderer.symbol.outlineWidth = float(outline_width_pt)
        bbox_layer.symbology = sym
    except handled as exc:
        warnings.append(f"Created feature class, but failed to apply symbology: {exc}")

    saved = False
    if save_if_disk and not getattr(aprx, "isReadOnly", False):
        try:
            aprx.save()
            saved = True
        except handled as exc:
            warnings.append(f"Could not auto-save APRX: {exc}")

    return BBoxResult(
        map_name=target_map.name,
        fc_path=fc_out,
        layer_name=str(getattr(bbox_layer, "name", fc_name)),
        feature_count=inserted_count,
        skipped_layers=skipped,
        saved=saved,
        warnings=warnings,
    )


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

    target_map = _resolve_target_map(aprx, map_name)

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

    _reorder_layers(target_map, all_layers, ordered_layers)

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
