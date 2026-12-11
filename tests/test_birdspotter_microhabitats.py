"""Falsifiable tests for geometry, access tiers, circle gates, graph queries, KML, and MCP."""

from __future__ import annotations

import asyncio
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
from mcp_types import CallToolResult, TextContent

from birdspotter_microhabitats.fetchers import _stitch_relation_outer_rings, classify_access
from birdspotter_microhabitats.geo import (
    albers_to_lonlat,
    build_default_circle_areas,
    compute_slope_aspect,
    load_areas,
    lonlat_to_albers,
)
from birdspotter_microhabitats.graph_store import (
    build_sqlite_graph,
    compare_scenarios_graph,
    query_area_graph,
    query_outreach_graph,
    query_owls_graph,
    query_species_graph,
)
from birdspotter_microhabitats.kml_export import KML_NS, export_kml_bundle
from birdspotter_microhabitats.mcp_server import create_server
from birdspotter_microhabitats.models import (
    AreaPolygon,
    EffortAdjustedProfileRow,
    MicrohabitatSpot,
    PublicPolygon,
    ScoredTarget,
    ScoutDataError,
    SpecialAccessZone,
    WeatherScenario,
)
from birdspotter_microhabitats.neo4j_loader import export_neo4j_cypher
from birdspotter_microhabitats.public_sources import (
    bbox_in_conus,
    bbox_overlaps_minnesota,
    lookup_audubon_circle,
    parse_open_meteo_forecast,
)
from birdspotter_microhabitats.scoring import build_ecological_baseline_profiles, score_targets


def _sample_fixtures() -> tuple[
    AreaPolygon, WeatherScenario, list[MicrohabitatSpot], list[ScoredTarget]
]:
    area = AreaPolygon(
        area="5",
        name="Area 5",
        ring=((-93.29, 44.77), (-93.22, 44.77), (-93.22, 44.83), (-93.29, 44.83), (-93.29, 44.77)),
        min_lon=-93.29,
        max_lon=-93.22,
        min_lat=44.77,
        max_lat=44.83,
    )
    scen = WeatherScenario("dec19_2026_forecast", "Mild Forecast", 31.0, 1.0, 0.0)
    spots = [
        MicrohabitatSpot(
            spot_id="s-cem",
            area="5",
            microhabitat="conifer_cemetery_roost",
            name="Test Cemetery",
            source="osm",
            lat=44.782,
            lon=-93.271,
            acres=None,
            slope_deg=None,
            aspect_deg=None,
            access_tier="public_cemetery",
            access_note="Public cemetery roads",
            is_known_landmark=False,
            detail="OSM landuse=cemetery",
        ),
        MicrohabitatSpot(
            spot_id="s-xcel",
            area="5",
            microhabitat="groundwater_seep",
            name="Fen Spring",
            source="mn_dnr_springs",
            lat=44.805,
            lon=-93.250,
            acres=None,
            slope_deg=None,
            aspect_deg=None,
            access_tier="special_access_coordinated",
            access_note="Requires Xcel Energy permission",
            is_known_landmark=False,
            detail="MN DNR Spring (fen)",
        ),
        MicrohabitatSpot(
            spot_id="s-priv",
            area="5",
            microhabitat="groundwater_seep",
            name="Private Yard Spring",
            source="mn_dnr_springs",
            lat=44.780,
            lon=-93.280,
            acres=None,
            slope_deg=None,
            aspect_deg=None,
            access_tier="private_outreach_candidate",
            access_note="Private parcel",
            is_known_landmark=False,
            detail="MN DNR Spring (spring)",
        ),
    ]
    targets = [
        ScoredTarget(
            species="Northern Saw-whet Owl",
            tier="owl_guide",
            score=7.0,
            weather_fit="low snow 1.6x",
            effort_fit="owling 2.9x",
            mnbl_recent="2 cd / 2 cw",
            mnbl_all_time="3 cd / 4 cw",
            close_neighbor_hits=21,
            cw_miss_pct=9.2,
            tactic="Scan dense spruce and cedar roosts",
            notes="Owl",
            microhabitats=("conifer_cemetery_roost",),
            owl_window="Pre-dawn + daytime roost scan",
        ),
        ScoredTarget(
            species="Wilson's Snipe",
            tier="unusual_target",
            score=6.5,
            weather_fit="mild 1.9x",
            effort_fit="general coverage",
            mnbl_recent="4 cd / 0 cw",
            mnbl_all_time="4 cd / 0 cw",
            close_neighbor_hits=29,
            cw_miss_pct=7.3,
            tactic="Walk unfrozen spring runs",
            notes="Spring seep specialist",
            microhabitats=("groundwater_seep",),
        ),
    ]
    return area, scen, spots, targets


