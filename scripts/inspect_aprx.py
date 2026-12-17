"""Inspect an ArcGIS Pro (.aprx) project: list maps, layers, broken links, and layouts.

Run on Windows with ArcGIS Pro's Python:
    windows\\run_pro.bat scripts\\inspect_aprx.py
    windows\\run_pro.bat scripts\\inspect_aprx.py --aprx "C:\\GIS\\china-cities\\china-cities.aprx"
"""

from __future__ import annotations

import argparse
from pathlib import Path

from china_cities_esri.config import load_config
from china_cities_esri.pro_env import require_arcpy


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Inspect an ArcGIS Pro (.aprx) project.")
    parser.add_argument(
        "--aprx",
        type=Path,
        default=None,
        help="Path to .aprx file (overrides config.local.json).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to JSON config file (defaults to config.local.json).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    aprx_path = args.aprx if args.aprx is not None else load_config(args.config).aprx_path

    if not aprx_path.exists():
        raise FileNotFoundError(f"APRX file not found: {aprx_path}")

    arcpy = require_arcpy()
    aprx = arcpy.mp.ArcGISProject(str(aprx_path))

    print(f"Project: {aprx.filePath}")
    print(f"Default GDB: {aprx.defaultGeodatabase}")

    maps = aprx.listMaps()
    print(f"\nMaps ({len(maps)}):")
    for m in maps:
        print(f"  - {m.name}")
        for lyr in m.listLayers():
            status = "BROKEN" if lyr.isBroken else "OK"
            ds = lyr.dataSource if lyr.supports("DATASOURCE") else "(no datasource)"
            print(f"      [{status}] {lyr.name} -> {ds}")

    layouts = aprx.listLayouts()
    print(f"\nLayouts ({len(layouts)}):")
    for layout in layouts:
        print(f"  - {layout.name} ({layout.pageWidth} x {layout.pageHeight} {layout.pageUnits})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
