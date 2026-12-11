"""End-to-end build pipeline: GIS layers, SQLite/Neo4j graph, MapLibre preview, KML, and guides."""

from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import numpy.typing as npt

from birdspotter_microhabitats.config import CircleConfig
from birdspotter_microhabitats.fetchers import (
    classify_access,
    fetch_dnr_springs,
    fetch_osm_microhabitats,
    fetch_osm_public_access,
    fetch_usgs_3dep_dem,
    load_known_landmark_tokens,
    load_special_access_zones,
)
from birdspotter_microhabitats.geo import (
    PIXEL_SIZE_M,
    albers_to_lonlat,
    areas_to_geojson,
    build_default_circle_areas,
    extract_connected_patches,
    extract_terrain_south_bluffs,
    label_area_grid,
    load_areas,
    natural_area_key,
    read_nlcd_grid,
)
from birdspotter_microhabitats.graph_store import build_sqlite_graph
from birdspotter_microhabitats.kml_export import AUDUBON_CREDIT, export_kml_bundle
from birdspotter_microhabitats.models import (
    AccessTier,
    AreaPolygon,
    MicrohabitatKind,
    MicrohabitatSpot,
    PublicPolygon,
    ScoredTarget,
    ScoutDataError,
    SpecialAccessZone,
    SpeciesTier,
    WeatherScenario,
)
from birdspotter_microhabitats.neo4j_loader import export_neo4j_cypher, load_into_neo4j
from birdspotter_microhabitats.public_sources import (
    bbox_overlaps_minnesota,
    fetch_live_weather_forecast,
    fetch_nlcd_geotiff,
)
from birdspotter_microhabitats.scoring import compute_effort_adjusted_profiles, score_targets

logger = logging.getLogger(__name__)

HABITAT_LABELS: dict[MicrohabitatKind, str] = {
    "groundwater_seep": "Groundwater Spring / Seep",
    "south_facing_wooded_bluff": "South-Facing Wooded Bluff",
    "conifer_grove": "Conifer / Mixed Forest Grove",
    "conifer_cemetery_roost": "Cemetery Roost / Fruit Trees",
    "warm_water_outflow": "Warm-Water Outflow",
    "landfill_gull_staging": "Landfill / Gull Staging",
    "emergent_wetland": "Emergent Wetland / Fen",
    "woody_wetland": "Woody Wetland / Floodplain",
    "open_grass_brush_edge": "Open Grass / Brush / Ag Edge",
    "deciduous_bluff_woods": "Deciduous Bluff Woods",
    "open_water_pocket": "Open Water Pocket",
    "urban_feeder_edge": "Urban / Feeder Edge",
}

ACCESS_LABELS: dict[AccessTier, str] = {
    "public_park_or_trail": "Public Park / Trail",
    "public_cemetery": "Public Cemetery",
    "special_access_coordinated": "Special Access (Coordinated)",
    "roadside_check": "Roadside / Overlook",
    "private_outreach_candidate": "Private Land (Outreach)",
}


def _load_live_scenario(path: Path | None) -> WeatherScenario:
    if path is None or not path.exists():
        return WeatherScenario(
            id="mild_open_winter",
            label="Mild / open winter (30 F, 1.0 in snow, 0% lakes frozen)",
            mean_temp_f=30.0,
            snow_depth_in=1.0,
            lakes_frozen_share=0.0,
        )
    with path.open(encoding="utf-8") as f:
        raw = json.load(f)
    inputs = raw["inputs"]
    low_f = float(inputs["low_f"]["value"])
    high_f = float(inputs["high_f"]["value"])
    snow_in = float(inputs["snow_depth_in"]["value"])
    lakes_frozen = 0.0
    for item in raw.get("added_inputs", []):
        if item.get("name") == "lakes_frozen_share":
            lakes_frozen = float(item["value"])
    mean_f = round(0.5 * (low_f + high_f), 1)
    date_s = str(raw.get("date") or "upcoming")
    return WeatherScenario(
        id="dec19_2026_forecast",
        label=(
            f"Forecast {date_s} ({low_f:.0f}-{high_f:.0f} F, "
            f"{snow_in:.1f} in snow, {int(100 * lakes_frozen)}% lakes frozen)"
        ),
        mean_temp_f=mean_f,
        snow_depth_in=snow_in,
        lakes_frozen_share=lakes_frozen,
    )


