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
