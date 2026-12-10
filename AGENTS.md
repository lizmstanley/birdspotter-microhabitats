# cbc-scout-graph

## Checks

```sh
uv run ruff check
uv run ruff format --check
uv run mypy
uv run pytest
```

## Layout

- Source: `src/cbc_scout_graph/`
- Config: `config/` (`bloomington.toml`, `special_access_zones.json`)
- Tests: `tests/`, files named `test_*.py`
- Local-only data and outputs (gitignored): `audubon/`, `cache/`, `output/`

Use the liz-factory plugin's `python` and `neo4j` skills for conventions; this file wins on conflict.
