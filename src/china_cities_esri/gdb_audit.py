"""Audit File Geodatabases: inventory datasets, classify types, and detect exact duplicates."""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from china_cities_esri.explore import format_bytes


@dataclass
class GdbDatasetRecord:
    """Single dataset inside a File Geodatabase."""

    gdb_rel_path: str
    dataset_rel_path: str
    full_rel_path: str
    data_type: str
    type_display: str
    details: str = ""
    spatial_ref: str = ""
    epsg: int | None = None
    pre_sig: str = ""
    content_hash: str | None = None
    duplicate_of: list[str] = field(default_factory=list)
    duplicate_status: str = "No (unique)"
    check_note: str = ""


@dataclass
class GdbSummary:
    """Per-geodatabase inventory summary."""

    gdb_rel_path: str
    size_bytes: int
    datasets: list[GdbDatasetRecord] = field(default_factory=list)

    @property
    def dataset_count(self) -> int:
        return len(self.datasets)

    @property
    def duplicate_count(self) -> int:
        return sum(1 for d in self.datasets if d.duplicate_of)


@dataclass
class GdbAuditReport:
    """Full audit across all geodatabases."""

    gdbs: list[GdbSummary]
    warnings: list[str] = field(default_factory=list)

    @property
    def all_records(self) -> list[GdbDatasetRecord]:
        return [rec for g in self.gdbs for rec in g.datasets]

    @property
    def duplicate_groups(self) -> list[list[GdbDatasetRecord]]:
        groups: dict[str, list[GdbDatasetRecord]] = defaultdict(list)
        for rec in self.all_records:
            if rec.duplicate_of and rec.content_hash:
                groups[f"{rec.pre_sig}::{rec.content_hash}"].append(rec)
        return sorted(groups.values(), key=lambda grp: grp[0].full_rel_path.lower())


def _safe_rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, filenames in os.walk(path):
        for fname in filenames:
            try:
                total += (Path(root) / fname).stat().st_size
            except OSError:
                pass
    return total


def _sr_info(obj: Any) -> tuple[str, int | None, str]:
    sr = getattr(obj, "spatialReference", None)
    if sr is None:
        return "", None, ""
    name = getattr(sr, "name", "") or ""
    code = getattr(sr, "factoryCode", None)
    if isinstance(code, int) and code <= 0:
        code = None
    if code:
        key = f"EPSG:{code}"
    else:
        try:
            key = sr.exportToString() or name
        except (AttributeError, RuntimeError, ValueError):
            key = name
    return name, code, key


def _canonical_value(val: Any) -> bytes:
    if val is None:
        return b"\x00"
    if isinstance(val, bool):
        return b"B1" if val else b"B0"
    if isinstance(val, int):
        return f"I:{val}".encode()
    if isinstance(val, float):
        return f"F:{val!r}".encode()
    if isinstance(val, str):
        return b"S:" + val.encode("utf-8", errors="surrogatepass")
    if isinstance(val, (bytes, bytearray, memoryview)):
        return b"Y:" + bytes(val)
    if isinstance(val, (datetime, date, time)):
        return f"D:{val.isoformat()}".encode()
    if isinstance(val, (list, tuple)):
        return b"L:[" + b",".join(_canonical_value(x) for x in val) + b"]"
    return f"O:{val!r}".encode("utf-8", errors="replace")


def _hash_table_or_fc(
    arcpy: Any,
    full_path: Path,
    cursor_fields: list[str],
) -> str:
    """Order-independent SHA-256 over all rows and geometries."""
    row_digests: list[bytes] = []
    with arcpy.da.SearchCursor(str(full_path), cursor_fields) as cursor:
        for row in cursor:
            h = hashlib.sha256()
            for item in row:
                chunk = _canonical_value(item)
                h.update(len(chunk).to_bytes(4, "big"))
                h.update(chunk)
            row_digests.append(h.digest())

    row_digests.sort()
    final = hashlib.sha256()
    final.update(len(row_digests).to_bytes(8, "big"))
    for digest in row_digests:
        final.update(digest)
    return final.hexdigest()


