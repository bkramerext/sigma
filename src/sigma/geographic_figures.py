"""Small-scale physical reference maps, rendered as self-contained TikZ.

No network, political boundaries, location markers or authored coordinates.
The fixed view catalogue is derived from Natural Earth physical region extents.
"""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

# Natural Earth v5.1.2 repository tag, 1:110m physical land (layer v4.0.0).
_LAND_BLOB = "04811d72fff2701ec67587e30ad8942675b511e3"
_LAND_PATH = Path(__file__).with_name("data") / "natural_earth_110m_land.geojson"
ATTRIBUTION = (
    "Made with Natural Earth (1:110m physical geography, public domain). "
    "Generalized modern coastlines; no political or maritime boundaries. "
    "Equidistant cylindrical projection; distances and areas are distorted."
)

# View rectangles are NOT region boundaries. Derived by padding the source
# feature bbox by seven degrees (at least 40 x 30 degrees), rounding outward
# to ten-degree grid lines and clamping to the valid longitude/latitude domain.
# Antimeridian-spanning features are omitted from regional views.
REGIONS: dict[str, tuple[int, int, int, int]] = {
    "World": (-180, -90, 180, 90),
    "South America": (-90, -70, -20, 20),
    "Australia": (100, -60, 170, 0),
    "Africa": (-30, -50, 60, 50),
    "Europe": (-20, 20, 80, 80),
    "Congo basin": (0, -20, 50, 20),
    "Amazon basin": (-90, -30, -30, 20),
    "Indian subcontinent": (50, 0, 100, 50),
    "Mainland Southeast Asia": (80, 0, 130, 40),
    "Sahara": (-30, 0, 50, 50),
    "Indian Ocean": (10, -70, 180, 20),
    "Bay of Bengal": (60, -10, 110, 40),
    "South China Sea": (90, -20, 140, 40),
    "Caribbean Sea": (-100, 0, -50, 40),
    "Mediterranean Sea": (-10, 20, 50, 60),
}


@lru_cache(maxsize=1)
def _land() -> tuple[tuple[tuple[tuple[float, float], ...], ...], ...]:
    raw = _LAND_PATH.read_bytes()
    # Verify exact pinned upstream Git blob bytes, before parsing.
    if hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() != _LAND_BLOB:
        raise ValueError("Natural Earth land data differs from pinned source")
    document = json.loads(raw)
    return tuple(
        tuple(
            tuple((float(x), float(y)) for x, y in ring)
            for ring in feature["geometry"]["coordinates"]
        )
        for feature in document["features"]
    )


