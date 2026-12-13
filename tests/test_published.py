"""Tests for the compact published dataset and the offline reweather command."""

from __future__ import annotations

import json
import socket
from collections.abc import Callable
from pathlib import Path

import pytest

from birdspotter_microhabitats.build import _published_area_stats, _published_spots
from birdspotter_microhabitats.cli import main
from birdspotter_microhabitats.models import (
    AccessTier,
    AreaPolygon,
    MicrohabitatSpot,
    ScoredTarget,
    ScoutDataError,
)
from birdspotter_microhabitats.published import (
    ForecastFormatError,
    PrivateSpotPublishError,
    ProfilesFormatError,
    PublishedFormatError,
    reweather_published_dataset,
    select_microhabitat_targets,
)

ATTRIBUTION = "CBC data assets are provided by the National Audubon Society."


def _profile(species: str, mild_odds_ratio: float = 1.0, mnbl_cd: int = 3) -> dict[str, object]:
    return {
        "species": species,
        "mnbl_cd": mnbl_cd,
        "mnbl_cw": 0,
        "mnbl_rec_cd": mnbl_cd,
        "mnbl_rec_cw": 0,
        "close_neighbor_rec_cd": 5,
        "close_neighbor_weighted": 4.0,
        "near_100km_rec_cd": 8,
        "reg_cd": 20,
        "reg_cw": 1,
        "cw_miss_share": 0.1,
        "noct_odds_ratio": 1.0,
        "feed_odds_ratio": 1.0,
        "foot_odds_ratio": 1.0,
        "mild_odds_ratio": mild_odds_ratio,
        "open_water_odds_ratio": 1.0,
        "low_snow_odds_ratio": 1.0,
        "top_flags": {},
        "median_temp_f": 25.0,
        "median_snow_in": 2.0,
    }


def _forecast(date: str, low_f: float, high_f: float, snow_in: float, frozen: float) -> object:
    return {
        "date": date,
        "inputs": {
            "low_f": {"value": low_f},
            "high_f": {"value": high_f},
            "snow_depth_in": {"value": snow_in},
        },
        "added_inputs": [{"name": "lakes_frozen_share", "value": frozen}],
    }


def _spot(spot_id: str, area: str, micro: str, tier: str, an: int) -> dict[str, object]:
    return {
        "id": spot_id,
        "area": area,
        "name": f"Spot {spot_id}",
        "microhabitat": micro,
        "habitatLabel": micro.replace("_", " "),
        "accessTier": tier,
        "accessLabel": tier.replace("_", " "),
        "an": an,
        "detail": f"Detail {spot_id}",
        "lat": 44.81234,
        "lng": -93.21234,
        "w": 0,
        "t": [0],
    }


def _published() -> dict[str, object]:
    return {
        "circleCode": "MNBL",
        "circleName": "Bloomington, MN",
        "forecastLabel": "Forecast 2026-12-19 (28-35 F, 1.1 in snow, 0% lakes frozen)",
        "attribution": ATTRIBUTION,
        "areaStats": {"1": {"totalAcres": 100.0, "naturalAcres": 40.0, "developedPct": 60}},
        "targets": [
            {
                "species": "Stale Bird",
                "tier": "unusual_target",
                "weatherFit": "mild 9.9x",
                "effortFit": "general coverage",
                "tactic": "old",
                "owlWindow": "",
            }
        ],
        "weatherSummaries": ["Stale summary."],
        "accessNotes": ["Inside public park: Mni Ówe Sni", "Roadside pullout"],
        "spots": [
            _spot("seep-1", "1", "groundwater_seep", "public_park_or_trail", 0),
            _spot("seep-2", "2", "groundwater_seep", "roadside_check", 1),
            _spot("grass-1", "1", "open_grass_brush_edge", "public_park_or_trail", 0),
        ],
    }


