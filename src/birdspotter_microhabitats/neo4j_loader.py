"""Neo4j Community Edition Cypher exporter and parameterized driver loader."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from neo4j import GraphDatabase, ManagedTransaction

from birdspotter_microhabitats.models import (
    AreaPolygon,
    MicrohabitatSpot,
    ScoredTarget,
    WeatherScenario,
)

logger = logging.getLogger(__name__)

BATCH_SIZE = 200

CONSTRAINTS_AND_INDEXES: tuple[str, ...] = (
    "CREATE CONSTRAINT cbc_area_id IF NOT EXISTS FOR (a:Area) REQUIRE a.id IS UNIQUE",
    "CREATE CONSTRAINT cbc_species_name IF NOT EXISTS FOR (s:Species) REQUIRE s.name IS UNIQUE",
    "CREATE CONSTRAINT cbc_micro_id IF NOT EXISTS FOR (m:Microhabitat) REQUIRE m.id IS UNIQUE",
    "CREATE CONSTRAINT cbc_spot_id IF NOT EXISTS FOR (p:Spot) REQUIRE p.id IS UNIQUE",
    (
        "CREATE CONSTRAINT cbc_scenario_id IF NOT EXISTS "
        "FOR (w:WeatherScenario) REQUIRE w.id IS UNIQUE"
    ),
    "CREATE INDEX cbc_spot_access IF NOT EXISTS FOR (p:Spot) ON (p.access_tier)",
    "CREATE INDEX cbc_species_tier IF NOT EXISTS FOR (s:Species) ON (s.tier)",
)


def _prepare_payloads(
    areas: tuple[AreaPolygon, ...],
    spots: list[MicrohabitatSpot],
    scenarios: tuple[WeatherScenario, ...],
    targets_by_scenario: dict[str, list[ScoredTarget]],
    circle_code: str = "MNBL",
) -> dict[str, list[dict[str, object]]]:
    code = circle_code.strip().upper()
    seen_sp: dict[str, ScoredTarget] = {}
    pref_edges: list[dict[str, object]] = []
    scen_edges: list[dict[str, object]] = []
    micros: set[str] = set()

    for scen_id, targets in targets_by_scenario.items():
        scoped_scen = f"{code}:{scen_id}"
        for tgt in targets:
            if tgt.species not in seen_sp:
                seen_sp[tgt.species] = tgt
                for m in tgt.microhabitats:
                    micros.add(m)
                    pref_edges.append({"species": tgt.species, "micro": m})
            scen_edges.append(
                {
                    "species": tgt.species,
                    "scenario": scoped_scen,
                    "score": tgt.score,
                    "weather_fit": tgt.weather_fit,
                }
            )
    for sp in spots:
        micros.add(sp.microhabitat)

    return {
        "areas": [
            {"id": f"{code}:{a.area}", "area_code": a.area, "circle_code": code, "name": a.name}
            for a in areas
        ],
        "scenarios": [
            {
                "id": f"{code}:{s.id}",
                "circle_code": code,
                "label": s.label,
                "mean_temp_f": s.mean_temp_f,
                "snow_depth_in": s.snow_depth_in,
                "lakes_frozen_share": s.lakes_frozen_share,
            }
            for s in scenarios
        ],
        "micros": [{"id": m, "label": m.replace("_", " ")} for m in sorted(micros)],
        "species": [
            {
                "name": t.species,
                "tier": t.tier,
                "mnbl_recent": t.mnbl_recent,
                "mnbl_all_time": t.mnbl_all_time,
                "close_neighbor_hits": t.close_neighbor_hits,
                "cw_miss_pct": t.cw_miss_pct,
                "effort_fit": t.effort_fit,
                "tactic": t.tactic,
                "owl_window": t.owl_window,
            }
            for t in seen_sp.values()
        ],
        "pref_edges": pref_edges,
        "scen_edges": scen_edges,
        "spots": [
            {
                "id": f"{code}:{p.spot_id}",
                "circle_code": code,
                "area": f"{code}:{p.area}",
                "micro": p.microhabitat,
                "name": p.name,
                "source": p.source,
                "lat": p.lat,
                "lon": p.lon,
                "acres": p.acres,
                "slope_deg": p.slope_deg,
                "aspect_deg": p.aspect_deg,
                "access_tier": p.access_tier,
                "access_note": p.access_note,
                "is_known_landmark": p.is_known_landmark,
                "detail": p.detail,
            }
            for p in spots
        ],
    }


def export_neo4j_cypher(
    out_path: Path,
    areas: tuple[AreaPolygon, ...],
    spots: list[MicrohabitatSpot],
    scenarios: tuple[WeatherScenario, ...],
    targets_by_scenario: dict[str, list[ScoredTarget]],
    circle_code: str = "MNBL",
) -> None:
    """Write idempotent Neo4j Community Edition DDL and MERGE-on-key Cypher import script."""
    data = _prepare_payloads(areas, spots, scenarios, targets_by_scenario, circle_code=circle_code)
    lines: list[str] = [
        "// Neo4j Community Edition schema and import for CBC Microhabitat Graph",
        *(f"{stmt};" for stmt in CONSTRAINTS_AND_INDEXES),
        "",
    ]

    def _emit_batch(rows: list[dict[str, object]], cypher: str) -> None:
        for start in range(0, len(rows), BATCH_SIZE):
            chunk = json.dumps(rows[start : start + BATCH_SIZE], ensure_ascii=True)
            lines.append(f"WITH {chunk} AS rows")
            lines.append("UNWIND rows AS row")
            lines.append(f"{cypher};")
            lines.append("")

    _emit_batch(
        data["areas"],
        (
            "MERGE (a:Area {id: row.id}) "
            "SET a.name = row.name, a.area_code = row.area_code, a.circle_code = row.circle_code"
        ),
    )
    _emit_batch(
        data["scenarios"],
        (
            "MERGE (w:WeatherScenario {id: row.id}) "
            "SET w.circle_code = row.circle_code, w.label = row.label, "
            "w.mean_temp_f = row.mean_temp_f, "
            "w.snow_depth_in = row.snow_depth_in, w.lakes_frozen_share = row.lakes_frozen_share"
        ),
    )
    _emit_batch(data["micros"], "MERGE (m:Microhabitat {id: row.id}) SET m.label = row.label")
    _emit_batch(
        data["species"],
        (
            "MERGE (s:Species {name: row.name}) "
            "SET s.tier = row.tier, s.mnbl_recent = row.mnbl_recent, "
            "s.mnbl_all_time = row.mnbl_all_time, "
            "s.close_neighbor_hits = row.close_neighbor_hits, "
            "s.cw_miss_pct = row.cw_miss_pct, s.effort_fit = row.effort_fit, "
            "s.tactic = row.tactic, s.owl_window = row.owl_window"
        ),
    )
    _emit_batch(
        data["pref_edges"],
        (
            "MATCH (s:Species {name: row.species}), (m:Microhabitat {id: row.micro}) "
            "MERGE (s)-[:PREFERS_MICROHABITAT]->(m)"
        ),
    )
    _emit_batch(
        data["scen_edges"],
        (
            "MATCH (s:Species {name: row.species}), (w:WeatherScenario {id: row.scenario}) "
            "MERGE (s)-[r:FAVORED_IN_SCENARIO]->(w) "
            "SET r.score = row.score, r.weather_fit = row.weather_fit"
        ),
    )
    _emit_batch(
        data["spots"],
        (
            "MERGE (p:Spot {id: row.id}) "
            "SET p.circle_code = row.circle_code, p.name = row.name, p.source = row.source, "
            "p.lat = row.lat, p.lon = row.lon, p.acres = row.acres, "
            "p.slope_deg = row.slope_deg, p.aspect_deg = row.aspect_deg, "
            "p.access_tier = row.access_tier, p.access_note = row.access_note, "
            "p.is_known_landmark = row.is_known_landmark, p.detail = row.detail"
        ),
    )
    _emit_batch(
        data["spots"],
        (
            "MATCH (p:Spot {id: row.id}), (a:Area {id: row.area}), "
            "(m:Microhabitat {id: row.micro}) "
            "MERGE (p)-[:LOCATED_IN_AREA]->(a) "
            "MERGE (p)-[:HAS_MICROHABITAT]->(m)"
        ),
    )
    out_path.write_text("\n".join(lines), encoding="utf-8")


def _run_batch_tx(tx: ManagedTransaction, query: str, rows: list[dict[str, object]]) -> None:
    tx.run(query, rows=rows).consume()


def load_into_neo4j(
    uri: str,
    user: str,
    password: str,
    areas: tuple[AreaPolygon, ...],
    spots: list[MicrohabitatSpot],
    scenarios: tuple[WeatherScenario, ...],
    targets_by_scenario: dict[str, list[ScoredTarget]],
    circle_code: str = "MNBL",
) -> None:
    """Load the scouting graph into Neo4j Community Edition using parameterized batched writes."""
    data = _prepare_payloads(areas, spots, scenarios, targets_by_scenario, circle_code=circle_code)
    with GraphDatabase.driver(uri, auth=(user, password)) as driver:
        driver.verify_connectivity()
        with driver.session() as session:
            for ddl in CONSTRAINTS_AND_INDEXES:
                session.run(ddl).consume()

            steps: tuple[tuple[str, str], ...] = (
                (
                    "areas",
                    (
                        "UNWIND $rows AS row MERGE (a:Area {id: row.id}) "
                        "SET a.name = row.name, a.area_code = row.area_code, "
                        "a.circle_code = row.circle_code"
                    ),
                ),
                (
                    "scenarios",
                    (
                        "UNWIND $rows AS row MERGE (w:WeatherScenario {id: row.id}) "
                        "SET w.circle_code = row.circle_code, w.label = row.label, "
                        "w.mean_temp_f = row.mean_temp_f, "
                        "w.snow_depth_in = row.snow_depth_in, "
                        "w.lakes_frozen_share = row.lakes_frozen_share"
                    ),
                ),
                (
                    "micros",
                    (
                        "UNWIND $rows AS row MERGE (m:Microhabitat {id: row.id}) "
                        "SET m.label = row.label"
                    ),
                ),
                (
                    "species",
                    (
                        "UNWIND $rows AS row MERGE (s:Species {name: row.name}) "
                        "SET s.tier = row.tier, s.mnbl_recent = row.mnbl_recent, "
                        "s.mnbl_all_time = row.mnbl_all_time, "
                        "s.close_neighbor_hits = row.close_neighbor_hits, "
                        "s.cw_miss_pct = row.cw_miss_pct, s.effort_fit = row.effort_fit, "
                        "s.tactic = row.tactic, s.owl_window = row.owl_window"
                    ),
                ),
                (
                    "pref_edges",
                    (
                        "UNWIND $rows AS row "
                        "MATCH (s:Species {name: row.species}), (m:Microhabitat {id: row.micro}) "
                        "MERGE (s)-[:PREFERS_MICROHABITAT]->(m)"
                    ),
                ),
                (
                    "scen_edges",
                    (
                        "UNWIND $rows AS row "
                        "MATCH (s:Species {name: row.species}), "
                        "(w:WeatherScenario {id: row.scenario}) "
                        "MERGE (s)-[r:FAVORED_IN_SCENARIO]->(w) "
                        "SET r.score = row.score, r.weather_fit = row.weather_fit"
                    ),
                ),
                (
                    "spots",
                    (
                        "UNWIND $rows AS row MERGE (p:Spot {id: row.id}) "
                        "SET p.circle_code = row.circle_code, p.name = row.name, "
                        "p.source = row.source, p.lat = row.lat, "
                        "p.lon = row.lon, p.acres = row.acres, p.slope_deg = row.slope_deg, "
                        "p.aspect_deg = row.aspect_deg, p.access_tier = row.access_tier, "
                        "p.access_note = row.access_note, "
                        "p.is_known_landmark = row.is_known_landmark, p.detail = row.detail"
                    ),
                ),
                (
                    "spots",
                    (
                        "UNWIND $rows AS row "
                        "MATCH (p:Spot {id: row.id}), (a:Area {id: row.area}), "
                        "(m:Microhabitat {id: row.micro}) "
                        "MERGE (p)-[:LOCATED_IN_AREA]->(a) "
                        "MERGE (p)-[:HAS_MICROHABITAT]->(m)"
                    ),
                ),
            )

            for key, cypher in steps:
                rows = data[key]
                for start in range(0, len(rows), BATCH_SIZE):
                    chunk = rows[start : start + BATCH_SIZE]
                    session.execute_write(_run_batch_tx, cypher, chunk)

    logger.info(
        "Loaded %d spots, %d species, and %d areas into Neo4j at %s",
        len(spots),
        len(data["species"]),
        len(areas),
        uri,
    )