def render_map(region: str) -> list[str] | None:
    """Return deterministic native TeX, or omit an unavailable optional map."""
    bounds = REGIONS.get(region)
    if bounds is None:
        return None
    try:
        polygons = _land()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    west, south, east, north = bounds
    scale = min(10.8 / (east - west), 6.0 / (north - south))
    width, height = (east - west) * scale, (north - south) * scale

    def xy(lon: float, lat: float) -> str:
        return f"({(lon - west) * scale:.3f},{(lat - south) * scale:.3f})"

    corner = f"({width:.3f},{height:.3f})"
    result = [
        r"\begin{tikzpicture}[x=1cm,y=1cm,font=\scriptsize]",
        r"\begin{scope}",
        r"\clip (0,0) rectangle " + corner + ";",
        r"\fill[blue!9] (0,0) rectangle " + corner + ";",
    ]
    for polygon in polygons:
        shell = polygon[0]
        if (
            max(x for x, _ in shell) < west
            or min(x for x, _ in shell) > east
            or max(y for _, y in shell) < south
            or min(y for _, y in shell) > north
        ):
            continue
        rings = [" -- ".join(xy(x, y) for x, y in ring) + " -- cycle" for ring in polygon]
        result.append(
            r"\path[fill=gray!19,draw=black!65,line width=0.25pt,even odd rule] "
            + " ".join(rings)
            + ";"
        )
    interval = 30 if east - west >= 120 else 10
    for lon in range(west + interval, east, interval):
        result.append(
            r"\draw[black!30,densely dotted,line width=0.2pt] "
            + xy(lon, south)
            + " -- "
            + xy(lon, north)
            + ";"
        )
    for lat in range(south + interval, north, interval):
        result.append(
            r"\draw[black!30,densely dotted,line width=0.2pt] "
            + xy(west, lat)
            + " -- "
            + xy(east, lat)
            + ";"
        )
    result.extend([r"\end{scope}", r"\draw[black!75] (0,0) rectangle " + corner + ";"])
    for lon in sorted({west, (west + east) // 2, east}):
        direction = "W" if lon < 0 else "E" if lon > 0 else ""
        label = f"{abs(lon)}" + r"$^\circ$" + direction
        result.append(r"\node[below] at " + xy(lon, south) + " {" + label + "};")
    for lat in sorted({south, (south + north) // 2, north}):
        direction = "S" if lat < 0 else "N" if lat > 0 else ""
        label = f"{abs(lat)}" + r"$^\circ$" + direction
        result.append(r"\node[left] at " + xy(west, lat) + " {" + label + "};")
    result.extend(
        [
            r"\node[above,font=\small\bfseries] at "
            + xy((west + east) / 2, north)
            + " {"
            + region
            + "};",
            r"\end{tikzpicture}",
        ]
    )
    return result


AUTHORING = (
    "Optional geographic illustrations: choose a map only if the saved evidence makes a "
    "broad physical geographic view materially useful to the reader. Use the maps field with "
    "region, caption, evidence_refs, claim_ids, and optional placement_after_section. "
    "Supported region names: " + ", ".join(REGIONS) + ". "
    "Use the exact region name; omit maps when no supported view fits. "
    "Do not invent coordinates, depict borders, operational routes, tactical locations, "
    "or claim that the modern generalized coastline depicts historical conditions. "
    "The map is contextual, not evidence of the findings. Write a complete evidence-linked caption."
)


def named_regions(text: str) -> tuple[str, ...]:
    """Match explicit catalogue names, not inferred place associations."""
    return tuple(
        region
        for region in REGIONS
        if region != "World"
        and re.search(r"(?<!\w)" + re.escape(region) + r"(?!\w)", text, re.IGNORECASE)
    )


def available(region: str) -> bool:
    if region not in REGIONS:
        return False
    try:
        return bool(_land())
    except (OSError, ValueError, KeyError, TypeError):
        return False


def placeholder(region: str) -> str:
    return r"\SigmaGeographicMap{" + region + "}"


def placeholder_identity(tex: str) -> tuple[tuple[str, int], ...]:
    """Protect exact region commands and their containing figure ordinal."""
    if r"\SigmaGeographicMap" not in tex:
        return ()
    return tuple(
        (match.group(0), tex.count(r"\begin{figure}", 0, match.start()))
        for match in re.finditer(r"\\SigmaGeographicMap(?:\s*\{[^{}\n]*\})?", tex)
    )


def map_signature_count(tex: str) -> int:
    """Count native map signatures in TeX, not inspected or rendered PDF maps."""
    return sum(
        r"\begin{tikzpicture}[x=1cm,y=1cm,font=\scriptsize]" in figure
        and "Made with Natural Earth" in figure
        for figure in re.findall(r"\\begin\{figure\}.*?\\end\{figure\}", tex, re.DOTALL)
    )


def expand_placeholders(tex: str, *, diagnostics: dict[str, int] | None = None) -> str:
    """Expand only trusted region names after proofreading, before compilation."""
    if diagnostics is not None:
        diagnostics.update(expanded=0, unavailable=0, unmatched=0)
    pattern = re.compile(
        r"\\begin\{figure\}(?:(?!\\begin\{figure\}).)*?"
        r"(\\SigmaGeographicMap\s*\{\s*([A-Za-z ]+?)\s*\}).*?\\end\{figure\}",
        re.DOTALL,
    )

    def expand(match: re.Match[str]) -> str:
        region = match.group(2)
        geometry = render_map(region)
        if geometry is None:
            if diagnostics is not None:
                diagnostics["unavailable"] += 1
            return ""
        if diagnostics is not None:
            diagnostics["expanded"] += 1
        return match.group(0).replace(match.group(1), "\n".join(geometry), 1)

    if r"\SigmaGeographicMap" not in tex:
        return tex
    result = pattern.sub(expand, tex)
    if diagnostics is not None:
        diagnostics["unmatched"] = len(placeholder_identity(result))
    return result