def _profiles() -> dict[str, object]:
    return {
        "Wilson's Snipe": _profile("Wilson's Snipe", mild_odds_ratio=1.9),
        "Snow Bunting": _profile("Snow Bunting", mild_odds_ratio=0.5),
        "Field Sparrow": _profile("Field Sparrow", mnbl_cd=0),
        "Barred Owl": _profile("Barred Owl"),
        "Short-eared Owl": _profile("Short-eared Owl"),
    }


def _write_inputs(
    tmp_path: Path, published: object, profiles: object, forecast: object
) -> tuple[Path, Path, Path]:
    paths = (tmp_path / "pub.json", tmp_path / "profiles.json", tmp_path / "forecast.json")
    for path, data in zip(paths, (published, profiles, forecast), strict=True):
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return paths


def _hydrate(data: dict[str, object]) -> dict[str, tuple[str, list[str]]]:
    targets = data["targets"]
    summaries = data["weatherSummaries"]
    spots = data["spots"]
    assert isinstance(targets, list) and isinstance(summaries, list) and isinstance(spots, list)
    return {s["id"]: (summaries[s["w"]], [targets[i]["species"] for i in s["t"]]) for s in spots}


def _without_weather(spots: object) -> list[dict[str, object]]:
    assert isinstance(spots, list)
    return [{k: v for k, v in s.items() if k not in ("w", "t")} for s in spots]


def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("reweather must not open network connections")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


def test_reweather_cli_rescores_weather_fields_and_keeps_spots_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published = _published()
    pub, prof, fc = _write_inputs(
        tmp_path, published, _profiles(), _forecast("2026-12-19", 30.2, 36.4, 0.5, 0.0)
    )
    out = tmp_path / "site" / "mnbl-microhabitats.json"
    _block_network(monkeypatch)
    monkeypatch.chdir(tmp_path)

    exit_code = main(
        [
            "reweather",
            "--published",
            str(pub),
            "--profiles",
            str(prof),
            "--forecast",
            str(fc),
            "--output",
            str(out),
        ]
    )

    assert exit_code == 0
    assert not (tmp_path / "cache").exists()
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["schemaVersion"] == 1
    assert result["forecastLabel"] == "Forecast 2026-12-19 (30-36 F, 0.5 in snow, 0% lakes frozen)"
    for key in ("circleCode", "circleName", "attribution", "areaStats", "accessNotes"):
        assert result[key] == published[key]
    assert _without_weather(result["spots"]) == _without_weather(published["spots"])
    seep_note = (
        "Mild, open-water conditions allow lingering waterfowl and seep specialists to stay. "
        "Weather-favored here: Wilson's Snipe."
    )
    grass_note = "Low snow cover keeps grass seedheads and marsh margins open for hunting/foraging."
    assert _hydrate(result) == {
        "seep-1": (seep_note, ["Wilson's Snipe", "Barred Owl"]),
        "seep-2": (seep_note, ["Wilson's Snipe", "Barred Owl"]),
        "grass-1": (grass_note, ["Snow Bunting", "Short-eared Owl"]),
    }
    assert [t["species"] for t in result["targets"]] == [
        "Wilson's Snipe",
        "Barred Owl",
        "Snow Bunting",
        "Short-eared Owl",
    ]
    assert result["targets"][0]["weatherFit"] == "mild 1.9x"


def test_reweather_cold_forecast_changes_weather_notes_and_fits(tmp_path: Path) -> None:
    pub, prof, fc = _write_inputs(
        tmp_path, _published(), _profiles(), _forecast("2026-12-20", 2.0, 12.0, 6.0, 1.0)
    )

    reweather_published_dataset(pub, prof, fc, pub, require_circle_history=True)

    result = json.loads(pub.read_text(encoding="utf-8"))
    assert result["forecastLabel"] == "Forecast 2026-12-20 (2-12 F, 6.0 in snow, 100% lakes frozen)"
    hydrated = _hydrate(result)
    assert hydrated["seep-1"][0].startswith("Cold freeze concentrates open-water and seep birds")
    assert hydrated["grass-1"][0] == (
        "Deep snow pushes open-country flocks onto plowed roadsides, manure spreads, and edges. "
        "Weather-favored here: Snow Bunting."
    )
    bunting = next(t for t in result["targets"] if t["species"] == "Snow Bunting")
    assert bunting["weatherFit"] == "cold 2.0x"