def _extract_nlcd_spots_and_stats(
    tiff_path: Path | None,
    areas: tuple[AreaPolygon, ...],
    exclusion: AreaPolygon | None,
    public_polys: tuple[PublicPolygon, ...],
    trail_lats: npt.NDArray[np.float64],
    trail_lons: npt.NDArray[np.float64],
    special_zones: tuple[SpecialAccessZone, ...],
) -> tuple[dict[str, dict[str, float]], list[MicrohabitatSpot]]:
    if tiff_path is None or not tiff_path.exists():
        return {a.area: {} for a in areas}, []

    values, left, top = read_nlcd_grid(tiff_path)
    rows, cols = values.shape
    xs = left + (np.arange(cols, dtype=np.float64) + 0.5) * PIXEL_SIZE_M
    ys = top - (np.arange(rows, dtype=np.float64) + 0.5) * PIXEL_SIZE_M
    gx, gy = np.meshgrid(xs, ys)
    lons, lats = albers_to_lonlat(gx, gy)
    area_grid = label_area_grid(lons, lats, areas, exclusion)

    pixel_acres = (PIXEL_SIZE_M * PIXEL_SIZE_M) / 4046.8564224
    class_groups: dict[str, tuple[int, ...]] = {
        "conifer_mixed_acres": (42, 43),
        "deciduous_acres": (41,),
        "woody_wetland_acres": (90,),
        "emergent_wetland_acres": (95,),
        "open_grass_ag_scrub_acres": (52, 71, 81, 82),
        "open_water_acres": (11,),
    }
    area_codes = tuple(a.area for a in areas)
    area_stats: dict[str, dict[str, float]] = {}
    area_indices: dict[str, list[int]] = defaultdict(list)
    for idx, area in enumerate(areas):
        area_indices[area.area].append(idx + 1)
    for aid, ids in area_indices.items():
        a_vals = values[np.isin(area_grid, ids)]
        stats: dict[str, float] = {"total_acres": round(float(len(a_vals)) * pixel_acres, 1)}
        for label, codes in class_groups.items():
            stats[label] = round(int(np.isin(a_vals, codes).sum()) * pixel_acres, 1)
        area_stats[aid] = stats

    patch_specs: tuple[tuple[MicrohabitatKind, tuple[int, ...], int, str], ...] = (
        ("conifer_grove", (42, 43), 8, "NLCD Evergreen/Mixed Forest cluster"),
        ("emergent_wetland", (95,), 14, "NLCD Emergent Herbaceous Wetland patch"),
        ("open_grass_brush_edge", (52, 71, 81, 82), 50, "NLCD Open Grassland/Scrub/Crop"),
    )

    spots: list[MicrohabitatSpot] = []
    for micro, codes, min_px, desc in patch_specs:
        mask = (area_grid > 0) & np.isin(values, codes)
        patches = extract_connected_patches(
            mask, area_grid, lons, lats, min_px, pixel_acres, area_codes=area_codes
        )
        for idx, (aid, c_lat, c_lon, acres, _, _) in enumerate(patches):
            access_tier, access_note = classify_access(
                c_lat, c_lon, aid, micro, public_polys, trail_lats, trail_lons, special_zones
            )
            spots.append(
                MicrohabitatSpot(
                    spot_id=f"nlcd-{micro}-a{aid}-{idx}",
                    area=aid,
                    microhabitat=micro,
                    name=f"NLCD {micro.replace('_', ' ')} ({acres:.1f} ac)",
                    source="nlcd_2025",
                    lat=c_lat,
                    lon=c_lon,
                    acres=acres,
                    slope_deg=None,
                    aspect_deg=None,
                    access_tier=access_tier,
                    access_note=access_note,
                    is_known_landmark=False,
                    detail=f"{desc}, {acres:.1f} acres",
                )
            )
    logger.info("Extracted %d NLCD 2025 patches across %d areas", len(spots), len(areas))
    return area_stats, spots


def _deduplicate_spots(
    spots: list[MicrohabitatSpot], merge_deg: float = 0.0018
) -> list[MicrohabitatSpot]:
    priority = {"mn_dnr_springs": 0, "usgs_3dep_terrain": 1, "osm": 2, "nlcd_2025": 3}
    ordered = sorted(
        spots,
        key=lambda s: (
            priority.get(s.source, 9),
            s.name.startswith("Unnamed"),
            -(s.acres or 0.0),
        ),
    )
    kept: list[MicrohabitatSpot] = []
    for spot in ordered:
        dup = False
        for existing in kept:
            if existing.area != spot.area or existing.microhabitat != spot.microhabitat:
                continue
            if (
                abs(existing.lat - spot.lat) <= merge_deg
                and abs(existing.lon - spot.lon) <= merge_deg
            ):
                dup = True
                break
        if not dup:
            kept.append(spot)
    return kept


def _parse_area_cities(area_ref_md: Path | None) -> dict[str, str]:
    cities: dict[str, str] = {}
    if area_ref_md is None or not area_ref_md.exists():
        return cities
    for line in area_ref_md.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| **"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 4:
            aid = parts[1].strip("*")
            cities[aid] = parts[2]
    return cities


def _pick_diverse_spots(spots: list[MicrohabitatSpot], limit: int) -> list[MicrohabitatSpot]:
    priority_micros = {"groundwater_seep", "south_facing_wooded_bluff", "conifer_cemetery_roost"}
    ordered = sorted(
        spots,
        key=lambda s: (
            s.name.startswith("Unnamed"),
            0 if s.microhabitat in priority_micros else 1,
            -(s.acres or 0.0),
        ),
    )
    picked: list[MicrohabitatSpot] = []
    seen_micros: set[str] = set()
    for s in ordered:
        if s.microhabitat not in seen_micros:
            picked.append(s)
            seen_micros.add(s.microhabitat)
            if len(picked) >= limit:
                return picked
    for s in ordered:
        if s not in picked:
            picked.append(s)
            if len(picked) >= limit:
                break
    return picked


