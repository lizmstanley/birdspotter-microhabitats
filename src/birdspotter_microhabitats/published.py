"""Compact published microhabitat dataset shared by the full build and the reweather command."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict, cast, get_args

from birdspotter_microhabitats.models import (
    AccessTier,
    EffortAdjustedProfileRow,
    MicrohabitatKind,
    ScoredTarget,
    ScoutDataError,
    SpeciesTier,
    WeatherScenario,
)
from birdspotter_microhabitats.scoring import score_targets

SCHEMA_VERSION = 1
UNUSUAL_TARGETS_PER_MICROHABITAT = 5
OWL_TARGETS_PER_MICROHABITAT = 3

_MICROHABITAT_KINDS: frozenset[str] = frozenset(get_args(MicrohabitatKind))
_ACCESS_TIERS: frozenset[str] = frozenset(get_args(AccessTier))
_PROFILE_NUMBER_FIELDS = (
    "mnbl_cd",
    "mnbl_cw",
    "mnbl_rec_cd",
    "mnbl_rec_cw",
    "close_neighbor_rec_cd",
    "close_neighbor_weighted",
    "cw_miss_share",
    "noct_odds_ratio",
    "feed_odds_ratio",
    "foot_odds_ratio",
    "mild_odds_ratio",
    "open_water_odds_ratio",
    "low_snow_odds_ratio",
)
_SPOT_TEXT_FIELDS = ("id", "area", "name", "habitatLabel", "accessLabel", "detail")


class ForecastFormatError(ScoutDataError):
    """CBC Forecast JSON is missing a field the weather scenario needs."""

    def __init__(self, path: Path, field: str) -> None:
        super().__init__(f"forecast: {path} has no valid {field}")
        self.path = path
        self.field = field


class ProfilesFormatError(ScoutDataError):
    """Species profiles JSON does not hold the fields scoring reads."""

    def __init__(self, path: Path, field: str) -> None:
        super().__init__(f"profiles: {path} has no valid {field}")
        self.path = path
        self.field = field


class PublishedFormatError(ScoutDataError):
    """Published microhabitat JSON does not match the compact format."""

    def __init__(self, path: Path, field: str) -> None:
        super().__init__(f"published: {path} has no valid {field}")
        self.path = path
        self.field = field


class PrivateSpotPublishError(ScoutDataError):
    """A private-land outreach spot reached the published dataset."""

    def __init__(self, spot_id: str) -> None:
        super().__init__(f"published: private outreach spot {spot_id} cannot be published")
        self.spot_id = spot_id


class AreaHabitatStats(TypedDict):
    totalAcres: float
    naturalAcres: float
    developedPct: int


class PublishedTarget(TypedDict):
    species: str
    tier: str
    weatherFit: str
    effortFit: str
    tactic: str
    owlWindow: str


class CompactSpot(TypedDict):
    id: str
    area: str
    name: str
    microhabitat: str
    habitatLabel: str
    accessTier: str
    accessLabel: str
    an: int
    detail: str
    lat: float
    lng: float
    w: int
    t: list[int]


class PublishedDataset(TypedDict):
    schemaVersion: int
    circleCode: str
    circleName: str
    forecastLabel: str
    attribution: str
    areaStats: dict[str, AreaHabitatStats]
    targets: list[PublishedTarget]
    weatherSummaries: list[str]
    accessNotes: list[str]
    spots: list[CompactSpot]


@dataclass(frozen=True)
class PublishedCircle:
    circle_code: str
    circle_name: str
    attribution: str
    area_stats: dict[str, AreaHabitatStats]


@dataclass(frozen=True)
class PublishedSpot:
    id: str
    area: str
    name: str
    microhabitat: MicrohabitatKind
    habitat_label: str
    access_tier: AccessTier
    access_label: str
    access_note: str
    detail: str
    lat: float
    lng: float


def active_species_tiers(include_boreal: bool) -> frozenset[SpeciesTier]:
    if include_boreal:
        return frozenset({"unusual_target", "owl_guide", "boreal_irruptive"})
    return frozenset({"unusual_target", "owl_guide"})


def load_forecast_scenario(path: Path) -> WeatherScenario:
    """Build the live weather scenario from a CBC Forecast output file.

    @raises ForecastFormatError: a field the scenario needs is missing or not a number.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("inputs"), dict):
        raise ForecastFormatError(path, "inputs")
    inputs = raw["inputs"]
    low_f = _forecast_input(path, inputs, "low_f")
    high_f = _forecast_input(path, inputs, "high_f")
    snow_in = _forecast_input(path, inputs, "snow_depth_in")
    lakes_frozen = 0.0
    for item in raw.get("added_inputs", []):
        if not isinstance(item, dict) or item.get("name") != "lakes_frozen_share":
            continue
        value = item.get("value")
        if value is not None:
            lakes_frozen = _as_number(path, value, "added_inputs.lakes_frozen_share")
    date_s = str(raw.get("date") or "upcoming")
    return WeatherScenario(
        id="dec19_2026_forecast",
        label=(
            f"Forecast {date_s} ({low_f:.0f}-{high_f:.0f} F, "
            f"{snow_in:.1f} in snow, {int(100 * lakes_frozen)}% lakes frozen)"
        ),
        mean_temp_f=round(0.5 * (low_f + high_f), 1),
        snow_depth_in=snow_in,
        lakes_frozen_share=lakes_frozen,
    )


