from __future__ import annotations

from pathlib import Path

from china_cities_esri.map_tools import (
    GeorefRaster,
    add_rasters_to_map,
    create_raster_bounding_boxes,
    extract_year_from_name,
    find_georeferenced_rasters,
    rename_and_sort_layers_by_year,
    resolve_agsl_scans_dir,
    sort_map_rasters_by_extent,
)


def test_find_georeferenced_rasters_filters_unknown_and_zero_byte(tmp_path: Path) -> None:
    scans = tmp_path / "agsl_scans"
    sub = scans / "flatbed_scans"
    sub.mkdir(parents=True)

    f_ok1 = scans / "chengdu_1975.jpg"
    f_ok2 = sub / "kunming_1917.tif"
    f_unk = scans / "raw_scan.png"
    f_zero = scans / "empty.png"
    f_psd = scans / "edit.psd"
    for f in (f_ok1, f_ok2, f_unk, f_psd):
        f.write_bytes(b"data")
    f_zero.write_bytes(b"")

    class _SR:
        def __init__(self, name: str, code: int) -> None:
            self.name = name
            self.factoryCode = code

    class _Desc:
        def __init__(self, dtype: str, sr_name: str, epsg: int) -> None:
            self.dataType = dtype
            self.spatialReference = _SR(sr_name, epsg)

    class _FakeArcpy:
        ExecuteError = RuntimeError

        @staticmethod
        def Describe(path: str):
            name = Path(path).name
            if name == "chengdu_1975.jpg":
                return _Desc("RasterDataset", "WGS_1984_UTM_Zone_48N", 32648)
            if name == "kunming_1917.tif":
                return _Desc("RasterDataset", "WGS_1984_Web_Mercator_Auxiliary_Sphere", 3857)
            return _Desc("RasterDataset", "Unknown", 0)

    found = find_georeferenced_rasters(scans, _FakeArcpy())
    assert [r.rel_path for r in found] == ["chengdu_1975.jpg", "flatbed_scans/kunming_1917.tif"]
    assert found[0].epsg == 32648
    assert found[1].epsg == 3857


def test_add_rasters_to_map_creates_reuses_and_deduplicates(tmp_path: Path) -> None:
    r1 = GeorefRaster(tmp_path / "a.tif", "a.tif", "EPSG:3857", 3857)
    r2 = GeorefRaster(tmp_path / "b.png", "b.png", "EPSG:4326", 4326)

    class _Layer:
        def __init__(self, ds: str) -> None:
            self.dataSource = ds

        def supports(self, prop: str) -> bool:
            return prop == "DATASOURCE"

    class _Map:
        def __init__(self, name: str) -> None:
            self.name = name
            self.layers: list[_Layer] = []
            self.opened = False

        def listLayers(self):
            return list(self.layers)

        def addDataFromPath(self, path: str) -> None:
            self.layers.append(_Layer(path))

        def openView(self) -> None:
            self.opened = True

    class _Aprx:
        def __init__(self) -> None:
            self.maps: list[_Map] = []
            self.isReadOnly = False
            self.saved = False

        def listMaps(self, wildcard: str = "*"):
            return [m for m in self.maps if m.name == wildcard]

        def createMap(self, name: str, map_type: str = "Map"):
            m = _Map(name)
            self.maps.append(m)
            return m

        def save(self) -> None:
            self.saved = True

    aprx = _Aprx()
    res1 = add_rasters_to_map(aprx, [r1, r2], map_name="agsl_scans_georeferenced")
    assert res1.created_map is True
    assert [r.rel_path for r in res1.added] == ["a.tif", "b.png"]
    assert res1.saved is True
    assert aprx.maps[0].opened is True

    # Running again reuses the map and skips already-added layers
    res2 = add_rasters_to_map(aprx, [r1, r2], map_name="agsl_scans_georeferenced")
    assert res2.created_map is False
    assert res2.added == []
    assert [r.rel_path for r in res2.skipped_existing] == ["a.tif", "b.png"]


