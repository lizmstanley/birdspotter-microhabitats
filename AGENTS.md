# birdspotter-microhabitats

Python CLI, SQLite/Neo4j microhabitat knowledge graph, stdio MCP server, and KML/GeoJSON exporter for birding and Christmas Bird Counts. See `README.md` for end-user setup and usage.

## Commands

| Command | Purpose / notes |
| --- | --- |
| `uv run ruff check` | Lint `src/` and `tests/` (pass `.agents/skills/adapt-region/scripts/check_inputs.py` explicitly when editing it) |
| `uv run ruff format --check` | Check formatting |
| `uv run mypy` | Strict typecheck on `src/` and `tests/` |
| `uv run pytest` | Unit tests (offline, no network or Neo4j required) |
| `uv run birdspotter-microhabitats build --circle <CODE>` | Network build from public GIS + Open-Meteo; writes `output/<code-lower>/` |
| `uv run birdspotter-microhabitats build --config config/<name>.local.toml` | Custom build; add `--load-neo4j` with Docker Neo4j on Bolt `127.0.0.1:7688` |
| `uv run birdspotter-microhabitats reweather --published <JSON> --profiles <JSON> --forecast <JSON>` | Re-score a published microhabitat file for a CBC Forecast file; local files only, no network or `cache/` |
| `uv run birdspotter-microhabitats query --db <SQLITE> --area <N> --public-only` | Query built SQLite graph (`--species`, `--owls`, `--outreach`, `--compare-scenarios`) |
| `python3 .agents/skills/adapt-region/scripts/check_inputs.py ...` | Validate local Audubon CSVs, area GeoJSON, TOML config, or built outputs |

## Layout

- `src/birdspotter_microhabitats/`: package source (`public_sources.py` for circle/NLCD/Open-Meteo, `fetchers.py` for DEM/OSM/state springs, `scoring.py` for regional CBC odds ratios, `build.py` for graph and exports, `published.py` for the compact published JSON and `reweather`, `mcp_server.py` for stdio MCP).
- `config/`: tracked `bloomington.example.toml` and `special_access_zones.json`; copy to gitignored `config/*.local.toml` for local paths.
- `.agents/skills/adapt-region/`: cross-agent skill (`SKILL.md` and `scripts/check_inputs.py`) for adding a new CBC circle, region, local GIS source, or Audubon CBC download.
- `tests/`: pytest suite (`test_*.py`).
- Gitignored local data and artifacts: `audubon/`, `cache/`, `output/`.

## Rules and invariants

- Never include `private_outreach_candidate` spots in counter KML files (`*-scouting.kml`, `kml/areas/*.kml`) or any public web export; keep them in the separate coordinator-only outreach outputs.
- The compact published JSON (`<code>-microhabitats.json`) carries `schemaVersion`; bump it in `published.py` on any change that breaks the format, since the Bloomington CBC site and CBC Scout reject versions they do not know.
- Raw Audubon CBC CSVs must stay local and gitignored (`audubon/`), never committed or redistributed; derived guides and web pages must keep the Audubon attribution line.
- Every public GIS fetcher in `fetchers.py` and `public_sources.py` must validate `https://` URLs and key cached responses by bounding box (`bbox_cache_tag`) so builds for different circles never collide in `cache/`.
- When adapting a new CBC circle, birding region, local GIS feed, or Audubon CBC download, read `.agents/skills/adapt-region/SKILL.md`.

## CI

`.github/workflows/ci.yml` runs `uv sync --locked`, `uv run ruff check`, `uv run ruff format --check`, `uv run mypy`, and `uv run pytest` on pushes to `main` and pull requests.
