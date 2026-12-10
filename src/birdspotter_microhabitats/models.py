"""Domain models for the CBC microhabitat scouting knowledge graph."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypedDict

AccessTier = Literal[
    "public_park_or_trail",
    "public_cemetery",
    "special_access_coordinated",
    "roadside_check",
    "private_outreach_candidate",
]

SpeciesTier = Literal[
    "unusual_target",
    "owl_guide",
    "boreal_irruptive",
]

MicrohabitatKind = Literal[
    "groundwater_seep",
    "south_facing_wooded_bluff",
    "conifer_grove",
    "conifer_cemetery_roost",
    "warm_water_outflow",
    "landfill_gull_staging",
    "emergent_wetland",
    "woody_wetland",
    "open_grass_brush_edge",
    "deciduous_bluff_woods",
    "open_water_pocket",
    "urban_feeder_edge",
]


class ScoutDataError(RuntimeError):
    """Input data or geospatial service failed validation."""


class EffortAdjustedProfileRow(TypedDict):
    species: str
    mnbl_cd: int
    mnbl_cw: int
    mnbl_rec_cd: int
    mnbl_rec_cw: int
    close_neighbor_rec_cd: int
    close_neighbor_weighted: float
    near_100km_rec_cd: int
    reg_cd: int
    reg_cw: int
    cw_miss_share: float
    noct_odds_ratio: float
    feed_odds_ratio: float
    foot_odds_ratio: float
    mild_odds_ratio: float
    open_water_odds_ratio: float
    low_snow_odds_ratio: float
    top_flags: dict[str, int]
    median_temp_f: float | None
    median_snow_in: float | None


@dataclass(frozen=True)
class AudubonCircleInfo:
    code: str
    name: str
    state: str
    lat: float
    lon: float
    count_date: str | None = None


@dataclass(frozen=True)
class AreaPolygon:
    area: str
    name: str
    ring: tuple[tuple[float, float], ...]
    min_lon: float
    max_lon: float
    min_lat: float
    max_lat: float


@dataclass(frozen=True)
class PublicPolygon:
    name: str
    kind: str
    ring: tuple[tuple[float, float], ...]
    min_lon: float
    max_lon: float
    min_lat: float
    max_lat: float


@dataclass(frozen=True)
class SpecialAccessZone:
    name: str
    areas: tuple[str, ...]
    min_lat: float
    max_lat: float
    min_lon: float
    max_lon: float
    note: str


@dataclass(frozen=True)
class WeatherScenario:
    id: str
    label: str
    mean_temp_f: float
    snow_depth_in: float
    lakes_frozen_share: float


@dataclass(frozen=True)
class SpeciesEcology:
    species: str
    tier: SpeciesTier
    microhabitats: tuple[MicrohabitatKind, ...]
    tactic: str
    notes: str
    owl_window: str = ""


@dataclass(frozen=True)
class MicrohabitatSpot:
    spot_id: str
    area: str
    microhabitat: MicrohabitatKind
    name: str
    source: str
    lat: float
    lon: float
    acres: float | None
    slope_deg: float | None
    aspect_deg: float | None
    access_tier: AccessTier
    access_note: str
    is_known_landmark: bool
    detail: str


@dataclass(frozen=True)
class ScoredTarget:
    species: str
    tier: SpeciesTier
    score: float
    weather_fit: str
    effort_fit: str
    mnbl_recent: str
    mnbl_all_time: str
    close_neighbor_hits: int
    cw_miss_pct: float
    tactic: str
    notes: str
    microhabitats: tuple[MicrohabitatKind, ...]
    owl_window: str = ""
