from __future__ import annotations

from pathlib import Path

from china_cities_esri.explore import add_database_connections
from china_cities_esri.gdb_audit import (
    GdbAuditReport,
    GdbDatasetRecord,
    GdbSummary,
    _hash_table_or_fc,
    assign_duplicate_statuses,
    render_gdb_audit_markdown,
)


class _FakeAprxWithDbs:
    def __init__(self, databases=None, read_only: bool = False) -> None:
        self.databases = databases or []
        self.isReadOnly = read_only
        self.saved = False

    def updateDatabases(self, dbs, update_aprx: bool = True) -> None:
        self.databases = list(dbs)

    def save(self) -> None:
        self.saved = True


def test_add_database_connections_adds_dedupes_and_preserves_default(tmp_path: Path) -> None:
    gdb1 = tmp_path / "a.gdb"
    gdb2 = tmp_path / "b.gdb"
    gdb3 = tmp_path / "c.gdb"
    for g in (gdb1, gdb2, gdb3):
        g.mkdir()

    aprx = _FakeAprxWithDbs(
        databases=[{"databasePath": str(gdb1.resolve()), "isDefaultDatabase": False}]
    )

    msg = add_database_connections(aprx, [gdb1, gdb2, gdb3], default_gdb=gdb2)
    assert "Added 2 geodatabase(s); total connected: 3" == msg
    assert aprx.saved is True
    assert len(aprx.databases) == 3
    defaults = [d["databasePath"] for d in aprx.databases if d["isDefaultDatabase"]]
    assert defaults == [str(gdb2.resolve())]

    aprx.saved = False
    msg2 = add_database_connections(aprx, [gdb1, gdb2, gdb3], default_gdb=gdb2)
    assert msg2 == "All 3 geodatabase(s) already connected"
    assert aprx.saved is False


def test_add_database_connections_read_only(tmp_path: Path) -> None:
    gdb1 = tmp_path / "a.gdb"
    gdb1.mkdir()
    aprx = _FakeAprxWithDbs(read_only=True)

    msg = add_database_connections(aprx, [gdb1])
    assert "read-only" in msg
    assert aprx.saved is False


def test_assign_duplicate_statuses_same_other_and_unique() -> None:
    rec_unique = GdbDatasetRecord(
        gdb_rel_path="a.gdb",
        dataset_rel_path="unique_fc",
        full_rel_path="a.gdb/unique_fc",
        data_type="FeatureClass",
        type_display="FeatureClass (Point)",
        pre_sig="sig1",
        content_hash="h_unique",
    )
    rec_same_1 = GdbDatasetRecord(
        gdb_rel_path="a.gdb",
        dataset_rel_path="copy1",
        full_rel_path="a.gdb/copy1",
        data_type="FeatureClass",
        type_display="FeatureClass (Polygon)",
        pre_sig="sig2",
        content_hash="h_same",
    )
    rec_same_2 = GdbDatasetRecord(
        gdb_rel_path="a.gdb",
        dataset_rel_path="copy2",
        full_rel_path="a.gdb/copy2",
        data_type="FeatureClass",
        type_display="FeatureClass (Polygon)",
        pre_sig="sig2",
        content_hash="h_same",
    )
    rec_cross_a = GdbDatasetRecord(
        gdb_rel_path="a.gdb",
        dataset_rel_path="shared",
        full_rel_path="a.gdb/shared",
        data_type="RasterDataset",
        type_display="RasterDataset (1-band U8)",
        pre_sig="sig3",
        content_hash="h_cross",
    )
    rec_cross_b = GdbDatasetRecord(
        gdb_rel_path="b.gdb",
        dataset_rel_path="shared",
        full_rel_path="b.gdb/shared",
        data_type="RasterDataset",
        type_display="RasterDataset (1-band U8)",
        pre_sig="sig3",
        content_hash="h_cross",
    )
    rec_cross_b2 = GdbDatasetRecord(
        gdb_rel_path="b.gdb",
        dataset_rel_path="shared_copy",
        full_rel_path="b.gdb/shared_copy",
        data_type="RasterDataset",
        type_display="RasterDataset (1-band U8)",
        pre_sig="sig3",
        content_hash="h_cross",
    )

    records = [rec_unique, rec_same_1, rec_same_2, rec_cross_a, rec_cross_b, rec_cross_b2]
    assign_duplicate_statuses(records)

    assert rec_unique.duplicate_status == "No (unique)"
    assert rec_same_1.duplicate_status == "YES — same GDB"
    assert rec_same_1.duplicate_of == ["a.gdb/copy2"]
    assert rec_cross_a.duplicate_status == "YES — other GDB"
    assert rec_cross_a.duplicate_of == ["b.gdb/shared", "b.gdb/shared_copy"]
    assert rec_cross_b.duplicate_status == "YES — same & other GDB"


