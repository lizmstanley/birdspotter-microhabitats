"""Circle configuration loader with boundary validation."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from birdspotter_microhabitats.models import ScoutDataError


@dataclass(frozen=True)
class CirclePaths:
    areas_geojson: Path
    forecast_json: Path | None
    area_reference_md: Path | None
    nlcd_tiff: Path | None
    audubon_dir: Path
    species_names_csv: Path | None
    special_access_json: Path | None
    cache_dir: Path
    output_dir: Path


@dataclass(frozen=True)
class CircleConfig:
    circle_code: str
    circle_name: str
    lat: float
    lon: float
    radius_km: float
    close_radius_km: float
    near_radius_km: float
    include_boreal: bool
    require_circle_history: bool
    paths: CirclePaths


def _resolve_path(raw: object, base_dir: Path) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ScoutDataError(f"Expected non-empty path string in config, got {raw!r}")
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (base_dir / p).resolve()


def _resolve_optional_path(raw: object, base_dir: Path) -> Path | None:
    if raw is None or raw == "":
        return None
    return _resolve_path(raw, base_dir)


def load_circle_config(config_path: Path) -> CircleConfig:
    """Load and validate a circle TOML configuration file."""
    if not config_path.exists():
        raise ScoutDataError(f"Circle config not found: {config_path}")
    with config_path.open("rb") as f:
        raw = tomllib.load(f)

    # Resolve relative paths against repository root (parent of config/) when inside config/.
    base_dir = (
        config_path.resolve().parent.parent
        if config_path.resolve().parent.name == "config"
        else config_path.resolve().parent
    )
    raw_paths = raw.get("paths")
    if not isinstance(raw_paths, dict):
        raise ScoutDataError(f"Config {config_path} missing [paths] table")

    paths = CirclePaths(
        areas_geojson=_resolve_path(raw_paths.get("areas_geojson"), base_dir),
        forecast_json=_resolve_optional_path(raw_paths.get("forecast_json"), base_dir),
        area_reference_md=_resolve_optional_path(raw_paths.get("area_reference_md"), base_dir),
        nlcd_tiff=_resolve_optional_path(raw_paths.get("nlcd_tiff"), base_dir),
        audubon_dir=_resolve_path(raw_paths.get("audubon_dir"), base_dir),
        species_names_csv=_resolve_optional_path(raw_paths.get("species_names_csv"), base_dir),
        special_access_json=_resolve_optional_path(raw_paths.get("special_access_json"), base_dir),
        cache_dir=_resolve_path(raw_paths.get("cache_dir", "cache"), base_dir),
        output_dir=_resolve_path(raw_paths.get("output_dir", "output"), base_dir),
    )

    return CircleConfig(
        circle_code=str(raw["circle_code"]).strip().upper(),
        circle_name=str(raw["circle_name"]).strip(),
        lat=float(raw["lat"]),
        lon=float(raw["lon"]),
        radius_km=float(raw.get("radius_km", 300.0)),
        close_radius_km=float(raw.get("close_radius_km", 55.0)),
        near_radius_km=float(raw.get("near_radius_km", 100.0)),
        include_boreal=bool(raw.get("include_boreal", False)),
        require_circle_history=bool(raw.get("require_circle_history", True)),
        paths=paths,
    )