def _hash_raster_pixels(
    arcpy: Any,
    full_path: Path,
    block_size: int = 2048,
) -> str:
    """Block-stream SHA-256 over every pixel in an ArcGIS RasterDataset."""
    import numpy as np  # bundled with ArcGIS Pro Python

    raster = arcpy.Raster(str(full_path))
    width = int(raster.width)
    height = int(raster.height)
    cell_w = float(raster.meanCellWidth)
    cell_h = float(raster.meanCellHeight)
    xmin = float(raster.extent.XMin)
    ymin = float(raster.extent.YMin)

    final = hashlib.sha256()
    header = json.dumps(
        {
            "w": width,
            "h": height,
            "bands": int(raster.bandCount),
            "ptype": str(raster.pixelType),
            "nodata": repr(getattr(raster, "noDataValues", getattr(raster, "noDataValue", None))),
        },
        sort_keys=True,
    ).encode("utf-8")
    final.update(header)

    for row_off in range(0, height, block_size):
        nrows = min(block_size, height - row_off)
        y_ll = ymin + row_off * cell_h
        for col_off in range(0, width, block_size):
            ncols = min(block_size, width - col_off)
            x_ll = xmin + col_off * cell_w
            ll = arcpy.Point(x_ll, y_ll)
            arr = arcpy.RasterToNumPyArray(raster, lower_left_corner=ll, ncols=ncols, nrows=nrows)
            final.update(np.ascontiguousarray(arr).tobytes())

    return final.hexdigest()


def assign_duplicate_statuses(records: list[GdbDatasetRecord]) -> None:
    """Populate `duplicate_of` and `duplicate_status` from `(pre_sig, content_hash)`."""
    by_key: dict[tuple[str, str], list[GdbDatasetRecord]] = defaultdict(list)
    for rec in records:
        if rec.content_hash:
            by_key[(rec.pre_sig, rec.content_hash)].append(rec)

    for rec in records:
        if rec.check_note:
            rec.duplicate_of = []
            rec.duplicate_status = f"Not checked ({rec.check_note})"
            continue
        if not rec.content_hash:
            rec.duplicate_of = []
            rec.duplicate_status = "No (unique)"
            continue

        matches = [
            other
            for other in by_key[(rec.pre_sig, rec.content_hash)]
            if other.full_rel_path != rec.full_rel_path
        ]
        if not matches:
            rec.duplicate_of = []
            rec.duplicate_status = "No (unique)"
            continue

        rec.duplicate_of = sorted(m.full_rel_path for m in matches)
        same_gdb = any(m.gdb_rel_path == rec.gdb_rel_path for m in matches)
        other_gdb = any(m.gdb_rel_path != rec.gdb_rel_path for m in matches)
        if same_gdb and other_gdb:
            rec.duplicate_status = "YES — same & other GDB"
        elif same_gdb:
            rec.duplicate_status = "YES — same GDB"
        else:
            rec.duplicate_status = "YES — other GDB"


