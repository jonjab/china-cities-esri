"""Explore a target data directory (filesystem + ArcGIS datasets) and render a Markdown report."""

from __future__ import annotations

import csv
import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

SKIP_DIR_NAMES = {
    ".git",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "GpMessages",
    "ImportLog",
    "Index",
    "node_modules",
}

NON_GIS_EXTENSIONS = {
    ".bat",
    ".gitignore",
    ".lock",
    ".md",
    ".ps1",
    ".py",
    ".toml",
    ".yaml",
    ".yml",
}

TABULAR_EXTENSIONS = {".csv", ".tsv"}
GEOJSON_EXTENSIONS = {".geojson"}


@dataclass
class FileEntry:
    rel_path: str
    size_bytes: int
    ext: str


@dataclass
class FolderScan:
    root: Path
    total_dirs: int = 0
    total_files: int = 0
    total_bytes: int = 0
    gdb_paths: list[str] = field(default_factory=list)
    files: list[FileEntry] = field(default_factory=list)
    ext_counts: dict[str, int] = field(default_factory=dict)
    ext_bytes: dict[str, int] = field(default_factory=dict)
    tree_lines: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class GisDatasetInfo:
    category: (
        str  # FeatureClass | Table | Raster | MosaicDataset | FeatureDataset | Toolbox | Other
    )
    name: str
    rel_path: str
    workspace: str
    data_type: str
    shape_type: str = ""
    row_count: int | None = None
    spatial_ref: str = ""
    epsg: int | None = None
    details: str = ""


@dataclass
class TabularPreview:
    rel_path: str
    row_count: int | None
    columns: list[str]
    truncated_count: bool = False


def format_bytes(num_bytes: int) -> str:
    """Return a human-readable size string."""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


def _norm_name(name: str) -> str:
    return re.sub(r"[\s\-]+", "_", name.strip().lower())


def resolve_target_folder(
    target_arg: Path | None,
    aprx_path: Path,
    cwd: Path | None = None,
    target_name: str = "urban_form",
) -> Path:
    """Resolve the `urban_form` folder path cleanly across common repo layouts."""
    if target_arg is not None:
        return target_arg.resolve()

    cur = (cwd or Path.cwd()).resolve()
    proj_dir = aprx_path.resolve().parent
    wanted = _norm_name(target_name)

    ancestors: list[Path] = []
    for base in (proj_dir, cur):
        for level in (base, *base.parents[:3]):
            if level not in ancestors:
                ancestors.append(level)

    # 1. Check ancestor directories themselves and their direct child directories
    for anc in ancestors:
        if anc != proj_dir and _norm_name(anc.name) == wanted:
            return anc.resolve()
        try:
            for child in sorted(anc.iterdir()):
                if child.is_dir() and _norm_name(child.name) == wanted:
                    return child.resolve()
        except OSError:
            continue

    # 2. Fallback: go up above the repo folder (project/ -> repo/ -> parent/)
    if proj_dir.parent.parent != proj_dir.parent:
        return proj_dir.parent.parent.resolve()
    return proj_dir.parent.resolve()


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, filenames in os.walk(path):
        for fname in filenames:
            try:
                total += (Path(root) / fname).stat().st_size
            except OSError:
                pass
    return total


