"""Build the GeoJSON points behind the heatmap.

Crime records imported from crime_rate.csv can have empty cells, which
MongoDB may hold as NaN or leave out entirely. A NaN Location used to crash
the /heatmap_data route, and a NaN crime type was sent to the browser as a
bare NaN, which is not valid JSON. Either one left the heatmap empty, so
every value is checked here before it reaches the response.

The route used to send the first 150 crimes MongoDB returned, about 1 in 70
of the dataset, so the hotspots were an arbitrary sample. Crimes are now
counted per grid cell once when the server starts (crime_cells), and only
the newest reports are read per request.
"""
import math
import re
from collections import Counter

POINT_PATTERN = re.compile(r"POINT\s*\(\s*(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s*\)")

CRIME_INTENSITY = 0.7
REPORT_INTENSITY = 0.9
UNKNOWN_TYPE = "UNKNOWN"

# Crimes are counted in square cells of this many degrees (about 220 m north
# to south and 175 m east to west in Oakland), and only the busiest cells are
# sent, so the map shows where crime really clusters across the whole dataset
# instead of an arbitrary slice of it.
CELL_DEGREES = 0.002
MAX_CELLS = 400
MIN_CELL_INTENSITY = 0.15


def _number(value):
    """Return value as a finite float, or None."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _valid_coordinates(lon, lat):
    if lon is None or lat is None:
        return False
    # (0, 0) is what a report without a location used to fall back to.
    if lon == 0 and lat == 0:
        return False
    return -180 <= lon <= 180 and -90 <= lat <= 90


def _label(value):
    if isinstance(value, str) and value.strip():
        return value.strip()
    return UNKNOWN_TYPE


def _feature(lon, lat, label, intensity, count=None):
    properties = {"type": label, "intensity": intensity}
    if count is not None:
        properties["count"] = count
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": properties,
    }


def parse_point(location):
    """Turn a 'POINT (lon lat)' string into (lon, lat), or None."""
    if not isinstance(location, str):
        return None
    match = POINT_PATTERN.search(location)
    if not match:
        return None
    lon, lat = _number(match.group(1)), _number(match.group(2))
    return (lon, lat) if _valid_coordinates(lon, lat) else None


def crime_features(crimes):
    features = []
    for crime in crimes:
        point = parse_point(crime.get("Location"))
        if point is None:
            continue
        features.append(_feature(point[0], point[1], _label(crime.get("CRIMETYPE")), CRIME_INTENSITY))
    return features


def crime_cells(crimes, cell_degrees=CELL_DEGREES, max_cells=MAX_CELLS):
    """Count crimes per grid cell and return the busiest cells as features.

    Each feature sits at the average position of the crimes in its cell, its
    type is the most common crime there, count is how many crimes it holds,
    and intensity grows with the log of the count so one very busy block does
    not wash out every other hotspot.
    """
    cells = {}
    for crime in crimes:
        point = parse_point(crime.get("Location"))
        if point is None:
            continue
        key = (math.floor(point[0] / cell_degrees), math.floor(point[1] / cell_degrees))
        cell = cells.get(key)
        if cell is None:
            cell = cells[key] = {"lon": 0.0, "lat": 0.0, "count": 0, "types": Counter()}
        cell["lon"] += point[0]
        cell["lat"] += point[1]
        cell["count"] += 1
        cell["types"][_label(crime.get("CRIMETYPE"))] += 1

    if not cells:
        return []
    busiest = sorted(cells.items(), key=lambda item: (-item[1]["count"], item[0]))[:max_cells]
    top = math.log1p(busiest[0][1]["count"])
    features = []
    for _, cell in busiest:
        count = cell["count"]
        intensity = max(MIN_CELL_INTENSITY, math.log1p(count) / top)
        # Prefer a real crime type over UNKNOWN when a cell has both.
        types = cell["types"].most_common()
        label = next((t for t, _ in types if t != UNKNOWN_TYPE), types[0][0])
        features.append(_feature(
            round(cell["lon"] / count, 6), round(cell["lat"] / count, 6),
            label, round(intensity, 3), count,
        ))
    return features


def report_features(reports):
    features = []
    for report in reports:
        location = report.get("location")
        if not isinstance(location, dict):
            continue
        lon, lat = _number(location.get("lon")), _number(location.get("lat"))
        if not _valid_coordinates(lon, lat):
            continue
        features.append(_feature(lon, lat, _label(report.get("incident_type")), REPORT_INTENSITY))
    return features


def heatmap_points(cells, reports):
    """Join precomputed crime cells (from crime_cells) with recent reports."""
    return list(cells) + report_features(reports)