def test_resolve_agsl_scans_dir(tmp_path: Path) -> None:
    uf = tmp_path / "urban_form"
    proj = uf / "shelley_scripts" / "china-cities-esri" / "project"
    scans = uf / "agsl_scans"
    proj.mkdir(parents=True)
    scans.mkdir(parents=True)
    aprx = proj / "hello_world.aprx"
    aprx.write_bytes(b"")

    assert resolve_agsl_scans_dir(aprx) == scans.resolve()
    assert resolve_agsl_scans_dir(aprx) == scans.resolve()


def test_sort_map_rasters_by_extent_puts_smallest_on_top_largest_on_bottom() -> None:
    class _Extent:
        def __init__(self, xmin: float, ymin: float, xmax: float, ymax: float) -> None:
            self.XMin = xmin
            self.YMin = ymin
            self.XMax = xmax
            self.YMax = ymax

        def projectAs(self, sr):
            return self

    class _Layer:
        def __init__(self, name: str, ds: str, *, basemap: bool = False) -> None:
            self.name = name
            self.longName = name
            self.dataSource = ds
            self.isBasemapLayer = basemap
            self.isWebLayer = basemap
            self.isGroupLayer = False
            self.isRasterLayer = not basemap

        def supports(self, prop: str) -> bool:
            return prop == "DATASOURCE"

    class _Map:
        def __init__(self, name: str, layers: list[_Layer]) -> None:
            self.name = name
            self._layers = layers

        def listLayers(self):
            return list(self._layers)

        def moveLayer(self, ref: _Layer, mov: _Layer, pos: str) -> None:
            self._layers.remove(mov)
            ref_idx = self._layers.index(ref)
            if pos == "BEFORE":
                self._layers.insert(ref_idx, mov)
            elif pos == "AFTER":
                self._layers.insert(ref_idx + 1, mov)
            else:
                raise AssertionError(f"Unexpected pos: {pos}")

    class _Aprx:
        def __init__(self, m: _Map) -> None:
            self.activeMap = m
            self.isReadOnly = False
            self.saved = False

        def listMaps(self, wildcard: str = "*"):
            return [self.activeMap]

        def save(self) -> None:
            self.saved = True

    class _FakeArcpy:
        ExecuteError = RuntimeError

        @staticmethod
        def SpatialReference(code: int):
            return code

        @staticmethod
        def Describe(path: str):
            extents = {
                "big.tif": _Extent(100.0, 20.0, 120.0, 40.0),  # 20x20 deg
                "med.tif": _Extent(104.0, 30.0, 106.0, 32.0),  # 2x2 deg
                "tiny.png": _Extent(104.0, 30.6, 104.1, 30.7),  # 0.1x0.1 deg
            }

            class _D:
                extent = extents[path]

            return _D()

    layers = [
        _Layer("big", "big.tif"),
        _Layer("tiny", "tiny.png"),
        _Layer("med", "med.tif"),
        _Layer("World Topographic Map", "https://cdn.arcgis.com/topo", basemap=True),
    ]
    m = _Map("agsl_scans_georeferenced", layers)
    aprx = _Aprx(m)

    res = sort_map_rasters_by_extent(aprx, arcpy=_FakeArcpy())
    assert res.saved is True
    assert [lyr.name for lyr in m.listLayers()] == [
        "tiny",
        "med",
        "big",
        "World Topographic Map",
    ]


