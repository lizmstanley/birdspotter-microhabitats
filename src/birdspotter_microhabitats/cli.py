"""CLI entry point for building, querying, loading Neo4j, and running the MCP server."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from birdspotter_microhabitats.build import run_build
from birdspotter_microhabitats.config import build_config_for_circle, load_circle_config
from birdspotter_microhabitats.graph_store import (
    compare_scenarios_graph,
    query_area_graph,
    query_outreach_graph,
    query_owls_graph,
    query_species_graph,
)
from birdspotter_microhabitats.mcp_server import create_server
from birdspotter_microhabitats.public_sources import lookup_audubon_circle
from birdspotter_microhabitats.published import reweather_published_dataset


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(
        prog="birdspotter-microhabitats",
        description="Build and query a birding microhabitat scouting knowledge graph.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    b_parser = sub.add_parser(
        "build",
        help="Build microhabitat graph, circle guide, KML bundle, MapLibre HTML, and GeoJSON.",
    )
    b_parser.add_argument(
        "--circle",
        type=str,
        default=None,
        help="Audubon CBC circle code (for example MNBL, WIMA, ILCH) to build directly.",
    )
    b_parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to circle TOML config file (used when --circle is omitted).",
    )
    b_parser.add_argument(
        "--areas",
        type=Path,
        default=None,
        help="Optional GeoJSON area boundaries file (defaults to 4 circle quadrants).",
    )
    b_parser.add_argument(
        "--audubon-dir",
        type=Path,
        default=None,
        help="Optional local Audubon CBC CSV directory for effort-controlled regional scoring.",
    )
    b_parser.add_argument(
        "--nlcd-tiff",
        type=Path,
        default=None,
        help="Optional local NLCD 30m EPSG:5070 GeoTIFF (fetched from MRLC WCS if omitted).",
    )
    b_parser.add_argument(
        "--forecast-json",
        type=Path,
        default=None,
        help="Optional local forecast JSON (fetched live from Open-Meteo if omitted).",
    )
    b_parser.add_argument(
        "--live-weather",
        action="store_true",
        help="Force fetching a fresh Open-Meteo weather forecast instead of local forecast JSON.",
    )
    b_parser.add_argument(
        "--include-boreal",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Include or exclude boreal irruptive species (defaults by latitude).",
    )
    b_parser.add_argument("--cache-dir", type=Path, default=Path("cache"))
    b_parser.add_argument("--output-dir", type=Path, default=None)
    b_parser.add_argument(
        "--load-neo4j",
        action="store_true",
        help="Also load the graph directly into Neo4j via bolt.",
    )
    b_parser.add_argument(
        "--neo4j-uri",
        type=str,
        default=os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7688"),
    )
    b_parser.add_argument("--neo4j-user", type=str, default=os.environ.get("NEO4J_USER", "neo4j"))
    b_parser.add_argument(
        "--neo4j-password",
        type=str,
        default=os.environ.get("NEO4J_PASSWORD", "birdspotter-dev"),
    )

    q_parser = sub.add_parser("query", help="Query the local SQLite scouting graph.")
    q_parser.add_argument("--db", type=Path, default=Path("output/mnbl_graph.sqlite"))
    q_parser.add_argument("--area", type=str, help="Area number to inspect.")
    q_parser.add_argument("--species", type=str, help="Species name substring to inspect.")
    q_parser.add_argument("--owls", action="store_true", help="Return owl profiles and spots.")
    q_parser.add_argument(
        "--outreach", action="store_true", help="Return private-land and special-access spots."
    )
    q_parser.add_argument(
        "--compare-scenarios",
        action="store_true",
        help="Compare top targets across weather scenarios.",
    )
    q_parser.add_argument(
        "--scenario",
        type=str,
        default=None,
        help="Optional weather scenario ID (defaults to the graph's active forecast).",
    )
    q_parser.add_argument(
        "--public-only",
        action="store_true",
        help="Exclude private-land outreach candidates.",
    )

    r_parser = sub.add_parser(
        "reweather",
        help=(
            "Re-score a published microhabitat JSON for a CBC Forecast file "
            "(local files only, no network)."
        ),
    )
    r_parser.add_argument(
        "--published", type=Path, required=True, help="Published microhabitat JSON to read."
    )
    r_parser.add_argument(
        "--profiles",
        type=Path,
        required=True,
        help="Species profiles JSON a full build with Audubon CSVs caches in cache/.",
    )
    r_parser.add_argument(
        "--forecast", type=Path, required=True, help="CBC Forecast output JSON to score for."
    )
    r_parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Where to write the new published JSON (defaults to overwriting --published).",
    )
    r_parser.add_argument(
        "--require-circle-history",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Only score species recorded in the circle (default on, as for MNBL).",
    )

    m_parser = sub.add_parser("serve-mcp", help="Run the stdio MCP server over the local graph.")
    m_parser.add_argument("--db", type=Path, default=Path("output/mnbl_graph.sqlite"))

    args = parser.parse_args(argv)
    if args.cmd == "build":
        if args.circle:
            circle_info = lookup_audubon_circle(args.circle, args.cache_dir)
            out_dir = (
                args.output_dir
                if args.output_dir is not None
                else Path("output") / circle_info.code.lower()
            )
            cfg = build_config_for_circle(
                circle_info,
                cache_dir=args.cache_dir,
                output_dir=out_dir,
                areas_geojson=args.areas,
                audubon_dir=args.audubon_dir,
                nlcd_tiff=args.nlcd_tiff,
                forecast_json=args.forecast_json,
                include_boreal=args.include_boreal,
                use_live_weather=bool(args.live_weather or args.forecast_json is None),
            )
        else:
            config_path = (
                args.config if args.config is not None else Path("config/bloomington.local.toml")
            )
            cfg = load_circle_config(config_path)
            if args.live_weather:
                from dataclasses import replace

                cfg = replace(cfg, use_live_weather=True)

        summary = run_build(
            cfg,
            neo4j_uri=args.neo4j_uri if args.load_neo4j else None,
            neo4j_user=args.neo4j_user,
            neo4j_password=args.neo4j_password,
        )
        sys.stdout.write(json.dumps(summary, indent=2) + "\n")
        return 0

    if args.cmd == "reweather":
        summary = reweather_published_dataset(
            args.published,
            args.profiles,
            args.forecast,
            args.output if args.output is not None else args.published,
            require_circle_history=args.require_circle_history,
        )
        sys.stdout.write(json.dumps(summary, indent=2) + "\n")
        return 0

    if args.cmd == "serve-mcp":
        server = create_server(args.db)
        server.run(transport="stdio")
        return 0

    if args.compare_scenarios:
        res = compare_scenarios_graph(args.db)
    elif args.owls:
        res = query_owls_graph(args.db, area=args.area)
    elif args.outreach:
        res = query_outreach_graph(args.db, area=args.area)
    elif args.area:
        res = query_area_graph(
            args.db,
            args.area,
            args.scenario,
            include_private=not args.public_only,
            include_irruptives=False,
        )
    elif args.species:
        res = query_species_graph(args.db, args.species)
    else:
        q_parser.error("Specify --area, --species, --owls, --outreach, or --compare-scenarios.")
        return 2

    sys.stdout.write(json.dumps(res, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
