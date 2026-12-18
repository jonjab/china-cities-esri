"""Prefix map layer names with their year and sort no-year on top, then latest-to-earliest.

Run from `project/` on Windows (close ArcGIS Pro first if saving to disk):
    ..\\windows\\run_pro.bat ..\\scripts\\rename_sort_layers_by_year.py
"""

from __future__ import annotations

import argparse
from pathlib import Path

from china_cities_esri.config import load_config
from china_cities_esri.map_tools import rename_and_sort_layers_by_year
from china_cities_esri.pro_env import require_arcpy


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Rename map layers to start with their year and sort latest-to-earliest."
    )
    parser.add_argument("--aprx", type=Path, default=None, help="Path to .aprx file.")
    parser.add_argument("--config", type=Path, default=None, help="Path to JSON config.")
    parser.add_argument("--map-name", default=None, help="Target map name (default: active/first).")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    aprx_path = args.aprx.resolve() if args.aprx is not None else load_config(args.config).aprx_path
    if not aprx_path.exists():
        raise FileNotFoundError(f"APRX file not found: {aprx_path}")

    arcpy = require_arcpy()
    aprx = arcpy.mp.ArcGISProject(str(aprx_path))
    if getattr(aprx, "isReadOnly", False):
        raise RuntimeError(
            f"APRX is read-only ({aprx_path}). Close ArcGIS Pro first or run "
            "`Shelley Tools -> Rename and Sort Layers by Year` inside Pro."
        )

    res = rename_and_sort_layers_by_year(
        aprx,
        map_name=args.map_name,
        save_if_disk=True,
        arcpy=arcpy,
    )
    print(
        f"Updated map '{res.map_name}': renamed {len(res.renamed)} layer(s), "
        f"{len(res.no_year_layers)} no-year layer(s) on top, "
        f"{len(res.dated_layers)} dated layer(s) sorted latest-to-earliest."
    )
    for warn in res.warnings:
        print(f"  WARNING: {warn}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
