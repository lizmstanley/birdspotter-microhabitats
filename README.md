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
- `output/mnbl/mnbl-microhabitats.json`: compact published file for web maps (public, special-access, and roadside spots only; private outreach spots excluded)
- `output/mnbl/kml/`: full-circle and per-area KML 2.2 files (public + special-access + roadside only) plus a separate private-outreach KML
- `output/mnbl/map_preview.html` and `output/mnbl/mnbl_graph.sqlite`

Pass `--areas path/to/areas.geojson` to group by your count areas and `--audubon-dir path/to/CBC_Data_Request` to add effort-controlled regional CBC historical odds ratios.

## Adapting to Your Region (AI Skill)

The national layers (`build --circle`) work out of the box across the contiguous US, but the biggest jump in usefulness comes from state and county GIS feeds (such as state groundwater spring inventories, Wildlife Management Areas, county parks, or thermal outflows), local special-access rules, and an optional Audubon CBC data download.

This repository bundles a cross-tool Agent Skill at `.agents/skills/adapt-region/SKILL.md` along with a local validator script at `.agents/skills/adapt-region/scripts/check_inputs.py` to walk through that setup:

- **Codex, Gemini CLI, Cursor, GitHub Copilot, Antigravity:** discover `.agents/skills/adapt-region/SKILL.md` and root `AGENTS.md` automatically.
- **Claude Code:** loads `CLAUDE.md` (which imports `AGENTS.md`) and reads `.agents/skills/adapt-region/SKILL.md` on demand.

### How to use the skill

1. Clone this repository and open it in your AI coding tool.
2. Ask your assistant to run the `adapt-region` skill for your circle or birding patch, for example:
   - *"Use the `adapt-region` skill to set up CBC circle `WIMA` (Madison, WI). Look for Wisconsin groundwater spring and public-land GIS feeds, and help me validate my Audubon CSV folder at `~/cbc_data/`."*
   - *"Use the `adapt-region` skill for a year-round birding patch around Duluth, MN (46.7867, -92.1005) with custom park boundaries in `my_areas.geojson`."*
3. The assistant will confirm your scope, search for up to 3 authoritative open-licensed state/county HTTPS feeds, help configure local special-access zones (escorts, utility property, gated refuges), validate your inputs, run the build, and verify that zero `private_outreach_candidate` spots appear in counter KMLs or public exports.

### Validating inputs and outputs directly

You can also run the bundled validator script yourself (uses Python's standard library only; scans the compact `Effort_Summary_Report.csv` instead of the 1+ GB `Circle_Species_Report.csv`):

```sh
# Check an Audubon CBC download folder and custom area polygons before building
python3 .agents/skills/adapt-region/scripts/check_inputs.py \
  --audubon-dir audubon/CBC_Data_Request \
  --circle MNBL \
  --areas data/circle-areas.json

# Verify built outputs have zero private-land spots in counter KML files
python3 .agents/skills/adapt-region/scripts/check_inputs.py \
  --output-dir output/mnbl
```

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

### Re-score the published file for a new forecast

The species picks and weather notes in the published file depend on the forecast, but the spots do not. `reweather` re-scores an existing published file for a CBC Forecast output file without a full rebuild. It reads only local files, makes no network calls, and needs no `cache/` directory:

```sh
uv run birdspotter-microhabitats reweather \
  --published path/to/mnbl-microhabitats.json \
  --profiles path/to/mnbl-profiles.json \
  --forecast path/to/cbc-forecast.json
```

- `--profiles` is the cache file a full build with a local Audubon download writes: `cache/effort_adjusted_profiles_<code>.json`, or `cache/effort_adjusted_profiles.json` for MNBL when that older file already exists.
- `--output` writes somewhere else; without it the command overwrites `--published`.
- `--no-require-circle-history` also scores species never recorded in the circle; the default matches MNBL.

The circle fields, spots, area stats, access notes, and attribution stay as they are. The forecast line, target species, weather notes, and each spot's links to them come from the forecast. The file carries `schemaVersion: 1`; any change that breaks its format bumps the number.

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
