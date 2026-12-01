import json
import math
from pathlib import Path

import pandas as pd
import pytest

from heatmap import MAX_CELLS, crime_cells, heatmap_points, parse_point, UNKNOWN_TYPE

CSV = Path(__file__).resolve().parents[1] / "crime_rate.csv"


def test_parses_point_strings():
    assert parse_point("POINT (-122.16835 37.75697)") == (-122.16835, 37.75697)


@pytest.mark.parametrize("value", [None, math.nan, "", "POINT EMPTY", "POINT (0 0)", "POINT (500 37)", 42])
def test_rejects_missing_or_invalid_locations(value):
    assert parse_point(value) is None


def test_missing_crime_type_becomes_unknown_instead_of_nan():
    crimes = [{"CRIMETYPE": math.nan, "Location": "POINT (-122.2 37.8)"}, {"Location": "POINT (-122.3 37.8)"}]
    points = heatmap_points(crime_cells(crimes), [])
    assert [p["properties"]["type"] for p in points] == [UNKNOWN_TYPE, UNKNOWN_TYPE]


def test_reports_without_a_usable_location_are_skipped():
    reports = [
        {"incident_type": "ROBBERY", "location": {"lat": 37.8, "lon": -122.27}},
        {"incident_type": "ROBBERY", "location": {"lat": None, "lon": None}},
        {"incident_type": "ROBBERY", "location": {}},
        {"incident_type": "ROBBERY"},
        {"incident_type": "ROBBERY", "location": {"lat": "abc", "lon": -122}},
    ]
    points = heatmap_points([], reports)
    assert len(points) == 1
    assert points[0]["geometry"]["coordinates"] == [-122.27, 37.8]
    assert points[0]["properties"] == {"type": "ROBBERY", "intensity": 0.9}


def test_dataset_imported_with_pandas_gives_strict_json():
    # Importing the CSV with pandas stores empty cells as NaN, which is how
    # the heatmap broke. The response must still be valid strict JSON.
    crimes = pd.read_csv(CSV).to_dict("records")
    assert any(isinstance(c["Location"], float) for c in crimes)

    points = heatmap_points(crime_cells(crimes), [])

    body = json.dumps(points, allow_nan=False)
    assert len(json.loads(body)) == MAX_CELLS


def test_crimes_in_one_cell_become_one_hotspot_at_their_average_position():
    crimes = [
        {"CRIMETYPE": "ROBBERY", "Location": "POINT (-122.27010 37.80010)"},
        {"CRIMETYPE": "ROBBERY", "Location": "POINT (-122.27030 37.80030)"},
        {"CRIMETYPE": "BURGLARY", "Location": "POINT (-122.27020 37.80020)"},
        {"CRIMETYPE": "VANDALISM", "Location": "POINT (-122.25010 37.81010)"},
    ]
    cells = crime_cells(crimes)
    assert [c["properties"]["count"] for c in cells] == [3, 1]
    busy, quiet = cells
    assert busy["geometry"]["coordinates"] == pytest.approx([-122.2702, 37.8002])
    assert busy["properties"]["type"] == "ROBBERY"
    assert busy["properties"]["intensity"] == 1.0
    assert 0 < quiet["properties"]["intensity"] < 1


def test_a_known_type_beats_unknown_in_a_cell():
    crimes = [
        {"Location": "POINT (-122.2701 37.8001)"},
        {"Location": "POINT (-122.2702 37.8002)"},
        {"CRIMETYPE": "ARSON", "Location": "POINT (-122.2703 37.8003)"},
    ]
    assert crime_cells(crimes)[0]["properties"]["type"] == "ARSON"


def test_only_the_busiest_cells_are_kept():
    crimes = [{"Location": f"POINT ({-122.30 + i * 0.01:.2f} 37.80)"} for i in range(5)]
    crimes += [{"Location": "POINT (-122.2001 37.8001)"}] * 3
    cells = crime_cells(crimes, max_cells=2)
    assert len(cells) == 2
    assert cells[0]["properties"]["count"] == 3
    assert crime_cells([]) == []


def test_the_whole_dataset_is_counted_not_a_slice():
    # The route used to send the first 150 rows only. Every hotspot sent now
    # stands for at least as many crimes as any cell left out, and together
    # they hold more than half of all located crimes.
    crimes = pd.read_csv(CSV).to_dict("records")
    located = sum(parse_point(c["Location"]) is not None for c in crimes)
    every_cell = crime_cells(crimes, max_cells=10**9)
    sent = crime_cells(crimes)
    assert sum(c["properties"]["count"] for c in every_cell) == located
    assert sum(c["properties"]["count"] for c in sent) > located / 2
    smallest_sent = sent[-1]["properties"]["count"]
    assert all(c["properties"]["count"] <= smallest_sent for c in every_cell[len(sent):])
