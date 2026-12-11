"""Polite, cached public GIS fetchers (USGS 3DEP DEM, OSM access & habitats, MN DNR Springs)."""

from __future__ import annotations

import hashlib
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import numpy.typing as npt

from birdspotter_microhabitats.geo import find_area, find_containing_public_poly, haversine_m
from birdspotter_microhabitats.models import (
    AccessTier,
    AreaPolygon,
    MicrohabitatKind,
    MicrohabitatSpot,
    PublicPolygon,
    ScoutDataError,
    SpecialAccessZone,
)

logger = logging.getLogger(__name__)

HTTP_TIMEOUT_S = 35.0
MAX_HTTP_ATTEMPTS = 3
USER_AGENT = "BirdspotterMicrohabitats/0.1 (local community science research)"


def _validate_https(url: str) -> None:
    if not url.startswith("https://"):
        raise ScoutDataError(f"Only HTTPS URLs are permitted: {url}")


def fetch_bytes_cached(cache_path: Path, url: str, data: bytes | None = None) -> bytes | None:
    if cache_path.exists() and cache_path.stat().st_size > 0:
        return cache_path.read_bytes()
    _validate_https(url)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, MAX_HTTP_ATTEMPTS + 1):
        # URL scheme is validated as https:// above.
        req = urllib.request.Request(  # noqa: S310
            url, data=data, headers={"User-Agent": USER_AGENT}
        )
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:  # noqa: S310
                raw = bytes(resp.read())
            if raw:
                tmp = cache_path.with_suffix(cache_path.suffix + ".part")
                tmp.write_bytes(raw)
                tmp.replace(cache_path)
                return raw
        except (urllib.error.URLError, TimeoutError) as err:
            logger.warning("Attempt %d/%d failed for %s: %s", attempt, MAX_HTTP_ATTEMPTS, url, err)
            if attempt < MAX_HTTP_ATTEMPTS:
                time.sleep(2.0 * attempt)
    return None


def fetch_json_cached(
    cache_path: Path, url: str, data: bytes | None = None
) -> dict[str, object] | None:
    raw = fetch_bytes_cached(cache_path, url, data=data)
    if raw is None:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        logger.warning("Invalid JSON from %s: %s", url, err)
        if cache_path.exists():
            cache_path.unlink()
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


_MNBL_LEGACY_BBOX = (-93.373, 44.703, -93.067, 44.922)


def bbox_cache_tag(bbox: tuple[float, float, float, float]) -> str:
    min_lon, min_lat, max_lon, max_lat = bbox
    key = f"{min_lon:.4f},{min_lat:.4f},{max_lon:.4f},{max_lat:.4f}"
    return hashlib.sha256(key.encode("ascii")).hexdigest()[:10]


def _matches_mnbl_legacy_bbox(bbox: tuple[float, float, float, float]) -> bool:
    return all(abs(a - b) <= 0.025 for a, b in zip(bbox, _MNBL_LEGACY_BBOX, strict=True))


def _cache_file(
    cache_dir: Path,
    circle_code: str,
    bbox: tuple[float, float, float, float],
    legacy_name: str,
    templated_name: str,
) -> Path:
    if (
        circle_code.upper() == "MNBL"
        and _matches_mnbl_legacy_bbox(bbox)
        and (cache_dir / legacy_name).exists()
    ):
        return cache_dir / legacy_name
    return cache_dir / templated_name.format(code=circle_code.lower(), bbox=bbox_cache_tag(bbox))