def test_create_raster_bounding_boxes_creates_fc_and_symbolizes_green(tmp_path: Path) -> None:
    gdb_path = tmp_path / "hello_world.gdb"
    gdb_path.mkdir()

    class _SR:
        def __init__(self, code: int, name: str) -> None:
            self.factoryCode = code
            self.name = name

    class _Extent:
        def __init__(self, xmin: float, ymin: float, xmax: float, ymax: float) -> None:
            self.XMin = xmin
            self.YMin = ymin
            self.XMax = xmax
            self.YMax = ymax
            self.lowerLeft = (xmin, ymin)
            self.lowerRight = (xmax, ymin)
            self.upperRight = (xmax, ymax)
            self.upperLeft = (xmin, ymax)

    class _Polygon:
        def __init__(self, ring, sr=None) -> None:
            self.ring = ring
            self.sr = sr

        def projectAs(self, target_sr):
            return _Polygon(self.ring, target_sr)

    class _Symbol:
        def __init__(self) -> None:
            self.color = None
            self.outlineColor = None
            self.outlineWidth = None

    class _Renderer:
        def __init__(self) -> None:
            self.symbol = _Symbol()

    class _Symbology:
        def __init__(self) -> None:
            self.renderer = _Renderer()

        def updateRenderer(self, name: str) -> None:
            assert name == "SimpleRenderer"

    class _Layer:
        def __init__(self, name: str, ds: str, *, is_raster: bool = True) -> None:
            self.name = name
            self.longName = name
            self.dataSource = ds
            self.isBasemapLayer = False
            self.isWebLayer = False
            self.isGroupLayer = False
            self.isRasterLayer = is_raster
            self.symbology = _Symbology()

        def supports(self, prop: str) -> bool:
            return prop == "DATASOURCE"

    class _Map:
        def __init__(self, name: str, layers: list[_Layer]) -> None:
            self.name = name
            self._layers = layers

        def listLayers(self):
            return list(self._layers)

        def addDataFromPath(self, path: str) -> _Layer:
            lyr = _Layer(Path(path).name, path, is_raster=False)
            self._layers.append(lyr)
            return lyr

        def moveLayer(self, ref: _Layer, mov: _Layer, pos: str) -> None:
            self._layers.remove(mov)
            idx = self._layers.index(ref)
            self._layers.insert(idx if pos == "BEFORE" else idx + 1, mov)

    class _Aprx:
        def __init__(self, m: _Map) -> None:
            self.activeMap = m
            self.defaultGeodatabase = str(gdb_path)
            self.isReadOnly = False
            self.saved = False

        def listMaps(self, wildcard: str = "*"):
            return [self.activeMap]

        def save(self) -> None:
            self.saved = True

    inserted_rows: list[tuple] = []

    class _InsertCursor:
        def __init__(self, fc, fields) -> None:
            self.fc = fc
            self.fields = fields

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

        def insertRow(self, row) -> None:
            inserted_rows.append(tuple(row))

    class _Management:
        @staticmethod
        def Delete(path: str) -> None:
            return None

        @staticmethod
        def CreateFeatureclass(out_gdb, name, geom_type, spatial_reference=None):
            assert geom_type == "POLYGON"
            return str(Path(out_gdb) / name)

        @staticmethod
        def AddField(*args, **kwargs) -> None:
            return None

    class _FakeArcpy:
        ExecuteError = RuntimeError
        management = _Management()

        class da:
            InsertCursor = _InsertCursor

        @staticmethod
        def Exists(path: str) -> bool:
            return False

        @staticmethod
        def SpatialReference(code: int):
            return _SR(code, f"EPSG_{code}")

        @staticmethod
        def Array(items):
            return list(items)

        @staticmethod
        def Polygon(ring, sr=None):
            return _Polygon(ring, sr)

        @staticmethod
        def Describe(path: str):
            class _D:
                extent = _Extent(104.0, 30.6, 104.1, 30.7)
                spatialReference = _SR(32648, "WGS_1984_UTM_Zone_48N")

            return _D()

    r_layer = _Layer("chengdu_1975.jpg", "C:/scans/chengdu_1975.jpg", is_raster=True)
    m = _Map("agsl_scans_georeferenced", [r_layer])
    aprx = _Aprx(m)

    res = create_raster_bounding_boxes(aprx, arcpy=_FakeArcpy())
    assert res.feature_count == 1
    assert res.saved is True
    assert len(inserted_rows) == 1
    assert inserted_rows[0][1] == "chengdu_1975.jpg"
    assert inserted_rows[0][4] == 32648

    top_layer = m.listLayers()[0]
    assert top_layer.name == "agsl_scans_bboxes"
    assert top_layer.symbology.renderer.symbol.color == {"RGB": [0, 0, 0, 0]}
    assert top_layer.symbology.renderer.symbol.outlineColor == {"RGB": [0, 255, 0, 100]}
    assert top_layer.symbology.renderer.symbol.outlineWidth == 10.0