def _outreach_pitch(micro: MicrohabitatKind) -> str:
    pitches: dict[MicrohabitatKind, str] = {
        "groundwater_seep": (
            "Unfrozen winter spring run (Wilson's Snipe, Winter Wren, Rusty Blackbird)"
        ),
        "south_facing_wooded_bluff": (
            "Warm south-facing wooded bluff shelter (Hermit Thrush, Carolina Wren, owls)"
        ),
        "conifer_grove": "Evergreen roost cover (Northern Saw-whet Owl, Long-eared Owl, feeders)",
        "open_grass_brush_edge": (
            "Open field/brush edge (Lapland Longspur, Snow Bunting, Northern Harrier, sparrows)"
        ),
        "emergent_wetland": (
            "Wetland/marsh edge (Northern Harrier, Short-eared Owl, Wilson's Snipe, Marsh Wren)"
        ),
    }
    return pitches.get(micro, "Potential winter microhabitat or feeder recruitment")


def _weather_summary_for_microhabitat(
    micro: MicrohabitatKind,
    scenario: WeatherScenario,
    matched_targets: list[ScoredTarget],
) -> str:
    is_mild = scenario.mean_temp_f >= 24.0
    is_open = scenario.lakes_frozen_share <= 0.4
    is_low_snow = scenario.snow_depth_in <= 2.5

    boosted = [t.species for t in matched_targets if t.weather_fit != "weather-neutral"][:3]
    boost_txt = f" Weather-favored here: {', '.join(boosted)}." if boosted else ""

    if micro in {"groundwater_seep", "warm_water_outflow", "open_water_pocket"}:
        if not is_open:
            return (
                "Cold freeze concentrates open-water and seep birds into unfrozen pockets here."
                + boost_txt
            )
        return (
            "Mild, open-water conditions allow lingering waterfowl and seep specialists to stay."
            + boost_txt
        )
    if micro == "south_facing_wooded_bluff":
        if not is_mild:
            return (
                "Cold weather makes sun-warmed, wind-sheltered south-facing bluffs prime refuges."
                + boost_txt
            )
        return (
            "Sheltered south-facing slope holds lingering berry-eaters and roosting birds."
            + boost_txt
        )
    if micro in {"open_grass_brush_edge", "emergent_wetland"}:
        if is_low_snow:
            return (
                "Low snow cover keeps grass seedheads and marsh margins open for hunting/foraging."
                + boost_txt
            )
        return (
            "Deep snow pushes open-country flocks onto plowed roadsides, manure spreads, and edges."
            + boost_txt
        )
    if micro in {"conifer_grove", "conifer_cemetery_roost"}:
        return (
            "Dense evergreens provide windbreak shelter and daytime roosts regardless of snow."
            + boost_txt
        )
    return f"Conditioned on {scenario.label}.{boost_txt}"


def _write_map_preview_html(
    out_path: Path,
    areas_raw: str,
    spots_geojson: dict[str, object],
    circle_name: str,
    center_lon: float,
    center_lat: float,
    live_label: str,
    cold_label: str,
) -> None:
    spots_raw = json.dumps(spots_geojson)
    template_path = Path(__file__).parent / "templates" / "map_preview.html"
    template = template_path.read_text(encoding="utf-8")
    html = (
        template.replace("__CIRCLE_NAME__", circle_name)
        .replace("__LIVE_LABEL__", live_label)
        .replace("__COLD_LABEL__", cold_label)
        .replace("__AREAS_JSON__", areas_raw)
        .replace("__SPOTS_JSON__", spots_raw)
        .replace("__CENTER_LON__", str(center_lon))
        .replace("__CENTER_LAT__", str(center_lat))
    )
    out_path.write_text(html, encoding="utf-8")