def fetch_usgs_3dep_dem(
    cache_dir: Path,
    bbox: tuple[float, float, float, float],
    width: int = 900,
    height: int = 900,
    circle_code: str = "MNBL",
) -> Path | None:
    """Fetch a 32-bit float GeoTIFF elevation grid from USGS 3DEP ImageServer."""
    min_lon, min_lat, max_lon, max_lat = bbox
    params = urllib.parse.urlencode(
        {
            "bbox": f"{min_lon},{min_lat},{max_lon},{max_lat}",
            "bboxSR": "4326",
            "size": f"{width},{height}",
            "imageSR": "4326",
            "format": "tiff",
            "pixelType": "F32",
            "interpolation": "RSP_BilinearInterpolation",
            "f": "image",
        }
    )
    url = (
        "https://elevation.nationalmap.gov/arcgis/rest/services/"
        f"3DEPElevation/ImageServer/exportImage?{params}"
    )
    cache_path = _cache_file(
        cache_dir,
        circle_code,
        bbox,
        f"usgs_3dep_{width}x{height}.tif",
        f"usgs_3dep_{{code}}_{{bbox}}_{width}x{height}.tif",
    )
    raw = fetch_bytes_cached(cache_path, url)
    if raw is None:
        logger.warning("USGS 3DEP DEM unavailable; skipping terrain aspect layer.")
        return None
    logger.info("USGS 3DEP DEM ready (%d KB) -> %s", len(raw) // 1024, cache_path)
    return cache_path


def _stitch_relation_outer_rings(
    members: list[object],
) -> list[tuple[tuple[float, float], ...]]:
    """Stitch OSM multipolygon outer way segments into closed rings."""
    segments: list[list[tuple[float, float]]] = []
    for member in members:
        if not isinstance(member, dict):
            continue
        if member.get("type") != "way" or member.get("role") not in {"outer", ""}:
            continue
        geom = member.get("geometry")
        if not isinstance(geom, list) or len(geom) < 2:
            continue
        pts = [
            (float(pt["lon"]), float(pt["lat"]))
            for pt in geom
            if isinstance(pt, dict) and "lon" in pt and "lat" in pt
        ]
        if len(pts) >= 2:
            segments.append(pts)

    rings: list[tuple[tuple[float, float], ...]] = []
    unused = list(segments)
    while unused:
        current = list(unused.pop(0))
        changed = True
        while changed and current[0] != current[-1]:
            changed = False
            for idx, seg in enumerate(unused):
                if seg[0] == current[-1]:
                    current.extend(seg[1:])
                    unused.pop(idx)
                    changed = True
                    break
                if seg[-1] == current[-1]:
                    current.extend(reversed(seg[:-1]))
                    unused.pop(idx)
                    changed = True
                    break
        if len(current) >= 4:
            if current[0] != current[-1]:
                current.append(current[0])
            rings.append(tuple(current))
    return rings


def fetch_osm_public_access(
    cache_dir: Path,
    bbox: tuple[float, float, float, float],
    circle_code: str = "MNBL",
) -> tuple[tuple[PublicPolygon, ...], npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Fetch OSM public parks/reserves/protected areas and public trail sample points."""
    min_lon, min_lat, max_lon, max_lat = bbox
    box_s = f"{min_lat:.4f},{min_lon:.4f},{max_lat:.4f},{max_lon:.4f}"
    way_query = (
        "[out:json][timeout:30];\n(\n"
        f'  way["leisure"="park"]({box_s});\n'
        f'  way["leisure"="nature_reserve"]({box_s});\n'
        f'  way["boundary"="protected_area"]({box_s});\n'
        f'  way["highway"="path"]({box_s});\n'
        f'  way["highway"="cycleway"]({box_s});\n'
        ");\nout geom tags;"
    )
    overpass_urls = (
        "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
        "https://overpass-api.de/api/interpreter",
    )

    def _run_overpass(cpath: Path, q: str) -> list[object]:
        body = urllib.parse.urlencode({"data": q}).encode("utf-8")
        for ov_url in overpass_urls:
            res = fetch_json_cached(cpath, ov_url, data=body)
            elems = res.get("elements") if res is not None else None
            if isinstance(elems, list):
                return list(elems)
        return []

    pub_cache = _cache_file(
        cache_dir,
        circle_code,
        bbox,
        "osm_public_access.json",
        "osm_public_access_{code}_{bbox}.json",
    )
    elements = _run_overpass(pub_cache, way_query)
    rel_cache = _cache_file(
        cache_dir,
        circle_code,
        bbox,
        "osm_public_relations.json",
        "osm_public_relations_{code}_{bbox}.json",
    )
    if rel_cache.exists():
        with rel_cache.open(encoding="utf-8") as f:
            rel_data = json.load(f)
        if isinstance(rel_data, dict) and isinstance(rel_data.get("elements"), list):
            elements.extend(rel_data["elements"])

    if not elements:
        logger.warning("OSM public access query unavailable; falling back to basic tagging.")
        return (), np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

    polys: list[PublicPolygon] = []
    trail_lats: list[float] = []
    trail_lons: list[float] = []

    for elem in elements:
        if not isinstance(elem, dict):
            continue
        tags = elem.get("tags")
        if not isinstance(tags, dict):
            continue
        access = str(tags.get("access") or "").lower()
        if access in {"private", "no"}:
            continue

        if elem.get("type") == "relation":
            members = elem.get("members")
            if not isinstance(members, list):
                continue
            kind = str(tags.get("leisure") or tags.get("boundary") or "protected_area")
            name = str(tags.get("name") or f"Public {kind}").strip()
            for ring in _stitch_relation_outer_rings(members):
                lons = [p[0] for p in ring]
                lats = [p[1] for p in ring]
                polys.append(
                    PublicPolygon(
                        name=name,
                        kind=kind,
                        ring=ring,
                        min_lon=min(lons),
                        max_lon=max(lons),
                        min_lat=min(lats),
                        max_lat=max(lats),
                    )
                )
            continue

        geom = elem.get("geometry")
        if not isinstance(geom, list) or len(geom) < 2:
            continue
        if "highway" in tags:
            for idx in range(0, len(geom), 3):
                pt = geom[idx]
                if isinstance(pt, dict) and "lat" in pt and "lon" in pt:
                    trail_lats.append(float(pt["lat"]))
                    trail_lons.append(float(pt["lon"]))
            continue

        if len(geom) < 4:
            continue
        ring = tuple(
            (float(pt["lon"]), float(pt["lat"]))
            for pt in geom
            if isinstance(pt, dict) and "lon" in pt and "lat" in pt
        )
        if len(ring) < 4:
            continue
        lons = [p[0] for p in ring]
        lats = [p[1] for p in ring]
        kind = str(tags.get("leisure") or tags.get("boundary") or "park")
        name = str(tags.get("name") or f"Public {kind}").strip()
        polys.append(
            PublicPolygon(
                name=name,
                kind=kind,
                ring=ring,
                min_lon=min(lons),
                max_lon=max(lons),
                min_lat=min(lats),
                max_lat=max(lats),
            )
        )

    logger.info(
        "Loaded %d OSM public park/reserve polygons and %d public trail sample points",
        len(polys),
        len(trail_lats),
    )
    return (
        tuple(polys),
        np.asarray(trail_lats, dtype=np.float64),
        np.asarray(trail_lons, dtype=np.float64),
    )


def load_special_access_zones(path: Path | None) -> tuple[SpecialAccessZone, ...]:
    if path is None or not path.exists():
        return ()
    with path.open(encoding="utf-8") as f:
        raw = json.load(f)
    return tuple(
        SpecialAccessZone(
            name=str(item["name"]),
            areas=tuple(str(a) for a in item["areas"]),
            min_lat=float(item["min_lat"]),
            max_lat=float(item["max_lat"]),
            min_lon=float(item["min_lon"]),
            max_lon=float(item["max_lon"]),
            note=str(item["note"]),
        )
        for item in raw
    )


def classify_access(
    lat: float,
    lon: float,
    area: str,
    microhabitat: MicrohabitatKind,
    public_polys: tuple[PublicPolygon, ...],
    trail_lats: npt.NDArray[np.float64],
    trail_lons: npt.NDArray[np.float64],
    special_zones: tuple[SpecialAccessZone, ...] = (),
) -> tuple[AccessTier, str]:
    """Classify public, special-access coordinated, roadside, or private outreach status."""
    if microhabitat == "conifer_cemetery_roost":
        return "public_cemetery", "Publicly accessible cemetery roads (respectful daytime scanning)"

    for zone in special_zones:
        if (
            area in zone.areas
            and zone.min_lat <= lat <= zone.max_lat
            and zone.min_lon <= lon <= zone.max_lon
        ):
            return "special_access_coordinated", f"{zone.name}: {zone.note}"

    if microhabitat in {"landfill_gull_staging", "warm_water_outflow"}:
        return (
            "roadside_check",
            "Scope from perimeter public roads or river overlooks (do not enter facility)",
        )

    containing = find_containing_public_poly(lon, lat, public_polys)
    if containing is not None:
        return "public_park_or_trail", f"Inside public {containing.kind}: {containing.name}"

    if len(trail_lats) > 0:
        near = (np.abs(trail_lats - lat) <= 0.0022) & (np.abs(trail_lons - lon) <= 0.0030)
        if np.any(near):
            cand_lats = trail_lats[near]
            cand_lons = trail_lons[near]
            min_dist = min(
                haversine_m(lat, lon, float(tlat), float(tlon))
                for tlat, tlon in zip(cand_lats, cand_lons, strict=True)
            )
            if min_dist <= 130.0:
                return (
                    "public_park_or_trail",
                    f"Within ~{round(min_dist)} m of a mapped public trail/path",
                )
            if min_dist <= 220.0:
                return (
                    "roadside_check",
                    f"~{round(min_dist)} m from nearest trail; check sightlines from edge",
                )

    return (
        "private_outreach_candidate",
        "Outside mapped public parks/trails; candidate for permission or landowner recruitment",
    )


def load_known_landmark_tokens(area_ref_md: Path | None) -> frozenset[str]:
    """Extract normalized landmark names from a circle area-reference markdown table."""
    tokens: set[str] = set()
    if area_ref_md is None or not area_ref_md.exists():
        return frozenset()
    text = area_ref_md.read_text(encoding="utf-8")
    for line in text.splitlines():
        if not line.startswith("| **"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 4:
            continue
        landmarks_col = parts[3]
        for chunk in landmarks_col.replace("/", ",").replace("(", ",").replace(")", ",").split(","):
            cleaned = chunk.strip().strip("*").lower()
            if len(cleaned) >= 5:
                tokens.add(cleaned)
    return frozenset(tokens)


def is_known_landmark_name(name: str, known_tokens: frozenset[str]) -> bool:
    if (
        not name
        or name.startswith("Unnamed")
        or name.startswith("NLCD ")
        or name.startswith("South-facing")
    ):
        return False
    low = name.lower()
    return any(tok in low or low in tok for tok in known_tokens if len(tok) >= 6)


def fetch_dnr_springs(
    cache_dir: Path,
    bbox: tuple[float, float, float, float],
    areas: tuple[AreaPolygon, ...],
    exclusion: AreaPolygon | None,
    known_tokens: frozenset[str],
    public_polys: tuple[PublicPolygon, ...],
    trail_lats: npt.NDArray[np.float64],
    trail_lons: npt.NDArray[np.float64],
    special_zones: tuple[SpecialAccessZone, ...] = (),
    circle_code: str = "MNBL",
) -> list[MicrohabitatSpot]:
    """Load MN DNR Spring Inventory points inside the circle and tag access."""
    min_lon, min_lat, max_lon, max_lat = bbox
    params = urllib.parse.urlencode(
        {
            "where": "1=1",
            "geometry": f"{min_lon},{min_lat},{max_lon},{max_lat}",
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "*",
            "outSR": "4326",
            "f": "geojson",
        }
    )
    url = (
        "https://enterprise.gisdata.mn.gov/aghost/rest/services/us_mn_state_dnr/"
        f"env_mn_springs_inventory/FeatureServer/0/query?{params}"
    )
    cache_path = _cache_file(
        cache_dir, circle_code, bbox, "dnr_springs_mnbl.json", "dnr_springs_{code}_{bbox}.json"
    )
    payload = fetch_json_cached(cache_path, url)
    if payload is None:
        return []
    raw_feats = payload.get("features")
    if not isinstance(raw_feats, list):
        return []

    spots: list[MicrohabitatSpot] = []
    for idx, feat in enumerate(raw_feats):
        if not isinstance(feat, dict):
            continue
        geom = feat.get("geometry")
        props = feat.get("properties")
        if not isinstance(geom, dict) or not isinstance(props, dict):
            continue
        coords = geom.get("coordinates")
        if not isinstance(coords, list) or len(coords) < 2:
            continue
        lon, lat = float(coords[0]), float(coords[1])
        area = find_area(lon, lat, areas, exclusion)
        if area is None:
            continue

        raw_name = props.get("name") or props.get("general_comment") or ""
        name = str(raw_name).strip() if raw_name else f"Unnamed DNR Spring #{idx + 1}"
        if name.lower() == "unknown":
            name = f"Unnamed DNR Spring #{idx + 1}"
        spr_type = str(props.get("spring_type") or props.get("feature_subtype") or "spring")
        flow_val = props.get("flow")
        flow_units = str(props.get("flow_units") or "").strip()
        temp_c = props.get("temp_c")
        bits: list[str] = [f"MN DNR Spring ({spr_type})"]
        if isinstance(flow_val, (int, float)):
            bits.append(f"flow={flow_val:.1f} {flow_units}".strip())
        if isinstance(temp_c, (int, float)):
            temp_f = temp_c * 9.0 / 5.0 + 32.0
            bits.append(f"water={temp_f:.0f}F")

        access_tier, access_note = classify_access(
            lat, lon, area, "groundwater_seep", public_polys, trail_lats, trail_lons, special_zones
        )
        spots.append(
            MicrohabitatSpot(
                spot_id=f"dnr-spring-a{area}-{idx}",
                area=area,
                microhabitat="groundwater_seep",
                name=name,
                source="mn_dnr_springs",
                lat=round(lat, 5),
                lon=round(lon, 5),
                acres=None,
                slope_deg=None,
                aspect_deg=None,
                access_tier=access_tier,
                access_note=access_note,
                is_known_landmark=is_known_landmark_name(name, known_tokens),
                detail=", ".join(bits),
            )
        )
    logger.info("Loaded %d MN DNR springs inside the circle areas", len(spots))
    return spots


def fetch_osm_microhabitats(
    cache_dir: Path,
    bbox: tuple[float, float, float, float],
    areas: tuple[AreaPolygon, ...],
    exclusion: AreaPolygon | None,
    known_tokens: frozenset[str],
    public_polys: tuple[PublicPolygon, ...],
    trail_lats: npt.NDArray[np.float64],
    trail_lons: npt.NDArray[np.float64],
    special_zones: tuple[SpecialAccessZone, ...] = (),
    circle_code: str = "MNBL",
) -> list[MicrohabitatSpot]:
    """Load OSM springs, fens/marshes, cemeteries, conifer groves, outflows, and landfills."""
    min_lon, min_lat, max_lon, max_lat = bbox
    box_s = f"{min_lat:.4f},{min_lon:.4f},{max_lat:.4f},{max_lon:.4f}"
    query = (
        "[out:json][timeout:25];\n(\n"
        f'  nwr["natural"="spring"]({box_s});\n'
        f'  nwr["wetland"="fen"]({box_s});\n'
        f'  nwr["wetland"="marsh"]({box_s});\n'
        f'  nwr["landuse"="cemetery"]({box_s});\n'
        f'  nwr["power"="plant"]({box_s});\n'
        f'  nwr["man_made"="wastewater_plant"]({box_s});\n'
        f'  nwr["landuse"="landfill"]({box_s});\n'
        f'  nwr["leaf_type"="needleleaved"]({box_s});\n'
        f'  nwr["landuse"="orchard"]({box_s});\n'
        ");\nout center tags;"
    )
    body = urllib.parse.urlencode({"data": query}).encode("utf-8")
    overpass_urls = (
        "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
        "https://overpass-api.de/api/interpreter",
    )
    cache_path = _cache_file(
        cache_dir, circle_code, bbox, "osm_mnbl.json", "osm_microhabitats_{code}_{bbox}.json"
    )
    payload: dict[str, object] | None = None
    for ov_url in overpass_urls:
        payload = fetch_json_cached(cache_path, ov_url, data=body)
        if payload is not None:
            break
    if payload is None:
        return []

    elements = payload.get("elements")
    if not isinstance(elements, list):
        return []

    spots: list[MicrohabitatSpot] = []
    for elem in elements:
        if not isinstance(elem, dict):
            continue
        tags = elem.get("tags")
        if not isinstance(tags, dict):
            continue
        center = elem.get("center")
        if isinstance(center, dict) and "lat" in center and "lon" in center:
            lat, lon = float(center["lat"]), float(center["lon"])
        elif "lat" in elem and "lon" in elem:
            lat, lon = float(elem["lat"]), float(elem["lon"])
        else:
            continue

        area = find_area(lon, lat, areas, exclusion)
        if area is None:
            continue
        micro, detail = _classify_osm_tags(tags)
        if micro is None:
            continue
        raw_name = str(tags.get("name") or "").strip()
        name = raw_name if raw_name else f"Unnamed OSM {micro.replace('_', ' ')}"
        access_tier, access_note = classify_access(
            lat, lon, area, micro, public_polys, trail_lats, trail_lons, special_zones
        )
        spots.append(
            MicrohabitatSpot(
                spot_id=f"osm-{elem.get('type', 'x')}-{elem.get('id', '0')}",
                area=area,
                microhabitat=micro,
                name=name,
                source="osm",
                lat=round(lat, 5),
                lon=round(lon, 5),
                acres=None,
                slope_deg=None,
                aspect_deg=None,
                access_tier=access_tier,
                access_note=access_note,
                is_known_landmark=is_known_landmark_name(name, known_tokens),
                detail=detail,
            )
        )
    logger.info("Loaded %d OSM microhabitat features inside the circle areas", len(spots))
    return spots


def _classify_osm_tags(tags: dict[str, object]) -> tuple[MicrohabitatKind | None, str]:
    natural = str(tags.get("natural") or "")
    landuse = str(tags.get("landuse") or "")
    wetland = str(tags.get("wetland") or "")
    power = str(tags.get("power") or "")
    man_made = str(tags.get("man_made") or "")
    leaf_type = str(tags.get("leaf_type") or "")

    if natural == "spring":
        return "groundwater_seep", "OSM natural=spring"
    if power == "plant" or man_made == "wastewater_plant":
        return "warm_water_outflow", f"OSM {power or man_made}"
    if landuse == "landfill":
        return "landfill_gull_staging", "OSM landuse=landfill"
    if landuse == "cemetery":
        return "conifer_cemetery_roost", "OSM landuse=cemetery (conifer/fruit roost check)"
    if wetland in {"fen", "marsh"}:
        return "emergent_wetland", f"OSM wetland={wetland}"
    if leaf_type == "needleleaved":
        return "conifer_grove", "OSM needleleaved stand"
    if landuse == "orchard":
        return "open_grass_brush_edge", "OSM landuse=orchard"
    return None, ""
