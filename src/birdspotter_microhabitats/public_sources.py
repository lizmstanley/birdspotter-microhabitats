"""Public data source fetchers: Audubon circle lookup, MRLC NLCD WCS, and Open-Meteo weather."""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import time
import urllib.parse
from pathlib import Path

import numpy as np

from birdspotter_microhabitats.fetchers import (
    bbox_cache_tag,
    fetch_bytes_cached,
    fetch_json_cached,
)
from birdspotter_microhabitats.geo import PIXEL_SIZE_M, lonlat_to_albers, read_nlcd_grid
from birdspotter_microhabitats.models import AudubonCircleInfo, ScoutDataError, WeatherScenario

logger = logging.getLogger(__name__)

CIRCLES_LIST_URL = "https://nas-cbc-circles-worker.nas-cbc-circles-worker.workers.dev/circles"
CIRCLES_CACHE_TTL_S = 7 * 24 * 60 * 60
MRLC_WORKSPACE = "mrlc_Land-Cover-Native_conus_year_data"
MRLC_COVERAGE = "Land-Cover-Native_conus_year_data"
MRLC_WCS_URL = f"https://www.mrlc.gov/geoserver/{MRLC_WORKSPACE}/wcs"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"


def bbox_overlaps_minnesota(bbox: tuple[float, float, float, float]) -> bool:
    """Return True when a lon/lat bounding box overlaps Minnesota."""
    min_lon, min_lat, max_lon, max_lat = bbox
    return max_lon >= -97.3 and min_lon <= -89.4 and max_lat >= 43.4 and min_lat <= 49.5


def bbox_in_conus(bbox: tuple[float, float, float, float]) -> bool:
    """Return True when a lon/lat bounding box lies inside CONUS NLCD coverage."""
    min_lon, min_lat, max_lon, max_lat = bbox
    return min_lon >= -126.0 and max_lon <= -66.0 and min_lat >= 24.0 and max_lat <= 50.0


def _read_circles_list_bytes(cache_dir: Path) -> bytes:
    cache_path = cache_dir / "audubon_circles.json"
    stale_backup: bytes | None = None
    if cache_path.exists() and cache_path.stat().st_size > 0:
        age_s = time.time() - cache_path.stat().st_mtime
        if age_s < CIRCLES_CACHE_TTL_S:
            return cache_path.read_bytes()
        stale_backup = cache_path.read_bytes()
        cache_path.unlink(missing_ok=True)

    fresh = fetch_bytes_cached(cache_path, CIRCLES_LIST_URL)
    if fresh is not None:
        return fresh
    if stale_backup is not None:
        logger.warning("Using stale cached Audubon circle list after refresh failure")
        cache_path.write_bytes(stale_backup)
        return stale_backup
    raise ScoutDataError(f"Could not download Audubon circle list from {CIRCLES_LIST_URL}")


def lookup_audubon_circle(circle_code: str, cache_dir: Path) -> AudubonCircleInfo:
    """Look up an Audubon CBC circle by code using the cached public circles list."""
    wanted = circle_code.strip().upper()
    if not wanted:
        raise ScoutDataError("Circle code must be non-empty")

    raw_bytes = _read_circles_list_bytes(cache_dir)
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise ScoutDataError(f"Invalid JSON in Audubon circle list: {err}") from err
    if not isinstance(parsed, list):
        raise ScoutDataError("Expected JSON list from Audubon circle list endpoint")

    for item in parsed:
        if not isinstance(item, dict):
            continue
        code = str(item.get("abbreviation") or "").strip().upper()
        if code != wanted:
            continue
        pos = item.get("position")
        if not isinstance(pos, dict) or "latitude" not in pos or "longitude" not in pos:
            raise ScoutDataError(f"Audubon circle {wanted} is missing coordinates")
        raw_date = item.get("countDate")
        count_date = (
            str(raw_date).strip() if isinstance(raw_date, str) and raw_date.strip() else None
        )
        return AudubonCircleInfo(
            code=code,
            name=str(item.get("circleName") or code).strip(),
            state=str(item.get("stateProvinceId") or "").strip(),
            lat=round(float(pos["latitude"]), 5),
            lon=round(float(pos["longitude"]), 5),
            count_date=count_date,
        )

    raise ScoutDataError(f"Audubon CBC circle code not found: {wanted}")