def _write_area_scouting_pointers_md(
    out_path: Path,
    cfg: CircleConfig,
    areas: tuple[AreaPolygon, ...],
    area_cities: dict[str, str],
    area_nlcd_stats: dict[str, dict[str, float]],
    spots: list[MicrohabitatSpot],
    live_scenario: WeatherScenario,
    live_targets: list[ScoredTarget],
) -> None:
    by_area: dict[str, list[MicrohabitatSpot]] = defaultdict(list)
    for spot in spots:
        by_area[spot.area].append(spot)

    lines: list[str] = [
        f"# {cfg.circle_name} CBC ({cfg.circle_code}) - Microhabitat Scouting Pointers by Area",
        "",
        (
            f"Conditioned on **{live_scenario.label}**. Built from MN DNR Spring Inventory, "
            "USGS 3DEP terrain aspect, OpenStreetMap, 2025 NLCD 30m land cover, and regional CBC."
        ),
        "",
        (
            f"Only species historically recorded in {cfg.circle_code} (excluding boreal-biome "
            "irruptives) are included. **Cedar Waxwing** is a regular winter bird here and is "
            "omitted from the unusual-species target list."
        ),
        "",
        f"> {AUDUBON_CREDIT}",
        "",
        "---",
        "",
    ]

    for area in areas:
        aid = area.area
        city = area_cities.get(aid, "")
        stats = area_nlcd_stats.get(aid, {})
        a_spots = by_area[aid]
        pub_spots = [
            s for s in a_spots if s.access_tier in {"public_park_or_trail", "public_cemetery"}
        ]
        spec_spots = [s for s in a_spots if s.access_tier == "special_access_coordinated"]
        road_spots = [s for s in a_spots if s.access_tier == "roadside_check"]
        priv_spots = [s for s in a_spots if s.access_tier == "private_outreach_candidate"]

        area_micros = {s.microhabitat for s in a_spots}
        matched_targets = [
            t
            for t in live_targets
            if t.tier == "unusual_target" and any(m in area_micros for m in t.microhabitats)
        ][:5]

        lines.append(f"## Area {aid} ({city})" if city else f"## Area {aid}")
        lines.append(
            f"- **2025 NLCD habitat mix:** "
            f"{stats.get('conifer_mixed_acres', 0.0):.1f} ac conifer/mixed, "
            f"{stats.get('deciduous_acres', 0.0):.1f} ac deciduous, "
            f"{stats.get('emergent_wetland_acres', 0.0):.1f} ac emergent wetland, "
            f"{stats.get('woody_wetland_acres', 0.0):.1f} ac woody wetland, "
            f"{stats.get('open_grass_ag_scrub_acres', 0.0):.1f} ac open grass/ag/scrub."
        )
        if matched_targets:
            t_txt = ", ".join(f"**{t.species}** ({t.weather_fit})" for t in matched_targets)
            lines.append(f"- **Top unusual targets for current forecast:** {t_txt}.")

        if pub_spots:
            lines.append("- **Public parks, trails, and cemeteries to check:**")
            for s in _pick_diverse_spots(pub_spots, limit=6):
                lines.append(
                    f"  - **{s.name}** (`{s.microhabitat.replace('_', ' ')}`, "
                    f"`{s.lat:.5f}, {s.lon:.5f}`): {s.detail}. *{s.access_note}.*"
                )
        if spec_spots:
            lines.append("- **Special-access spots (coordinate escort / gate / utility access):**")
            for s in _pick_diverse_spots(spec_spots, limit=5):
                lines.append(
                    f"  - **{s.name}** (`{s.microhabitat.replace('_', ' ')}`, "
                    f"`{s.lat:.5f}, {s.lon:.5f}`): {s.detail}. *{s.access_note}.*"
                )
        if road_spots:
            lines.append("- **Roadside / overlook checks:**")
            for s in _pick_diverse_spots(road_spots, limit=3):
                lines.append(
                    f"  - **{s.name}** (`{s.microhabitat.replace('_', ' ')}`, "
                    f"`{s.lat:.5f}, {s.lon:.5f}`): {s.detail}. *{s.access_note}.*"
                )
        if priv_spots:
            lines.append(
                f"- **Private-land outreach candidates in Area {aid}:** {len(priv_spots)} spot(s) "
                "(see `private_land_outreach.md` and `kml/mnbl-private-outreach.kml`)."
            )
        lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")


def _write_private_outreach_md(
    out_path: Path,
    cfg: CircleConfig,
    areas: tuple[AreaPolygon, ...],
    area_cities: dict[str, str],
    spots: list[MicrohabitatSpot],
) -> None:
    priv = [s for s in spots if s.access_tier == "private_outreach_candidate"]
    by_area: dict[str, list[MicrohabitatSpot]] = defaultdict(list)
    for s in priv:
        by_area[s.area].append(s)

    lines: list[str] = [
        f"# {cfg.circle_name} CBC - Private-Land Microhabitat Outreach List",
        "",
        (
            "These spots sit outside mapped public parks, trails, and coordinated special-access "
            "zones. Do not send count parties onto private property without permission. Use this "
            "list to identify landowners worth asking for permission or recruiting as counters."
        ),
        "",
        f"Total private-land candidates mapped: **{len(priv)}** across **{len(by_area)}** areas.",
        "",
        "---",
        "",
    ]

    for area in areas:
        aid = area.area
        items = by_area.get(aid, [])
        if not items:
            continue
        city = area_cities.get(aid, "")
        lines.append(f"## Area {aid} ({city}) - {len(items)} spot(s)" if city else f"## Area {aid}")
        ranked = sorted(
            items,
            key=lambda s: (
                0
                if s.microhabitat == "groundwater_seep"
                else 1
                if s.microhabitat == "south_facing_wooded_bluff"
                else 2,
                -(s.acres or 0.0),
                s.name.startswith("Unnamed"),
            ),
        )
        for s in ranked[:8]:
            why = _outreach_pitch(s.microhabitat)
            lines.append(
                f"- **{s.name}** (`{s.microhabitat.replace('_', ' ')}`, "
                f"`{s.lat:.5f}, {s.lon:.5f}`): {s.detail}. *Why worth outreach:* {why}."
            )
        lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")


