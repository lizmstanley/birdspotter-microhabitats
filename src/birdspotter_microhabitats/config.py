"""Circle configuration loader with boundary validation and --circle builder."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from birdspotter_microhabitats.models import AudubonCircleInfo, ScoutDataError


@dataclass(frozen=True)
class CirclePaths:
    areas_geojson: Path | None
    forecast_json: Path | None
    area_reference_md: Path | None
    nlcd_tiff: Path | None
    audubon_dir: Path | None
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
    state: str = ""
    count_date: str | None = None
    use_live_weather: bool = False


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
        areas_geojson=_resolve_optional_path(raw_paths.get("areas_geojson"), base_dir),
        forecast_json=_resolve_optional_path(raw_paths.get("forecast_json"), base_dir),
        area_reference_md=_resolve_optional_path(raw_paths.get("area_reference_md"), base_dir),
        nlcd_tiff=_resolve_optional_path(raw_paths.get("nlcd_tiff"), base_dir),
        audubon_dir=_resolve_optional_path(raw_paths.get("audubon_dir"), base_dir),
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
        state=str(raw.get("state", "")).strip(),
        count_date=(str(raw["count_date"]).strip() if raw.get("count_date") else None),
        use_live_weather=bool(raw.get("use_live_weather", False)),
    )


def build_config_for_circle(
    circle: AudubonCircleInfo,
    *,
    cache_dir: Path,
    output_dir: Path,
    areas_geojson: Path | None = None,
    audubon_dir: Path | None = None,
    nlcd_tiff: Path | None = None,
    forecast_json: Path | None = None,
    area_reference_md: Path | None = None,
    species_names_csv: Path | None = None,
    special_access_json: Path | None = None,
    include_boreal: bool | None = None,
    use_live_weather: bool = True,
) -> CircleConfig:
    """Create a CircleConfig directly from a looked-up Audubon CBC circle."""
    display_name = (
        f"{circle.name}, {circle.state}"
        if circle.state and circle.state.lower() not in circle.name.lower()
        else circle.name
    )
    boreal = include_boreal if include_boreal is not None else (circle.lat >= 46.5)
    has_audubon = audubon_dir is not None and audubon_dir.exists()
    return CircleConfig(
        circle_code=circle.code,
        circle_name=display_name,
        lat=circle.lat,
        lon=circle.lon,
        radius_km=300.0,
        close_radius_km=55.0,
        near_radius_km=100.0,
        include_boreal=boreal,
        require_circle_history=has_audubon,
        paths=CirclePaths(
            areas_geojson=areas_geojson,
            forecast_json=forecast_json,
            area_reference_md=area_reference_md,
            nlcd_tiff=nlcd_tiff,
            audubon_dir=audubon_dir,
            species_names_csv=species_names_csv,
            special_access_json=special_access_json,
            cache_dir=cache_dir,
            output_dir=output_dir,
        ),
        state=circle.state,
        count_date=circle.count_date,
        use_live_weather=use_live_weather,
    )