def audit_geodatabases(
    root: Path,
    gdb_rel_paths: list[str],
    arcpy: Any,
    progress_fn: Any = None,
) -> GdbAuditReport:
    """Walk all File Geodatabases, describe every dataset, and check exact duplicates."""
    root = root.resolve()
    arcpy_err = getattr(arcpy, "ExecuteError", RuntimeError)
    handled_errors = (arcpy_err, OSError, RuntimeError, ValueError, TypeError)

    summaries: list[GdbSummary] = []
    warnings: list[str] = []
    hash_plans: dict[str, tuple[str, Path, list[str]]] = {}
    feature_dataset_children: dict[str, list[GdbDatasetRecord]] = defaultdict(list)

    total_gdbs = len(gdb_rel_paths)
    for idx, gdb_rel in enumerate(sorted(gdb_rel_paths, key=str.lower), start=1):
        gdb_abs = (root / gdb_rel).resolve()
        if progress_fn:
            progress_fn(f"[{idx}/{total_gdbs}] Inspecting {gdb_rel}...")

        summary = GdbSummary(gdb_rel_path=gdb_rel, size_bytes=_dir_size(gdb_abs))
        summaries.append(summary)

        if not gdb_abs.exists():
            warnings.append(f"Geodatabase not found: `{gdb_rel}`")
            continue

        seen_in_gdb: set[str] = set()
        for dirpath, dirnames, filenames in arcpy.da.Walk(str(gdb_abs)):
            cur_dir = Path(dirpath)
            rel_dir_in_gdb = _safe_rel(cur_dir, gdb_abs)
            parent_fd_key: str | None = None
            if cur_dir.resolve() != gdb_abs:
                parent_fd_key = f"{gdb_rel}/{rel_dir_in_gdb}"

            for dname in sorted(dirnames, key=str.lower):
                full_d = cur_dir / dname
                d_key = os.path.normcase(str(full_d))
                if d_key in seen_in_gdb:
                    continue
                try:
                    desc = arcpy.Describe(str(full_d))
                    dtype = getattr(desc, "dataType", "")
                except handled_errors as exc:
                    warnings.append(f"arcpy.Describe failed for `{gdb_rel}/{dname}`: {exc}")
                    continue

                if dtype == "FeatureDataset":
                    seen_in_gdb.add(d_key)
                    ds_rel = _safe_rel(full_d, gdb_abs)
                    sr_name, epsg, sr_key = _sr_info(desc)
                    rec = GdbDatasetRecord(
                        gdb_rel_path=gdb_rel,
                        dataset_rel_path=ds_rel,
                        full_rel_path=f"{gdb_rel}/{ds_rel}",
                        data_type="FeatureDataset",
                        type_display="FeatureDataset",
                        spatial_ref=sr_name,
                        epsg=epsg,
                        pre_sig=json.dumps(["fd", sr_key]),
                    )
                    summary.datasets.append(rec)

            for fname in sorted(filenames, key=str.lower):
                full_f = cur_dir / fname
                f_key = os.path.normcase(str(full_f))
                if f_key in seen_in_gdb:
                    continue
                seen_in_gdb.add(f_key)

                ds_rel = _safe_rel(full_f, gdb_abs)
                full_rel = f"{gdb_rel}/{ds_rel}"

                try:
                    desc = arcpy.Describe(str(full_f))
                except handled_errors as exc:
                    warnings.append(f"arcpy.Describe failed for `{full_rel}`: {exc}")
                    summary.datasets.append(
                        GdbDatasetRecord(
                            gdb_rel_path=gdb_rel,
                            dataset_rel_path=ds_rel,
                            full_rel_path=full_rel,
                            data_type="Unknown",
                            type_display="Unknown",
                            check_note="Describe failed",
                        )
                    )
                    continue

                dtype = getattr(desc, "dataType", "Unknown")
                sr_name, epsg, sr_key = _sr_info(desc)

                if dtype == "FeatureClass":
                    shape_type = getattr(desc, "shapeType", "") or ""
                    row_count = _safe_get_count(arcpy, full_f, full_rel, warnings)
                    cursor_fields, schema_sig = _fc_schema(desc)
                    rec = GdbDatasetRecord(
                        gdb_rel_path=gdb_rel,
                        dataset_rel_path=ds_rel,
                        full_rel_path=full_rel,
                        data_type=dtype,
                        type_display=f"FeatureClass ({shape_type or 'Unknown'})",
                        details=f"{row_count:,} features" if row_count is not None else "",
                        spatial_ref=sr_name,
                        epsg=epsg,
                        pre_sig=json.dumps(
                            ["fc", shape_type, sr_key, row_count, schema_sig],
                            sort_keys=True,
                        ),
                    )
                    hash_plans[full_rel] = ("fc", full_f, cursor_fields)
                elif dtype == "Table":
                    row_count = _safe_get_count(arcpy, full_f, full_rel, warnings)
                    cursor_fields, schema_sig = _table_schema(desc)
                    rec = GdbDatasetRecord(
                        gdb_rel_path=gdb_rel,
                        dataset_rel_path=ds_rel,
                        full_rel_path=full_rel,
                        data_type=dtype,
                        type_display="Table",
                        details=f"{row_count:,} rows" if row_count is not None else "",
                        pre_sig=json.dumps(["table", row_count, schema_sig], sort_keys=True),
                    )
                    hash_plans[full_rel] = ("table", full_f, cursor_fields)
                elif dtype == "RasterDataset":
                    rec, r_sig_ok = _build_raster_record(
                        arcpy,
                        gdb_rel,
                        ds_rel,
                        full_rel,
                        full_f,
                        desc,
                        sr_name,
                        epsg,
                        sr_key,
                        warnings,
                    )
                    if r_sig_ok:
                        hash_plans[full_rel] = ("raster", full_f, [])
                elif dtype == "MosaicDataset":
                    row_count = _safe_get_count(arcpy, full_f, full_rel, warnings)
                    rec = GdbDatasetRecord(
                        gdb_rel_path=gdb_rel,
                        dataset_rel_path=ds_rel,
                        full_rel_path=full_rel,
                        data_type=dtype,
                        type_display="MosaicDataset",
                        details=f"{row_count:,} items" if row_count is not None else "",
                        spatial_ref=sr_name,
                        epsg=epsg,
                        pre_sig=json.dumps(["mosaic", sr_key, row_count]),
                    )
                    hash_plans[full_rel] = (
                        "mosaic",
                        full_f,
                        ["SHAPE@WKB", "Name", "MinPS", "MaxPS", "LowPS", "HighPS"],
                    )
                else:
                    rec = GdbDatasetRecord(
                        gdb_rel_path=gdb_rel,
                        dataset_rel_path=ds_rel,
                        full_rel_path=full_rel,
                        data_type=dtype,
                        type_display=dtype,
                        spatial_ref=sr_name,
                        epsg=epsg,
                        pre_sig=json.dumps(["other", dtype, sr_key]),
                        check_note=f"unsupported type {dtype}",
                    )

                summary.datasets.append(rec)
                if parent_fd_key is not None:
                    feature_dataset_children[parent_fd_key].append(rec)

    # Phase 2: Hash only candidate datasets that share a `pre_sig` with >= 1 other dataset
    all_records = [rec for s in summaries for rec in s.datasets]
    buckets: dict[str, list[GdbDatasetRecord]] = defaultdict(list)
    for rec in all_records:
        if rec.pre_sig and rec.data_type != "FeatureDataset" and not rec.check_note:
            buckets[rec.pre_sig].append(rec)

    candidate_records = [rec for group in buckets.values() if len(group) >= 2 for rec in group]
    if progress_fn and candidate_records:
        progress_fn(
            f"Hashing {len(candidate_records)} potential duplicate datasets across geodatabases..."
        )

    for rec in candidate_records:
        plan = hash_plans.get(rec.full_rel_path)
        if plan is None:
            continue
        kind, full_f, cursor_fields = plan
        try:
            if kind in {"fc", "table"}:
                rec.content_hash = _hash_table_or_fc(arcpy, full_f, cursor_fields)
            elif kind == "raster":
                rec.content_hash = _hash_raster_pixels(arcpy, full_f)
            elif kind == "mosaic":
                avail = _existing_fields(arcpy, full_f, cursor_fields)
                rec.content_hash = _hash_table_or_fc(arcpy, full_f, avail)
        except handled_errors as exc:
            rec.check_note = f"hash error: {exc}"
            warnings.append(f"Content hash failed for `{rec.full_rel_path}`: {exc}")

    # Phase 3: Compute FeatureDataset fingerprints from their child datasets
    fd_records = [r for r in all_records if r.data_type == "FeatureDataset"]
    for fd in fd_records:
        children = sorted(
            feature_dataset_children.get(fd.full_rel_path, []),
            key=lambda c: c.dataset_rel_path.lower(),
        )
        fd.details = f"{len(children)} feature classes"
        child_sigs = [
            [
                c.dataset_rel_path.split("/")[-1],
                c.content_hash or c.pre_sig,
            ]
            for c in children
        ]
        fd_payload = json.dumps([fd.pre_sig, child_sigs], sort_keys=True)
        fd.pre_sig = "fd_children"
        fd.content_hash = hashlib.sha256(fd_payload.encode("utf-8")).hexdigest()

    assign_duplicate_statuses(all_records)
    return GdbAuditReport(gdbs=summaries, warnings=warnings)


