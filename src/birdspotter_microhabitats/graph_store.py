"""Local SQLite knowledge graph store and read-only query functions."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from birdspotter_microhabitats.models import (
    AreaPolygon,
    MicrohabitatSpot,
    ScoredTarget,
    WeatherScenario,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS nodes (
    node_id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    name TEXT NOT NULL,
    props_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edges (
    src_id TEXT NOT NULL,
    rel_type TEXT NOT NULL,
    dst_id TEXT NOT NULL,
    props_json TEXT NOT NULL,
    PRIMARY KEY (src_id, rel_type, dst_id)
);

CREATE INDEX IF NOT EXISTS idx_nodes_label ON nodes(label);
CREATE INDEX IF NOT EXISTS idx_edges_src_rel ON edges(src_id, rel_type);
CREATE INDEX IF NOT EXISTS idx_edges_dst_rel ON edges(dst_id, rel_type);
"""


def build_sqlite_graph(
    db_path: Path,
    areas: tuple[AreaPolygon, ...],
    area_nlcd_stats: dict[str, dict[str, float]],
    spots: list[MicrohabitatSpot],
    scenarios: tuple[WeatherScenario, ...],
    targets_by_scenario: dict[str, list[ScoredTarget]],
) -> None:
    """Create a fresh SQLite knowledge graph with typed nodes and directed relationships."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)

        node_rows: list[tuple[str, str, str, str]] = []
        edge_rows: list[tuple[str, str, str, str]] = []
        seen_micros: set[str] = set()
        seen_species: set[str] = set()

        for area in areas:
            node_rows.append(
                (
                    f"area:{area.area}",
                    "Area",
                    area.name,
                    json.dumps(
                        {
                            "area": area.area,
                            "nlcd_stats": area_nlcd_stats.get(area.area, {}),
                        }
                    ),
                )
            )

        for scen in scenarios:
            node_rows.append(
                (
                    f"scenario:{scen.id}",
                    "WeatherScenario",
                    scen.label,
                    json.dumps(
                        {
                            "id": scen.id,
                            "mean_temp_f": scen.mean_temp_f,
                            "snow_depth_in": scen.snow_depth_in,
                            "lakes_frozen_share": scen.lakes_frozen_share,
                        }
                    ),
                )
            )

        for scen_id, targets in targets_by_scenario.items():
            for tgt in targets:
                sp_id = f"species:{tgt.species}"
                if sp_id not in seen_species:
                    seen_species.add(sp_id)
                    node_rows.append(
                        (
                            sp_id,
                            "Species",
                            tgt.species,
                            json.dumps(
                                {
                                    "tier": tgt.tier,
                                    "mnbl_recent": tgt.mnbl_recent,
                                    "mnbl_all_time": tgt.mnbl_all_time,
                                    "close_neighbor_hits": tgt.close_neighbor_hits,
                                    "cw_miss_pct": tgt.cw_miss_pct,
                                    "effort_fit": tgt.effort_fit,
                                    "tactic": tgt.tactic,
                                    "notes": tgt.notes,
                                    "owl_window": tgt.owl_window,
                                }
                            ),
                        )
                    )
                    for micro in tgt.microhabitats:
                        seen_micros.add(micro)
                        edge_rows.append((sp_id, "PREFERS_MICROHABITAT", f"micro:{micro}", "{}"))
                edge_rows.append(
                    (
                        sp_id,
                        "FAVORED_IN_SCENARIO",
                        f"scenario:{scen_id}",
                        json.dumps({"score": tgt.score, "weather_fit": tgt.weather_fit}),
                    )
                )

        for spot in spots:
            seen_micros.add(spot.microhabitat)
            spot_node_id = f"spot:{spot.spot_id}"
            node_rows.append(
                (
                    spot_node_id,
                    "Spot",
                    spot.name,
                    json.dumps(
                        {
                            "spot_id": spot.spot_id,
                            "area": spot.area,
                            "microhabitat": spot.microhabitat,
                            "name": spot.name,
                            "source": spot.source,
                            "lat": spot.lat,
                            "lon": spot.lon,
                            "acres": spot.acres,
                            "slope_deg": spot.slope_deg,
                            "aspect_deg": spot.aspect_deg,
                            "access_tier": spot.access_tier,
                            "access_note": spot.access_note,
                            "is_known_landmark": spot.is_known_landmark,
                            "detail": spot.detail,
                        }
                    ),
                )
            )
            edge_rows.append((spot_node_id, "LOCATED_IN_AREA", f"area:{spot.area}", "{}"))
            edge_rows.append((spot_node_id, "HAS_MICROHABITAT", f"micro:{spot.microhabitat}", "{}"))

        for micro_id in sorted(seen_micros):
            node_rows.append(
                (
                    f"micro:{micro_id}",
                    "Microhabitat",
                    micro_id.replace("_", " "),
                    json.dumps({"id": micro_id}),
                )
            )

        conn.executemany(
            "INSERT OR REPLACE INTO nodes(node_id, label, name, props_json) VALUES (?, ?, ?, ?)",
            node_rows,
        )
        conn.executemany(
            "INSERT OR REPLACE INTO edges(src_id, rel_type, dst_id, props_json) "
            "VALUES (?, ?, ?, ?)",
            edge_rows,
        )
        conn.commit()


def _resolve_active_scenario(conn: sqlite3.Connection, scenario_id: str | None) -> str:
    if scenario_id:
        return scenario_id
    rows = conn.execute(
        "SELECT node_id FROM nodes WHERE label = 'WeatherScenario' ORDER BY node_id"
    ).fetchall()
    scenario_ids = [str(r[0]).removeprefix("scenario:") for r in rows]
    for candidate in scenario_ids:
        if candidate != "cold_deep_snow":
            return candidate
    return scenario_ids[0] if scenario_ids else "live_forecast"


def query_area_graph(
    db_path: Path,
    area: str,
    scenario_id: str | None = None,
    include_private: bool = True,
    include_irruptives: bool = False,
) -> dict[str, object]:
    """Traverse Spot -> Area, Spot -> Microhabitat <- Species -> WeatherScenario for one area."""
    with sqlite3.connect(db_path) as conn:
        resolved_scenario = _resolve_active_scenario(conn, scenario_id)
        area_row = conn.execute(
            "SELECT name, props_json FROM nodes WHERE node_id = ?", (f"area:{area}",)
        ).fetchone()
        if area_row is None:
            return {"error": f"Unknown area: {area}"}

        spot_rows = conn.execute(
            """
            SELECT n.props_json
            FROM edges e
            JOIN nodes n ON n.node_id = e.src_id
            WHERE e.rel_type = 'LOCATED_IN_AREA' AND e.dst_id = ?
            """,
            (f"area:{area}",),
        ).fetchall()

        spots = [json.loads(r[0]) for r in spot_rows]
        if not include_private:
            spots = [s for s in spots if s["access_tier"] != "private_outreach_candidate"]

        area_micros = {s["microhabitat"] for s in spots}
        species_rows = conn.execute(
            """
            SELECT s.name, s.props_json, fs.props_json, pm.dst_id
            FROM edges fs
            JOIN nodes s ON s.node_id = fs.src_id
            JOIN edges pm ON pm.src_id = s.node_id AND pm.rel_type = 'PREFERS_MICROHABITAT'
            WHERE fs.rel_type = 'FAVORED_IN_SCENARIO' AND fs.dst_id = ?
            """,
            (f"scenario:{resolved_scenario}",),
        ).fetchall()

    sp_map: dict[str, dict[str, object]] = {}
    for sp_name, sp_props_s, scen_props_s, micro_node_id in species_rows:
        sp_props = json.loads(sp_props_s)
        if sp_props["tier"] == "boreal_irruptive" and not include_irruptives:
            continue
        micro = micro_node_id.removeprefix("micro:")
        if micro not in area_micros:
            continue
        if sp_name not in sp_map:
            scen_props = json.loads(scen_props_s)
            sp_map[sp_name] = {
                "species": sp_name,
                "tier": sp_props["tier"],
                "score": scen_props["score"],
                "weather_fit": scen_props["weather_fit"],
                "effort_fit": sp_props["effort_fit"],
                "mnbl_recent": sp_props["mnbl_recent"],
                "mnbl_all_time": sp_props.get("mnbl_all_time", ""),
                "tactic": sp_props["tactic"],
                "matched_microhabitats": [],
            }
        matched = sp_map[sp_name]["matched_microhabitats"]
        if isinstance(matched, list) and micro not in matched:
            matched.append(micro)

    ranked_species = sorted(
        sp_map.values(),
        key=lambda x: float(x["score"]) if isinstance(x["score"], (int, float)) else 0.0,
        reverse=True,
    )
    return {
        "area": area,
        "area_name": area_row[0],
        "nlcd_stats": json.loads(area_row[1]).get("nlcd_stats", {}),
        "scenario": resolved_scenario,
        "spot_count": len(spots),
        "ranked_species": ranked_species[:15],
        "spots": spots,
    }


def query_species_graph(db_path: Path, species_query: str) -> dict[str, object]:
    """Traverse Species -> Microhabitat <- Spot -> Area for a species name substring."""
    with sqlite3.connect(db_path) as conn:
        match = conn.execute(
            (
                "SELECT node_id, name, props_json FROM nodes "
                "WHERE label = 'Species' AND lower(name) LIKE ? LIMIT 1"
            ),
            (f"%{species_query.lower()}%",),
        ).fetchone()
        if match is None:
            return {"error": f"No species matching '{species_query}'"}
        sp_id, sp_name, sp_props_s = match
        micros = [
            r[0].removeprefix("micro:")
            for r in conn.execute(
                "SELECT dst_id FROM edges WHERE src_id = ? AND rel_type = 'PREFERS_MICROHABITAT'",
                (sp_id,),
            ).fetchall()
        ]
        scen_rows = conn.execute(
            "SELECT dst_id, props_json FROM edges "
            "WHERE src_id = ? AND rel_type = 'FAVORED_IN_SCENARIO'",
            (sp_id,),
        ).fetchall()
        spot_rows = conn.execute(
            """
            SELECT p.props_json
            FROM edges pm
            JOIN edges hm ON hm.dst_id = pm.dst_id AND hm.rel_type = 'HAS_MICROHABITAT'
            JOIN nodes p ON p.node_id = hm.src_id
            WHERE pm.src_id = ? AND pm.rel_type = 'PREFERS_MICROHABITAT'
            """,
            (sp_id,),
        ).fetchall()

    spots = [json.loads(r[0]) for r in spot_rows]
    seen_ids: set[str] = set()
    uniq_spots: list[dict[str, object]] = []
    for s in spots:
        sid = str(s["spot_id"])
        if sid not in seen_ids:
            seen_ids.add(sid)
            uniq_spots.append(s)

    return {
        "species": sp_name,
        "profile": json.loads(sp_props_s),
        "microhabitats": micros,
        "scenarios": {r[0].removeprefix("scenario:"): json.loads(r[1]) for r in scen_rows},
        "matching_spots_total": len(uniq_spots),
        "public_spots": [s for s in uniq_spots if s["access_tier"] != "private_outreach_candidate"][
            :20
        ],
        "private_outreach_spots": [
            s for s in uniq_spots if s["access_tier"] == "private_outreach_candidate"
        ][:15],
    }


def query_owls_graph(db_path: Path, area: str | None = None) -> dict[str, object]:
    """Return owl profiles and matching roost/listening spots (optionally filtered to one area)."""
    with sqlite3.connect(db_path) as conn:
        owl_rows = conn.execute(
            "SELECT node_id, name, props_json FROM nodes WHERE label = 'Species'"
        ).fetchall()
        owls: list[dict[str, object]] = []
        owl_micros: set[str] = set()
        for sp_id, name, props_s in owl_rows:
            props = json.loads(props_s)
            if props.get("tier") != "owl_guide":
                continue
            micros = [
                r[0].removeprefix("micro:")
                for r in conn.execute(
                    "SELECT dst_id FROM edges "
                    "WHERE src_id = ? AND rel_type = 'PREFERS_MICROHABITAT'",
                    (sp_id,),
                ).fetchall()
            ]
            owl_micros.update(micros)
            owls.append({"species": name, "microhabitats": micros, **props})

        spot_rows = conn.execute("SELECT props_json FROM nodes WHERE label = 'Spot'").fetchall()

    spots = [json.loads(r[0]) for r in spot_rows]
    matched_spots = [
        s for s in spots if s["microhabitat"] in owl_micros and (area is None or s["area"] == area)
    ]
    return {
        "area": area or "all",
        "owls": owls,
        "public_and_special_spots": [
            s for s in matched_spots if s["access_tier"] != "private_outreach_candidate"
        ][:30],
        "private_outreach_spots": [
            s for s in matched_spots if s["access_tier"] == "private_outreach_candidate"
        ][:15],
    }


def query_outreach_graph(db_path: Path, area: str | None = None) -> dict[str, object]:
    """Return private-land microhabitat outreach candidates and special-access coordinated spots."""
    with sqlite3.connect(db_path) as conn:
        spot_rows = conn.execute("SELECT props_json FROM nodes WHERE label = 'Spot'").fetchall()
    spots = [json.loads(r[0]) for r in spot_rows]
    if area is not None:
        spots = [s for s in spots if s["area"] == area]
    return {
        "area": area or "all",
        "private_outreach_candidates": [
            s for s in spots if s["access_tier"] == "private_outreach_candidate"
        ],
        "special_access_coordinated": [
            s for s in spots if s["access_tier"] == "special_access_coordinated"
        ],
    }


def compare_scenarios_graph(db_path: Path, limit: int = 12) -> dict[str, object]:
    """Compare top ranked unusual targets across every WeatherScenario in the graph."""
    with sqlite3.connect(db_path) as conn:
        scen_rows = conn.execute(
            "SELECT node_id, name, props_json FROM nodes WHERE label = 'WeatherScenario'"
        ).fetchall()
        out: dict[str, object] = {}
        for scen_node_id, label, props_s in scen_rows:
            scen_id = scen_node_id.removeprefix("scenario:")
            sp_rows = conn.execute(
                """
                SELECT s.name, s.props_json, e.props_json
                FROM edges e
                JOIN nodes s ON s.node_id = e.src_id
                WHERE e.rel_type = 'FAVORED_IN_SCENARIO' AND e.dst_id = ?
                """,
                (scen_node_id,),
            ).fetchall()
            ranked: list[dict[str, object]] = []
            for name, sp_s, e_s in sp_rows:
                sp_p = json.loads(sp_s)
                if sp_p.get("tier") != "unusual_target":
                    continue
                ep = json.loads(e_s)
                ranked.append(
                    {
                        "species": name,
                        "score": ep["score"],
                        "weather_fit": ep["weather_fit"],
                        "effort_fit": sp_p["effort_fit"],
                        "mnbl_recent": sp_p["mnbl_recent"],
                        "mnbl_all_time": sp_p.get("mnbl_all_time", ""),
                    }
                )
            ranked.sort(
                key=lambda x: float(x["score"]) if isinstance(x["score"], (int, float)) else 0.0,
                reverse=True,
            )
            out[scen_id] = {
                "label": label,
                "conditions": json.loads(props_s),
                "top_targets": ranked[:limit],
            }
    return out