def test_albers_roundtrip_submeter_accuracy() -> None:
    lons = np.array([-93.2199, -93.35, -93.08], dtype=np.float64)
    lats = np.array([44.8127, 44.75, 44.91], dtype=np.float64)
    x, y = lonlat_to_albers(lons, lats)
    lons_rt, lats_rt = albers_to_lonlat(x, y)
    assert np.allclose(lons, lons_rt, atol=1e-7)
    assert np.allclose(lats, lats_rt, atol=1e-7)


@pytest.mark.parametrize(
    ("slope_dir", "expected_aspect"),
    [
        ("south", 180.0),
        ("north", 0.0),
        ("east", 90.0),
        ("west", 270.0),
    ],
    ids=["south-facing", "north-facing", "east-facing", "west-facing"],
)
def test_compute_slope_aspect_cardinal_directions(slope_dir: str, expected_aspect: float) -> None:
    rows, cols = np.meshgrid(
        np.arange(5, dtype=np.float64), np.arange(5, dtype=np.float64), indexing="ij"
    )
    if slope_dir == "south":
        dem = (4.0 - rows) * 10.0
    elif slope_dir == "north":
        dem = rows * 10.0
    elif slope_dir == "east":
        dem = (4.0 - cols) * 10.0
    else:
        dem = cols * 10.0

    slope_deg, aspect_deg = compute_slope_aspect(dem, 10.0, 10.0)
    assert slope_deg[2, 2] == pytest.approx(45.0, abs=0.1)
    got = float(aspect_deg[2, 2])
    if expected_aspect == 0.0:
        assert min(got, 360.0 - got) < 0.5
    else:
        assert got == pytest.approx(expected_aspect, abs=0.5)


def test_classify_access_separates_public_special_cemetery_and_private() -> None:
    park = PublicPolygon(
        name="Test Reserve",
        kind="nature_reserve",
        ring=((-93.30, 44.80), (-93.28, 44.80), (-93.28, 44.82), (-93.30, 44.82), (-93.30, 44.80)),
        min_lon=-93.30,
        max_lon=-93.28,
        min_lat=44.80,
        max_lat=44.82,
    )
    special = (
        SpecialAccessZone(
            name="Black Dog Lake / Xcel Energy",
            areas=("5",),
            min_lat=44.788,
            max_lat=44.822,
            min_lon=-93.285,
            max_lon=-93.223,
            note="Requires Xcel Energy permission",
        ),
    )
    empty = np.empty(0, dtype=np.float64)

    t_park, note_park = classify_access(
        44.81, -93.29, "16", "groundwater_seep", (park,), empty, empty, special
    )
    assert t_park == "public_park_or_trail"
    assert "Test Reserve" in note_park

    t_spec, note_spec = classify_access(
        44.805, -93.250, "5", "groundwater_seep", (park,), empty, empty, special
    )
    assert t_spec == "special_access_coordinated"
    assert "Xcel Energy" in note_spec

    t_cem, _ = classify_access(
        44.75, -93.15, "22", "conifer_cemetery_roost", (park,), empty, empty, special
    )
    assert t_cem == "public_cemetery"

    t_priv, _ = classify_access(
        44.75, -93.15, "22", "groundwater_seep", (park,), empty, empty, special
    )
    assert t_priv == "private_outreach_candidate"


def test_score_targets_excludes_never_seen_and_boreal_species() -> None:
    def _row(species: str, cd: int, cw: int) -> EffortAdjustedProfileRow:
        return EffortAdjustedProfileRow(
            species=species,
            mnbl_cd=cd,
            mnbl_cw=cw,
            mnbl_rec_cd=cd,
            mnbl_rec_cw=cw,
            close_neighbor_rec_cd=20,
            close_neighbor_weighted=15.0,
            near_100km_rec_cd=30,
            reg_cd=100,
            reg_cw=5,
            cw_miss_share=0.05,
            noct_odds_ratio=1.0,
            feed_odds_ratio=1.0,
            foot_odds_ratio=1.0,
            mild_odds_ratio=1.5,
            open_water_odds_ratio=1.5,
            low_snow_odds_ratio=1.5,
            top_flags={},
            median_temp_f=25.0,
            median_snow_in=2.0,
        )

    profiles = {
        "Common Raven": _row("Common Raven", 0, 0),
        "Bohemian Waxwing": _row("Bohemian Waxwing", 2, 1),
        "Snow Goose": _row("Snow Goose", 0, 0),
        "Winter Wren": _row("Winter Wren", 6, 0),
    }
    scen = WeatherScenario("mild", "Mild", 30.0, 1.0, 0.0)
    targets = score_targets(
        profiles,
        scen,
        frozenset({"unusual_target", "owl_guide"}),
        require_circle_history=True,
    )
    assert [t.species for t in targets] == ["Winter Wren"]


