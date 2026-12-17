"""Add the `urban_form` folder connection to the ArcGIS Pro project, explore it, and write a Markdown report.

Run from the `project/` folder on Windows:
    ..\\windows\\run_pro.bat ..\\scripts\\explore_urban_form.py

Or from the repository root:
    windows\\run_pro.bat scripts\\explore_urban_form.py
"""

from __future__ import annotations

import argparse
from pathlib import Path

from china_cities_esri.config import load_config
from china_cities_esri.explore import (
    add_database_connections,
    add_folder_connection,
    inspect_geojson_files,
    inspect_tabular_files,
    render_markdown_report,
    resolve_target_folder,
    scan_filesystem,
    walk_arcpy_datasets,
)
from china_cities_esri.gdb_audit import audit_geodatabases, render_gdb_audit_markdown
from china_cities_esri.pro_env import require_arcpy


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Connect `urban_form` folder to the .aprx and generate a Markdown data report."
    )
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
    parser.add_argument(
        "--target",
        type=Path,
        default=None,
        help="Folder to add and explore (defaults to auto-detecting `urban_form` / `../`).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output Markdown path (defaults to `<aprx_dir>/urban_form_report.md`).",
    )
    parser.add_argument(
        "--skip-aprx",
        action="store_true",
        help="Explore the folder and write the report without touching the .aprx.",
    )
    return parser.parse_args()


def _resolve_aprx_path(args: argparse.Namespace) -> Path:
    if args.aprx is not None:
        return args.aprx.resolve()
    try:
        return load_config(args.config).aprx_path
    except FileNotFoundError:
        local_aprx = sorted(Path.cwd().glob("*.aprx"))
        if local_aprx:
            return local_aprx[0].resolve()
        raise


def main() -> int:
    args = parse_args()
    aprx_path = _resolve_aprx_path(args)
    if not aprx_path.exists():
        raise FileNotFoundError(f"APRX file not found: {aprx_path}")

    target_dir = resolve_target_folder(args.target, aprx_path=aprx_path)
    if not target_dir.is_dir():
        raise NotADirectoryError(f"Target folder does not exist: {target_dir}")

    output_path = (
        args.output.resolve()
        if args.output is not None
        else aprx_path.parent / "urban_form_report.md"
    )

    print(f"APRX:   {aprx_path}")
    print(f"Target: {target_dir}")

    connection_status: str | None = None
    database_connection_status: str | None = None
    arcpy = None
    aprx = None
    if not args.skip_aprx:
        arcpy = require_arcpy()
        aprx = arcpy.mp.ArcGISProject(str(aprx_path))
        connection_status = add_folder_connection(aprx, target_dir, alias=target_dir.name)
        print(f"Folder connection: {connection_status}")
    else:
        try:
            arcpy = require_arcpy()
        except RuntimeError:
            arcpy = None
        connection_status = "Skipped (--skip-aprx)"
        database_connection_status = "Skipped (--skip-aprx)"

    print("Scanning filesystem...")
    scan = scan_filesystem(target_dir)

    if aprx is not None:
        gdb_abs_paths = [(target_dir / rel).resolve() for rel in scan.gdb_paths]
        local_default_gdb = aprx_path.parent / f"{aprx_path.stem}.gdb"
        database_connection_status = add_database_connections(
            aprx,
            gdb_abs_paths,
            default_gdb=local_default_gdb if local_default_gdb.exists() else None,
        )
        print(f"Database connections: {database_connection_status}")

    datasets = []
    arcpy_warnings: list[str] = []
    gdb_audit_lines: list[str] | None = None
    if arcpy is not None:
        print("Cataloging GIS datasets with arcpy.da.Walk...")
        datasets, arcpy_warnings = walk_arcpy_datasets(target_dir, arcpy)

        if scan.gdb_paths:
            print(f"Auditing {len(scan.gdb_paths)} geodatabases for datasets & exact duplicates...")
            gdb_audit = audit_geodatabases(
                target_dir,
                scan.gdb_paths,
                arcpy,
                progress_fn=print,
            )
            gdb_audit_lines = render_gdb_audit_markdown(gdb_audit)
            arcpy_warnings.extend(gdb_audit.warnings)

    seen_rel = {d.rel_path for d in datasets}
    for gj in inspect_geojson_files(target_dir, scan.files):
        if gj.rel_path not in seen_rel:
            datasets.append(gj)

    tabular_previews = inspect_tabular_files(target_dir, scan.files)

    report = render_markdown_report(
        scan=scan,
        datasets=datasets,
        tabular_previews=tabular_previews,
        aprx_path=aprx_path,
        connection_status=connection_status,
        database_connection_status=database_connection_status,
        gdb_audit_lines=gdb_audit_lines,
        extra_warnings=arcpy_warnings,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report, encoding="utf-8")
    print(f"Report written to: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