def test_create_raster_bounding_boxes_skips_unknown_and_out_of_bounds_rasters(
    tmp_path: Path,
) -> None:
    gdb_path = tmp_path / "hello_world.gdb"
    gdb_path.mkdir()

    class _SR:
        def __init__(self, code: int, name: str) -> None:
            self.factoryCode = code
            self.name = name

    class _Extent:
        def __init__(self, xmin: float, ymin: float, xmax: float, ymax: float) -> None:
            self.XMin = xmin
            self.YMin = ymin
            self.XMax = xmax
            self.YMax = ymax
            self.lowerLeft = (xmin, ymin)
            self.lowerRight = (xmax, ymin)
            self.upperRight = (xmax, ymax)
            self.upperLeft = (xmin, ymax)

    class _Polygon:
        def __init__(self, ring, sr=None) -> None:
            self.ring = ring
            self.sr = sr
            xs = [p[0] for p in ring]
            ys = [p[1] for p in ring]
            self.extent = _Extent(min(xs), min(ys), max(xs), max(ys))

        def projectAs(self, target_sr):
            return _Polygon(self.ring, target_sr)

    class _Symbology:
        class _R:
            class _S:
                color = None
                outlineColor = None
                outlineWidth = None

            symbol = _S()

        renderer = _R()

        def updateRenderer(self, _name: str) -> None:
            return None

    class _Layer:
        def __init__(self, name: str, ds: str) -> None:
            self.name = name
            self.longName = name
            self.dataSource = ds
            self.isBasemapLayer = False
            self.isWebLayer = False
            self.isGroupLayer = False
            self.isRasterLayer = True
            self.symbology = _Symbology()

        def supports(self, prop: str) -> bool:
            return prop == "DATASOURCE"

    class _Map:
        def __init__(self, name: str, layers: list[_Layer]) -> None:
            self.name = name
            self._layers = layers

        def listLayers(self):
            return list(self._layers)

        def addDataFromPath(self, path: str) -> _Layer:
            lyr = _Layer(Path(path).name, path)
            self._layers.append(lyr)
            return lyr

        def moveLayer(self, ref: _Layer, mov: _Layer, pos: str) -> None:
            self._layers.remove(mov)
            idx = self._layers.index(ref)
            self._layers.insert(idx if pos == "BEFORE" else idx + 1, mov)

    class _Aprx:
        def __init__(self, m: _Map) -> None:
            self.activeMap = m
            self.defaultGeodatabase = str(gdb_path)
            self.isReadOnly = False

        def listMaps(self, wildcard: str = "*"):
            return [self.activeMap]

        def save(self) -> None:
            return None

    inserted_rows: list[tuple] = []
    deleted_rows = False

    class _InsertCursor:
        def __init__(self, fc, fields) -> None:
            self.fc = fc

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

        def insertRow(self, row) -> None:
            inserted_rows.append(tuple(row))

    class _Management:
        @staticmethod
        def Delete(path: str) -> None:
            raise RuntimeError("Schema lock")

        @staticmethod
        def DeleteRows(path: str) -> None:
            nonlocal deleted_rows
            deleted_rows = True

        @staticmethod
        def CreateFeatureclass(*args, **kwargs):
            raise AssertionError("Should use DeleteRows when Delete hits a lock")

        @staticmethod
        def AddField(*args, **kwargs) -> None:
            return None

    class _FakeArcpy:
        ExecuteError = RuntimeError
        management = _Management()

        class da:
            InsertCursor = _InsertCursor

        @staticmethod
        def Exists(path: str) -> bool:
            return True

        @staticmethod
        def SpatialReference(code: int):
            return _SR(code, f"EPSG_{code}")

        @staticmethod
        def Point(x: float, y: float):
            return (x, y)

        @staticmethod
        def Array(items):
            return list(items)

        @staticmethod
        def Polygon(ring, sr=None):
            return _Polygon(ring, sr)

        @staticmethod
        def Describe(path: str):
            class _D:
                pass

            d = _D()
            if "unknown" in path:
                d.extent = _Extent(0.0, -5000.0, 5000.0, 0.0)
                d.spatialReference = _SR(0, "Unknown")
            elif "oob" in path:
                d.extent = _Extent(400000.0, 3500000.0, 410000.0, 3510000.0)
                d.spatialReference = _SR(4326, "GCS_WGS_1984")
            else:
                d.extent = _Extent(104.0, 30.6, 104.1, 30.7)
                d.spatialReference = _SR(4326, "GCS_WGS_1984")
            return d

    m = _Map(
        "cities",
        [
            _Layer("unknown_scan.png", "C:/scans/unknown.png"),
            _Layer("oob_scan.tif", "C:/scans/oob.tif"),
            _Layer("good_scan.tif", "C:/scans/good.tif"),
        ],
    )
    res = create_raster_bounding_boxes(_Aprx(m), arcpy=_FakeArcpy())
    assert deleted_rows is True
    assert res.feature_count == 1
    assert inserted_rows[0][1] == "good_scan.tif"
    assert any("unknown_scan.png" in w for w in res.warnings)
    assert any("oob_scan.tif" in w for w in res.warnings)