def _write_owl_guide_md(
    out_path: Path,
    cfg: CircleConfig,
    areas: tuple[AreaPolygon, ...],
    area_cities: dict[str, str],
    area_nlcd_stats: dict[str, dict[str, float]],
    spots: list[MicrohabitatSpot],
    owl_targets: list[ScoredTarget],
) -> None:
    by_area: dict[str, list[MicrohabitatSpot]] = defaultdict(list)
    for s in spots:
        by_area[s.area].append(s)

    lines: list[str] = [
        f"# {cfg.circle_name} CBC ({cfg.circle_code}) - Owl Scouting & Roost Guide",
        "",
        "## Ethical Owling Reminder",
        (
            "- Start with 5 to 10 minutes of quiet listening before brief playback "
            "(Great Horned and Barred Owls call naturally in December)."
        ),
        (
            "- If you locate a daytime roosting **Long-eared Owl** or **Northern Saw-whet Owl**, "
            "count quietly from a respectful distance and move on without flushing the bird."
        ),
        "- Do not share exact owl roost coordinates publicly after the count.",
        "",
        "## Winter Owls Recorded in Circle: Effort & Timing Matrix",
        "",
        (
            "| Species | Circle (2000+) | Circle All-Time | Close Neighbors | "
            "Effort-Controlled Signal | Best Window | Primary Microhabitats |"
        ),
        "|---|---|---|---|---|---|---|",
    ]
    for t in owl_targets:
        m_txt = ", ".join(m.replace("_", " ") for m in t.microhabitats)
        lines.append(
            f"| **{t.species}** | {t.mnbl_recent} | {t.mnbl_all_time} | "
            f"{t.close_neighbor_hits} | {t.effort_fit} | {t.owl_window} | {m_txt} |"
        )

    lines.extend(["", "## Best Areas by Owl Strategy", ""])
    wood_areas = sorted(
        areas,
        key=lambda a: (
            area_nlcd_stats.get(a.area, {}).get("deciduous_acres", 0.0)
            + 1.5 * area_nlcd_stats.get(a.area, {}).get("woody_wetland_acres", 0.0)
        ),
        reverse=True,
    )[:8]
    lines.append("### 1. Pre-Dawn Listening Corridors (Great Horned, Barred, Eastern Screech-Owl)")
    lines.append("Best window: **5:30 to 7:15 AM** on calm mornings (wind under 10 mph).")
    for a in wood_areas:
        st = area_nlcd_stats.get(a.area, {})
        bluffs = [
            s
            for s in by_area[a.area]
            if s.microhabitat == "south_facing_wooded_bluff"
            and s.access_tier != "private_outreach_candidate"
        ]
        b_note = (
            f" | South-facing wooded bluff: `{bluffs[0].lat:.5f}, {bluffs[0].lon:.5f}`"
            if bluffs
            else ""
        )
        lines.append(
            f"- **Area {a.area} ({area_cities.get(a.area, '')})**: "
            f"{st.get('deciduous_acres', 0.0):.0f} ac deciduous + "
            f"{st.get('woody_wetland_acres', 0.0):.0f} ac woody wetland{b_note}"
        )
    lines.append("")

    lines.append("### 2. Daytime Conifer & Cemetery Roost Checks (Saw-whet & Long-eared Owl)")
    lines.append("Look for whitewash and pellets under dense spruce, red cedar, and pine branches.")
    cemeteries = [s for s in spots if s.microhabitat == "conifer_cemetery_roost"]
    conifer_pub = [
        s
        for s in spots
        if s.microhabitat == "conifer_grove" and s.access_tier != "private_outreach_candidate"
    ]
    lines.append("- **Publicly accessible cemeteries to scan:**")
    for s in sorted(cemeteries, key=lambda x: natural_area_key(x.area)):
        lines.append(f"  - **Area {s.area}:** {s.name} (`{s.lat:.5f}, {s.lon:.5f}`)")
    lines.append("- **Top public and special-access conifer/mixed groves:**")
    for s in sorted(conifer_pub, key=lambda x: -(x.acres or 0.0))[:10]:
        lines.append(
            f"  - **Area {s.area}:** {s.name} (`{s.lat:.5f}, {s.lon:.5f}`) - {s.access_note}"
        )
    lines.append("")

    lines.append("### 3. Open-Country Watches (Snowy Owl Daytime, Short-eared Owl at Dusk)")
    lines.append(
        "Short-eared Owl hunts low over wide grass and cattail marshes during the last 45 min "
        "before dark. Snowy Owl perches on flat airport/industrial roofs, poles, and landfills."
    )
    open_areas = sorted(
        areas,
        key=lambda a: (
            area_nlcd_stats.get(a.area, {}).get("open_grass_ag_scrub_acres", 0.0)
            + 0.4 * area_nlcd_stats.get(a.area, {}).get("emergent_wetland_acres", 0.0)
        ),
        reverse=True,
    )[:8]
    for a in open_areas:
        st = area_nlcd_stats.get(a.area, {})
        lines.append(
            f"- **Area {a.area} ({area_cities.get(a.area, '')})**: "
            f"{st.get('open_grass_ag_scrub_acres', 0.0):.0f} ac open grass/ag/scrub + "
            f"{st.get('emergent_wetland_acres', 0.0):.0f} ac emergent wetland"
        )
    lines.append("")
    lines.append(f"> {AUDUBON_CREDIT}")
    lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")


