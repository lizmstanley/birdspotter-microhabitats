"""Geospatial helpers: EPSG:5070 Albers, polygons, NLCD patches, and 3DEP terrain aspect."""

from __future__ import annotations

import json
import logging
import math
from collections import deque
from pathlib import Path

import numpy as np
import numpy.typing as npt
import tifffile

from birdspotter_microhabitats.models import (
    AreaPolygon,
    MicrohabitatKind,
    PublicPolygon,
    ScoutDataError,
)

logger = logging.getLogger(__name__)

PIXEL_SIZE_M = 30.0
ALBERS_A = 6378137.0
ALBERS_F = 1.0 / 298.257222101
ALBERS_E2 = 2.0 * ALBERS_F - ALBERS_F * ALBERS_F
ALBERS_E = math.sqrt(ALBERS_E2)
ALBERS_PHI1 = math.radians(29.5)
ALBERS_PHI2 = math.radians(45.5)
ALBERS_PHI0 = math.radians(23.0)
ALBERS_LAM0 = math.radians(-96.0)


def _albers_q(phi: float) -> float:
    s = math.sin(phi)
    es = ALBERS_E * s
    return (1.0 - ALBERS_E2) * (
        s / (1.0 - es * es) - (1.0 / (2.0 * ALBERS_E)) * math.log((1.0 - es) / (1.0 + es))
    )


def _albers_m(phi: float) -> float:
    s = math.sin(phi)
    return math.cos(phi) / math.sqrt(1.0 - ALBERS_E2 * s * s)


_Q1 = _albers_q(ALBERS_PHI1)
_Q2 = _albers_q(ALBERS_PHI2)
_Q0 = _albers_q(ALBERS_PHI0)
_M1 = _albers_m(ALBERS_PHI1)
_M2 = _albers_m(ALBERS_PHI2)
_N = (_M1**2 - _M2**2) / (_Q2 - _Q1)
_C = _M1**2 + _N * _Q1
_RHO0 = ALBERS_A * math.sqrt(_C - _N * _Q0) / _N


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(math.sqrt(a))