def test_extract_year_from_name_handles_edge_cases() -> None:
    assert extract_year_from_name("yangzhou_1989.jpg") == ("1989", 1989)
    assert extract_year_from_name("jinan__flattened_1989x1.5.png") == ("1989", 1989)
    assert extract_year_from_name("shijiazhuang_a_2005_2x.png") == ("2005", 2005)
    assert extract_year_from_name("zhengzhou_199x.png") == ("199x", 1990)
    assert extract_year_from_name("hotan_2.png") is None
    assert extract_year_from_name("zhili_prov_trans2x.png") is None
    assert extract_year_from_name("agsl_scans_bboxes") is None


def test_rename_and_sort_layers_by_year() -> None:
    class _Layer:
        def __init__(self, name: str, *, basemap: bool = False) -> None:
            self.name = name
            self.longName = name
            self.isBasemapLayer = basemap

    class _Map:
        def __init__(self, name: str, layers: list[_Layer]) -> None:
            self.name = name
            self._layers = layers

        def listLayers(self):
            return list(self._layers)

        def moveLayer(self, ref: _Layer, mov: _Layer, pos: str) -> None:
            self._layers.remove(mov)
            idx = self._layers.index(ref)
            self._layers.insert(idx if pos == "BEFORE" else idx + 1, mov)

    class _Aprx:
        def __init__(self, m: _Map) -> None:
            self.activeMap = m
            self.isReadOnly = False
            self.saved = False

        def listMaps(self, wildcard: str = "*"):
            return [self.activeMap]

        def save(self) -> None:
            self.saved = True

    layers = [
        _Layer("wuhan_1915.jpg"),
        _Layer("zhili_detail.png"),
        _Layer("xian_2000.png"),
        _Layer("zhengzhou_199x.png"),
        _Layer("jinan__flattened_1989x1.5.png"),
        _Layer("agsl_scans_bboxes"),
        _Layer("World Topographic Map", basemap=True),
    ]
    m = _Map("agsl_scans_georeferenced", layers)
    aprx = _Aprx(m)

    res = rename_and_sort_layers_by_year(aprx)
    assert res.saved is True
    assert [lyr.name for lyr in m.listLayers()] == [
        "zhili_detail.png",
        "agsl_scans_bboxes",
        "2000_xian_2000.png",
        "199x_zhengzhou_199x.png",
        "1989_jinan__flattened_1989x1.5.png",
        "1915_wuhan_1915.jpg",
        "World Topographic Map",
    ]

    # Running a second time is idempotent (no double year prefixes)
    res2 = rename_and_sort_layers_by_year(aprx)
    assert res2.renamed == []
    assert [lyr.name for lyr in m.listLayers()] == [
        "zhili_detail.png",
        "agsl_scans_bboxes",
        "2000_xian_2000.png",
        "199x_zhengzhou_199x.png",
        "1989_jinan__flattened_1989x1.5.png",
        "1915_wuhan_1915.jpg",
        "World Topographic Map",
    ]
