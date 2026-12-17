"""Configuration loader for local ArcGIS Pro project paths."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any

DEFAULT_CONFIG_CANDIDATES = ("config.local.json", "config.json")


@dataclass(frozen=True)
class ProjectConfig:
    """Paths and settings for the target ArcGIS Pro project."""

    aprx_path: Path
    default_gdb: Path | None = None
    output_dir: Path | None = None
    extra: dict[str, Any] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], base_dir: Path | None = None) -> ProjectConfig:
        aprx_raw = data.get("aprx_path")
        if not aprx_raw:
            raise ValueError("Config must define a non-empty 'aprx_path'.")

        known = {"aprx_path", "default_gdb", "output_dir"}
        extra = {k: v for k, v in data.items() if k not in known}

        def _resolve(raw: str) -> Path:
            p = Path(raw)
            if p.is_absolute() or PureWindowsPath(raw).is_absolute() or base_dir is None:
                return p
            anchored = (base_dir / p).resolve()
            if anchored.exists() or not p.exists():
                return anchored
            return p.resolve()

        return cls(
            aprx_path=_resolve(aprx_raw),
            default_gdb=_resolve(data["default_gdb"]) if data.get("default_gdb") else None,
            output_dir=_resolve(data["output_dir"]) if data.get("output_dir") else None,
            extra=extra or None,
        )


def find_repo_root(start: Path | None = None) -> Path:
    """Walk upward from `start` (or this file) to locate the repo root."""
    cur = (start or Path(__file__)).resolve()
    if cur.is_file():
        cur = cur.parent
    for parent in (cur, *cur.parents):
        if (parent / "pyproject.toml").exists() or (parent / ".git").exists():
            return parent
    return Path.cwd()


def resolve_config_path(
    config_path: str | Path | None = None, repo_root: Path | None = None
) -> Path:
    """Resolve the config file path from explicit arg, env var, or repo defaults."""
    if config_path is not None:
        return Path(config_path)

    env_path = os.environ.get("CHINA_CITIES_CONFIG")
    if env_path:
        return Path(env_path)

    root = repo_root or find_repo_root()
    for name in DEFAULT_CONFIG_CANDIDATES:
        candidate = root / name
        if candidate.exists():
            return candidate

    raise FileNotFoundError(
        "No config file found. Copy config.example.json to config.local.json "
        f"(in {root}) or set CHINA_CITIES_CONFIG."
    )


def load_config(
    config_path: str | Path | None = None, repo_root: Path | None = None
) -> ProjectConfig:
    """Load and validate ProjectConfig from JSON."""
    path = resolve_config_path(config_path=config_path, repo_root=repo_root)
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise TypeError(f"Expected JSON object in {path}, got {type(data).__name__}.")
    return ProjectConfig.from_dict(data, base_dir=path.resolve().parent)