def test_hash_table_or_fc_is_order_independent(tmp_path: Path) -> None:
    class _FakeCursor:
        def __init__(self, rows) -> None:
            self._rows = rows

        def __enter__(self):
            return iter(self._rows)

        def __exit__(self, *args) -> None:
            return None

    class _FakeDA:
        def __init__(self, rows_by_path) -> None:
            self._rows_by_path = rows_by_path

        def SearchCursor(self, path: str, fields):
            return _FakeCursor(self._rows_by_path[path])

    class _FakeArcpy:
        def __init__(self, rows_by_path) -> None:
            self.da = _FakeDA(rows_by_path)

    p1 = tmp_path / "one"
    p2 = tmp_path / "two"
    p3 = tmp_path / "three"
    fake = _FakeArcpy(
        {
            str(p1): [(b"\x01\x02", "Beijing", 10), (b"\x03\x04", "Wuhan", 20)],
            str(p2): [(b"\x03\x04", "Wuhan", 20), (b"\x01\x02", "Beijing", 10)],
            str(p3): [(b"\x03\x04", "Wuhan", 21), (b"\x01\x02", "Beijing", 10)],
        }
    )

    h1 = _hash_table_or_fc(fake, p1, ["SHAPE@WKB", "name", "val"])
    h2 = _hash_table_or_fc(fake, p2, ["SHAPE@WKB", "name", "val"])
    h3 = _hash_table_or_fc(fake, p3, ["SHAPE@WKB", "name", "val"])

    assert h1 == h2
    assert h1 != h3


def test_render_gdb_audit_markdown_formats_empty_and_duplicates() -> None:
    rec1 = GdbDatasetRecord(
        gdb_rel_path="cities/a.gdb",
        dataset_rel_path="water",
        full_rel_path="cities/a.gdb/water",
        data_type="FeatureClass",
        type_display="FeatureClass (Polygon)",
        details="100 features",
        spatial_ref="WGS_1984",
        epsg=4326,
        pre_sig="sig",
        content_hash="abcdef1234567890",
    )
    rec2 = GdbDatasetRecord(
        gdb_rel_path="cities/b.gdb",
        dataset_rel_path="water_copy",
        full_rel_path="cities/b.gdb/water_copy",
        data_type="FeatureClass",
        type_display="FeatureClass (Polygon)",
        details="100 features",
        spatial_ref="WGS_1984",
        epsg=4326,
        pre_sig="sig",
        content_hash="abcdef1234567890",
    )
    assign_duplicate_statuses([rec1, rec2])

    audit = GdbAuditReport(
        gdbs=[
            GdbSummary(gdb_rel_path="cities/a.gdb", size_bytes=1024, datasets=[rec1]),
            GdbSummary(gdb_rel_path="cities/b.gdb", size_bytes=2048, datasets=[rec2]),
            GdbSummary(gdb_rel_path="cities/empty.gdb", size_bytes=512, datasets=[]),
        ]
    )

    md = "\n".join(render_gdb_audit_markdown(audit))
    assert "## Geodatabase Inventory & Exact Duplicate Analysis" in md
    assert "### Exact Duplicate Groups" in md
    assert "`cities/a.gdb/water`" in md
    assert "`cities/b.gdb/water_copy`" in md
    assert "_Empty geodatabase (no datasets)._" in md
    assert "**YES — other GDB**" in md
