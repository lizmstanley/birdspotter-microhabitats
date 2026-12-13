---
name: adapt-region
description: Adapt birdspotter-microhabitats to a new CBC circle or birding patch (local GIS feeds, access rules, Audubon CSVs).
metadata:
  version: "1.0.0"
---

# Adapt birdspotter-microhabitats to a new region

Configure, enrich, and validate `birdspotter-microhabitats` for a new CBC circle or year-round birding patch.

## 1. Confirm scope

Ask only for what is missing:

- Target: US CBC circle code (e.g., `WIMA`) or patch name + center lat/lon + state/province.
- Season focus: CBC winter count, year-round birding, or both.
- Existing local files: area polygons GeoJSON, NLCD GeoTIFF, or Audubon CBC CSV folder.
- Local access rules: utility sites, airport escorts, refuge check-in gates, or private areas.

## 2. Discover local GIS sources (beyond the CONUS baseline)

In CONUS, `build --circle` already fetches Annual NLCD 30m, USGS 3DEP DEM, OpenStreetMap, Open-Meteo, and MN DNR springs (inside MN). Do not re-fetch those.

Search for up to 3 authoritative, open-licensed HTTPS feeds (ArcGIS REST, GeoJSON, WFS) for the target state/county:

- **Groundwater springs / seeps** (especially valuable in freezing-winter states where springs stay open).
- **Public land boundaries** (PAD-US, state WMAs, county parks) to sharpen public vs. private classification.
- **Warm-water outflows and staging sites** (power plants, wastewater outfalls, lake aerators, landfills).
- **Biome-specific habitats** outside the Upper Midwest (coastal jetties, mudflats, riparian canyons, vernal pools, talus).

Inspect one sample feature before coding. Wire new fetchers in `src/birdspotter_microhabitats/fetchers.py` (following the HTTPS and bbox-cache rules in `AGENTS.md`). Save local access zones in a gitignored `config/<region>_special_access.json` matching `config/special_access_zones.json`.

## 3. Validate an optional Audubon CBC download

1. Request URL if the user does not have files yet: `https://www.audubon.org/community-science/christmas-bird-count/explore-christmas-bird-count-data`.
2. Validate without reading raw CSVs:
   ```sh
   python3 .agents/skills/adapt-region/scripts/check_inputs.py \
     --audubon-dir <PATH> --circle <CODE>
   ```
   Confirm `ok: true`, `gitignored` is not `false`, all 4 CSVs present (`*_CBC_Circle_Species_Report.csv`, `*_CBC_Effort_Summary_Report.csv`, `*_CBC_Effort_Many_Types_Report.csv`, `*_CBC_Weather_Report.csv`), and `target_found: true`.
3. In config, set `require_circle_history = true` for multi-year circles, widen `radius_km` (default `300.0`) if neighboring circles are sparse, and set `include_boreal = false` outside boreal zones.

## 4. Build and verify

Validate any custom GeoJSON or local TOML, run the build, then verify outputs:

```sh
python3 .agents/skills/adapt-region/scripts/check_inputs.py \
  --areas <GEOJSON> --config config/<region>.local.toml
uv run birdspotter-microhabitats build --circle <CODE> \
  [--areas <GEOJSON>] [--audubon-dir <PATH>]
python3 .agents/skills/adapt-region/scripts/check_inputs.py \
  --output-dir output/<region>
```

Check:

- `leaked_private_kmls` and `leaked_private_published` are empty.
- Spot-check 2 areas with `uv run birdspotter-microhabitats query --db <SQLITE> --area <N> --public-only` to verify species fit the biome and season.
- If code changed, run the repo checks in `AGENTS.md`.