def albers_to_lonlat(
    x: npt.NDArray[np.float64], y: npt.NDArray[np.float64]
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Exact inverse EPSG:5070 (NAD83 CONUS Albers) to lon/lat degrees."""
    dy = _RHO0 - y
    rho = np.hypot(x, dy)
    theta = np.arctan2(x, dy)
    q = (_C - (rho * _N / ALBERS_A) ** 2) / _N
    phi = np.arcsin(np.clip(q / 2.0, -1.0, 1.0))
    for _ in range(5):
        s = np.sin(phi)
        es = ALBERS_E * s
        one_m_es2 = 1.0 - es * es
        f_val = (1.0 - ALBERS_E2) * (
            s / one_m_es2 - (1.0 / (2.0 * ALBERS_E)) * np.log((1.0 - es) / (1.0 + es))
        )
        phi = phi + (one_m_es2**2 / (2.0 * np.cos(phi))) * ((q - f_val) / (1.0 - ALBERS_E2))
    lon = np.degrees(ALBERS_LAM0 + theta / _N)
    lat = np.degrees(phi)
    return lon, lat


def lonlat_to_albers(
    lon: npt.NDArray[np.float64], lat: npt.NDArray[np.float64]
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Forward WGS84/NAD83 lon/lat degrees to EPSG:5070 meters."""
    phi = np.radians(lat)
    lam = np.radians(lon)
    s = np.sin(phi)
    es = ALBERS_E * s
    q = (1.0 - ALBERS_E2) * (
        s / (1.0 - es * es) - (1.0 / (2.0 * ALBERS_E)) * np.log((1.0 - es) / (1.0 + es))
    )
    rho = ALBERS_A * np.sqrt(_C - _N * q) / _N
    theta = _N * (lam - ALBERS_LAM0)
    x = rho * np.sin(theta)
    y = _RHO0 - rho * np.cos(theta)
    return x, y


def point_in_ring(lon: float, lat: float, ring: tuple[tuple[float, float], ...]) -> bool:
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        crosses = (yi > lat) != (yj > lat)
        if crosses and lon < (xj - xi) * (lat - yi) / (yj - yi + 1e-15) + xi:
            inside = not inside
        j = i
    return inside


def points_in_ring_vec(
    lons: npt.NDArray[np.float64],
    lats: npt.NDArray[np.float64],
    ring: tuple[tuple[float, float], ...],
) -> npt.NDArray[np.bool_]:
    inside = np.zeros(len(lons), dtype=bool)
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        crosses = (yi > lats) != (yj > lats)
        if np.any(crosses):
            x_int = (xj - xi) * (lats[crosses] - yi) / (yj - yi + 1e-15) + xi
            inside[crosses] ^= lons[crosses] < x_int
        j = i
    return inside


def natural_area_key(code: str) -> tuple[int, int, str]:
    if code.isdigit():
        return (0, int(code), code)
    return (1, 0, code)


def _natural_area_key(area: AreaPolygon) -> tuple[int, int, str]:
    return natural_area_key(area.area)


def build_default_circle_areas(
    lat: float, lon: float, radius_miles: float = 7.5
) -> tuple[AreaPolygon, ...]:
    """Build 4 quadrant wedge polygons covering a standard 15-mile diameter CBC circle."""
    radius_m = radius_miles * 1609.344
    lat_deg_per_m = 1.0 / 111320.0
    lon_deg_per_m = 1.0 / (111320.0 * max(math.cos(math.radians(lat)), 0.1))
    d_lat = radius_m * lat_deg_per_m
    d_lon = radius_m * lon_deg_per_m

    quadrants: tuple[tuple[str, str, int, int], ...] = (
        ("1", "NE Quadrant", 0, 90),
        ("2", "NW Quadrant", 90, 180),
        ("3", "SW Quadrant", 180, 270),
        ("4", "SE Quadrant", 270, 360),
    )
    areas: list[AreaPolygon] = []
    for code, name, start_deg, end_deg in quadrants:
        pts: list[tuple[float, float]] = [(round(lon, 6), round(lat, 6))]
        for step in range(25):
            ang = math.radians(start_deg + (end_deg - start_deg) * (step / 24.0))
            p_lon = round(lon + d_lon * math.cos(ang), 6)
            p_lat = round(lat + d_lat * math.sin(ang), 6)
            pts.append((p_lon, p_lat))
        pts.append((round(lon, 6), round(lat, 6)))
        ring = tuple(pts)
        lons = [pt[0] for pt in ring]
        lats = [pt[1] for pt in ring]
        areas.append(
            AreaPolygon(
                area=code,
                name=name,
                ring=ring,
                min_lon=min(lons),
                max_lon=max(lons),
                min_lat=min(lats),
                max_lat=max(lats),
            )
        )
    return tuple(areas)


def areas_to_geojson(
    areas: tuple[AreaPolygon, ...], exclusion: AreaPolygon | None = None
) -> dict[str, object]:
    """Serialize AreaPolygon tuples into a GeoJSON FeatureCollection for map previews."""
    palette = ("#2563eb", "#0d9488", "#ea580c", "#7c3aed", "#15803d", "#ca8a04")
    features: list[dict[str, object]] = []
    for idx, area in enumerate(areas):
        features.append(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[lon, lat] for lon, lat in area.ring]],
                },
                "properties": {
                    "kind": "area",
                    "area": area.area,
                    "name": area.name,
                    "color": palette[idx % len(palette)],
                },
            }
        )
    if exclusion is not None:
        features.append(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[lon, lat] for lon, lat in exclusion.ring]],
                },
                "properties": {
                    "kind": "not-counted",
                    "area": exclusion.area,
                    "name": exclusion.name,
                    "color": "#64748b",
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}


