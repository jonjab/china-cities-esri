from __future__ import annotations

import json
from pathlib import Path

import pytest

from china_cities_esri.config import ProjectConfig, load_config, resolve_config_path
from china_cities_esri.pro_env import require_arcpy


def test_project_config_from_dict() -> None:
    cfg = ProjectConfig.from_dict(
        {
            "aprx_path": "C:/GIS/china-cities/china-cities.aprx",
            "default_gdb": "C:/GIS/china-cities/china-cities.gdb",
            "output_dir": "C:/GIS/china-cities/outputs",
            "city_layer": "cities",
        }
    )
    assert cfg.aprx_path == Path("C:/GIS/china-cities/china-cities.aprx")
    assert cfg.default_gdb == Path("C:/GIS/china-cities/china-cities.gdb")
    assert cfg.output_dir == Path("C:/GIS/china-cities/outputs")
    assert cfg.extra == {"city_layer": "cities"}


def test_project_config_requires_aprx_path() -> None:
    with pytest.raises(ValueError, match="aprx_path"):
        ProjectConfig.from_dict({})


def test_load_config_prefers_local_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CHINA_CITIES_CONFIG", raising=False)
    (tmp_path / "config.json").write_text(
        json.dumps({"aprx_path": "C:/fallback.aprx"}), encoding="utf-8"
    )
    (tmp_path / "config.local.json").write_text(
        json.dumps({"aprx_path": "C:/local.aprx"}), encoding="utf-8"
    )

    cfg = load_config(repo_root=tmp_path)
    assert cfg.aprx_path == Path("C:/local.aprx")


def test_resolve_config_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom = tmp_path / "custom.json"
    custom.write_text(json.dumps({"aprx_path": "C:/env.aprx"}), encoding="utf-8")
    monkeypatch.setenv("CHINA_CITIES_CONFIG", str(custom))

    assert resolve_config_path(repo_root=tmp_path) == custom
    assert load_config(repo_root=tmp_path).aprx_path == Path("C:/env.aprx")


def test_require_arcpy_raises_helpful_error_on_linux() -> None:
    try:
        import arcpy  # noqa: F401
    except ImportError:
        with pytest.raises(RuntimeError, match="ArcGIS Pro's Python"):
            require_arcpy()


def test_load_config_anchors_relative_paths_to_config_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CHINA_CITIES_CONFIG", raising=False)
    proj_dir = tmp_path / "project"
    proj_dir.mkdir()
    aprx = proj_dir / "hello_world.aprx"
    aprx.write_bytes(b"fake")
    (tmp_path / "config.local.json").write_text(
        json.dumps({"aprx_path": "project/hello_world.aprx"}), encoding="utf-8"
    )

    monkeypatch.chdir(proj_dir)
    cfg = load_config(repo_root=tmp_path)
    assert cfg.aprx_path == aprx.resolve()