def fetch_nlcd_geotiff(
    cache_dir: Path,
    circle_code: str,
    bbox: tuple[float, float, float, float],
    years: tuple[int, ...] = (2025, 2024),
) -> Path | None:
    """Fetch a clipped 30m Annual NLCD GeoTIFF (EPSG:5070) via MRLC WCS 1.0.0."""
    if not bbox_in_conus(bbox):
        logger.info("Circle %s is outside CONUS NLCD coverage; skipping NLCD fetch", circle_code)
        return None

    min_lon, min_lat, max_lon, max_lat = bbox
    corner_lons = np.array([min_lon, min_lon, max_lon, max_lon], dtype=np.float64)
    corner_lats = np.array([min_lat, max_lat, min_lat, max_lat], dtype=np.float64)
    xs, ys = lonlat_to_albers(corner_lons, corner_lats)
    pad = 150.0
    left = math.floor((float(np.min(xs)) - pad) / PIXEL_SIZE_M) * PIXEL_SIZE_M
    bottom = math.floor((float(np.min(ys)) - pad) / PIXEL_SIZE_M) * PIXEL_SIZE_M
    right = math.ceil((float(np.max(xs)) + pad) / PIXEL_SIZE_M) * PIXEL_SIZE_M
    top = math.ceil((float(np.max(ys)) + pad) / PIXEL_SIZE_M) * PIXEL_SIZE_M

    code_slug = circle_code.lower()
    btag = bbox_cache_tag(bbox)
    for year in years:
        cache_path = cache_dir / f"nlcd_{code_slug}_{btag}_{year}.tif"
        if cache_path.exists() and cache_path.stat().st_size > 1024:
            logger.info("Using cached NLCD %d raster -> %s", year, cache_path)
            return cache_path

        params = urllib.parse.urlencode(
            {
                "service": "WCS",
                "version": "1.0.0",
                "request": "GetCoverage",
                "coverage": f"{MRLC_WORKSPACE}:{MRLC_COVERAGE}",
                "format": "GeoTIFF",
                "crs": "EPSG:5070",
                "bbox": f"{left:.0f},{bottom:.0f},{right:.0f},{top:.0f}",
                "resx": f"{PIXEL_SIZE_M:.0f}",
                "resy": f"{PIXEL_SIZE_M:.0f}",
                "time": f"{year}-01-01T00:00:00.000Z",
            }
        )
        url = f"{MRLC_WCS_URL}?{params}"
        raw = fetch_bytes_cached(cache_path, url)
        if raw is None:
            continue
        if b"ExceptionReport" in raw[:1024] or raw[:4] not in (b"II*\x00", b"MM\x00*", b"II+\x00"):
            logger.warning("MRLC WCS did not return a valid GeoTIFF for year %d", year)
            cache_path.unlink(missing_ok=True)
            continue
        try:
            read_nlcd_grid(cache_path)
        except ScoutDataError as err:
            logger.warning("Downloaded NLCD %d failed grid validation: %s", year, err)
            cache_path.unlink(missing_ok=True)
            continue
        logger.info("Fetched MRLC Annual NLCD %d (%d KB) -> %s", year, len(raw) // 1024, cache_path)
        return cache_path

    logger.warning(
        "MRLC Annual NLCD unavailable for %s; continuing without NLCD layer", circle_code
    )
    return None


def _estimate_lakes_frozen_share(mean_temp_f: float) -> float:
    if mean_temp_f <= 16.0:
        return 0.9
    if mean_temp_f <= 24.0:
        return 0.5
    if mean_temp_f <= 30.0:
        return 0.2
    return 0.0


def _is_number(val: object) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def parse_open_meteo_forecast(
    payload: dict[str, object],
    circle_code: str,
    target_date: str | None = None,
) -> WeatherScenario | None:
    """Parse an Open-Meteo JSON response into a WeatherScenario for the chosen date."""
    daily = payload.get("daily")
    if not isinstance(daily, dict):
        return None

    times = daily.get("time")
    highs = daily.get("temperature_2m_max")
    lows = daily.get("temperature_2m_min")
    snows = daily.get("snowfall_sum")
    winds = daily.get("wind_speed_10m_max")
    if not (
        isinstance(times, list)
        and isinstance(highs, list)
        and isinstance(lows, list)
        and len(times) > 0
        and len(highs) == len(times)
        and len(lows) == len(times)
    ):
        return None

    chosen_idx = 0
    if target_date and target_date in times:
        chosen_idx = times.index(target_date)
    else:
        for idx, day_s in enumerate(times[:7]):
            try:
                if dt.date.fromisoformat(str(day_s)).weekday() == 5:
                    chosen_idx = idx
                    break
            except ValueError:
                continue

    raw_high = highs[chosen_idx]
    raw_low = lows[chosen_idx]
    if not (_is_number(raw_high) and _is_number(raw_low)):
        logger.warning(
            "Open-Meteo forecast missing temperatures for %s on index %d", circle_code, chosen_idx
        )
        return None

    chosen_date = str(times[chosen_idx])
    high_f = float(raw_high)
    low_f = float(raw_low)
    mean_f = round(0.5 * (high_f + low_f), 1)
    snow_in = (
        float(snows[chosen_idx])
        if isinstance(snows, list) and chosen_idx < len(snows) and _is_number(snows[chosen_idx])
        else 0.0
    )
    wind_mph = (
        float(winds[chosen_idx])
        if isinstance(winds, list) and chosen_idx < len(winds) and _is_number(winds[chosen_idx])
        else 0.0
    )

    hourly = payload.get("hourly")
    if isinstance(hourly, dict):
        h_times = hourly.get("time")
        h_depths = hourly.get("snow_depth")
        day_depths: list[float] = []
        if isinstance(h_times, list) and isinstance(h_depths, list):
            prefix = f"{chosen_date}T"
            for ts, val in zip(h_times, h_depths, strict=False):
                if str(ts).startswith(prefix) and _is_number(val):
                    day_depths.append(float(val))
        elif isinstance(h_depths, list):
            day_slice = h_depths[chosen_idx * 24 : (chosen_idx + 1) * 24]
            day_depths = [float(v) for v in day_slice if _is_number(v)]
        if day_depths:
            # Open-Meteo snow_depth is in meters; convert chosen-day max depth to inches.
            snow_in = max(snow_in, round(max(day_depths) * 39.3701, 1))

    lakes_frozen = _estimate_lakes_frozen_share(mean_f)
    label = (
        f"Live Forecast {chosen_date} ({low_f:.0f}-{high_f:.0f} F, "
        f"{snow_in:.1f} in snow, wind {wind_mph:.0f} mph, "
        f"~{int(100 * lakes_frozen)}% lakes frozen)"
    )
    logger.info("Loaded live Open-Meteo forecast for %s: %s", circle_code, label)
    return WeatherScenario(
        id="live_forecast",
        label=label,
        mean_temp_f=mean_f,
        snow_depth_in=round(snow_in, 1),
        lakes_frozen_share=lakes_frozen,
    )


def fetch_live_weather_forecast(
    cache_dir: Path,
    circle_code: str,
    lat: float,
    lon: float,
    target_date: str | None = None,
) -> WeatherScenario | None:
    """Fetch a live weather forecast for (lat, lon) from Open-Meteo (free, no key)."""
    today_str = dt.datetime.now(tz=dt.UTC).date().isoformat()
    cache_path = cache_dir / f"weather_{circle_code.lower()}_{today_str}.json"
    params = urllib.parse.urlencode(
        {
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "daily": "temperature_2m_max,temperature_2m_min,snowfall_sum,wind_speed_10m_max",
            "hourly": "snow_depth",
            "temperature_unit": "fahrenheit",
            "wind_speed_unit": "mph",
            "precipitation_unit": "inch",
            "forecast_days": "14",
            "timezone": "auto",
        }
    )
    payload = fetch_json_cached(cache_path, f"{OPEN_METEO_URL}?{params}")
    if payload is None:
        return None
    return parse_open_meteo_forecast(payload, circle_code, target_date=target_date)
