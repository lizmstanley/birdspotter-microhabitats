"""Distance/latitude-weighted neighbor profiles and effort-controlled odds ratios."""

from __future__ import annotations

import csv
import json
import logging
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import numpy.typing as npt
from sklearn.linear_model import LogisticRegression

from birdspotter_microhabitats.config import CircleConfig
from birdspotter_microhabitats.ecology import SPECIES_ECOLOGY
from birdspotter_microhabitats.models import (
    EffortAdjustedProfileRow,
    ScoredTarget,
    SpeciesTier,
    WeatherScenario,
)

logger = logging.getLogger(__name__)

MIN_YR = 68
RECENT_YR = 101

SUBSP_RE = re.compile(r"\s*\([^)]*\)\s*$")
WATER_MAP: dict[str, float] = {
    "open": 0.0,
    "mostly open": 0.2,
    "partly open": 0.33,
    "partly frozen": 0.67,
    "mostly frozen": 0.8,
    "frozen": 1.0,
}


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(math.sqrt(a))


def _parse_float(val: str | None) -> float | None:
    if not val:
        return None
    s = val.strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _load_species_map(species_names_csv: Path | None) -> dict[str, str]:
    name_map: dict[str, str] = {}
    if species_names_csv is not None and species_names_csv.exists():
        with species_names_csv.open(encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                name_map[row["reported_name"].strip()] = row["current_name"].strip()
    extra = {
        "Marsh Wren": "Eastern Marsh-Wren",
        "Rock Dove": "Rock Pigeon",
        "Oldsquaw": "Long-tailed Duck",
        "Common Snipe": "Wilson's Snipe",
        "Rufous-sided Towhee": "Eastern Towhee",
        "Yellow-rumped Warbler (Myrtle)": "Yellow-rumped Warbler",
        "Northern Flicker (Yellow-shafted)": "Northern Flicker",
        "Dark-eyed Junco (Slate-colored)": "Dark-eyed Junco",
    }
    for k, v in extra.items():
        name_map.setdefault(k, v)
    return name_map


def _normalize_species(raw: str, name_map: dict[str, str]) -> str | None:
    s = raw.strip()
    if not s or "sp." in s or "/" in s or "hybrid" in s.lower() or " x " in s.lower():
        return None
    if s in name_map:
        mapped = name_map[s]
        return None if "sp." in mapped else mapped
    base = SUBSP_RE.sub("", s).strip()
    if base in name_map:
        mapped = name_map[base]
        return None if "sp." in mapped else mapped
    return base


def _zscore(arr: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    sd = float(np.std(arr))
    if sd < 1e-8:
        return np.zeros_like(arr)
    return (arr - float(np.mean(arr))) / sd


def _controlled_odds_ratio(
    y: npt.NDArray[np.float64],
    feature: npt.NDArray[np.float64],
    log_counters: npt.NDArray[np.float64],
    log_hours: npt.NDArray[np.float64],
    lat: npt.NDArray[np.float64],
    valid_mask: npt.NDArray[np.bool_],
) -> float:
    """Odds ratio controlling for turnout, party-hours, and latitude."""
    ys = y[valid_mask]
    if int(ys.sum()) < 8 or int(len(ys) - ys.sum()) < 8:
        return 1.0
    feat = feature[valid_mask]
    if float(np.std(feat)) < 1e-6:
        return 1.0
    x_mat = np.column_stack(
        [
            feat,
            _zscore(log_counters[valid_mask]),
            _zscore(log_hours[valid_mask]),
            _zscore(lat[valid_mask]),
        ]
    )
    clf = LogisticRegression(C=0.5, max_iter=300)
    clf.fit(x_mat, ys)
    coef = float(np.clip(clf.coef_[0, 0], -2.2, 2.2))
    return round(math.exp(coef), 2)


def build_ecological_baseline_profiles() -> dict[str, EffortAdjustedProfileRow]:
    """Build weather- and habitat-informed fallback profiles when no Audubon CSVs are supplied."""
    profiles: dict[str, EffortAdjustedProfileRow] = {}
    for eco in SPECIES_ECOLOGY:
        micros = set(eco.microhabitats)
        is_water = bool(
            micros
            & {"warm_water_outflow", "open_water_pocket", "groundwater_seep", "emergent_wetland"}
        )
        is_open = bool(micros & {"open_grass_brush_edge", "emergent_wetland"})
        is_boreal = eco.tier == "boreal_irruptive"
        is_owl = eco.tier == "owl_guide"

        mild_or = 0.65 if is_boreal else (1.7 if is_water else 1.25)
        water_or = 1.8 if is_water else 1.0
        snow_or = 0.65 if is_boreal else (1.7 if is_open else 1.2)
        noct_or = 2.5 if is_owl else 1.0
        foot_or = (
            1.6 if "south_facing_wooded_bluff" in micros or "groundwater_seep" in micros else 1.0
        )
        feed_or = 1.7 if "urban_feeder_edge" in micros else 1.0

        profiles[eco.species] = EffortAdjustedProfileRow(
            species=eco.species,
            mnbl_cd=-1,
            mnbl_cw=0,
            mnbl_rec_cd=-1,
            mnbl_rec_cw=0,
            close_neighbor_rec_cd=0,
            close_neighbor_weighted=0.0,
            near_100km_rec_cd=0,
            reg_cd=0,
            reg_cw=0,
            cw_miss_share=0.0,
            noct_odds_ratio=noct_or,
            feed_odds_ratio=feed_or,
            foot_odds_ratio=foot_or,
            mild_odds_ratio=mild_or,
            open_water_odds_ratio=water_or,
            low_snow_odds_ratio=snow_or,
            top_flags={},
            median_temp_f=None,
            median_snow_in=None,
        )
    return profiles


def compute_effort_adjusted_profiles(
    cfg: CircleConfig,
    cache_path: Path,
) -> dict[str, EffortAdjustedProfileRow]:
    """Build or load cached effort-controlled & latitude-weighted species profiles."""
    if cache_path.exists():
        with cache_path.open(encoding="utf-8") as f:
            cached: dict[str, EffortAdjustedProfileRow] = json.load(f)
        logger.info("Loaded %d effort-adjusted species profiles from cache", len(cached))
        return cached

    audubon_dir = cfg.paths.audubon_dir
    if audubon_dir is None or not audubon_dir.exists():
        logger.info("No local Audubon CBC CSV directory; using ecological habitat/weather baseline")
        return build_ecological_baseline_profiles()

    name_map = _load_species_map(cfg.paths.species_names_csv)
    target_names = {e.species for e in SPECIES_ECOLOGY} | {"Cedar Waxwing"}
    sp_file = next(audubon_dir.glob("*_CBC_Circle_Species_Report.csv"))
    eff_sum_file = next(audubon_dir.glob("*_CBC_Effort_Summary_Report.csv"))
    eff_many_file = next(audubon_dir.glob("*_CBC_Effort_Many_Types_Report.csv"))
    w_file = next(audubon_dir.glob("*_CBC_Weather_Report.csv"))

    circles: dict[str, tuple[float, float, float]] = {}
    circle_years: set[tuple[str, int]] = set()
    obs: dict[tuple[str, int], dict[str, tuple[int, bool, list[str]]]] = defaultdict(dict)

    logger.info("Scanning %s for effort-controlled regional profiles...", sp_file.name)
    with sp_file.open(encoding="utf-8-sig", errors="replace") as f:
        next(f)
        for line in f:
            row = next(csv.reader([line]))
            if len(row) < 14 or not row[7]:
                continue
            yr = int(row[7])
            if yr < MIN_YR:
                continue
            ab = row[1]
            if ab not in circles:
                lat = _parse_float(row[3])
                lon = _parse_float(row[4])
                if lat is None or lon is None:
                    continue
                circles[ab] = (lat, lon, _haversine_km(cfg.lat, cfg.lon, lat, lon))
            if circles[ab][2] > cfg.radius_km:
                continue

            key = (ab, yr)
            circle_years.add(key)
            sp = _normalize_species(row[9], name_map)
            if sp is None or sp not in target_names:
                continue
            hm = _parse_float(row[11])
            if hm is None:
                continue
            ec = row[13].strip().lower()
            prev_cnt, prev_cw, prev_flags = obs[key].get(sp, (0, False, []))
            new_cnt = prev_cnt + (round(hm) if hm > 0 else 0)
            new_cw = prev_cw or (hm == 0)
            if ec:
                prev_flags.append(ec)
            obs[key][sp] = (new_cnt, new_cw, prev_flags)

    kept = {ab: meta for ab, meta in circles.items() if meta[2] <= cfg.radius_km}

    eff_sum: dict[tuple[str, int], tuple[float, float, float]] = {}
    with eff_sum_file.open(encoding="utf-8-sig", errors="replace") as f:
        for drow in csv.DictReader(f):
            ab = drow["abbrev"]
            if ab not in kept:
                continue
            yr = int(drow["count_yr"])
            if yr < MIN_YR:
                continue
            eff_sum[(ab, yr)] = (
                _parse_float(drow["field_counters"]) or 0.0,
                _parse_float(drow["feeder_hrs"]) or 0.0,
                _parse_float(drow["nocturnal_hrs"]) or 0.0,
            )

    seen_many: set[tuple[str, int, str, str, str]] = set()
    foot_hrs: dict[tuple[str, int], float] = defaultdict(float)
    total_hrs: dict[tuple[str, int], float] = defaultdict(float)
    with eff_many_file.open(encoding="utf-8-sig", errors="replace") as f:
        for drow in csv.DictReader(f):
            ab = drow["abbrev"]
            if ab not in kept:
                continue
            yr = int(drow["count_yr"])
            if yr < MIN_YR:
                continue
            dedup = (ab, yr, drow["description"], drow["distance"], drow["hours"])
            if dedup in seen_many:
                continue
            seen_many.add(dedup)
            hrs = _parse_float(drow["hours"]) or 0.0
            total_hrs[(ab, yr)] += hrs
            if drow["description"].strip().lower() == "foot":
                foot_hrs[(ab, yr)] += hrs

    weather: dict[tuple[str, int], tuple[float | None, float | None, float | None]] = {}
    with w_file.open(encoding="utf-8-sig", errors="replace") as f:
        for drow in csv.DictReader(f):
            ab = drow["abbrev"]
            if ab not in kept:
                continue
            yr = int(drow["count_yr"])
            if yr < MIN_YR:
                continue
            lo = _parse_float(drow["min_temp"])
            hi = _parse_float(drow["max_temp"])
            mt = 0.5 * (lo + hi) if (lo is not None and hi is not None) else None
            sn = _parse_float(drow["max_snow"])
            if sn is not None and sn < 0:
                sn = None
            sw = WATER_MAP.get((drow["still_water"] or "").strip().lower())
            weather[(ab, yr)] = (mt, sn, sw)

    reg_cy = sorted(k for k in circle_years if k[0] != cfg.circle_code)
    circle_cy = sorted(k for k in circle_years if k[0] == cfg.circle_code)
    n_reg = len(reg_cy)

    log_counters = np.zeros(n_reg, dtype=np.float64)
    log_hours = np.zeros(n_reg, dtype=np.float64)
    lats = np.zeros(n_reg, dtype=np.float64)
    has_noct = np.zeros(n_reg, dtype=np.float64)
    has_feed = np.zeros(n_reg, dtype=np.float64)
    foot_share = np.full(n_reg, np.nan, dtype=np.float64)
    mean_temp = np.full(n_reg, np.nan, dtype=np.float64)
    max_snow = np.full(n_reg, np.nan, dtype=np.float64)
    still_water = np.full(n_reg, np.nan, dtype=np.float64)

    for i, cy in enumerate(reg_cy):
        fc, fhrs, nhrs = eff_sum.get(cy, (0.0, 0.0, 0.0))
        th = total_hrs.get(cy, 0.0)
        fh = foot_hrs.get(cy, 0.0)
        log_counters[i] = math.log1p(max(fc, 0.0))
        log_hours[i] = math.log1p(max(th, 0.0))
        lats[i] = kept[cy[0]][0]
        has_noct[i] = 1.0 if nhrs >= 1.0 else 0.0
        has_feed[i] = 1.0 if fhrs >= 10.0 else 0.0
        if th >= 10.0:
            foot_share[i] = fh / th
        mt, sn, sw = weather.get(cy, (None, None, None))
        if mt is not None:
            mean_temp[i] = mt
        if sn is not None:
            max_snow[i] = sn
        if sw is not None:
            still_water[i] = sw

    valid_eff = (log_counters > 0) & (log_hours > 0)
    valid_foot = valid_eff & np.isfinite(foot_share)
    valid_temp = valid_eff & np.isfinite(mean_temp)
    valid_sw = valid_eff & np.isfinite(still_water)
    valid_snow = valid_eff & np.isfinite(max_snow)

    mild_bin = (mean_temp >= 26.0).astype(np.float64)
    open_sw_bin = (still_water <= 0.34).astype(np.float64)
    low_snow_bin = (max_snow <= 1.5).astype(np.float64)
    foot_high_bin = (foot_share >= 0.40).astype(np.float64)

    def neighbor_weight(ab: str) -> float:
        lat, _, dist = kept[ab]
        if ab == cfg.circle_code or dist > cfg.near_radius_km:
            return 0.0
        lat_pen = math.exp(-max(0.0, lat - cfg.lat - 0.15) * 3.0)
        dist_w = 1.0 / (1.0 + dist / 35.0)
        return dist_w * lat_pen

    profiles: dict[str, EffortAdjustedProfileRow] = {}
    for sp in sorted(target_names):
        y_reg = np.array(
            [1.0 if obs[cy].get(sp, (0, False, []))[0] > 0 else 0.0 for cy in reg_cy],
            dtype=np.float64,
        )
        reg_cd = int(y_reg.sum())
        reg_cw = sum(
            1
            for cy in reg_cy
            if obs[cy].get(sp, (0, False, []))[1] and obs[cy].get(sp, (0, False, []))[0] == 0
        )

        c_cd = sum(1 for cy in circle_cy if obs[cy].get(sp, (0, False, []))[0] > 0)
        c_cw = sum(
            1
            for cy in circle_cy
            if obs[cy].get(sp, (0, False, []))[1] and obs[cy].get(sp, (0, False, []))[0] == 0
        )
        c_rec_cd = sum(
            1 for cy in circle_cy if cy[1] >= RECENT_YR and obs[cy].get(sp, (0, False, []))[0] > 0
        )
        c_rec_cw = sum(
            1
            for cy in circle_cy
            if cy[1] >= RECENT_YR
            and obs[cy].get(sp, (0, False, []))[1]
            and obs[cy].get(sp, (0, False, []))[0] == 0
        )

        close_rec_cd = sum(
            1
            for cy in reg_cy
            if cy[1] >= RECENT_YR
            and kept[cy[0]][2] <= cfg.close_radius_km
            and obs[cy].get(sp, (0, False, []))[0] > 0
        )
        near_rec_cd = sum(
            1
            for cy in reg_cy
            if cy[1] >= RECENT_YR
            and kept[cy[0]][2] <= cfg.near_radius_km
            and obs[cy].get(sp, (0, False, []))[0] > 0
        )
        weighted_near = sum(
            neighbor_weight(cy[0])
            for cy in reg_cy
            if cy[1] >= RECENT_YR and obs[cy].get(sp, (0, False, []))[0] > 0
        )

        flags: Counter[str] = Counter()
        for cy in circle_years:
            for fl in obs[cy].get(sp, (0, False, []))[2]:
                for tok in re.split(r"[\s,]+", fl):
                    if tok:
                        flags[tok] += 1

        det_temps = [
            float(mean_temp[i]) for i in range(n_reg) if y_reg[i] > 0 and np.isfinite(mean_temp[i])
        ]
        det_snows = [
            float(max_snow[i]) for i in range(n_reg) if y_reg[i] > 0 and np.isfinite(max_snow[i])
        ]

        profiles[sp] = EffortAdjustedProfileRow(
            species=sp,
            mnbl_cd=c_cd,
            mnbl_cw=c_cw,
            mnbl_rec_cd=c_rec_cd,
            mnbl_rec_cw=c_rec_cw,
            close_neighbor_rec_cd=close_rec_cd,
            close_neighbor_weighted=round(weighted_near, 2),
            near_100km_rec_cd=near_rec_cd,
            reg_cd=reg_cd,
            reg_cw=reg_cw,
            cw_miss_share=round(reg_cw / max(reg_cd + reg_cw, 1), 3),
            noct_odds_ratio=_controlled_odds_ratio(
                y_reg, has_noct, log_counters, log_hours, lats, valid_eff
            ),
            feed_odds_ratio=_controlled_odds_ratio(
                y_reg, has_feed, log_counters, log_hours, lats, valid_eff
            ),
            foot_odds_ratio=_controlled_odds_ratio(
                y_reg, foot_high_bin, log_counters, log_hours, lats, valid_foot
            ),
            mild_odds_ratio=_controlled_odds_ratio(
                y_reg, mild_bin, log_counters, log_hours, lats, valid_temp
            ),
            open_water_odds_ratio=_controlled_odds_ratio(
                y_reg, open_sw_bin, log_counters, log_hours, lats, valid_sw
            ),
            low_snow_odds_ratio=_controlled_odds_ratio(
                y_reg, low_snow_bin, log_counters, log_hours, lats, valid_snow
            ),
            top_flags=dict(flags.most_common(5)),
            median_temp_f=round(float(np.median(det_temps)), 1) if det_temps else None,
            median_snow_in=round(float(np.median(det_snows)), 1) if det_snows else None,
        )

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(profiles, indent=2), encoding="utf-8")
    logger.info("Computed and cached %d effort-controlled species profiles", len(profiles))
    return profiles


def score_targets(
    profiles: dict[str, EffortAdjustedProfileRow],
    scenario: WeatherScenario,
    tiers: frozenset[SpeciesTier],
    require_circle_history: bool = True,
) -> list[ScoredTarget]:
    """Rank species for a scenario using effort-controlled odds ratios and circle history."""
    is_mild = scenario.mean_temp_f >= 24.0
    is_open = scenario.lakes_frozen_share <= 0.4
    is_low_snow = scenario.snow_depth_in <= 2.5

    results: list[ScoredTarget] = []
    for eco in SPECIES_ECOLOGY:
        if eco.tier not in tiers:
            continue
        prof = profiles.get(eco.species)
        if prof is None:
            continue
        is_baseline = prof["mnbl_cd"] < 0
        if require_circle_history and (is_baseline or (prof["mnbl_cd"] + prof["mnbl_cw"]) == 0):
            continue

        temp_or = prof["mild_odds_ratio"] if is_mild else (1.0 / max(prof["mild_odds_ratio"], 0.15))
        water_or = (
            prof["open_water_odds_ratio"]
            if is_open
            else (1.0 / max(prof["open_water_odds_ratio"], 0.2))
        )
        snow_or = (
            prof["low_snow_odds_ratio"]
            if is_low_snow
            else (1.0 / max(prof["low_snow_odds_ratio"], 0.2))
        )
        weather_mult = min(3.2, (temp_or * water_or * snow_or) ** (1.0 / 3.0))

        plausibility = (
            math.log1p(8.0)
            if is_baseline
            else math.log1p(
                2.0 * prof["close_neighbor_weighted"]
                + 2.0 * prof["mnbl_rec_cd"]
                + 2.5 * prof["mnbl_rec_cw"]
            )
        )
        score = round(plausibility * weather_mult, 2)

        w_bits: list[str] = []
        if is_mild and prof["mild_odds_ratio"] >= 1.35:
            w_bits.append(f"mild {prof['mild_odds_ratio']:.1f}x")
        if not is_mild and prof["mild_odds_ratio"] <= 0.75:
            w_bits.append(f"cold {1.0 / prof['mild_odds_ratio']:.1f}x")
        if is_open and prof["open_water_odds_ratio"] >= 1.35:
            w_bits.append(f"open water {prof['open_water_odds_ratio']:.1f}x")
        if is_low_snow and prof["low_snow_odds_ratio"] >= 1.35:
            w_bits.append(f"low snow {prof['low_snow_odds_ratio']:.1f}x")
        if not is_low_snow and prof["low_snow_odds_ratio"] <= 0.75:
            w_bits.append(f"deep snow {1.0 / prof['low_snow_odds_ratio']:.1f}x")
        weather_fit = ", ".join(w_bits) if w_bits else "weather-neutral"

        e_bits: list[str] = []
        if prof["noct_odds_ratio"] >= 1.6:
            e_bits.append(f"owling {prof['noct_odds_ratio']:.1f}x")
        if prof["foot_odds_ratio"] >= 1.5:
            e_bits.append(f"walking {prof['foot_odds_ratio']:.1f}x")
        if prof["feed_odds_ratio"] >= 1.5:
            e_bits.append(f"feeders {prof['feed_odds_ratio']:.1f}x")
        effort_fit = ", ".join(e_bits) if e_bits else "general coverage"

        results.append(
            ScoredTarget(
                species=eco.species,
                tier=eco.tier,
                score=score,
                weather_fit=weather_fit,
                effort_fit=effort_fit,
                mnbl_recent=(
                    "n/a (baseline)"
                    if is_baseline
                    else f"{prof['mnbl_rec_cd']} cd / {prof['mnbl_rec_cw']} cw"
                ),
                mnbl_all_time=(
                    "n/a (baseline)"
                    if is_baseline
                    else f"{prof['mnbl_cd']} cd / {prof['mnbl_cw']} cw"
                ),
                close_neighbor_hits=0 if is_baseline else prof["close_neighbor_rec_cd"],
                cw_miss_pct=0.0 if is_baseline else round(100.0 * prof["cw_miss_share"], 1),
                tactic=eco.tactic,
                notes=eco.notes,
                microhabitats=eco.microhabitats,
                owl_window=eco.owl_window,
            )
        )
    results.sort(key=lambda t: t.score, reverse=True)
    return results