def _existing_fields(arcpy: Any, full_path: Path, wanted: list[str]) -> list[str]:
    existing = {f.name.lower(): f.name for f in arcpy.ListFields(str(full_path))}
    out: list[str] = []
    for name in wanted:
        if name.upper().startswith("SHAPE@"):
            out.append(name)
        elif name.lower() in existing:
            out.append(existing[name.lower()])
    return out


def _fc_schema(desc: Any) -> tuple[list[str], list[list[Any]]]:
    shape_field = (getattr(desc, "shapeFieldName", "") or "").lower()
    len_field = (getattr(desc, "lengthFieldName", "") or "").lower()
    area_field = (getattr(desc, "areaFieldName", "") or "").lower()
    skip = {shape_field, len_field, area_field} - {""}

    cursor_fields = ["SHAPE@WKB"]
    schema_sig: list[list[Any]] = []
    for fld in getattr(desc, "fields", []) or []:
        ftype = getattr(fld, "type", "")
        fname = getattr(fld, "name", "")
        if ftype in {"OID", "Geometry"} or fname.lower() in skip:
            continue
        cursor_fields.append(fname)
        schema_sig.append([fname, ftype, getattr(fld, "length", None)])
    return cursor_fields, schema_sig


def _table_schema(desc: Any) -> tuple[list[str], list[list[Any]]]:
    cursor_fields: list[str] = []
    schema_sig: list[list[Any]] = []
    for fld in getattr(desc, "fields", []) or []:
        ftype = getattr(fld, "type", "")
        fname = getattr(fld, "name", "")
        if ftype == "OID":
            continue
        cursor_fields.append(fname)
        schema_sig.append([fname, ftype, getattr(fld, "length", None)])
    return cursor_fields, schema_sig


