"""CLI entry point for building, querying, loading Neo4j, and running the MCP server."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from birdspotter_microhabitats.build import run_build
from birdspotter_microhabitats.config import load_circle_config
from birdspotter_microhabitats.graph_store import (
    compare_scenarios_graph,
    query_area_graph,
    query_outreach_graph,
    query_owls_graph,
    query_species_graph,
)
from birdspotter_microhabitats.mcp_server import create_server


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(
        prog="birdspotter-microhabitats",
        description="Build and query a birding microhabitat scouting knowledge graph.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    b_parser = sub.add_parser(
        "build", help="Build SQLite graph, Neo4j Cypher, KML bundle, MapLibre HTML, and guides."
    )
    b_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/bloomington.local.toml"),
        help="Path to circle TOML config file.",
    )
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
        default="dec19_2026_forecast",
        choices=("dec19_2026_forecast", "cold_deep_snow", "mild_open_winter"),
    )
    q_parser.add_argument(
        "--public-only",
        action="store_true",
        help="Exclude private-land outreach candidates.",
    )

    m_parser = sub.add_parser("serve-mcp", help="Run the stdio MCP server over the local graph.")
    m_parser.add_argument("--db", type=Path, default=Path("output/mnbl_graph.sqlite"))

    args = parser.parse_args(argv)
    if args.cmd == "build":
        cfg = load_circle_config(args.config)
        summary = run_build(
            cfg,
            neo4j_uri=args.neo4j_uri if args.load_neo4j else None,
            neo4j_user=args.neo4j_user,
            neo4j_password=args.neo4j_password,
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