def scan_filesystem(root: Path, max_tree_lines: int = 500) -> FolderScan:
    """Walk `root`, treating `.gdb` directories as atomic geodatabase entries."""
    root = root.resolve()
    scan = FolderScan(root=root)
    ext_counts: dict[str, int] = defaultdict(int)
    ext_bytes: dict[str, int] = defaultdict(int)

    tree_lines: list[str] = [f"{root.name}/"]
    tree_truncated = False

    def _walk_tree(directory: Path, prefix: str) -> None:
        nonlocal tree_truncated
        try:
            entries = sorted(
                directory.iterdir(),
                key=lambda p: (not p.is_dir(), p.name.lower()),
            )
        except OSError as exc:
            scan.warnings.append(f"Could not list directory `{directory}`: {exc}")
            return

        visible: list[Path] = []
        for entry in entries:
            if entry.is_dir() and entry.name in SKIP_DIR_NAMES:
                continue
            visible.append(entry)

        for idx, entry in enumerate(visible):
            is_last = idx == len(visible) - 1
            connector = "└── " if is_last else "├── "
            child_prefix = prefix + ("    " if is_last else "│   ")
            rel = entry.relative_to(root).as_posix()

            if entry.is_dir():
                scan.total_dirs += 1
                if entry.suffix.lower() == ".gdb":
                    gdb_bytes = _dir_size(entry)
                    scan.gdb_paths.append(rel)
                    ext_counts[".gdb"] += 1
                    ext_bytes[".gdb"] += gdb_bytes
                    scan.total_bytes += gdb_bytes
                    if len(tree_lines) < max_tree_lines:
                        tree_lines.append(
                            f"{prefix}{connector}{entry.name}/  [FileGDB, {format_bytes(gdb_bytes)}]"
                        )
                    else:
                        tree_truncated = True
                    continue

                if len(tree_lines) < max_tree_lines:
                    tree_lines.append(f"{prefix}{connector}{entry.name}/")
                else:
                    tree_truncated = True
                _walk_tree(entry, child_prefix)
            else:
                try:
                    size = entry.stat().st_size
                except OSError as exc:
                    scan.warnings.append(f"Could not stat `{rel}`: {exc}")
                    size = 0

                ext = entry.suffix.lower() or "(no ext)"
                scan.total_files += 1
                scan.total_bytes += size
                ext_counts[ext] += 1
                ext_bytes[ext] += size
                scan.files.append(FileEntry(rel_path=rel, size_bytes=size, ext=ext))

                if len(tree_lines) < max_tree_lines:
                    tree_lines.append(f"{prefix}{connector}{entry.name}  ({format_bytes(size)})")
                else:
                    tree_truncated = True

    _walk_tree(root, "")
    if tree_truncated:
        tree_lines.append(f"... (tree truncated at {max_tree_lines} lines)")

    scan.ext_counts = dict(sorted(ext_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    scan.ext_bytes = dict(ext_bytes)
    scan.tree_lines = tree_lines
    return scan


def inspect_tabular_files(
    root: Path,
    files: list[FileEntry],
    max_files: int = 50,
    max_rows_to_count: int = 100_000,
) -> list[TabularPreview]:
    """Read column headers and row counts for CSV/TSV files."""
    previews: list[TabularPreview] = []
    tabular = [f for f in files if f.ext in TABULAR_EXTENSIONS][:max_files]

    for entry in tabular:
        full_path = root / entry.rel_path
        delimiter = "\t" if entry.ext == ".tsv" else ","
        try:
            with full_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
                reader = csv.reader(fh, delimiter=delimiter)
                header = next(reader, [])
                count = 0
                truncated = False
                for _ in reader:
                    count += 1
                    if count >= max_rows_to_count:
                        truncated = True
                        break
            previews.append(
                TabularPreview(
                    rel_path=entry.rel_path,
                    row_count=count,
                    columns=header,
                    truncated_count=truncated,
                )
            )
        except OSError:
            previews.append(TabularPreview(rel_path=entry.rel_path, row_count=None, columns=[]))
    return previews


def inspect_geojson_files(
    root: Path,
    files: list[FileEntry],
    max_size_bytes: int = 25 * 1024 * 1024,
) -> list[GisDatasetInfo]:
    """Inspect GeoJSON files purely in Python when small enough."""
    results: list[GisDatasetInfo] = []
    for entry in files:
        if entry.ext not in GEOJSON_EXTENSIONS:
            continue
        if entry.size_bytes > max_size_bytes:
            results.append(
                GisDatasetInfo(
                    category="FeatureClass",
                    name=Path(entry.rel_path).name,
                    rel_path=entry.rel_path,
                    workspace=str(Path(entry.rel_path).parent),
                    data_type="GeoJSON",
                    details=f"Skipped deep parse (>{format_bytes(max_size_bytes)})",
                )
            )
            continue
        full_path = root / entry.rel_path
        try:
            data = json.loads(full_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue

        geom_types: set[str] = set()
        feature_count: int | None = None
        if isinstance(data, dict):
            if data.get("type") == "FeatureCollection":
                feats = data.get("features") or []
                feature_count = len(feats)
                for feat in feats[:500]:
                    geom = (feat or {}).get("geometry") or {}
                    gtype = geom.get("type")
                    if gtype:
                        geom_types.add(str(gtype))
            elif data.get("type") == "Feature":
                feature_count = 1
                gtype = ((data.get("geometry") or {}).get("type")) or ""
                if gtype:
                    geom_types.add(str(gtype))

        results.append(
            GisDatasetInfo(
                category="FeatureClass",
                name=Path(entry.rel_path).name,
                rel_path=entry.rel_path,
                workspace=str(Path(entry.rel_path).parent),
                data_type="GeoJSON",
                shape_type=", ".join(sorted(geom_types)),
                row_count=feature_count,
                spatial_ref="WGS 84 (GeoJSON)",
                epsg=4326,
            )
        )
    return results


def _safe_rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _format_sr(desc: Any) -> tuple[str, int | None]:
    sr = getattr(desc, "spatialReference", None)
    if sr is None:
        return "", None
    name = getattr(sr, "name", "") or ""
    code = getattr(sr, "factoryCode", None)
    if isinstance(code, int) and code <= 0:
        code = None
    return name, code


def walk_arcpy_datasets(
    root: Path,
    arcpy: Any,
) -> tuple[list[GisDatasetInfo], list[str]]:
    """Use `arcpy.da.Walk` + `arcpy.Describe` to catalog GIS datasets inside `root`."""
    datasets: list[GisDatasetInfo] = []
    warnings: list[str] = []
    seen_paths: set[str] = set()
    arcpy_err = getattr(arcpy, "ExecuteError", RuntimeError)
    handled_errors = (arcpy_err, OSError, RuntimeError, ValueError, TypeError)

    for dirpath, dirnames, filenames in arcpy.da.Walk(str(root)):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES]
        workspace_rel = _safe_rel(Path(dirpath), root)

        for dname in sorted(dirnames):
            full_d = Path(dirpath) / dname
            key = os.path.normcase(str(full_d))
            if key in seen_paths:
                continue
            try:
                desc = arcpy.Describe(str(full_d))
                dtype = getattr(desc, "dataType", "")
            except handled_errors as exc:
                warnings.append(f"arcpy.Describe failed for `{_safe_rel(full_d, root)}`: {exc}")
                continue

            if dtype == "FeatureDataset":
                seen_paths.add(key)
                sr_name, epsg = _format_sr(desc)
                datasets.append(
                    GisDatasetInfo(
                        category="FeatureDataset",
                        name=dname,
                        rel_path=_safe_rel(full_d, root),
                        workspace=workspace_rel,
                        data_type=dtype,
                        spatial_ref=sr_name,
                        epsg=epsg,
                    )
                )

        for fname in sorted(filenames):
            full_f = Path(dirpath) / fname
            if full_f.suffix.lower() in NON_GIS_EXTENSIONS:
                continue
            key = os.path.normcase(str(full_f))
            if key in seen_paths:
                continue
            seen_paths.add(key)

            rel = _safe_rel(full_f, root)
            try:
                desc = arcpy.Describe(str(full_f))
            except handled_errors as exc:
                warnings.append(f"arcpy.Describe failed for `{rel}`: {exc}")
                continue

            dtype = getattr(desc, "dataType", "Unknown")
            sr_name, epsg = _format_sr(desc)

            if dtype in {"FeatureClass", "ShapeFile"}:
                count = _safe_get_count(arcpy, full_f, rel, warnings)
                datasets.append(
                    GisDatasetInfo(
                        category="FeatureClass",
                        name=fname,
                        rel_path=rel,
                        workspace=workspace_rel,
                        data_type=dtype,
                        shape_type=getattr(desc, "shapeType", "") or "",
                        row_count=count,
                        spatial_ref=sr_name,
                        epsg=epsg,
                    )
                )
            elif dtype in {"Table", "DbaseTable", "TextFile"}:
                count = _safe_get_count(arcpy, full_f, rel, warnings)
                datasets.append(
                    GisDatasetInfo(
                        category="Table",
                        name=fname,
                        rel_path=rel,
                        workspace=workspace_rel,
                        data_type=dtype,
                        row_count=count,
                    )
                )
            elif dtype in {"RasterDataset", "MosaicDataset"}:
                band_count = getattr(desc, "bandCount", None)
                width = getattr(desc, "width", None)
                height = getattr(desc, "height", None)
                fmt = getattr(desc, "format", "") or ""
                cell_x = getattr(desc, "meanCellWidth", None)
                cell_y = getattr(desc, "meanCellHeight", None)
                parts = []
                if fmt:
                    parts.append(f"format={fmt}")
                if band_count is not None:
                    parts.append(f"bands={band_count}")
                if width and height:
                    parts.append(f"{width}x{height}px")
                if cell_x and cell_y:
                    parts.append(f"cell={cell_x:.4g}x{cell_y:.4g}")
                datasets.append(
                    GisDatasetInfo(
                        category="MosaicDataset" if dtype == "MosaicDataset" else "Raster",
                        name=fname,
                        rel_path=rel,
                        workspace=workspace_rel,
                        data_type=dtype,
                        spatial_ref=sr_name,
                        epsg=epsg,
                        details=", ".join(parts),
                    )
                )
            elif dtype in {"Toolbox", "ArcToolbox"}:
                datasets.append(
                    GisDatasetInfo(
                        category="Toolbox",
                        name=fname,
                        rel_path=rel,
                        workspace=workspace_rel,
                        data_type=dtype,
                    )
                )
            else:
                datasets.append(
                    GisDatasetInfo(
                        category="Other",
                        name=fname,
                        rel_path=rel,
                        workspace=workspace_rel,
                        data_type=dtype,
                        spatial_ref=sr_name,
                        epsg=epsg,
                    )
                )

    return datasets, warnings


def _safe_get_count(arcpy: Any, path: Path, rel: str, warnings: list[str]) -> int | None:
    arcpy_err = getattr(arcpy, "ExecuteError", RuntimeError)
    try:
        return int(arcpy.management.GetCount(str(path))[0])
    except (arcpy_err, OSError, RuntimeError, ValueError, TypeError) as exc:
        warnings.append(f"GetCount failed for `{rel}`: {exc}")
        return None


def add_folder_connection(
    aprx: Any,
    folder_path: Path,
    alias: str | None = None,
) -> str:
    """Add `folder_path` to `aprx.folderConnections` if not already present.

    Returns a short status message.
    """
    target_norm = os.path.normcase(os.path.abspath(str(folder_path)))
    existing = list(aprx.folderConnections or [])

    for conn in existing:
        conn_str = conn.get("connectionString", "")
        if conn_str and os.path.normcase(os.path.abspath(conn_str)) == target_norm:
            return f"Already connected (`{conn_str}`)"

    new_conn = {
        "connectionString": str(folder_path.resolve()),
        "alias": alias or folder_path.name,
        "isHomeFolder": False,
    }
    existing.append(new_conn)

    if getattr(aprx, "isReadOnly", False):
        return (
            "Skipped saving folder connection (APRX is read-only—likely open in ArcGIS Pro GUI; "
            "close ArcGIS Pro or run from Pro's Python window to persist)"
        )

    aprx.updateFolderConnections(existing)
    aprx.save()
    return f"Added and saved (`{new_conn['connectionString']}`)"


def add_database_connections(
    aprx: Any,
    gdb_paths: list[Path],
    default_gdb: Path | None = None,
) -> str:
    """Add all `.gdb` paths to `aprx.databases` if not already present.

    Returns a short status message.
    """
    existing = list(getattr(aprx, "databases", None) or [])
    seen: set[str] = set()
    has_default = False
    for db in existing:
        db_path = db.get("databasePath", "")
        if db_path:
            seen.add(os.path.normcase(os.path.abspath(db_path)))
        if db.get("isDefaultDatabase"):
            has_default = True

    default_norm = (
        os.path.normcase(os.path.abspath(str(default_gdb))) if default_gdb is not None else None
    )

    added = 0
    for gdb in gdb_paths:
        resolved = gdb.resolve()
        norm = os.path.normcase(os.path.abspath(str(resolved)))
        if norm in seen:
            continue
        seen.add(norm)
        is_default = bool(not has_default and default_norm and norm == default_norm)
        if is_default:
            has_default = True
        existing.append(
            {
                "databasePath": str(resolved),
                "isDefaultDatabase": is_default,
            }
        )
        added += 1

    if added == 0:
        return f"All {len(gdb_paths)} geodatabase(s) already connected"

    if getattr(aprx, "isReadOnly", False):
        return (
            f"Skipped saving {added} new database connection(s) "
            "(APRX is read-only—close ArcGIS Pro or run from Pro's Python window)"
        )

    aprx.updateDatabases(existing, True)
    aprx.save()
    return f"Added {added} geodatabase(s); total connected: {len(existing)}"


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_markdown_report(
    *,
    scan: FolderScan,
    datasets: list[GisDatasetInfo],
    tabular_previews: list[TabularPreview],
    aprx_path: Path | None = None,
    connection_status: str | None = None,
    database_connection_status: str | None = None,
    gdb_audit_lines: list[str] | None = None,
    extra_warnings: list[str] | None = None,
    generated_at: datetime | None = None,
) -> str:
    """Render the full directory and dataset inventory into a Markdown report."""
    now = generated_at or datetime.now()
    warnings = [*scan.warnings, *(extra_warnings or [])]

    feature_classes = [d for d in datasets if d.category == "FeatureClass"]
    rasters = [d for d in datasets if d.category in {"Raster", "MosaicDataset"}]
    tables = [d for d in datasets if d.category == "Table"]
    other_gis = [d for d in datasets if d.category in {"FeatureDataset", "Toolbox", "Other"}]

    lines: list[str] = [
        f"# Data Inventory Report: `{scan.root.name}`",
        "",
        f"- **Generated:** {now.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- **Target Folder:** `{scan.root}`",
    ]
    if aprx_path is not None:
        lines.append(f"- **ArcGIS Pro Project:** `{aprx_path}`")
    if connection_status is not None:
        lines.append(f"- **Folder Connection Status:** {connection_status}")
    if database_connection_status is not None:
        lines.append(f"- **Database Connections Status:** {database_connection_status}")

    lines.extend(
        [
            "",
            "## Summary",
            "",
            "| Metric | Value |",
            "| --- | ---: |",
            f"| Subfolders | {scan.total_dirs} |",
            f"| Regular Files | {scan.total_files} |",
            f"| File Geodatabases (`.gdb`) | {len(scan.gdb_paths)} |",
            f"| Total Size | {format_bytes(scan.total_bytes)} |",
            f"| Feature Classes / GeoJSON | {len(feature_classes)} |",
            f"| Rasters / Mosaics | {len(rasters)} |",
            f"| Tables | {len(tables)} |",
            f"| Other GIS Items | {len(other_gis)} |",
            "",
        ]
    )

    if scan.ext_counts:
        lines.extend(
            [
                "### Files by Type",
                "",
                "| Extension | Count | Total Size |",
                "| --- | ---: | ---: |",
            ]
        )
        for ext, count in scan.ext_counts.items():
            lines.append(
                f"| `{_md_escape(ext)}` | {count} | {format_bytes(scan.ext_bytes.get(ext, 0))} |"
            )
        lines.append("")

    if scan.gdb_paths:
        lines.extend(["### File Geodatabases", ""])
        for gdb in scan.gdb_paths:
            lines.append(f"- `{gdb}`")
        lines.append("")

    if gdb_audit_lines:
        lines.extend(gdb_audit_lines)

    lines.extend(
        [
            "## Directory Tree",
            "",
            "```text",
            *scan.tree_lines,
            "```",
            "",
        ]
    )

    if feature_classes:
        lines.extend(
            [
                "## Vector Datasets (Feature Classes & GeoJSON)",
                "",
                "| Path | Type | Geometry | Features | Spatial Reference |",
                "| --- | --- | --- | ---: | --- |",
            ]
        )
        for d in feature_classes:
            sr = d.spatial_ref or "—"
            if d.epsg:
                sr = f"{sr} (EPSG:{d.epsg})" if d.spatial_ref else f"EPSG:{d.epsg}"
            cnt = f"{d.row_count:,}" if d.row_count is not None else "—"
            lines.append(
                f"| `{_md_escape(d.rel_path)}` | {_md_escape(d.data_type)} | "
                f"{_md_escape(d.shape_type or '—')} | {cnt} | {_md_escape(sr)} |"
            )
        lines.append("")

    if rasters:
        lines.extend(
            [
                "## Rasters & Mosaic Datasets",
                "",
                "| Path | Type | Details | Spatial Reference |",
                "| --- | --- | --- | --- |",
            ]
        )
        for d in rasters:
            sr = d.spatial_ref or "—"
            if d.epsg:
                sr = f"{sr} (EPSG:{d.epsg})" if d.spatial_ref else f"EPSG:{d.epsg}"
            lines.append(
                f"| `{_md_escape(d.rel_path)}` | {_md_escape(d.data_type)} | "
                f"{_md_escape(d.details or '—')} | {_md_escape(sr)} |"
            )
        lines.append("")

    if tables:
        lines.extend(
            [
                "## GIS Tables",
                "",
                "| Path | Type | Rows |",
                "| --- | --- | ---: |",
            ]
        )
        for d in tables:
            cnt = f"{d.row_count:,}" if d.row_count is not None else "—"
            lines.append(f"| `{_md_escape(d.rel_path)}` | {_md_escape(d.data_type)} | {cnt} |")
        lines.append("")

    if other_gis:
        lines.extend(
            [
                "## Other GIS Datasets & Toolboxes",
                "",
                "| Path | Category | Type | Spatial Reference |",
                "| --- | --- | --- | --- |",
            ]
        )
        for d in other_gis:
            sr = d.spatial_ref or "—"
            if d.epsg:
                sr = f"{sr} (EPSG:{d.epsg})" if d.spatial_ref else f"EPSG:{d.epsg}"
            lines.append(
                f"| `{_md_escape(d.rel_path)}` | {d.category} | "
                f"{_md_escape(d.data_type)} | {_md_escape(sr)} |"
            )
        lines.append("")

    if tabular_previews:
        lines.extend(
            [
                "## CSV / TSV File Previews",
                "",
                "| Path | Rows | Columns |",
                "| --- | ---: | --- |",
            ]
        )
        for tp in tabular_previews:
            if tp.row_count is None:
                row_str = "—"
            elif tp.truncated_count:
                row_str = f"{tp.row_count:,}+"
            else:
                row_str = f"{tp.row_count:,}"
            cols = ", ".join(f"`{_md_escape(c)}`" for c in tp.columns[:15])
            if len(tp.columns) > 15:
                cols += f", ... (+{len(tp.columns) - 15} more)"
            lines.append(f"| `{_md_escape(tp.rel_path)}` | {row_str} | {cols or '—'} |")
        lines.append("")

    if warnings:
        lines.extend(["## Warnings", ""])
        for warn in warnings:
            lines.append(f"- {warn}")
        lines.append("")

    return "\n".join(lines)
