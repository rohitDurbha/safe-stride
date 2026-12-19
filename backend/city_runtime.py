"""Everything one city needs to answer a route: streets, scores and reports.

Oakland is loaded when the server starts. The other cities are loaded the
first time someone needs them, so nobody in one city waits for the streets of
another. Their street maps and police data are built by the deploy and only
read here, never downloaded during a request.
"""
from __future__ import annotations

import json
import threading

from crime_index import load_index
from report_feed import ReportFeed
from routing import SafetyRouter, crimes_from_records
from street_graph import read_pack


class CityUnavailable(Exception):
    """This server has no street map or police data for the city."""


class CityRuntime:
    def __init__(self, city, streets, router, reports):
        self.city = city
        self.streets = streets
        self.router = router
        # What each counted report added to which streets, so a deleted one
        # comes off by exactly the same amounts.
        self._shares = {}
        self.feed = ReportFeed(reports, self._score, remove=self._unscore)

    def _score(self, docs):
        docs = [doc for doc in self.local(docs) if doc.get("_id") not in self._shares]
        lons, lats, types, times, ids = [], [], [], [], []
        for doc in docs:
            record = crimes_from_records([], [doc])
            if record[0]:
                for column, value in zip((lons, lats, types, times), record):
                    column.append(value[0])
                ids.append(doc.get("_id"))
        point_idx, edge_idx, day, night = self.router.record_shares(lons, lats, types, times)
        self.router.add_shares(edge_idx, day, night)
        for n, report_id in enumerate(ids):
            mine = point_idx == n
            if report_id is not None:
                self._shares[report_id] = (edge_idx[mine], day[mine], night[mine])

    def _unscore(self, ids):
        for report_id in ids:
            share = self._shares.pop(report_id, None)
            if share is not None:
                self.router.add_shares(*share, sign=-1.0)

    def local(self, docs):
        """The reports that happened in this city."""
        return [doc for doc in docs if _inside(self.city, doc.get("location"))]


def _inside(city, location):
    try:
        return city.contains(float(location["lat"]), float(location["lon"]))
    except (KeyError, TypeError, ValueError):
        return False


def load_city(city, reports):
    """Read the files the deploy built for this city."""
    try:
        streets = read_pack(city.graph_file)
    except (OSError, ValueError) as exc:
        raise CityUnavailable(f"No street map for {city.name}: {exc}") from exc
    index = load_index(streets.edge_count, city.index_file)
    if index is None:
        raise CityUnavailable(f"No police data for {city.name}")
    router = SafetyRouter.from_pack(streets)
    router.add_crime_index(index)
    return CityRuntime(city, streets, router, reports)


class CityRuntimes:
    """Hands out loaded cities, loading each one once."""

    def __init__(self, reports, load=load_city, log=print):
        self._reports = reports
        self._load = load
        self._log = log
        self._loaded = {}
        self._lock = threading.Lock()

    def add(self, runtime):
        self._loaded[runtime.city.key] = runtime

    def get(self, city):
        """The loaded city. Raises CityUnavailable when its files are missing."""
        with self._lock:
            if city.key not in self._loaded:
                self._loaded[city.key] = self._load(city, self._reports)
                self._log(f"Loaded {city.name}")
            return self._loaded[city.key]

    def expire_reports(self):
        """Read reports again before the next route, because one was just saved."""
        for runtime in list(self._loaded.values()):
            runtime.feed.expire()

    def keys(self):
        return sorted(self._loaded)


def read_heatmap(city):
    """The city's saved hotspots and the dates they cover, or None."""
    try:
        return json.loads(city.heatmap_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