def load_areas(path: Path) -> tuple[tuple[AreaPolygon, ...], AreaPolygon | None]:
    with path.open(encoding="utf-8") as f:
        raw = json.load(f)
    areas: list[AreaPolygon] = []
    exclusion: AreaPolygon | None = None
    for idx, feat in enumerate(raw["features"]):
        geom = feat.get("geometry")
        if not isinstance(geom, dict):
            continue
        gtype = geom.get("type")
        outer_rings: list[list[list[float]]] = []
        if gtype == "Polygon" and geom.get("coordinates"):
            outer_rings = [geom["coordinates"][0]]
        elif gtype == "MultiPolygon" and geom.get("coordinates"):
            outer_rings = [poly[0] for poly in geom["coordinates"] if poly and poly[0]]
        else:
            continue
        props = feat.get("properties") or {}
        kind = props.get("kind")
        raw_area = props.get("area") or props.get("code")
        area_code = str(raw_area).strip() if raw_area is not None else str(idx + 1)
        name = str(props.get("name") or f"Area {area_code}")
        for coords in outer_rings:
            ring = tuple((float(pt[0]), float(pt[1])) for pt in coords)
            lons = [pt[0] for pt in ring]
            lats = [pt[1] for pt in ring]
            poly = AreaPolygon(
                area=area_code,
                name=name,
                ring=ring,
                min_lon=min(lons),
                max_lon=max(lons),
                min_lat=min(lats),
                max_lat=max(lats),
            )
            if kind == "not-counted":
                exclusion = poly
            elif kind in (None, "area"):
                areas.append(poly)
    areas.sort(key=_natural_area_key)
    return tuple(areas), exclusion


def find_area(
    lon: float,
    lat: float,
    areas: tuple[AreaPolygon, ...],
    exclusion: AreaPolygon | None,
) -> str | None:
    if (
        exclusion is not None
        and exclusion.min_lon <= lon <= exclusion.max_lon
        and exclusion.min_lat <= lat <= exclusion.max_lat
        and point_in_ring(lon, lat, exclusion.ring)
    ):
        return None
    for area in areas:
        if not (area.min_lon <= lon <= area.max_lon and area.min_lat <= lat <= area.max_lat):
            continue
        if point_in_ring(lon, lat, area.ring):
            return area.area
    return None


def find_containing_public_poly(
    lon: float, lat: float, polys: tuple[PublicPolygon, ...]
) -> PublicPolygon | None:
    for poly in polys:
        if not (poly.min_lon <= lon <= poly.max_lon and poly.min_lat <= lat <= poly.max_lat):
            continue
        if point_in_ring(lon, lat, poly.ring):
            return poly
    return None