def test_stitch_relation_outer_rings_closes_multipolygon() -> None:
    members: list[object] = [
        {
            "type": "way",
            "role": "outer",
            "geometry": [{"lon": -93.30, "lat": 44.80}, {"lon": -93.28, "lat": 44.80}],
        },
        {
            "type": "way",
            "role": "outer",
            "geometry": [{"lon": -93.28, "lat": 44.82}, {"lon": -93.28, "lat": 44.80}],
        },
        {
            "type": "way",
            "role": "outer",
            "geometry": [
                {"lon": -93.28, "lat": 44.82},
                {"lon": -93.30, "lat": 44.82},
                {"lon": -93.30, "lat": 44.80},
            ],
        },
    ]
    rings = _stitch_relation_outer_rings(members)
    assert len(rings) == 1
    assert rings[0][0] == rings[0][-1]
    assert len(rings[0]) == 5


def test_graph_queries_cypher_kml_and_mcp_server(tmp_path: Path) -> None:
    area, scen, spots, targets = _sample_fixtures()
    db = tmp_path / "mnbl_graph.sqlite"
    build_sqlite_graph(
        db,
        (area,),
        {"5": {"open_water_acres": 100.0}},
        spots,
        (scen,),
        {scen.id: targets},
    )

    area_res = query_area_graph(db, "5", include_private=False)
    assert area_res["spot_count"] == 2
    assert area_res["scenario"] == scen.id
    sp_res = query_species_graph(db, "snipe")
    assert sp_res["species"] == "Wilson's Snipe"
    assert sp_res["matching_spots_total"] == 2
    owl_res = query_owls_graph(db, area="5")
    assert isinstance(owl_res["owls"], list) and len(owl_res["owls"]) == 1
    outreach_res = query_outreach_graph(db, area="5")
    assert isinstance(outreach_res["private_outreach_candidates"], list)
    assert len(outreach_res["private_outreach_candidates"]) == 1
    assert isinstance(outreach_res["special_access_coordinated"], list)
    assert len(outreach_res["special_access_coordinated"]) == 1
    comp_res = compare_scenarios_graph(db)
    assert scen.id in comp_res

    cypher_path = tmp_path / "import.cypher"
    export_neo4j_cypher(
        cypher_path, (area,), spots, (scen,), {scen.id: targets}, circle_code="WIMA"
    )
    cypher_text = cypher_path.read_text(encoding="utf-8")
    assert "CREATE CONSTRAINT cbc_spot_id IF NOT EXISTS" in cypher_text
    assert "WIMA:5" in cypher_text
    assert "WIMA:dec19_2026_forecast" in cypher_text
    assert "MERGE (p)-[:LOCATED_IN_AREA]->(a)" in cypher_text

    kml_dir = tmp_path / "kml"
    kml_stats = export_kml_bundle(
        kml_dir,
        "MNBL",
        "Bloomington, MN",
        scen.label,
        (area,),
        spots,
        [t for t in targets if t.tier == "unusual_target"],
        [t for t in targets if t.tier == "owl_guide"],
    )
    assert kml_stats == {"counter_spots": 2, "area_kml_files": 1, "private_outreach_spots": 1}

    ns = {"k": KML_NS}
    # Parsing locally generated test KML from tmp_path, not untrusted external XML.
    area_kml = ET.parse(kml_dir / "areas" / "area-5.kml")  # noqa: S314
    area_names = [el.text for el in area_kml.findall(".//k:Placemark/k:name", ns)]
    assert set(area_names) == {"Test Cemetery", "Fen Spring"}
    assert "Private Yard Spring" not in area_names

    priv_kml = ET.parse(kml_dir / "mnbl-private-outreach.kml")  # noqa: S314
    priv_names = [el.text for el in priv_kml.findall(".//k:Placemark/k:name", ns)]
    assert priv_names == ["Private Yard Spring"]

    mcp = create_server(db)
    tools = asyncio.run(mcp.list_tools())
    tool_names = {t.name for t in tools}
    assert {
        "query_area_scouting",
        "query_species_habitats",
        "query_owl_guide",
        "query_private_outreach",
        "compare_weather_scenarios",
    }.issubset(tool_names)

    call_res = asyncio.run(
        mcp.call_tool("query_area_scouting", {"area": "5", "include_private": False})
    )
    assert isinstance(call_res, CallToolResult)
    assert not call_res.is_error
    first_block = call_res.content[0]
    assert isinstance(first_block, TextContent)
    payload = json.loads(first_block.text)
    assert payload["spot_count"] == 2