def _build_raster_record(
    arcpy: Any,
    gdb_rel: str,
    ds_rel: str,
    full_rel: str,
    full_f: Path,
    desc: Any,
    sr_name: str,
    epsg: int | None,
    sr_key: str,
    warnings: list[str],
) -> tuple[GdbDatasetRecord, bool]:
    arcpy_err = getattr(arcpy, "ExecuteError", RuntimeError)
    try:
        r = arcpy.Raster(str(full_f))
        width = int(r.width)
        height = int(r.height)
        bands = int(r.bandCount)
        ptype = str(r.pixelType)
        cell_x = float(r.meanCellWidth)
        cell_y = float(r.meanCellHeight)
        nodata = getattr(r, "noDataValues", getattr(r, "noDataValue", None))
        ext = r.extent
        ext_sig = [
            round(float(ext.XMin), 6),
            round(float(ext.YMin), 6),
            round(float(ext.XMax), 6),
            round(float(ext.YMax), 6),
        ]
        if not sr_name:
            sr_name, epsg, sr_key = _sr_info(r)

        details = f"{width}x{height}px, {bands} band(s), {ptype}, cell={cell_x:.4g}x{cell_y:.4g}"
        pre_sig = json.dumps(
            [
                "raster",
                bands,
                width,
                height,
                ptype,
                round(cell_x, 6),
                round(cell_y, 6),
                repr(nodata),
                ext_sig,
                sr_key,
            ]
        )
        return (
            GdbDatasetRecord(
                gdb_rel_path=gdb_rel,
                dataset_rel_path=ds_rel,
                full_rel_path=full_rel,
                data_type="RasterDataset",
                type_display=f"RasterDataset ({bands}-band {ptype})",
                details=details,
                spatial_ref=sr_name,
                epsg=epsg,
                pre_sig=pre_sig,
            ),
            True,
        )
    except (arcpy_err, OSError, RuntimeError, ValueError, TypeError) as exc:
        warnings.append(f"arcpy.Raster failed for `{full_rel}`: {exc}")
        bands = getattr(desc, "bandCount", None)
        return (
            GdbDatasetRecord(
                gdb_rel_path=gdb_rel,
                dataset_rel_path=ds_rel,
                full_rel_path=full_rel,
                data_type="RasterDataset",
                type_display=f"RasterDataset ({bands}-band)" if bands else "RasterDataset",
                spatial_ref=sr_name,
                epsg=epsg,
                check_note="Raster open failed",
            ),
            False,
        )


