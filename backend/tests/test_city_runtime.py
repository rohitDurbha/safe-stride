"""Loading the cities beyond Oakland from the files the deploy builds."""
import dataclasses
import json
from datetime import datetime, timezone

import mongomock
import pytest

import cities
import city_runtime as CR
from crime_index import build_index, save_heatmap, save_index
from street_graph import save_pack
from test_startup_profile import CRIMES, grid_pack


@pytest.fixture
def city(tmp_path, monkeypatch):
    """A city with Oakland's small test grid and its own files."""
    monkeypatch.setattr(cities, "CACHE", tmp_path)
    return dataclasses.replace(cities.OAKLAND, key="test-city", name="Test City")


def build_files(city):
    pack = grid_pack()
    save_pack(pack, city.graph_file)
    index = build_index(pack, CRIMES)
    save_index(index, city.index_file)
    save_heatmap(index, city.heatmap_file)


def test_a_city_loads_once_with_its_crimes_scored(city):
    build_files(city)
    loads = []

    def load(which, reports):
        loads.append(which.key)
        return CR.load_city(which, reports)

    runtimes = CR.CityRuntimes(mongomock.MongoClient().db.incident_reports, load=load, log=lambda m: None)
    runtime = runtimes.get(city)
    assert runtimes.get(city) is runtime
    assert loads == ["test-city"]
    assert runtime.router.hot_day.max() > 0


def test_missing_files_make_only_that_city_unavailable(city):
    runtimes = CR.CityRuntimes(None, log=lambda m: None)
    with pytest.raises(CR.CityUnavailable, match="No street map"):
        runtimes.get(city)
    save_pack(grid_pack(), city.graph_file)
    with pytest.raises(CR.CityUnavailable, match="No police data"):
        runtimes.get(city)
    assert CR.read_heatmap(city) is None


def test_a_city_counts_the_reports_filed_in_it(city):
    build_files(city)
    reports = mongomock.MongoClient().db.incident_reports
    runtime = CR.load_city(city, reports)
    lon, lat = runtime.streets.node_lonlat[0]
    before = runtime.router.hot_night.copy()
    now = datetime.now(timezone.utc)
    reports.insert_one({"incident_type": "ROBBERY", "timestamp": now, "location": {"lat": 37.3362, "lon": -121.8906}})
    runtime.feed.refresh()
    assert (runtime.router.hot_night == before).all()
    reports.insert_one({"incident_type": "ROBBERY", "timestamp": now, "location": {"lat": float(lat), "lon": float(lon)}})
    runtime.feed.expire()
    runtime.feed.refresh()
    assert runtime.router.hot_night.max() > before.max()


def test_the_saved_heatmap_says_which_days_it_covers(city):
    build_files(city)
    saved = CR.read_heatmap(city)
    assert (saved["first_day"], saved["last_day"]) == ("2025-01-20", "2025-01-21")
    assert saved["crimes"] == 2 and len(saved["cells"]) == 2
    json.dumps(saved)


def test_the_boxes_do_not_overlap():
    for city in cities.CITIES:
        middle = ((city.south + city.north) / 2, (city.west + city.east) / 2)
        assert [c for c in cities.CITIES if c.contains(*middle)] == [city]
    assert cities.city_at(37.7955, -122.3937) is cities.SAN_FRANCISCO
    assert cities.city_at(37.8044, -122.2711) is cities.OAKLAND
    assert cities.city_at(37.5485, -121.9886) is None  # Fremont


def test_a_deleted_report_comes_off_the_streets_by_exactly_what_it_added(city):
    import numpy as np

    from report_feed import DELETED_CHECK_SECONDS

    build_files(city)
    reports = mongomock.MongoClient().db.incident_reports
    runtime = CR.load_city(city, reports)
    clock = [0.0]
    runtime.feed.clock = lambda: clock[0]
    before_day, before_night = runtime.router.hot_day.copy(), runtime.router.hot_night.copy()
    corners = [runtime.streets.node_lonlat[i] for i in (0, 1)]
    now = datetime.now(timezone.utc)
    kept, deleted = (reports.insert_one({"incident_type": "ROBBERY", "timestamp": now,
                                         "location": {"lat": float(lat), "lon": float(lon)}}).inserted_id
                     for lon, lat in corners)
    runtime.feed.refresh()
    with_both = runtime.router.hot_night.copy()
    assert with_both.max() > before_night.max()

    reports.delete_one({"_id": deleted})
    clock[0] += DELETED_CHECK_SECONDS
    runtime.feed.refresh()
    assert runtime.feed.counted == 1
    assert (runtime.router.hot_night < with_both).any()
    assert (runtime.router.hot_night > before_night).any()  # the kept report still counts

    reports.delete_one({"_id": kept})
    clock[0] += DELETED_CHECK_SECONDS
    runtime.feed.refresh()
    assert np.allclose(runtime.router.hot_day, before_day, atol=1e-9)
    assert np.allclose(runtime.router.hot_night, before_night, atol=1e-9)
    assert (runtime.router.raw_night >= 0).all()


def test_reports_scored_at_startup_can_be_taken_off_again(city):
    import numpy as np

    build_files(city)
    reports = mongomock.MongoClient().db.incident_reports
    runtime = CR.load_city(city, reports)
    before = runtime.router.hot_night.copy()
    lon, lat = runtime.streets.node_lonlat[0]
    doc = {"incident_type": "ROBBERY", "timestamp": datetime.now(timezone.utc),
           "location": {"lat": float(lat), "lon": float(lon)}}
    reports.insert_one(doc)
    runtime.feed.prime([doc])
    assert runtime.router.hot_night.max() > before.max()
    reports.delete_one({"_id": doc["_id"]})
    runtime.feed.expire()
    runtime.feed.refresh()
    assert np.allclose(runtime.router.hot_night, before, atol=1e-9)