def test_reweather_without_circle_history_rule_adds_unrecorded_species(tmp_path: Path) -> None:
    pub, prof, fc = _write_inputs(
        tmp_path, _published(), _profiles(), _forecast("2026-12-19", 30.0, 36.0, 0.5, 0.0)
    )

    reweather_published_dataset(pub, prof, fc, pub, require_circle_history=False)

    result = json.loads(pub.read_text(encoding="utf-8"))
    assert "Field Sparrow" in _hydrate(result)["grass-1"][1]


def _set_version(data: dict[str, object]) -> None:
    data["schemaVersion"] = 2


def _make_private(data: dict[str, object]) -> None:
    spots = data["spots"]
    assert isinstance(spots, list)
    spots[1]["accessTier"] = "private_outreach_candidate"


def _bad_note_index(data: dict[str, object]) -> None:
    spots = data["spots"]
    assert isinstance(spots, list)
    spots[0]["an"] = 9


def _unknown_microhabitat(data: dict[str, object]) -> None:
    spots = data["spots"]
    assert isinstance(spots, list)
    spots[0]["microhabitat"] = "parking_lot"


@pytest.mark.parametrize(
    ("mutate", "error", "field"),
    [
        pytest.param(_set_version, PublishedFormatError, "schemaVersion", id="unknown-version"),
        pytest.param(_bad_note_index, PublishedFormatError, "spots[0].an", id="note-out-of-range"),
        pytest.param(
            _unknown_microhabitat, PublishedFormatError, "spots[0].microhabitat", id="bad-kind"
        ),
        pytest.param(_make_private, PrivateSpotPublishError, None, id="private-spot"),
    ],
)
def test_reweather_rejects_bad_published_file_and_writes_nothing(
    tmp_path: Path,
    mutate: Callable[[dict[str, object]], None],
    error: type[ScoutDataError],
    field: str | None,
) -> None:
    published = _published()
    mutate(published)
    pub, prof, fc = _write_inputs(
        tmp_path, published, _profiles(), _forecast("2026-12-19", 30.0, 36.0, 0.5, 0.0)
    )
    out = tmp_path / "out.json"

    with pytest.raises(error) as info:
        reweather_published_dataset(pub, prof, fc, out, require_circle_history=True)

    assert not out.exists()
    if isinstance(info.value, PublishedFormatError):
        assert info.value.field == field
    if isinstance(info.value, PrivateSpotPublishError):
        assert info.value.spot_id == "seep-2"


def test_reweather_treats_null_lake_ice_as_open_water(tmp_path: Path) -> None:
    forecast = _forecast("2026-12-19", 30.0, 36.0, 0.5, 0.0)
    assert isinstance(forecast, dict)
    forecast["added_inputs"] = [{"name": "lakes_frozen_share", "value": None}]
    pub, prof, fc = _write_inputs(tmp_path, _published(), _profiles(), forecast)

    reweather_published_dataset(pub, prof, fc, pub, require_circle_history=True)

    result = json.loads(pub.read_text(encoding="utf-8"))
    assert result["forecastLabel"] == "Forecast 2026-12-19 (30-36 F, 0.5 in snow, 0% lakes frozen)"
    assert _hydrate(result)["seep-1"][0].startswith("Mild, open-water conditions")


def test_reweather_rejects_forecast_without_snow_depth(tmp_path: Path) -> None:
    forecast = _forecast("2026-12-19", 30.0, 36.0, 0.5, 0.0)
    assert isinstance(forecast, dict)
    del forecast["inputs"]["snow_depth_in"]
    pub, prof, fc = _write_inputs(tmp_path, _published(), _profiles(), forecast)

    with pytest.raises(ForecastFormatError) as info:
        reweather_published_dataset(
            pub, prof, fc, tmp_path / "out.json", require_circle_history=True
        )

    assert info.value.field == "inputs.snow_depth_in"