def _safe_get_count(arcpy: Any, path: Path, rel: str, warnings: list[str]) -> int | None:
    arcpy_err = getattr(arcpy, "ExecuteError", RuntimeError)
    try:
        return int(arcpy.management.GetCount(str(path))[0])
    except (arcpy_err, OSError, RuntimeError, ValueError, TypeError) as exc:
        warnings.append(f"GetCount failed for `{rel}`: {exc}")
        return None


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_gdb_audit_markdown(audit: GdbAuditReport) -> list[str]:
    """Render all geodatabases, their datasets, and exact duplicate status into Markdown lines."""
    all_recs = audit.all_records
    dup_groups = audit.duplicate_groups
    dup_rec_count = sum(len(g) for g in dup_groups)

    lines: list[str] = [
        "## Geodatabase Inventory & Exact Duplicate Analysis",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Total Geodatabases | {len(audit.gdbs)} |",
        f"| Empty Geodatabases | {sum(1 for g in audit.gdbs if g.dataset_count == 0)} |",
        f"| Total Datasets in Geodatabases | {len(all_recs)} |",
        f"| Exact Duplicate Datasets | {dup_rec_count} (across {len(dup_groups)} group(s)) |",
        "",
        "### All Geodatabases Overview",
        "",
        "| # | Geodatabase | Size | Datasets | Duplicates |",
        "| ---: | --- | ---: | ---: | ---: |",
    ]

    for idx, gdb in enumerate(audit.gdbs, start=1):
        lines.append(
            f"| {idx} | `{_md_escape(gdb.gdb_rel_path)}` | "
            f"{format_bytes(gdb.size_bytes)} | {gdb.dataset_count} | {gdb.duplicate_count} |"
        )
    lines.append("")

    lines.extend(["### Exact Duplicate Groups", ""])
    if not dup_groups:
        lines.append("No exact duplicate datasets were found within or across any geodatabases.")
        lines.append("")
    else:
        for grp_idx, grp in enumerate(dup_groups, start=1):
            sample = grp[0]
            gdb_span = len({r.gdb_rel_path for r in grp})
            scope = "same geodatabase" if gdb_span == 1 else f"{gdb_span} geodatabases"
            lines.append(
                f"- **Group {grp_idx}** (`{sample.type_display}`, {sample.details or '—'}, "
                f"{len(grp)} copies across {scope}, sha256=`{(sample.content_hash or '')[:12]}`):"
            )
            for rec in sorted(grp, key=lambda r: r.full_rel_path.lower()):
                lines.append(f"  - `{rec.full_rel_path}`")
        lines.append("")

    lines.extend(["### Datasets by Geodatabase", ""])
    for gdb in audit.gdbs:
        lines.append(
            f"#### `{gdb.gdb_rel_path}` ({format_bytes(gdb.size_bytes)}, {gdb.dataset_count} dataset(s))"
        )
        lines.append("")
        if not gdb.datasets:
            lines.append("_Empty geodatabase (no datasets)._")
            lines.append("")
            continue

        lines.extend(
            [
                "| Dataset | Type | Details | Spatial Reference | Exact Duplicate? |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for rec in gdb.datasets:
            sr = rec.spatial_ref or "—"
            if rec.epsg:
                sr = f"{sr} (EPSG:{rec.epsg})" if rec.spatial_ref else f"EPSG:{rec.epsg}"
            if rec.duplicate_of:
                dup_list = ", ".join(f"`{p}`" for p in rec.duplicate_of[:5])
                if len(rec.duplicate_of) > 5:
                    dup_list += f" (+{len(rec.duplicate_of) - 5} more)"
                dup_cell = f"**{rec.duplicate_status}**: {dup_list}"
            else:
                dup_cell = rec.duplicate_status

            lines.append(
                f"| `{_md_escape(rec.dataset_rel_path)}` | {_md_escape(rec.type_display)} | "
                f"{_md_escape(rec.details or '—')} | {_md_escape(sr)} | {_md_escape(dup_cell)} |"
            )
        lines.append("")

    return lines
