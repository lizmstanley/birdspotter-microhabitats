# birdspotter-microhabitats

A local microhabitat knowledge graph, MCP server, and KML generator for birding and Christmas Bird Counts.

Given area polygons, 30m NLCD land cover, USGS 3DEP terrain elevation and aspect, state groundwater springs, OpenStreetMap features, and regional bird observation history, `birdspotter-microhabitats` identifies fine-grained birding microhabitats (springs, south-facing wooded bluffs, conifer roosts, cemeteries, emergent marshes, warm-water outflows), classifies public vs. special-access vs. private-land outreach spots, matches weather-conditioned target species and owls, and exports KML files ready for map tools such as Birdspotter / CBC Scout.

Bloomington, MN (Audubon CBC circle `MNBL`) is included as the first configured example and adapter.

## What it builds

- **Knowledge graph (SQLite + Neo4j Community):** Typed nodes (`Area`, `Spot`, `Microhabitat`, `Species`, `WeatherScenario`) and directed relationships (`LOCATED_IN_AREA`, `HAS_MICROHABITAT`, `PREFERS_MICROHABITAT`, `FAVORED_IN_SCENARIO`).
- **MCP server (`birdspotter-microhabitats-mcp`):** Read-only stdio MCP tools (`query_area_scouting`, `query_species_habitats`, `query_owl_guide`, `query_private_outreach`, `compare_weather_scenarios`).
- **KML 2.2 bundle for Birdspotter / CBC Scout:**
  - `output/kml/<region>-scouting.kml`: full-region public, special-access, and roadside pointers organized by area (private parcels excluded).
  - `output/kml/areas/area-<N>.kml`: one KML per area grouped by access tier.
  - `output/kml/<region>-private-outreach.kml`: separate coordinator-only KML for landowner permission or feeder recruitment.
- **Interactive MapLibre preview and guides:** `output/map_preview.html`, `output/area_scouting_pointers.md`, `output/<region>_owl_guide.md`, and `output/private_land_outreach.md`.

## Quick Start (Any CBC Circle by ID)

Run a full microhabitat build and guide directly from an Audubon CBC circle code (no config file required):

```sh
uv sync
uv run birdspotter-microhabitats build --circle MNBL
```

That looks up the circle's coordinates and count date, fetches public GIS layers appropriate for the location (MRLC Annual NLCD 30m land cover in CONUS, USGS 3DEP terrain slope/aspect, OpenStreetMap parks/trails/habitats, and MN DNR springs when inside Minnesota), pulls the live Open-Meteo weather forecast for that circle, and writes:

- `output/mnbl/mnbl_circle_guide.md`: unified guide covering what to look for, where, and under what weather conditions
- `output/mnbl/mnbl_microhabitats.geojson`: enriched point layer ready to import into CBC Circle Manager (`birdspotter`)
- `output/mnbl/kml/`: full-circle and per-area KML 2.2 files (public + special-access + roadside only) plus a separate private-outreach KML
- `output/mnbl/map_preview.html` and `output/mnbl/mnbl_graph.sqlite`

Pass `--areas path/to/areas.geojson` to group by your count areas and `--audubon-dir path/to/CBC_Data_Request` to add effort-controlled regional CBC historical odds ratios.

## Adapting to Your Region (AI Skill)

This repository includes a cross-tool Agent Skill at `.agents/skills/adapt-region/SKILL.md` (with a local validator at `.agents/skills/adapt-region/scripts/check_inputs.py`) to help you discover state/county GIS feeds (such as groundwater springs, public land parcels, or thermal outflows), configure local special-access rules, and validate an optional Audubon CBC data download.

- **Codex, Gemini CLI, Cursor, GitHub Copilot, Antigravity:** discovers `.agents/skills/adapt-region/SKILL.md` and root `AGENTS.md` automatically.
- **Claude Code:** loads `CLAUDE.md` (which imports `AGENTS.md`) and points to `.agents/skills/adapt-region/SKILL.md` on demand.

Ask your coding assistant to use the `adapt-region` skill for your CBC circle code or birding area.

## Custom Config Setup

```sh
cp config/bloomington.example.toml config/bloomington.local.toml
```

Edit `config/bloomington.local.toml` (gitignored) to point to your local area polygons, NLCD GeoTIFF, optional forecast JSON, and regional species history (for example an Audubon CBC download).

### Build from config

```sh
uv run birdspotter-microhabitats build --config config/bloomington.local.toml
```

### Load into local Neo4j (optional)

```sh
docker compose up -d --wait
uv run birdspotter-microhabitats build --config config/bloomington.local.toml --load-neo4j
```

Neo4j Browser listens on `http://127.0.0.1:7475` and Bolt on `bolt://127.0.0.1:7688` (configurable via `NEO4J_HTTP_PORT`, `NEO4J_BOLT_PORT`, and `NEO4J_PASSWORD`).

### Query via CLI or MCP

```sh
uv run birdspotter-microhabitats query --area 17 --public-only
uv run birdspotter-microhabitats query --species "saw-whet"
uv run birdspotter-microhabitats query --owls --area 7
uv run birdspotter-microhabitats query --outreach --area 21
uv run birdspotter-microhabitats query --compare-scenarios
```

Run the stdio MCP server (point `BIRDSPOTTER_GRAPH_DB` to your built SQLite graph):

```sh
BIRDSPOTTER_GRAPH_DB=output/mnbl_graph.sqlite uv run birdspotter-microhabitats-mcp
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