def test_default_circle_quadrants_and_regional_bounds() -> None:
    quads = build_default_circle_areas(44.8127, -93.2199, radius_miles=7.5)
    assert [q.area for q in quads] == ["1", "2", "3", "4"]
    for q in quads:
        assert q.ring[0] == q.ring[-1]
        assert q.min_lat < 44.95 and q.max_lat > 44.68

    assert bbox_overlaps_minnesota((-93.4, 44.7, -93.0, 44.9))
    assert not bbox_overlaps_minnesota((-87.8, 41.7, -87.5, 42.0))
    assert bbox_in_conus((-87.8, 41.7, -87.5, 42.0))
    assert not bbox_in_conus((-150.0, 61.0, -149.5, 61.3))


def test_lookup_audubon_circle_and_baseline_scoring(tmp_path: Path) -> None:
    sample_list = [
        {
            "abbreviation": "MNBL",
            "circleName": "Bloomington",
            "stateProvinceId": "MN",
            "position": {"latitude": 44.8127, "longitude": -93.2199},
            "countDate": "2026-12-19",
        }
    ]
    (tmp_path / "audubon_circles.json").write_text(json.dumps(sample_list), encoding="utf-8")

    found = lookup_audubon_circle("mnbl", tmp_path)
    assert found.code == "MNBL"
    assert found.state == "MN"
    assert found.count_date == "2026-12-19"

    with pytest.raises(ScoutDataError):
        lookup_audubon_circle("ZZZZ", tmp_path)

    baseline = build_ecological_baseline_profiles()
    scen = WeatherScenario("live_forecast", "Live Forecast", 33.0, 0.5, 0.0)
    scored = score_targets(
        baseline, scen, frozenset({"unusual_target", "owl_guide"}), require_circle_history=False
    )
    assert len(scored) >= 20
    assert any(t.weather_fit != "weather-neutral" for t in scored)
    assert all(t.mnbl_recent == "n/a (baseline)" for t in scored)
    assert all(t.close_neighbor_hits == 0 for t in scored)


def test_parse_open_meteo_forecast_uses_chosen_day_snow_and_handles_null_temps() -> None:
    payload: dict[str, object] = {
        "daily": {
            "time": ["2026-12-18", "2026-12-19"],
            "temperature_2m_max": [20.0, 38.0],
            "temperature_2m_min": [10.0, 28.0],
            "snowfall_sum": [3.0, 0.0],
            "wind_speed_10m_max": [12.0, 7.0],
        },
        "hourly": {
            "time": ["2026-12-18T12:00", "2026-12-19T12:00"],
            "snow_depth": [0.25, 0.0],
        },
    }
    scen = parse_open_meteo_forecast(payload, "MNBL", target_date="2026-12-19")
    assert scen is not None
    assert scen.mean_temp_f == 33.0
    assert scen.snow_depth_in == 0.0

    bad_payload: dict[str, object] = {
        "daily": {
            "time": ["2026-12-19"],
            "temperature_2m_max": [None],
            "temperature_2m_min": [28.0],
        }
    }
    assert parse_open_meteo_forecast(bad_payload, "MNBL", target_date="2026-12-19") is None


def test_load_areas_preserves_multipolygon_components(tmp_path: Path) -> None:
    gj = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"code": "A", "name": "Split Area"},
                "geometry": {
                    "type": "MultiPolygon",
                    "coordinates": [
                        [[[-93.3, 44.8], [-93.29, 44.8], [-93.29, 44.81], [-93.3, 44.8]]],
                        [[[-93.2, 44.8], [-93.19, 44.8], [-93.19, 44.81], [-93.2, 44.8]]],
                    ],
                },
            }
        ],
    }
    p = tmp_path / "areas.geojson"
    p.write_text(json.dumps(gj), encoding="utf-8")
    areas, _ = load_areas(p)
    assert len(areas) == 2
    assert [a.area for a in areas] == ["A", "A"]