def _forecast_input(path: Path, inputs: dict[str, object], name: str) -> float:
    entry = inputs.get(name)
    if not isinstance(entry, dict):
        raise ForecastFormatError(path, f"inputs.{name}")
    return _as_number(path, entry.get("value"), f"inputs.{name}.value")


def _as_number(path: Path, value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ForecastFormatError(path, field)
    return float(value)


def load_species_profiles(path: Path) -> dict[str, EffortAdjustedProfileRow]:
    """Read species profiles written by `compute_effort_adjusted_profiles`.

    @raises ProfilesFormatError: the file is not an object of profiles with numeric fields.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not raw:
        raise ProfilesFormatError(path, "species profiles")
    for species, prof in raw.items():
        if not isinstance(prof, dict):
            raise ProfilesFormatError(path, species)
        for field in _PROFILE_NUMBER_FIELDS:
            value = prof.get(field)
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ProfilesFormatError(path, f"{species}.{field}")
    return cast(dict[str, EffortAdjustedProfileRow], raw)


def select_microhabitat_targets(
    micro: MicrohabitatKind,
    live_standard: list[ScoredTarget],
    owl_targets: list[ScoredTarget],
) -> list[ScoredTarget]:
    matched_std = [t for t in live_standard if micro in t.microhabitats]
    matched_owls = [t for t in owl_targets if micro in t.microhabitats]
    return [
        *matched_std[:UNUSUAL_TARGETS_PER_MICROHABITAT],
        *matched_owls[:OWL_TARGETS_PER_MICROHABITAT],
    ]


def weather_summary_for_microhabitat(
    micro: MicrohabitatKind,
    scenario: WeatherScenario,
    matched_targets: list[ScoredTarget],
) -> str:
    is_mild = scenario.mean_temp_f >= 24.0
    is_open = scenario.lakes_frozen_share <= 0.4
    is_low_snow = scenario.snow_depth_in <= 2.5

    boosted = [t.species for t in matched_targets if t.weather_fit != "weather-neutral"][:3]
    boost_txt = f" Weather-favored here: {', '.join(boosted)}." if boosted else ""

    if micro in {"groundwater_seep", "warm_water_outflow", "open_water_pocket"}:
        if not is_open:
            return (
                "Cold freeze concentrates open-water and seep birds into unfrozen pockets here."
                + boost_txt
            )
        return (
            "Mild, open-water conditions allow lingering waterfowl and seep specialists to stay."
            + boost_txt
        )
    if micro == "south_facing_wooded_bluff":
        if not is_mild:
            return (
                "Cold weather makes sun-warmed, wind-sheltered south-facing bluffs prime refuges."
                + boost_txt
            )
        return (
            "Sheltered south-facing slope holds lingering berry-eaters and roosting birds."
            + boost_txt
        )
    if micro in {"open_grass_brush_edge", "emergent_wetland"}:
        if is_low_snow:
            return (
                "Low snow cover keeps grass seedheads and marsh margins open for hunting/foraging."
                + boost_txt
            )
        return (
            "Deep snow pushes open-country flocks onto plowed roadsides, manure spreads, and edges."
            + boost_txt
        )
    if micro in {"conifer_grove", "conifer_cemetery_roost"}:
        return (
            "Dense evergreens provide windbreak shelter and daytime roosts regardless of snow."
            + boost_txt
        )
    return f"Conditioned on {scenario.label}.{boost_txt}"


def _published_target(t: ScoredTarget) -> PublishedTarget:
    return {
        "species": t.species,
        "tier": t.tier,
        "weatherFit": t.weather_fit,
        "effortFit": t.effort_fit,
        "tactic": t.tactic,
        "owlWindow": t.owl_window,
    }


def _catalog_index(catalog: dict[str, int], key: str) -> int:
    return catalog.setdefault(key, len(catalog))


def build_published_dataset(
    circle: PublishedCircle,
    spots: list[PublishedSpot],
    scenario: WeatherScenario,
    live_standard: list[ScoredTarget],
    owl_targets: list[ScoredTarget],
) -> PublishedDataset:
    """Assemble the compact dataset, sharing targets, weather notes, and access notes by index.

    @raises PrivateSpotPublishError: a spot has the private outreach access tier.
    """
    target_index: dict[str, int] = {}
    target_entries: list[PublishedTarget] = []
    weather_index: dict[str, int] = {}
    note_index: dict[str, int] = {}
    compact_spots: list[CompactSpot] = []
    for spot in spots:
        if spot.access_tier == "private_outreach_candidate":
            raise PrivateSpotPublishError(spot.id)
        spot_targets = select_microhabitat_targets(spot.microhabitat, live_standard, owl_targets)
        for t in spot_targets:
            if t.species not in target_index:
                target_index[t.species] = len(target_entries)
                target_entries.append(_published_target(t))
        matched_all = [
            t for t in [*live_standard, *owl_targets] if spot.microhabitat in t.microhabitats
        ]
        summary = weather_summary_for_microhabitat(spot.microhabitat, scenario, matched_all)
        compact_spots.append(
            {
                "id": spot.id,
                "area": spot.area,
                "name": spot.name,
                "microhabitat": spot.microhabitat,
                "habitatLabel": spot.habitat_label,
                "accessTier": spot.access_tier,
                "accessLabel": spot.access_label,
                "an": _catalog_index(note_index, spot.access_note),
                "detail": spot.detail,
                "lat": spot.lat,
                "lng": spot.lng,
                "w": _catalog_index(weather_index, summary),
                "t": [target_index[t.species] for t in spot_targets],
            }
        )
    return {
        "schemaVersion": SCHEMA_VERSION,
        "circleCode": circle.circle_code,
        "circleName": circle.circle_name,
        "forecastLabel": scenario.label,
        "attribution": circle.attribution,
        "areaStats": dict(circle.area_stats),
        "targets": target_entries,
        "weatherSummaries": list(weather_index),
        "accessNotes": list(note_index),
        "spots": compact_spots,
    }


def write_published_dataset(path: Path, dataset: PublishedDataset) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(dataset, separators=(",", ":"), ensure_ascii=False), encoding="utf-8"
    )


def read_published_dataset(path: Path) -> tuple[PublishedCircle, list[PublishedSpot]]:
    """Read the weather-independent parts of a published dataset.

    @raises PublishedFormatError: a field is missing, of the wrong type, or the version is unknown.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise PublishedFormatError(path, "top-level object")
    version = raw.get("schemaVersion", SCHEMA_VERSION)
    if version != SCHEMA_VERSION or isinstance(version, bool):
        raise PublishedFormatError(path, "schemaVersion")
    for field in ("circleCode", "circleName", "attribution"):
        if not isinstance(raw.get(field), str):
            raise PublishedFormatError(path, field)
    notes = raw.get("accessNotes")
    if not isinstance(notes, list) or not all(isinstance(n, str) for n in notes):
        raise PublishedFormatError(path, "accessNotes")
    raw_spots = raw.get("spots")
    if not isinstance(raw_spots, list):
        raise PublishedFormatError(path, "spots")
    circle = PublishedCircle(
        circle_code=raw["circleCode"],
        circle_name=raw["circleName"],
        attribution=raw["attribution"],
        area_stats=_read_area_stats(path, raw.get("areaStats", {})),
    )
    return circle, [_read_spot(path, idx, s, notes) for idx, s in enumerate(raw_spots)]


def _read_area_stats(path: Path, raw: object) -> dict[str, AreaHabitatStats]:
    if not isinstance(raw, dict):
        raise PublishedFormatError(path, "areaStats")
    for area, stats in raw.items():
        if not isinstance(stats, dict) or not all(
            isinstance(stats.get(k), int | float) and not isinstance(stats.get(k), bool)
            for k in ("totalAcres", "naturalAcres", "developedPct")
        ):
            raise PublishedFormatError(path, f"areaStats.{area}")
    return cast(dict[str, AreaHabitatStats], raw)


def _read_spot(path: Path, idx: int, raw: object, notes: list[str]) -> PublishedSpot:
    where = f"spots[{idx}]"
    if not isinstance(raw, dict):
        raise PublishedFormatError(path, where)
    for field in _SPOT_TEXT_FIELDS:
        if not isinstance(raw.get(field), str):
            raise PublishedFormatError(path, f"{where}.{field}")
    if raw.get("microhabitat") not in _MICROHABITAT_KINDS:
        raise PublishedFormatError(path, f"{where}.microhabitat")
    if raw.get("accessTier") not in _ACCESS_TIERS:
        raise PublishedFormatError(path, f"{where}.accessTier")
    note_idx = raw.get("an")
    if isinstance(note_idx, bool) or not isinstance(note_idx, int):
        raise PublishedFormatError(path, f"{where}.an")
    if not 0 <= note_idx < len(notes):
        raise PublishedFormatError(path, f"{where}.an")
    for field in ("lat", "lng"):
        value = raw.get(field)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise PublishedFormatError(path, f"{where}.{field}")
    return PublishedSpot(
        id=raw["id"],
        area=raw["area"],
        name=raw["name"],
        microhabitat=raw["microhabitat"],
        habitat_label=raw["habitatLabel"],
        access_tier=raw["accessTier"],
        access_label=raw["accessLabel"],
        access_note=notes[note_idx],
        detail=raw["detail"],
        lat=raw["lat"],
        lng=raw["lng"],
    )


def reweather_published_dataset(
    published_path: Path,
    profiles_path: Path,
    forecast_path: Path,
    output_path: Path,
    require_circle_history: bool,
) -> dict[str, object]:
    """Re-score a published dataset's species picks and weather notes for a new forecast.

    Reads only local files and makes no network calls.
    @returns: a summary of the written file.
    """
    circle, spots = read_published_dataset(published_path)
    profiles = load_species_profiles(profiles_path)
    scenario = load_forecast_scenario(forecast_path)
    live_all = score_targets(
        profiles,
        scenario,
        active_species_tiers(include_boreal=False),
        require_circle_history=require_circle_history,
    )
    dataset = build_published_dataset(
        circle,
        spots,
        scenario,
        [t for t in live_all if t.tier == "unusual_target"],
        [t for t in live_all if t.tier == "owl_guide"],
    )
    write_published_dataset(output_path, dataset)
    return {
        "output": str(output_path),
        "schemaVersion": dataset["schemaVersion"],
        "forecastLabel": dataset["forecastLabel"],
        "targets": len(dataset["targets"]),
        "weatherSummaries": len(dataset["weatherSummaries"]),
        "spots": len(dataset["spots"]),
    }