def compute_slope_aspect(
    dem_m: npt.NDArray[np.float64], cell_dx_m: float, cell_dy_m: float
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Compute slope (deg) and compass aspect (0=N, 90=E, 180=S, 270=W) from elevation grid."""
    dz_dy_south, dz_dx_east = np.gradient(dem_m, cell_dy_m, cell_dx_m)
    slope_rad = np.arctan(np.hypot(dz_dx_east, dz_dy_south))
    slope_deg = np.degrees(slope_rad)
    down_east = -dz_dx_east
    down_north = dz_dy_south
    aspect_deg = (np.degrees(np.arctan2(down_east, down_north)) + 360.0) % 360.0
    return slope_deg, aspect_deg


def read_nlcd_grid(
    tiff_path: Path,
) -> tuple[npt.NDArray[np.uint8], float, float]:
    with tifffile.TiffFile(tiff_path) as tif:
        geo = tif.geotiff_metadata
        if not geo:
            raise ScoutDataError(f"NLCD GeoTIFF missing GeoTIFF metadata: {tiff_path}")
        if "ModelTransformation" in geo:
            transform = geo["ModelTransformation"]
            left = float(transform[0][3])
            top = float(transform[1][3])
        elif "ModelTiepoint" in geo and "ModelPixelScale" in geo:
            tie = geo["ModelTiepoint"]
            scale = geo["ModelPixelScale"]
            left = float(tie[3]) - float(tie[0]) * float(scale[0])
            top = float(tie[4]) + float(tie[1]) * float(scale[1])
        else:
            raise ScoutDataError(
                f"NLCD GeoTIFF missing ModelTransformation and ModelTiepoint: {tiff_path}"
            )
        values = tif.asarray()
    if values.ndim != 2:
        raise ScoutDataError(f"Expected 2D NLCD raster, got shape {values.shape}: {tiff_path}")
    return np.asarray(values, dtype=np.uint8), left, top


def extract_connected_patches(
    mask: npt.NDArray[np.bool_],
    area_grid: npt.NDArray[np.int16],
    lons: npt.NDArray[np.float64],
    lats: npt.NDArray[np.float64],
    min_pixels: int,
    pixel_acres: float,
    slope_grid: npt.NDArray[np.float64] | None = None,
    aspect_grid: npt.NDArray[np.float64] | None = None,
    area_codes: tuple[str, ...] | None = None,
) -> list[tuple[str, float, float, float, float | None, float | None]]:
    """Return (area, lat, lon, acres, mean_slope, circular_mean_aspect) for 8-connected patches."""
    rows, cols = mask.shape
    visited = np.zeros_like(mask, dtype=bool)
    rr_all, cc_all = np.nonzero(mask)
    patches: list[tuple[str, float, float, float, float | None, float | None]] = []

    for r0, c0 in zip(rr_all.tolist(), cc_all.tolist(), strict=True):
        if visited[r0, c0]:
            continue
        aid = int(area_grid[r0, c0])
        if aid <= 0:
            continue
        comp_r: list[int] = []
        comp_c: list[int] = []
        queue: deque[tuple[int, int]] = deque([(r0, c0)])
        visited[r0, c0] = True
        while queue:
            cur_r, cur_c = queue.popleft()
            comp_r.append(cur_r)
            comp_c.append(cur_c)
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    if dr == 0 and dc == 0:
                        continue
                    nr, nc = cur_r + dr, cur_c + dc
                    if (
                        0 <= nr < rows
                        and 0 <= nc < cols
                        and not visited[nr, nc]
                        and mask[nr, nc]
                        and area_grid[nr, nc] == aid
                    ):
                        visited[nr, nc] = True
                        queue.append((nr, nc))
        if len(comp_r) < min_pixels:
            continue
        acres = round(len(comp_r) * pixel_acres, 1)
        c_lat = round(float(np.mean(lats[comp_r, comp_c])), 5)
        c_lon = round(float(np.mean(lons[comp_r, comp_c])), 5)
        mean_slope: float | None = None
        mean_aspect: float | None = None
        if slope_grid is not None:
            mean_slope = round(float(np.mean(slope_grid[comp_r, comp_c])), 1)
        if aspect_grid is not None:
            ang = np.radians(aspect_grid[comp_r, comp_c])
            circ = math.degrees(
                math.atan2(float(np.mean(np.sin(ang))), float(np.mean(np.cos(ang))))
            )
            mean_aspect = round((circ + 360.0) % 360.0, 1)
        code = (
            area_codes[aid - 1] if area_codes is not None and aid <= len(area_codes) else str(aid)
        )
        patches.append((code, c_lat, c_lon, acres, mean_slope, mean_aspect))
    return patches


def label_area_grid(
    lons: npt.NDArray[np.float64],
    lats: npt.NDArray[np.float64],
    areas: tuple[AreaPolygon, ...],
    exclusion: AreaPolygon | None,
) -> npt.NDArray[np.int16]:
    area_grid = np.zeros(lons.shape, dtype=np.int16)
    for idx, area in enumerate(areas):
        cand = (
            (lons >= area.min_lon)
            & (lons <= area.max_lon)
            & (lats >= area.min_lat)
            & (lats <= area.max_lat)
        )
        rr, cc = np.nonzero(cand)
        if len(rr) == 0:
            continue
        mask_in = points_in_ring_vec(lons[rr, cc], lats[rr, cc], area.ring)
        area_grid[rr[mask_in], cc[mask_in]] = idx + 1

    if exclusion is not None:
        cand_ex = (
            (area_grid > 0)
            & (lons >= exclusion.min_lon)
            & (lons <= exclusion.max_lon)
            & (lats >= exclusion.min_lat)
            & (lats <= exclusion.max_lat)
        )
        rr, cc = np.nonzero(cand_ex)
        if len(rr) > 0:
            in_ex = points_in_ring_vec(lons[rr, cc], lats[rr, cc], exclusion.ring)
            area_grid[rr[in_ex], cc[in_ex]] = 0
    return area_grid


def extract_terrain_south_bluffs(
    dem_path: Path,
    bbox: tuple[float, float, float, float],
    nlcd_path: Path,
    areas: tuple[AreaPolygon, ...],
    exclusion: AreaPolygon | None,
) -> list[tuple[str, float, float, float, float | None, float | None, MicrohabitatKind]]:
    """Identify south-facing wooded bluffs (slope >= 7 deg, aspect 125-235 deg, NLCD forest)."""
    with tifffile.TiffFile(dem_path) as tif:
        dem = np.asarray(tif.asarray(), dtype=np.float64)
    if dem.ndim != 2:
        raise ScoutDataError(f"Expected 2D DEM raster, got shape {dem.shape}")

    rows, cols = dem.shape
    min_lon, min_lat, max_lon, max_lat = bbox
    lon_1d = np.linspace(min_lon, max_lon, cols, dtype=np.float64)
    lat_1d = np.linspace(max_lat, min_lat, rows, dtype=np.float64)
    lons, lats = np.meshgrid(lon_1d, lat_1d)

    mid_lat = 0.5 * (min_lat + max_lat)
    cell_dx_m = haversine_m(mid_lat, min_lon, mid_lat, max_lon) / max(cols - 1, 1)
    cell_dy_m = haversine_m(min_lat, min_lon, max_lat, min_lon) / max(rows - 1, 1)
    slope_deg, aspect_deg = compute_slope_aspect(dem, cell_dx_m, cell_dy_m)

    nlcd_vals, nlcd_left, nlcd_top = read_nlcd_grid(nlcd_path)
    n_rows, n_cols = nlcd_vals.shape
    ax, ay = lonlat_to_albers(lons, lats)
    nc = np.floor((ax - nlcd_left) / PIXEL_SIZE_M).astype(np.int32)
    nr = np.floor((nlcd_top - ay) / PIXEL_SIZE_M).astype(np.int32)
    valid_nlcd = (nr >= 0) & (nr < n_rows) & (nc >= 0) & (nc < n_cols)
    sampled = np.zeros_like(nr, dtype=np.uint8)
    sampled[valid_nlcd] = nlcd_vals[nr[valid_nlcd], nc[valid_nlcd]]
    forest_mask = np.isin(sampled, (41, 42, 43, 90))

    area_grid = label_area_grid(lons, lats, areas, exclusion)
    bluff_mask = (
        (area_grid > 0)
        & forest_mask
        & np.isfinite(dem)
        & (slope_deg >= 7.0)
        & (aspect_deg >= 125.0)
        & (aspect_deg <= 235.0)
    )
    pixel_acres = (cell_dx_m * cell_dy_m) / 4046.8564224
    raw_patches = extract_connected_patches(
        bluff_mask,
        area_grid,
        lons,
        lats,
        min_pixels=10,
        pixel_acres=pixel_acres,
        slope_grid=slope_deg,
        aspect_grid=aspect_deg,
        area_codes=tuple(a.area for a in areas),
    )
    logger.info("Extracted %d south-facing wooded bluff patches from 3DEP DEM", len(raw_patches))
    return [(*p, "south_facing_wooded_bluff") for p in raw_patches]