def _write_circle_guide_md(
    out_path: Path,
    cfg: CircleConfig,
    areas: tuple[AreaPolygon, ...],
    area_nlcd_stats: dict[str, dict[str, float]],
    spots: list[MicrohabitatSpot],
    live_scenario: WeatherScenario,
    cold_scenario: WeatherScenario,
    live_standard: list[ScoredTarget],
    cold_standard: list[ScoredTarget],
    owl_targets: list[ScoredTarget],
    used_audubon_history: bool,
) -> None:
    public_spots = [s for s in spots if s.access_tier != "private_outreach_candidate"]
    totals: dict[str, float] = defaultdict(float)
    for stats in area_nlcd_stats.values():
        for k, v in stats.items():
            totals[k] += v

    lines: list[str] = [
        f"# {cfg.circle_name} ({cfg.circle_code}) - Microhabitat & Scouting Guide",
        "",
        f"- **Center:** `{cfg.lat:.4f}, {cfg.lon:.4f}` (15-mile diameter circle)",
    ]
    if cfg.count_date:
        lines.append(f"- **Audubon Count Date:** {cfg.count_date}")
    lines.extend(
        [
            f"- **Active Weather Forecast:** {live_scenario.label}",
            (
                "- **Species Scoring Basis:** "
                + (
                    "Effort-controlled regional Audubon CBC history (circle-recorded species only)."
                    if used_audubon_history
                    else (
                        "Habitat and weather ecological baseline "
                        "(add local Audubon CBC CSVs via --audubon-dir for historical odds ratios)."
                    )
                )
            ),
            "",
        ]
    )

    if totals.get("total_acres", 0.0) > 0:
        lines.extend(
            [
                "## Circle Habitat Mix (30m Annual NLCD)",
                (
                    f"- Conifer / mixed forest: **{totals['conifer_mixed_acres']:.0f} ac** | "
                    f"Deciduous: **{totals['deciduous_acres']:.0f} ac** | "
                    f"Woody wetland: **{totals['woody_wetland_acres']:.0f} ac**"
                ),
                (
                    f"- Emergent wetland: **{totals['emergent_wetland_acres']:.0f} ac** | "
                    f"Open grass / scrub / ag: **{totals['open_grass_ag_scrub_acres']:.0f} ac** | "
                    f"Open water: **{totals['open_water_acres']:.0f} ac**"
                ),
                "",
            ]
        )

    lines.extend(
        [
            "## What to Look For Under the Forecast",
            f"Conditioned on **{live_scenario.label}**:",
            "",
            "| Target Species | Weather Influence | Microhabitats | Field Tactic |",
            "|---|---|---|---|",
        ]
    )
    for tgt in live_standard[:14]:
        hab_txt = ", ".join(HABITAT_LABELS.get(m, m) for m in tgt.microhabitats)
        lines.append(f"| **{tgt.species}** | {tgt.weather_fit} | {hab_txt} | {tgt.tactic} |")

    lines.extend(
        [
            "",
            f"## If Conditions Turn Cold / Snowy ({cold_scenario.label})",
        ]
    )
    for tgt in cold_standard[:6]:
        hab_txt = ", ".join(HABITAT_LABELS.get(m, m) for m in tgt.microhabitats)
        lines.append(f"- **{tgt.species}** ({tgt.weather_fit}): check {hab_txt}. {tgt.tactic}.")

    lines.extend(["", "## Top Accessible Microhabitats by Type", ""])
    by_micro: dict[MicrohabitatKind, list[MicrohabitatSpot]] = defaultdict(list)
    for spot in public_spots:
        by_micro[spot.microhabitat].append(spot)

    micro_order: tuple[MicrohabitatKind, ...] = (
        "groundwater_seep",
        "south_facing_wooded_bluff",
        "warm_water_outflow",
        "conifer_cemetery_roost",
        "conifer_grove",
        "emergent_wetland",
        "open_grass_brush_edge",
        "landfill_gull_staging",
    )
    for micro in micro_order:
        items = by_micro.get(micro, [])
        if not items:
            continue
        matched = [t for t in live_standard + owl_targets if micro in t.microhabitats]
        summary = _weather_summary_for_microhabitat(micro, live_scenario, matched)
        lines.append(f"### {HABITAT_LABELS.get(micro, micro)} ({len(items)} accessible spots)")
        lines.append(f"*{summary}*")
        for s in _pick_diverse_spots(items, limit=6):
            acc_lbl = ACCESS_LABELS.get(s.access_tier, s.access_tier)
            lines.append(
                f"- **Area {s.area} - {s.name}** (`{s.lat:.5f}, {s.lon:.5f}`, {acc_lbl}): "
                f"{s.detail}. {s.access_note}."
            )
        lines.append("")

    if owl_targets:
        lines.extend(["## Winter Owl Quick Reference", ""])
        for owl in owl_targets:
            hab_txt = ", ".join(HABITAT_LABELS.get(m, m) for m in owl.microhabitats)
            lines.append(
                f"- **{owl.species}** ({owl.owl_window or 'Dawn / dusk'}): {hab_txt}. {owl.tactic}."
            )
        lines.append("")

    lines.extend(
        [
            f"*(Mapped {len(public_spots)} accessible spots and "
            f"{len(spots) - len(public_spots)} private-outreach candidates across "
            f"{len(areas)} areas.)*",
            "",
            f"> {AUDUBON_CREDIT}",
            "",
        ]
    )
    out_path.write_text("\n".join(lines), encoding="utf-8")


