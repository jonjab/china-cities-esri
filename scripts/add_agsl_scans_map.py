"""Create a new map in the .aprx and add all georeferenced scans from `urban_form/agsl_scans`.

Run from `project/` on Windows (close ArcGIS Pro first if saving to disk):
    ..\\windows\\run_pro.bat ..\\scripts\\add_agsl_scans_map.py
"""

from __future__ import annotations

import argparse
from pathlib import Path

from china_cities_esri.config import load_config
from china_cities_esri.map_tools import (
    add_rasters_to_map,
    find_georeferenced_rasters,
    resolve_agsl_scans_dir,
)
from china_cities_esri.pro_env import require_arcpy


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Add all georeferenced rasters in `agsl_scans` to a new map."
    )
    parser.add_argument("--aprx", type=Path, default=None, help="Path to .aprx file.")
    parser.add_argument("--config", type=Path, default=None, help="Path to JSON config.")
    parser.add_argument(
        "--scan-dir",
        type=Path,
        default=None,
        help="Path to agsl_scans directory (auto-detected if omitted).",
    )
    parser.add_argument(
        "--map-name",
        default="agsl_scans_georeferenced",
        help="Name of the map to create or update (default: agsl_scans_georeferenced).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    aprx_path = args.aprx.resolve() if args.aprx is not None else load_config(args.config).aprx_path
    if not aprx_path.exists():
        raise FileNotFoundError(f"APRX file not found: {aprx_path}")

    scan_dir = resolve_agsl_scans_dir(aprx_path, explicit_dir=args.scan_dir)
    if not scan_dir.is_dir():
        raise NotADirectoryError(f"agsl_scans directory not found: {scan_dir}")

    arcpy = require_arcpy()
    print(f"Scanning for georeferenced rasters in: {scan_dir}")
    rasters = find_georeferenced_rasters(scan_dir, arcpy)
    print(f"Found {len(rasters)} georeferenced raster(s).")

    aprx = arcpy.mp.ArcGISProject(str(aprx_path))
    if getattr(aprx, "isReadOnly", False):
        raise RuntimeError(
            f"APRX is read-only ({aprx_path}). Close ArcGIS Pro first or run from the "
            "`Shelley Tools -> Add Georeferenced Scans to Map` geoprocessing tool inside Pro."
        )

    result = add_rasters_to_map(
        aprx,
        rasters,
        map_name=args.map_name,
        open_view=False,
        save_if_disk=True,
        arcpy=arcpy,
    )
    action = "Created" if result.created_map else "Updated"
    print(
        f"{action} map '{result.map_name}': added {len(result.added)}, "
        f"already present {len(result.skipped_existing)}, failed {len(result.failed)}."
    )
    for raster, err in result.failed:
        print(f"  FAILED: {raster.rel_path} -> {err}")
    for warn in result.warnings:
        print(f"  WARNING: {warn}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
