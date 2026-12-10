# cbc-scout-graph

A local knowledge graph, MCP server, and KML generator for Christmas Bird Count (CBC) microhabitat scouting.

Given a count circle's area polygons, regional Audubon CBC history, 30m NLCD land cover, USGS 3DEP terrain elevation/aspect, MN DNR groundwater springs, and OpenStreetMap features, `cbc-scout-graph` matches weather-conditioned unusual species and winter owls to specific microhabitats inside each sector, tags public vs. special-access vs. private-land outreach spots, and exports KML files ready for CBC Scout.

## What it builds

- **Knowledge graph (SQLite + Neo4j Community):** Typed nodes (`Area`, `Spot`, `Microhabitat`, `Species`, `WeatherScenario`) and directed relationships (`LOCATED_IN_AREA`, `HAS_MICROHABITAT`, `PREFERS_MICROHABITAT`, `FAVORED_IN_SCENARIO`).
- **MCP server (`cbc-scout-mcp`):** Read-only stdio MCP tools (`query_area_scouting`, `query_species_habitats`, `query_owl_guide`, `query_private_outreach`, `compare_weather_scenarios`).
- **KML 2.2 bundle for CBC Scout:**
  - `output/kml/<circle>-scouting.kml`: full-circle public, special-access, and roadside pointers organized by area (private parcels excluded).
  - `output/kml/areas/area-<N>.kml`: one KML per area grouped by access tier.
  - `output/kml/<circle>-private-outreach.kml`: separate coordinator-only KML for landowner permission or feeder recruitment.
- **Interactive MapLibre preview & guides:** `output/map_preview.html`, `output/area_scouting_pointers.md`, `output/<circle>_owl_guide.md`, and `output/private_land_outreach.md`.

## Setup

```sh
uv sync
cp config/bloomington.example.toml config/bloomington.local.toml
```

Edit `config/bloomington.local.toml` (gitignored) to point to your local Audubon CBC download, circle GeoJSON, NLCD GeoTIFF, and optional forecast JSON.

### Build locally

```sh
uv run cbc-scout-graph build --config config/bloomington.local.toml
```

### Load into local Neo4j (optional)

```sh
docker compose up -d --wait
uv run cbc-scout-graph build --config config/bloomington.local.toml --load-neo4j
```

Neo4j Browser listens on `http://127.0.0.1:7475` and Bolt on `bolt://127.0.0.1:7688` (configurable via `NEO4J_HTTP_PORT`, `NEO4J_BOLT_PORT`, and `NEO4J_PASSWORD`).

### Query via CLI or MCP

```sh
uv run cbc-scout-graph query --area 17 --public-only
uv run cbc-scout-graph query --species "saw-whet"
uv run cbc-scout-graph query --owls --area 7
uv run cbc-scout-graph query --outreach --area 21
uv run cbc-scout-graph query --compare-scenarios
```

Run the stdio MCP server (point `CBC_SCOUT_DB` to your built SQLite graph):

```sh
CBC_SCOUT_DB=output/mnbl_graph.sqlite uv run cbc-scout-mcp
```

## Checks

```sh
uv run ruff check
uv run ruff format --check
uv run mypy
uv run pytest
```

## Data and Attribution

Raw Audubon CBC files, local caches, and generated databases are gitignored and stay on your machine. Audubon's terms of use apply to any CBC data you load or derive outputs from:

> CBC data assets are provided by the National Audubon Society and through the generous efforts of Birds Canada and countless volunteers across the Western Hemisphere.
