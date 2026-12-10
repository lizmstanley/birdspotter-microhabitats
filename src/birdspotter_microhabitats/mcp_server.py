"""Read-only MCP server over the CBC microhabitat scouting knowledge graph."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from birdspotter_microhabitats.graph_store import (
    compare_scenarios_graph,
    query_area_graph,
    query_outreach_graph,
    query_owls_graph,
    query_species_graph,
)

DEFAULT_DB_PATH = Path("output/mnbl_graph.sqlite")


def _resolve_db_path() -> Path:
    env_val = os.environ.get("BIRDSPOTTER_GRAPH_DB") or os.environ.get("CBC_SCOUT_DB")
    return Path(env_val).expanduser() if env_val else DEFAULT_DB_PATH


def create_server(db_path: Path | None = None) -> MCPServer[Any]:
    """Create an MCPServer bound to a local microhabitat graph SQLite file."""
    target_db = db_path if db_path is not None else _resolve_db_path()
    mcp: MCPServer[Any] = MCPServer("birdspotter-microhabitats")

    @mcp.tool()
    def query_area_scouting(
        area: str,
        scenario: str = "dec19_2026_forecast",
        include_private: bool = False,
    ) -> str:
        """Return ranked unusual species and microhabitat spots for a single CBC area (1-24)."""
        result = query_area_graph(
            target_db,
            area=area,
            scenario_id=scenario,
            include_private=include_private,
            include_irruptives=False,
        )
        return json.dumps(result, indent=2)

    @mcp.tool()
    def query_species_habitats(species: str) -> str:
        """Return regional CBC stats, tactics, and matching circle spots for a species."""
        result = query_species_graph(target_db, species_query=species)
        return json.dumps(result, indent=2)

    @mcp.tool()
    def query_owl_guide(area: str | None = None) -> str:
        """Return winter owl profiles, timing windows, and roost or listening spots."""
        result = query_owls_graph(target_db, area=area)
        return json.dumps(result, indent=2)

    @mcp.tool()
    def query_private_outreach(area: str | None = None) -> str:
        """Return private-land outreach candidates and special-access coordinated spots."""
        result = query_outreach_graph(target_db, area=area)
        return json.dumps(result, indent=2)

    @mcp.tool()
    def compare_weather_scenarios(limit: int = 12) -> str:
        """Compare top unusual target species across the weather scenarios in the graph."""
        result = compare_scenarios_graph(target_db, limit=limit)
        return json.dumps(result, indent=2)

    return mcp


def main() -> None:
    server = create_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