def run_build(
    cfg: CircleConfig,
    neo4j_uri: str | None = None,
    neo4j_user: str = "neo4j",
    neo4j_password: str | None = None,
) -> dict[str, object]:
    """Run full GIS extraction, graph build, KML export, MapLibre preview, and guides."""
    cache_dir = cfg.paths.cache_dir
    out_dir = cfg.paths.output_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    if cfg.paths.areas_geojson is not None:
        if not cfg.paths.areas_geojson.exists():
            raise ScoutDataError(f"Area boundaries file not found: {cfg.paths.areas_geojson}")
        areas, exclusion = load_areas(cfg.paths.areas_geojson)
    else:
        areas = build_default_circle_areas(cfg.lat, cfg.lon)
        exclusion = None

    unique_areas = tuple({a.area: a for a in areas}.values())
    areas_raw_json = json.dumps(areas_to_geojson(areas, exclusion))

    known_tokens = load_known_landmark_tokens(cfg.paths.area_reference_md)
    special_zones = load_special_access_zones(cfg.paths.special_access_json)
    area_cities = _parse_area_cities(cfg.paths.area_reference_md)
    bbox = (
        min(a.min_lon for a in areas),
        min(a.min_lat for a in areas),
        max(a.max_lon for a in areas),
        max(a.max_lat for a in areas),
    )

    public_polys, trail_lats, trail_lons = fetch_osm_public_access(
        cache_dir, bbox, circle_code=cfg.circle_code
    )
    dem_path = fetch_usgs_3dep_dem(
        cache_dir, bbox, width=900, height=900, circle_code=cfg.circle_code
    )
    nlcd_path = (
        cfg.paths.nlcd_tiff
        if cfg.paths.nlcd_tiff is not None and cfg.paths.nlcd_tiff.exists()
        else fetch_nlcd_geotiff(cache_dir, cfg.circle_code, bbox)
    )

    dnr_spots: list[MicrohabitatSpot] = []
    if bbox_overlaps_minnesota(bbox):
        dnr_spots = fetch_dnr_springs(
            cache_dir,
            bbox,
            areas,
            exclusion,
            known_tokens,
            public_polys,
            trail_lats,
            trail_lons,
            special_zones,
            circle_code=cfg.circle_code,
        )
    else:
        logger.info(
            "Circle %s is outside Minnesota; skipping MN DNR springs layer", cfg.circle_code
        )

    osm_spots = fetch_osm_microhabitats(
        cache_dir,
        bbox,
        areas,
        exclusion,
        known_tokens,
        public_polys,
        trail_lats,
        trail_lons,
        special_zones,
        circle_code=cfg.circle_code,
    )
    area_nlcd_stats, nlcd_spots = _extract_nlcd_spots_and_stats(
        nlcd_path, areas, exclusion, public_polys, trail_lats, trail_lons, special_zones
    )

    terrain_spots: list[MicrohabitatSpot] = []
    if dem_path is not None and nlcd_path is not None and nlcd_path.exists():
        raw_bluffs = extract_terrain_south_bluffs(dem_path, bbox, nlcd_path, areas, exclusion)
        for idx, (aid, lat, lon, acres, slope_deg, aspect_deg, micro) in enumerate(raw_bluffs):
            access_tier, access_note = classify_access(
                lat, lon, aid, micro, public_polys, trail_lats, trail_lons, special_zones
            )
            slope_val = slope_deg if slope_deg is not None else 0.0
            aspect_val = aspect_deg if aspect_deg is not None else 180.0
            terrain_spots.append(
                MicrohabitatSpot(
                    spot_id=f"3dep-bluff-a{aid}-{idx}",
                    area=aid,
                    microhabitat=micro,
                    name=f"South-facing wooded bluff ({acres:.1f} ac, {slope_val:.0f} deg)",
                    source="usgs_3dep_terrain",
                    lat=lat,
                    lon=lon,
                    acres=acres,
                    slope_deg=slope_deg,
                    aspect_deg=aspect_deg,
                    access_tier=access_tier,
                    access_note=access_note,
                    is_known_landmark=False,
                    detail=(
                        f"USGS 3DEP + NLCD forest: {acres:.1f} ac, "
                        f"slope {slope_val:.1f} deg, aspect {aspect_val:.0f} deg (S-facing)"
                    ),
                )
            )

    all_spots = _deduplicate_spots([*dnr_spots, *terrain_spots, *osm_spots, *nlcd_spots])
    code_lower = cfg.circle_code.lower()
    legacy_prof = cache_dir / "effort_adjusted_profiles.json"
    prof_cache = (
        legacy_prof
        if cfg.circle_code.upper() == "MNBL" and legacy_prof.exists()
        else cache_dir / f"effort_adjusted_profiles_{code_lower}.json"
    )
    used_audubon_history = prof_cache.exists() or (
        cfg.paths.audubon_dir is not None and cfg.paths.audubon_dir.exists()
    )
    profiles = compute_effort_adjusted_profiles(cfg, prof_cache)

    live_scenario: WeatherScenario | None = None
    if cfg.use_live_weather or cfg.paths.forecast_json is None:
        live_scenario = fetch_live_weather_forecast(
            cache_dir, cfg.circle_code, cfg.lat, cfg.lon, cfg.count_date
        )
    if live_scenario is None:
        live_scenario = _load_live_scenario(cfg.paths.forecast_json)

    cold_scenario = WeatherScenario(
        id="cold_deep_snow",
        label="Contrast Cold / Deep Snow (5 F, 8.0 in snow, 100% lakes frozen)",
        mean_temp_f=5.0,
        snow_depth_in=8.0,
        lakes_frozen_share=1.0,
    )
    scenarios = (live_scenario, cold_scenario)

    active_tiers: frozenset[SpeciesTier] = (
        frozenset({"unusual_target", "owl_guide", "boreal_irruptive"})
        if cfg.include_boreal
        else frozenset({"unusual_target", "owl_guide"})
    )
    require_hist = cfg.require_circle_history and used_audubon_history
    live_all = score_targets(
        profiles, live_scenario, active_tiers, require_circle_history=require_hist
    )
    cold_all = score_targets(
        profiles, cold_scenario, active_tiers, require_circle_history=require_hist
    )
    targets_by_scenario = {live_scenario.id: live_all, cold_scenario.id: cold_all}

    live_standard = [t for t in live_all if t.tier == "unusual_target"]
    cold_standard = [t for t in cold_all if t.tier == "unusual_target"]
    owl_targets = [t for t in live_all if t.tier == "owl_guide"]

    build_sqlite_graph(
        out_dir / f"{code_lower}_graph.sqlite",
        unique_areas,
        area_nlcd_stats,
        all_spots,
        scenarios,
        targets_by_scenario,
    )
    export_neo4j_cypher(
        out_dir / f"{code_lower}_neo4j_import.cypher",
        unique_areas,
        all_spots,
        scenarios,
        targets_by_scenario,
        circle_code=cfg.circle_code,
    )
    if neo4j_uri is not None:
        if not neo4j_password:
            raise ValueError("NEO4J_PASSWORD (or --neo4j-password) is required with --load-neo4j")
        load_into_neo4j(
            neo4j_uri,
            neo4j_user,
            neo4j_password,
            unique_areas,
            all_spots,
            scenarios,
            targets_by_scenario,
            circle_code=cfg.circle_code,
        )

    def _fmt(targets: list[ScoredTarget], micro: MicrohabitatKind, limit: int = 4) -> list[str]:
        return [
            f"{t.species} ({t.weather_fit}; {t.effort_fit})"
            for t in targets
            if micro in t.microhabitats
        ][:limit]

    def _structured_targets(micro: MicrohabitatKind) -> list[dict[str, str]]:
        matched_std = [t for t in live_standard if micro in t.microhabitats][:5]
        matched_owls = [t for t in owl_targets if micro in t.microhabitats][:3]
        return [
            {
                "species": t.species,
                "tier": t.tier,
                "weather_fit": t.weather_fit,
                "effort_fit": t.effort_fit,
                "tactic": t.tactic,
                "owl_window": t.owl_window,
            }
            for t in [*matched_std, *matched_owls]
        ]

    features: list[dict[str, object]] = []
    for s in all_spots:
        matched_all = [
            t for t in [*live_standard, *owl_targets] if s.microhabitat in t.microhabitats
        ]
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [s.lon, s.lat]},
                "properties": {
                    "id": s.spot_id,
                    "area": s.area,
                    "microhabitat": s.microhabitat,
                    "habitat_label": HABITAT_LABELS.get(
                        s.microhabitat, s.microhabitat.replace("_", " ")
                    ),
                    "name": s.name,
                    "source": s.source,
                    "acres": s.acres,
                    "slope_deg": s.slope_deg,
                    "aspect_deg": s.aspect_deg,
                    "access_tier": s.access_tier,
                    "access_label": ACCESS_LABELS.get(s.access_tier, s.access_tier),
                    "access_note": s.access_note,
                    "is_known_landmark": s.is_known_landmark,
                    "detail": s.detail,
                    "forecast_label": live_scenario.label,
                    "weather_summary": _weather_summary_for_microhabitat(
                        s.microhabitat, live_scenario, matched_all
                    ),
                    "targets": _structured_targets(s.microhabitat),
                    "dec19_mild_targets": _fmt(live_standard, s.microhabitat),
                    "cold_snow_targets": _fmt(cold_standard, s.microhabitat),
                    "owl_targets": _fmt(owl_targets, s.microhabitat, limit=5),
                },
            }
        )
    spots_geojson: dict[str, object] = {
        "type": "FeatureCollection",
        "metadata": {
            "circle_code": cfg.circle_code,
            "circle_name": cfg.circle_name,
            "forecast_label": live_scenario.label,
            "attribution": AUDUBON_CREDIT,
        },
        "features": features,
    }
    geojson_path = out_dir / f"{code_lower}_microhabitats.geojson"
    geojson_path.write_text(json.dumps(spots_geojson, indent=2), encoding="utf-8")

    kml_stats = export_kml_bundle(
        out_dir / "kml",
        cfg.circle_code,
        cfg.circle_name,
        live_scenario.label,
        unique_areas,
        all_spots,
        live_standard,
        owl_targets,
    )
    _write_map_preview_html(
        out_dir / "map_preview.html",
        areas_raw_json,
        spots_geojson,
        cfg.circle_name,
        cfg.lon,
        cfg.lat,
        live_scenario.label,
        cold_scenario.label,
    )
    circle_guide_path = out_dir / f"{code_lower}_circle_guide.md"
    _write_circle_guide_md(
        circle_guide_path,
        cfg,
        unique_areas,
        area_nlcd_stats,
        all_spots,
        live_scenario,
        cold_scenario,
        live_standard,
        cold_standard,
        owl_targets,
        used_audubon_history=used_audubon_history,
    )
    _write_area_scouting_pointers_md(
        out_dir / "area_scouting_pointers.md",
        cfg,
        unique_areas,
        area_cities,
        area_nlcd_stats,
        all_spots,
        live_scenario,
        live_all,
    )
    _write_private_outreach_md(
        out_dir / "private_land_outreach.md", cfg, unique_areas, area_cities, all_spots
    )
    _write_owl_guide_md(
        out_dir / f"{code_lower}_owl_guide.md",
        cfg,
        unique_areas,
        area_cities,
        area_nlcd_stats,
        all_spots,
        owl_targets,
    )

    return {
        "circle": cfg.circle_code,
        "circle_name": cfg.circle_name,
        "weather_scenario": live_scenario.label,
        "species_in_graph": len(live_all),
        "total_spots": len(all_spots),
        "by_source": dict(Counter(s.source for s in all_spots)),
        "by_access_tier": dict(Counter(s.access_tier for s in all_spots)),
        "kml": kml_stats,
        "circle_guide": str(circle_guide_path),
        "microhabitats_geojson": str(geojson_path),
    }
