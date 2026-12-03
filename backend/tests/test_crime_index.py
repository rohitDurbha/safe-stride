from datetime import datetime

import numpy as np
import pytest

import crime_index
import routing
import seed_crimes
from crime_index import build_index, load_index, save_index
from heatmap import crime_cells
from routing import SafetyRouter, crimes_from_records
from test_startup_profile import ROUTE_END, ROUTE_START, grid_pack
from street_graph import save_pack

NOW = datetime(2025, 3, 1, 12, 0)


def crime(kind, when, lon, lat):
    return {"CRIMETYPE": kind, "DATETIME": when, "Location": f"POINT ({lon} {lat})"}


CRIMES = [
    crime("ROBBERY", "01/20/2025 05:05:00 PM", ROUTE_START[1], ROUTE_START[0]),  # day
    crime("FELONY ASSAULT", "02/27/2025 11:30:00 PM", ROUTE_START[1] + 0.0004, ROUTE_START[0]),  # night
    crime("PETTY THEFT", "", ROUTE_END[1], ROUTE_END[0]),  # time unknown
    crime("SOMETHING NEW", "03/05/2025 09:00:00 AM", ROUTE_END[1] - 0.0005, ROUTE_END[0]),  # after NOW
    crime("VANDALISM", "06/01/2019 02:00:00 AM", ROUTE_END[1], ROUTE_END[0] - 0.0007),  # old
    crime("FRAUD", "01/01/2025 01:00:00 PM", "", ""),  # no location, skipped
    {"CRIMETYPE": "ARSON", "DATETIME": "01/02/2025 01:00:00 PM"},  # no Location at all
]


def test_vector_weights_match_the_per_crime_weights():
    index = build_index(grid_pack(), CRIMES)
    _, _, types, times = crimes_from_records(CRIMES, [])
    want_day, want_night = routing.crime_weights(types, times, NOW)

    day, night = crime_index.crime_weights(index, NOW)

    assert index.crime_count == 5
    np.testing.assert_allclose(day, want_day)
    np.testing.assert_allclose(night, want_night)


def test_the_index_scores_every_street_exactly_like_reading_the_crimes():
    old = SafetyRouter.from_pack(grid_pack(), now=NOW)
    old_scored = old.add_records(*crimes_from_records(CRIMES, []))
    new = SafetyRouter.from_pack(grid_pack(), now=NOW)
    new_scored = new.add_crime_index(build_index(grid_pack(), CRIMES))

    assert new_scored == old_scored > 0
    for key in old.edge_keys:
        a, b = old.graph.edges[key], new.graph.edges[key]
        assert b["hot_day"] == pytest.approx(a["hot_day"])
        assert b["hot_night"] == pytest.approx(a["hot_night"])

    start, end = grid_pack().nearest_node(ROUTE_START[1], ROUTE_START[0]), grid_pack().nearest_node(ROUTE_END[1], ROUTE_END[0])
    assert new.route(start, end, night=True).summary() == old.route(start, end, night=True).summary()


def test_the_index_carries_the_heatmap_cells():
    assert build_index(grid_pack(), CRIMES).heatmap_cells == crime_cells(CRIMES)


def test_an_index_for_another_graph_is_refused_by_the_router():
    index = build_index(grid_pack(), CRIMES)
    index.edge_count += 1
    with pytest.raises(ValueError, match="another street graph"):
        SafetyRouter.from_pack(grid_pack(), now=NOW).add_crime_index(index)


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "index.pkl.gz"
    index = build_index(grid_pack(), CRIMES)
    save_index(index, path)

    loaded = load_index(index.edge_count, path, log=lambda _m: None)

    assert loaded is not None
    np.testing.assert_array_equal(loaded.edge_idx, index.edge_idx)
    np.testing.assert_array_equal(loaded.period, index.period)
    assert loaded.heatmap_cells == index.heatmap_cells
    assert not (tmp_path / "index.pkl.gz.tmp").exists()


def test_load_falls_back_to_mongodb_when_the_index_cannot_be_used(tmp_path, monkeypatch):
    messages = []
    log = messages.append
    path = tmp_path / "index.pkl.gz"
    index = build_index(grid_pack(), CRIMES)

    assert load_index(index.edge_count, path, log=log) is None  # missing

    save_index(index, path)
    assert load_index(index.edge_count + 1, path, log=log) is None  # another graph

    path.write_bytes(b"not gzip")
    assert load_index(index.edge_count, path, log=log) is None  # unreadable

    monkeypatch.setattr(crime_index, "INDEX_VERSION", 99)
    save_index(index, path)
    monkeypatch.setattr(crime_index, "INDEX_VERSION", 1)
    assert load_index(index.edge_count, path, log=log) is None  # older version

    assert len(messages) == 4 and all("reading crimes from MongoDB" in m for m in messages)


def test_index_path_reads_crime_index_path():
    assert crime_index.index_path({}) == crime_index.DEFAULT_INDEX_PATH
    assert str(crime_index.index_path({"CRIME_INDEX_PATH": " /tmp/x.pkl.gz "})) == "/tmp/x.pkl.gz"


def test_main_builds_the_index_from_the_csv_for_the_packed_graph(tmp_path, monkeypatch, capsys):
    graph = tmp_path / "graph.pkl.gz"
    save_pack(grid_pack(), graph)
    out = tmp_path / "index.pkl.gz"
    monkeypatch.setenv("CRIME_INDEX_PATH", str(out))
    monkeypatch.setattr(seed_crimes, "read_crimes", lambda: CRIMES)

    crime_index.main([str(graph)])

    assert "Matched 5 crimes to streets" in capsys.readouterr().out
    assert load_index(len(grid_pack().edge_keys), out, log=lambda _m: None).crime_count == 5


def test_main_stops_with_a_hint_when_the_graph_is_missing(tmp_path):
    with pytest.raises(SystemExit, match="street_graph.py"):
        crime_index.main([str(tmp_path / "missing.pkl.gz")])
