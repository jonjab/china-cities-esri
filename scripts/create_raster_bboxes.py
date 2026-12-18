"""Create a polygon feature class of raster bounding boxes in the default GDB and add it to the map.

Run from `project/` on Windows (close ArcGIS Pro first if saving to disk):
    ..\\windows\\run_pro.bat ..\\scripts\\create_raster_bboxes.py
"""

from __future__ import annotations

import argparse
from pathlib import Path

from china_cities_esri.config import load_config
from china_cities_esri.map_tools import create_raster_bounding_boxes
from china_cities_esri.pro_env import require_arcpy


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Draw 10 pt bright green bounding boxes around all raster layers in a map."
    )
    parser.add_argument("--aprx", type=Path, default=None, help="Path to .aprx file.")
    parser.add_argument("--config", type=Path, default=None, help="Path to JSON config.")
    parser.add_argument("--map-name", default=None, help="Target map name (default: active/first).")
    parser.add_argument(
        "--fc-name",
        default="agsl_scans_bboxes",
        help="Output feature class name in default GDB.",
    )
    parser.add_argument(
        "--outline-width",
        type=float,
        default=10.0,
        help="Outline width in points (default: 10.0).",
    )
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
            "`Shelley Tools -> Create Raster Bounding Boxes` inside Pro."
        )

    res = create_raster_bounding_boxes(
        aprx,
        map_name=args.map_name,
        fc_name=args.fc_name,
        outline_width_pt=args.outline_width,
        save_if_disk=True,
        arcpy=arcpy,
    )
    print(
        f"Created {res.feature_count} bounding box(es) in {res.fc_path} "
        f"and symbolized '{res.layer_name}' on map '{res.map_name}'."
    )
    for warn in res.warnings:
        print(f"  WARNING: {warn}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
