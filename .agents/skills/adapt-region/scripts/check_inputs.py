#!/usr/bin/env python3
"""Validate local inputs and built outputs for birdspotter-microhabitats."""

from __future__ import annotations

import argparse
import contextlib
import csv
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

REQUIRED_AUDUBON_GLOBS = (
    "*_CBC_Circle_Species_Report.csv",
    "*_CBC_Effort_Summary_Report.csv",
    "*_CBC_Effort_Many_Types_Report.csv",
    "*_CBC_Weather_Report.csv",
)


def _is_gitignored(path: Path) -> bool | None:
    git_bin = shutil.which("git")
    if git_bin is None:
        return None
    resolved = path.resolve()
    cwd = resolved if resolved.is_dir() else resolved.parent
    try:
        res = subprocess.run(  # noqa: S603
            [git_bin, "-C", str(cwd), "check-ignore", "-q", str(resolved)],
            check=False,
            capture_output=True,
        )
    except OSError:
        return None
    if res.returncode == 0:
        return True
    if res.returncode == 1:
        return False
    return None


def check_audubon_dir(
    audubon_dir: Path,
    circle_code: str | None,
) -> dict[str, object]:
    if not audubon_dir.exists():
        return {"ok": False, "error": f"Directory not found: {audubon_dir}"}

    found: dict[str, str] = {}
    missing: list[str] = []
    for pattern in REQUIRED_AUDUBON_GLOBS:
        match = next(audubon_dir.glob(pattern), None)
        if match is None:
            missing.append(pattern)
        else:
            found[pattern] = match.name

    result: dict[str, object] = {
        "ok": len(missing) == 0,
        "gitignored": _is_gitignored(audubon_dir),
        "found_files": found,
        "missing_patterns": missing,
    }
    if missing:
        return result

    sp_file = audubon_dir / found["*_CBC_Circle_Species_Report.csv"]
    with sp_file.open(encoding="utf-8-sig", errors="replace") as f:
        sp_header = next(csv.reader([f.readline()]), [])
    required_cols = {"abbrev", "latitude", "longitude", "count_yr", "com_name"}
    missing_cols = sorted(required_cols - {c.strip() for c in sp_header})
    if missing_cols:
        result["ok"] = False
        result["missing_species_columns"] = missing_cols
        return result

    # Scan the compact Effort Summary report (~20 MB vs 1+ GB for Species Report).
    eff_file = audubon_dir / found["*_CBC_Effort_Summary_Report.csv"]
    target = circle_code.strip().upper() if circle_code else None
    circles: set[str] = set()
    target_years: set[int] = set()
    target_name: str | None = None
    with eff_file.open(encoding="utf-8-sig", errors="replace") as f:
        reader = csv.reader(f)
        next(reader, None)
        for row in reader:
            if len(row) < 4:
                continue
            code = row[1].strip().upper()
            if not code:
                continue
            circles.add(code)
            if target and code == target:
                if target_name is None and row[2].strip():
                    target_name = row[2].strip()
                with contextlib.suppress(ValueError):
                    target_years.add(int(row[3]))

    result["total_circles"] = len(circles)
    if target:
        result["target_circle"] = target
        result["target_name"] = target_name
        result["target_found"] = target in circles
        result["target_count_years"] = len(target_years)
        if target not in circles:
            result["ok"] = False
    return result


def check_areas_geojson(areas_path: Path) -> dict[str, object]:
    if not areas_path.exists():
        return {"ok": False, "error": f"File not found: {areas_path}"}
    try:
        data = json.loads(areas_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        return {"ok": False, "error": f"Invalid JSON: {err}"}
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        return {"ok": False, "error": "GeoJSON missing features list"}

    poly_count = 0
    labels: list[str] = []
    for feat in features:
        if not isinstance(feat, dict):
            continue
        geom = feat.get("geometry")
        gtype = geom.get("type") if isinstance(geom, dict) else None
        if gtype in {"Polygon", "MultiPolygon"}:
            poly_count += 1
        props = feat.get("properties")
        if isinstance(props, dict):
            label = props.get("area") or props.get("name") or props.get("id")
            if label is not None:
                labels.append(str(label))
    return {
        "ok": poly_count > 0,
        "feature_count": len(features),
        "polygon_count": poly_count,
        "sample_labels": labels[:8],
    }


def check_config_toml(config_path: Path) -> dict[str, object]:
    if not config_path.exists():
        return {"ok": False, "error": f"File not found: {config_path}"}
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as err:
        return {"ok": False, "error": f"Invalid TOML: {err}"}
    required = ("circle_code", "circle_name", "lat", "lon", "paths")
    missing = [k for k in required if k not in raw]
    return {
        "ok": len(missing) == 0,
        "gitignored": _is_gitignored(config_path),
        "circle_code": raw.get("circle_code"),
        "missing_keys": missing,
    }


def check_output_dir(output_dir: Path) -> dict[str, object]:
    if not output_dir.exists():
        return {"ok": False, "error": f"Output directory not found: {output_dir}"}

    geojsons = sorted(output_dir.glob("*_microhabitats.geojson"))
    kml_dir = output_dir / "kml"
    public_kmls = (
        sorted(p for p in kml_dir.rglob("*.kml") if "private" not in p.name.lower())
        if kml_dir.exists()
        else []
    )

    tiers: dict[str, int] = {}
    hab_counts: dict[str, int] = {}
    if geojsons:
        data = json.loads(geojsons[0].read_text(encoding="utf-8"))
        for feat in data.get("features", []):
            props = feat.get("properties", {})
            t = str(props.get("access_tier", "unknown"))
            h = str(props.get("microhabitat", "unknown"))
            tiers[t] = tiers.get(t, 0) + 1
            hab_counts[h] = hab_counts.get(h, 0) + 1

    leaked_private_kmls: list[str] = []
    for kml_path in public_kmls:
        text = kml_path.read_text(encoding="utf-8", errors="replace")
        if "private_outreach_candidate" in text:
            leaked_private_kmls.append(kml_path.name)
    leaked_private_published = [
        p.name
        for p in sorted(output_dir.glob("*-microhabitats.json"))
        if "private_outreach_candidate" in p.read_text(encoding="utf-8", errors="replace")
    ]

    return {
        "ok": len(geojsons) > 0 and not leaked_private_kmls and not leaked_private_published,
        "geojson": geojsons[0].name if geojsons else None,
        "access_tiers": tiers,
        "microhabitats": hab_counts,
        "public_kml_count": len(public_kmls),
        "leaked_private_kmls": leaked_private_kmls,
        "leaked_private_published": leaked_private_published,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate microhabitat inputs and outputs.")
    parser.add_argument("--audubon-dir", type=Path)
    parser.add_argument("--circle", type=str)
    parser.add_argument("--areas", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args(argv)

    report: dict[str, object] = {}
    if args.audubon_dir:
        report["audubon"] = check_audubon_dir(args.audubon_dir, args.circle)
    if args.areas:
        report["areas"] = check_areas_geojson(args.areas)
    if args.config:
        report["config"] = check_config_toml(args.config)
    if args.output_dir:
        report["output"] = check_output_dir(args.output_dir)

    if not report:
        parser.error("Provide at least one of --audubon-dir, --areas, --config, or --output-dir.")
        return 2

    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    all_ok = all(bool(v.get("ok")) for v in report.values() if isinstance(v, dict))
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
