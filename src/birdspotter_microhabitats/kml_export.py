"""KML 2.2 exporter for CBC Scout (full-circle, per-area, and private-outreach layers)."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

from birdspotter_microhabitats.models import (
    AccessTier,
    AreaPolygon,
    MicrohabitatKind,
    MicrohabitatSpot,
    ScoredTarget,
)

logger = logging.getLogger(__name__)

KML_NS = "http://www.opengis.net/kml/2.2"
AUDUBON_CREDIT = (
    "CBC data assets are provided by the National Audubon Society and through the generous "
    "efforts of Birds Canada and countless volunteers across the Western Hemisphere."
)

# KML uses AABBGGRR hex color format.
MICROHABITAT_STYLES: dict[MicrohabitatKind, tuple[str, str]] = {
    "groundwater_seep": ("ffc78402", "http://maps.google.com/mapfiles/kml/paddle/blu-circle.png"),
    "south_facing_wooded_bluff": (
        "ff0c58ea",
        "http://maps.google.com/mapfiles/kml/paddle/ylw-diamond.png",
    ),
    "conifer_grove": ("ff3d8015", "http://maps.google.com/mapfiles/kml/paddle/grn-circle.png"),
    "conifer_cemetery_roost": (
        "ffed3a7c",
        "http://maps.google.com/mapfiles/kml/paddle/purple-circle.png",
    ),
    "warm_water_outflow": (
        "ff2626dc",
        "http://maps.google.com/mapfiles/kml/paddle/red-circle.png",
    ),
    "landfill_gull_staging": (
        "ff1b1b99",
        "http://maps.google.com/mapfiles/kml/paddle/red-stars.png",
    ),
    "emergent_wetland": (
        "ff88940d",
        "http://maps.google.com/mapfiles/kml/paddle/ltblu-circle.png",
    ),
    "woody_wetland": ("ff55751e", "http://maps.google.com/mapfiles/kml/paddle/grn-blank.png"),
    "open_grass_brush_edge": (
        "ff048aca",
        "http://maps.google.com/mapfiles/kml/paddle/ylw-circle.png",
    ),
    "deciduous_bluff_woods": (
        "ff3d8015",
        "http://maps.google.com/mapfiles/kml/paddle/grn-diamond.png",
    ),
    "open_water_pocket": (
        "ffc78402",
        "http://maps.google.com/mapfiles/kml/paddle/blu-blank.png",
    ),
    "urban_feeder_edge": (
        "ff666666",
        "http://maps.google.com/mapfiles/kml/paddle/wht-circle.png",
    ),
}

ACCESS_LABELS: dict[AccessTier, str] = {
    "public_park_or_trail": "Public Parks and Trails",
    "public_cemetery": "Public Cemeteries",
    "special_access_coordinated": "Special Access (Coordinate Ahead)",
    "roadside_check": "Roadside and Overlook Checks",
    "private_outreach_candidate": "Private Land (Outreach / Permission Needed)",
}


def _build_kml_root(doc_name: str, doc_desc: str) -> tuple[ET.Element, ET.Element]:
    kml = ET.Element("kml", {"xmlns": KML_NS})
    doc = ET.SubElement(kml, "Document")
    ET.SubElement(doc, "name").text = doc_name
    ET.SubElement(doc, "description").text = doc_desc
    for micro, (color, icon_href) in MICROHABITAT_STYLES.items():
        style = ET.SubElement(doc, "Style", {"id": f"style_{micro}"})
        icon_style = ET.SubElement(style, "IconStyle")
        ET.SubElement(icon_style, "color").text = color
        ET.SubElement(icon_style, "scale").text = "0.9"
        icon = ET.SubElement(icon_style, "Icon")
        ET.SubElement(icon, "href").text = icon_href
    return kml, doc


def _add_placemark(
    parent: ET.Element,
    spot: MicrohabitatSpot,
    live_targets: list[ScoredTarget],
    owl_targets: list[ScoredTarget],
) -> None:
    pm = ET.SubElement(parent, "Placemark")
    ET.SubElement(pm, "name").text = spot.name
    ET.SubElement(pm, "styleUrl").text = f"#style_{spot.microhabitat}"

    matched_live = [
        f"{t.species} ({t.weather_fit})"
        for t in live_targets
        if spot.microhabitat in t.microhabitats
    ][:4]
    matched_owls = [
        f"{t.species} ({t.owl_window})" for t in owl_targets if spot.microhabitat in t.microhabitats
    ][:4]

    desc_lines = [
        f"Area {spot.area} | {spot.microhabitat.replace('_', ' ')}",
        f"Access: {ACCESS_LABELS[spot.access_tier]} - {spot.access_note}",
        f"Details: {spot.detail}",
        f"Coordinates: {spot.lat:.5f}, {spot.lon:.5f}",
    ]
    if matched_live:
        desc_lines.append("Forecast targets: " + "; ".join(matched_live))
    if matched_owls:
        desc_lines.append("Owl guide notes: " + "; ".join(matched_owls))
    ET.SubElement(pm, "description").text = "\n".join(desc_lines)

    ext = ET.SubElement(pm, "ExtendedData")
    for k, v in (
        ("area", spot.area),
        ("microhabitat", spot.microhabitat),
        ("access_tier", spot.access_tier),
        ("source", spot.source),
    ):
        data_el = ET.SubElement(ext, "Data", {"name": k})
        ET.SubElement(data_el, "value").text = v

    point = ET.SubElement(pm, "Point")
    ET.SubElement(point, "coordinates").text = f"{spot.lon:.5f},{spot.lat:.5f},0"


def _write_kml(root: ET.Element, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(root, space="  ")
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    out_path.write_bytes(xml_bytes)


def export_kml_bundle(
    kml_dir: Path,
    circle_code: str,
    circle_name: str,
    scenario_label: str,
    areas: tuple[AreaPolygon, ...],
    spots: list[MicrohabitatSpot],
    live_targets: list[ScoredTarget],
    owl_targets: list[ScoredTarget],
) -> dict[str, int]:
    """Export full-circle counter KML, per-area KMLs, and a separate private-outreach KML."""
    code_lower = circle_code.lower()
    counter_spots = [s for s in spots if s.access_tier != "private_outreach_candidate"]
    private_spots = [s for s in spots if s.access_tier == "private_outreach_candidate"]

    by_area_counter: dict[str, list[MicrohabitatSpot]] = defaultdict(list)
    for spot in counter_spots:
        by_area_counter[spot.area].append(spot)

    by_area_private: dict[str, list[MicrohabitatSpot]] = defaultdict(list)
    for spot in private_spots:
        by_area_private[spot.area].append(spot)

    # 1. Full-circle counter KML (public + special-access + roadside only)
    full_root, full_doc = _build_kml_root(
        f"{circle_name} CBC Scouting Points ({circle_code})",
        (
            f"Public, special-access, and roadside microhabitat pointers conditioned on "
            f"{scenario_label}. Private parcels excluded. {AUDUBON_CREDIT}"
        ),
    )
    for area in areas:
        a_spots = by_area_counter.get(area.area, [])
        if not a_spots:
            continue
        folder = ET.SubElement(full_doc, "Folder")
        ET.SubElement(folder, "name").text = area.name
        for spot in a_spots:
            _add_placemark(folder, spot, live_targets, owl_targets)
    _write_kml(full_root, kml_dir / f"{code_lower}-scouting.kml")

    # 2. Per-area KMLs (one file per Area, grouped by access tier for CBC Scout)
    area_files_written = 0
    access_order: tuple[AccessTier, ...] = (
        "public_park_or_trail",
        "public_cemetery",
        "special_access_coordinated",
        "roadside_check",
    )
    for area in areas:
        a_spots = by_area_counter.get(area.area, [])
        if not a_spots:
            continue
        a_root, a_doc = _build_kml_root(
            f"{circle_name} CBC - {area.name} Scouting Pointers",
            (
                f"Microhabitat pointers for {area.name} conditioned on {scenario_label}. "
                f"Private parcels excluded. {AUDUBON_CREDIT}"
            ),
        )
        for tier in access_order:
            t_spots = [s for s in a_spots if s.access_tier == tier]
            if not t_spots:
                continue
            folder = ET.SubElement(a_doc, "Folder")
            ET.SubElement(folder, "name").text = ACCESS_LABELS[tier]
            for spot in t_spots:
                _add_placemark(folder, spot, live_targets, owl_targets)
        _write_kml(a_root, kml_dir / "areas" / f"area-{area.area}.kml")
        area_files_written += 1

    # 3. Separate Private-Land Outreach KML (coordinator use only)
    priv_root, priv_doc = _build_kml_root(
        f"{circle_name} CBC - Private-Land Outreach Candidates ({circle_code})",
        (
            "Coordinator reference only: microhabitats outside mapped public parks/trails for "
            "asking landowner permission or recruiting feeder/property counters. Do not distribute "
            f"as public count access. {AUDUBON_CREDIT}"
        ),
    )
    for area in areas:
        p_spots = by_area_private.get(area.area, [])
        if not p_spots:
            continue
        folder = ET.SubElement(priv_doc, "Folder")
        ET.SubElement(folder, "name").text = area.name
        for spot in p_spots:
            _add_placemark(folder, spot, live_targets, owl_targets)
    _write_kml(priv_root, kml_dir / f"{code_lower}-private-outreach.kml")

    logger.info(
        "Exported KML bundle -> %s (%d counter spots across %d area KMLs, %d private spots)",
        kml_dir,
        len(counter_spots),
        area_files_written,
        len(private_spots),
    )
    return {
        "counter_spots": len(counter_spots),
        "area_kml_files": area_files_written,
        "private_outreach_spots": len(private_spots),
    }
