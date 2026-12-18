from __future__ import annotations

from pathlib import Path

from china_cities_esri.map_tools import (
    GeorefRaster,
    add_rasters_to_map,
    find_georeferenced_rasters,
    resolve_agsl_scans_dir,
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
