from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from china_cities_esri.explore import (
    GisDatasetInfo,
    add_folder_connection,
    inspect_geojson_files,
    inspect_tabular_files,
    render_markdown_report,
    resolve_target_folder,
    scan_filesystem,
)


class _FakeAprx:
    def __init__(self, connections=None, read_only: bool = False) -> None:
        self.folderConnections = connections or []
        self.isReadOnly = read_only
        self.saved = False

    def updateFolderConnections(self, conns) -> None:
        self.folderConnections = list(conns)

    def save(self) -> None:
        self.saved = True


def test_resolve_target_folder_finds_urban_form_sibling_or_ancestor(tmp_path: Path) -> None:
    # Layout: urban_form/china-cities-esri/project/hello_world.aprx
    urban_form = tmp_path / "urban_form"
    repo = urban_form / "china-cities-esri"
    proj = repo / "project"
    proj.mkdir(parents=True)
    aprx = proj / "hello_world.aprx"
    aprx.write_bytes(b"")

    resolved = resolve_target_folder(None, aprx_path=aprx, cwd=proj)
    assert resolved == urban_form.resolve()

    # Layout 2: parent/china-cities-esri/project/hello_world.aprx + parent/urban_form/
    other_root = tmp_path / "work"
    repo2 = other_root / "china-cities-esri"
    proj2 = repo2 / "project"
    uf2 = other_root / "urban_form"
    proj2.mkdir(parents=True)
    uf2.mkdir(parents=True)
    aprx2 = proj2 / "hello_world.aprx"
    aprx2.write_bytes(b"")

    resolved2 = resolve_target_folder(None, aprx_path=aprx2, cwd=proj2)
    assert resolved2 == uf2.resolve()


def test_resolve_target_folder_finds_deeper_and_variant_names(tmp_path: Path) -> None:
    # Layout 3: "Urban Form"/repos/china-cities-esri/project/hello_world.aprx
    uf_space = tmp_path / "Urban Form"
    proj3 = uf_space / "repos" / "china-cities-esri" / "project"
    proj3.mkdir(parents=True)
    aprx3 = proj3 / "hello_world.aprx"
    aprx3.write_bytes(b"")

    assert resolve_target_folder(None, aprx_path=aprx3, cwd=proj3) == uf_space.resolve()


def test_resolve_target_folder_fallback_goes_above_repo(tmp_path: Path) -> None:
    # Fallback when no folder is named urban_form: goes above the repo folder
    custom_root = tmp_path / "my_data_root"
    proj4 = custom_root / "china-cities-esri" / "project"
    proj4.mkdir(parents=True)
    aprx4 = proj4 / "hello_world.aprx"
    aprx4.write_bytes(b"")

    assert resolve_target_folder(None, aprx_path=aprx4, cwd=proj4) == custom_root.resolve()


def test_scan_filesystem_skips_gdb_internals_and_git(tmp_path: Path) -> None:

    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("x", encoding="utf-8")

    gdb = tmp_path / "cities.gdb"
    gdb.mkdir()
    (gdb / "a00000001.gdbtable").write_bytes(b"12345")

    sub = tmp_path / "raw"
    sub.mkdir()
    (sub / "beijing.csv").write_text("city,pop\nBeijing,21000000\n", encoding="utf-8")
    (sub / "bounds.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "Polygon", "coordinates": []},
                        "properties": {"name": "Beijing"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    scan = scan_filesystem(tmp_path)
    assert scan.gdb_paths == ["cities.gdb"]
    assert scan.total_files == 2
    assert ".git" not in "\n".join(scan.tree_lines)
    assert "a00000001.gdbtable" not in "\n".join(scan.tree_lines)
    assert "[FileGDB," in "\n".join(scan.tree_lines)

    previews = inspect_tabular_files(tmp_path, scan.files)
    assert len(previews) == 1
    assert previews[0].columns == ["city", "pop"]
    assert previews[0].row_count == 1

    gj = inspect_geojson_files(tmp_path, scan.files)
    assert len(gj) == 1
    assert gj[0].shape_type == "Polygon"
    assert gj[0].row_count == 1


def test_add_folder_connection_adds_and_deduplicates(tmp_path: Path) -> None:
    target = tmp_path / "urban_form"
    target.mkdir()
    aprx = _FakeAprx()

    status1 = add_folder_connection(aprx, target, alias="urban_form")
    assert status1.startswith("Added and saved")
    assert aprx.saved is True
    assert len(aprx.folderConnections) == 1
    assert aprx.folderConnections[0]["alias"] == "urban_form"

    aprx.saved = False
    status2 = add_folder_connection(aprx, target, alias="urban_form")
    assert status2.startswith("Already connected")
    assert aprx.saved is False
    assert len(aprx.folderConnections) == 1


def test_add_folder_connection_respects_read_only(tmp_path: Path) -> None:
    target = tmp_path / "urban_form"
    target.mkdir()
    aprx = _FakeAprx(read_only=True)

    status = add_folder_connection(aprx, target)
    assert "read-only" in status
    assert aprx.saved is False


def test_render_markdown_report_contains_sections(tmp_path: Path) -> None:
    (tmp_path / "sample.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    scan = scan_filesystem(tmp_path)
    previews = inspect_tabular_files(tmp_path, scan.files)
    datasets = [
        GisDatasetInfo(
            category="FeatureClass",
            name="roads",
            rel_path="cities.gdb/roads",
            workspace="cities.gdb",
            data_type="FeatureClass",
            shape_type="Polyline",
            row_count=42,
            spatial_ref="WGS_1984_UTM_Zone_50N",
            epsg=32650,
        )
    ]

    md = render_markdown_report(
        scan=scan,
        datasets=datasets,
        tabular_previews=previews,
        aprx_path=tmp_path / "project" / "hello_world.aprx",
        connection_status="Added and saved",
        generated_at=datetime(2026, 12, 17, 15, 30, 0),
    )
    assert "# Data Inventory Report:" in md
    assert "## Directory Tree" in md
    assert "## Vector Datasets" in md
    assert "## CSV / TSV File Previews" in md
    assert "EPSG:32650" in md