def test_reweather_rejects_profile_missing_odds_ratio(tmp_path: Path) -> None:
    profiles = _profiles()
    snipe = profiles["Wilson's Snipe"]
    assert isinstance(snipe, dict)
    del snipe["mild_odds_ratio"]
    pub, prof, fc = _write_inputs(
        tmp_path, _published(), profiles, _forecast("2026-12-19", 30.0, 36.0, 0.5, 0.0)
    )

    with pytest.raises(ProfilesFormatError) as info:
        reweather_published_dataset(
            pub, prof, fc, tmp_path / "out.json", require_circle_history=True
        )

    assert info.value.field == "Wilson's Snipe.mild_odds_ratio"


def _target(species: str, tier: str, score: float) -> ScoredTarget:
    return ScoredTarget(
        species=species,
        tier="owl_guide" if tier == "owl" else "unusual_target",
        score=score,
        weather_fit="weather-neutral",
        effort_fit="general coverage",
        mnbl_recent="1 cd / 0 cw",
        mnbl_all_time="1 cd / 0 cw",
        close_neighbor_hits=0,
        cw_miss_pct=0.0,
        tactic="",
        notes="",
        microhabitats=("conifer_grove",) if species != "Elsewhere" else ("landfill_gull_staging",),
    )


def test_select_microhabitat_targets_keeps_top_five_unusual_then_top_three_owls() -> None:
    standard = [_target("Elsewhere", "std", 9.0)] + [
        _target(f"Bird {i}", "std", 8.0 - i) for i in range(7)
    ]
    owls = [_target(f"Owl {i}", "owl", 5.0 - i) for i in range(4)]

    picked = select_microhabitat_targets("conifer_grove", standard, owls)

    assert [t.species for t in picked] == [
        "Bird 0",
        "Bird 1",
        "Bird 2",
        "Bird 3",
        "Bird 4",
        "Owl 0",
        "Owl 1",
        "Owl 2",
    ]


def _area(code: str) -> AreaPolygon:
    return AreaPolygon(
        area=code,
        name=f"Area {code}",
        ring=((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0)),
        min_lon=0.0,
        max_lon=1.0,
        min_lat=0.0,
        max_lat=1.0,
    )


def test_published_area_stats_sums_natural_cover_and_skips_areas_without_land_cover() -> None:
    stats = {
        "1": {
            "total_acres": 4278.4,
            "conifer_mixed_acres": 30.7,
            "deciduous_acres": 1138.4,
            "woody_wetland_acres": 37.6,
            "emergent_wetland_acres": 83.0,
            "open_grass_ag_scrub_acres": 168.8,
            "open_water_acres": 248.2,
        },
        "2": {},
    }

    published = _published_area_stats((_area("1"), _area("2")), stats)

    assert published == {"1": {"totalAcres": 4278.4, "naturalAcres": 1706.7, "developedPct": 60}}


def test_published_spots_drop_private_land_and_round_coordinates() -> None:
    def spot(spot_id: str, tier: AccessTier) -> MicrohabitatSpot:
        return MicrohabitatSpot(
            spot_id=spot_id,
            area="1",
            microhabitat="conifer_cemetery_roost",
            name="Lakewood",
            source="osm",
            lat=44.912345678,
            lon=-93.298765432,
            acres=None,
            slope_deg=None,
            aspect_deg=None,
            access_tier=tier,
            access_note="Inside public cemetery",
            is_known_landmark=True,
            detail="Cemetery",
        )

    published = _published_spots(
        [spot("pub", "public_cemetery"), spot("priv", "private_outreach_candidate")]
    )

    assert [(s.id, s.lat, s.lng, s.habitat_label, s.access_label) for s in published] == [
        ("pub", 44.91235, -93.29877, "Cemetery Roost / Fruit Trees", "Public Cemetery")
    ]
