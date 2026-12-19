"""Safety-aware walking routes for SafeStride.

How a route is chosen
---------------------
Every street segment (graph edge) gets a crime exposure score. Each crime
spreads its weight over nearby streets with a Gaussian falloff, so a street
right next to a cluster of incidents scores high and the next block over
scores a little. Before this module, a crime only counted if it sat inside
a 25 m buffer, so one block away from a hotspot looked perfectly safe.

A crime's weight is the product of three things.

* Severity for someone on foot. Robbery and assault count far more than
  car break-ins, fraud or a stolen vehicle.
* Recency. Older incidents fade with a 90 day half-life but never drop
  below a floor, so the historic dataset still matters.
* Time of day. Crimes that happened in the same period as the walk (day or
  night) count fully and the others count partly, so night routes avoid
  places that are dangerous at night.

The cost of walking an edge is

    cost = length * (1 + darkness_penalty) + safety_weight * hot

where ``hot = log1p(exposure)``. The log keeps one very busy downtown block
from swamping everything else, and ``safety_weight`` is in metres, so it
reads as "how far out of the way to walk to avoid one unit of danger".
At night, streets OpenStreetMap tags as unlit cost extra, and untagged
streets cost a little extra.

Routes are found with Dijkstra's algorithm over plain lists built from the
packed street arrays, so the server needs neither networkx nor a graph
object, and scoring streets is a few vector operations.

Finally, the route is never allowed to wander more than ``max_detour``
times the length of the plain shortest path. If the safest route is longer
than that, the safety weight is halved until the route fits, so people get
the safest route that is still a reasonable walk.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import heapq
from itertools import count
from zoneinfo import ZoneInfo

import numpy as np
import shapely

METRIC_CRS = "EPSG:32610"  # UTM zone 10N, metres, covers the Bay Area
LOCAL_TZ = ZoneInfo("America/Los_Angeles")

KERNEL_SIGMA_M = 40.0
KERNEL_RADIUS_M = 120.0

HALF_LIFE_DAYS = 90.0
RECENCY_FLOOR = 0.35

SAME_PERIOD_WEIGHT = 1.0
OTHER_PERIOD_WEIGHT = 0.4
NIGHT_START_HOUR = 19
NIGHT_END_HOUR = 6

DEFAULT_SAFETY_WEIGHT_M = 300.0
DEFAULT_MAX_DETOUR = 1.5
MIN_SAFETY_WEIGHT_M = 10.0

UNLIT_PENALTY = 0.5
UNKNOWN_LIGHTING_PENALTY = 0.1

# How dangerous each category is for a pedestrian, from 0 to 1.
DEFAULT_SEVERITY = 0.3
SEVERITY = {
    "HOMICIDE": 1.0,
    "FORCIBLE RAPE": 1.0,
    "KIDNAPPING": 0.95,
    "FELONY ASSAULT": 0.9,
    "ROBBERY": 0.9,
    "WEAPONS": 0.8,
    "BRANDISHING": 0.8,
    "OTHER SEX OFFENSES": 0.75,
    "ARSON": 0.6,
    "THREATS": 0.6,
    "MISDEMEANOR ASSAULT": 0.6,
    "CHILD ABUSE": 0.5,
    "DOMESTIC VIOLENCE": 0.4,
    "GRAND THEFT": 0.4,
    "PETTY THEFT": 0.35,
    "DISORDERLY CONDUCT": 0.35,
    "NARCOTICS": 0.35,
    "BURG - RESIDENTIAL": 0.3,
    "PROSTITUTION": 0.25,
    "CURFEW & LOITERING": 0.25,
    "VANDALISM": 0.25,
    "BURG - COMMERCIAL": 0.2,
    "BURG - OTHER": 0.2,
    "BURG - AUTO": 0.15,
    "DUI": 0.15,
    "STOLEN VEHICLE": 0.1,
    "STOLEN AND RECOVERED VEHICLE": 0.1,
    "RECOVERED VEHICLE - OAKLAND STOLEN": 0.05,
    "RECOVERED O/S STOLEN": 0.05,
    "POSSESSION - STOLEN PROPERTY": 0.1,
    "MISCELLANEOUS TRAFFIC CRIME": 0.1,
    "FELONY WARRANT": 0.1,
    "MISDEMEANOR WARRANT": 0.05,
    "FRAUD": 0.05,
    "FORGERY & COUNTERFEITING": 0.05,
    "EMBEZZLEMENT": 0.05,
    "GAMBLING": 0.05,
    "ENVIRONMENTAL CRIME": 0.05,
}


def severity(crime_type):
    if isinstance(crime_type, str):
        return SEVERITY.get(crime_type.strip().upper(), DEFAULT_SEVERITY)
    return DEFAULT_SEVERITY


def is_night(hour):
    return hour >= NIGHT_START_HOUR or hour < NIGHT_END_HOUR


def recency_weight(when, now):
    """Weight between RECENCY_FLOOR and 1 that halves every HALF_LIFE_DAYS."""
    if when is None:
        return RECENCY_FLOOR
    age_days = max((now - when).total_seconds() / 86400.0, 0.0)
    return RECENCY_FLOOR + (1 - RECENCY_FLOOR) * 0.5 ** (age_days / HALF_LIFE_DAYS)


def crime_weights(crime_types, times, now):
    """Return (day_weights, night_weights) arrays for a list of crimes."""
    day, night = [], []
    for crime_type, when in zip(crime_types, times):
        base = severity(crime_type) * recency_weight(when, now)
        if when is None:
            # Time unknown, so count it as if it could be either period.
            day.append(base * (SAME_PERIOD_WEIGHT + OTHER_PERIOD_WEIGHT) / 2)
            night.append(day[-1])
        elif is_night(when.hour):
            day.append(base * OTHER_PERIOD_WEIGHT)
            night.append(base * SAME_PERIOD_WEIGHT)
        else:
            day.append(base * SAME_PERIOD_WEIGHT)
            night.append(base * OTHER_PERIOD_WEIGHT)
    return np.asarray(day, dtype=float), np.asarray(night, dtype=float)


def kernel_pairs(edge_geoms, points, tree=None):
    """Find every (point, edge) pair within range and its kernel value.

    Uses one spatial index query, so it costs about the same for ten crimes
    or ten thousand instead of scanning the edge table per crime. Pass a
    ``shapely.STRtree`` of ``edge_geoms`` as ``tree`` to reuse one.
    """
    edge_geoms = np.asarray(edge_geoms, dtype=object)
    points = np.asarray(points, dtype=object)
    if len(edge_geoms) == 0 or len(points) == 0:
        empty = np.array([], dtype=int)
        return empty, empty, np.array([], dtype=float)
    tree = tree if tree is not None else shapely.STRtree(edge_geoms)
    point_idx, edge_idx = tree.query(points, predicate="dwithin", distance=KERNEL_RADIUS_M)
    distance = shapely.distance(points[point_idx], edge_geoms[edge_idx])
    kernel = np.exp(-0.5 * (distance / KERNEL_SIGMA_M) ** 2)
    return point_idx, edge_idx, kernel


def exposure(edge_geoms, points, day_weights, night_weights):
    """Sum each crime's kernel-weighted contribution onto every edge."""
    day = np.zeros(len(edge_geoms))
    night = np.zeros(len(edge_geoms))
    point_idx, edge_idx, kernel = kernel_pairs(edge_geoms, points)
    np.add.at(day, edge_idx, np.asarray(day_weights)[point_idx] * kernel)
    np.add.at(night, edge_idx, np.asarray(night_weights)[point_idx] * kernel)
    return day, night


def darkness(lit):
    """Night penalty from the OSM lit tag (a string, a list of them, or None)."""
    values = lit if isinstance(lit, list) else [lit]
    values = [str(v).strip().lower() for v in values if isinstance(v, str)]
    if not values:
        return UNKNOWN_LIGHTING_PENALTY
    if any(v in ("no", "disused") for v in values):
        return UNLIT_PENALTY
    if any(v in ("yes", "24/7", "automatic", "limited", "interval", "sunset-sunrise", "dusk-dawn") for v in values):
        return 0.0
    return UNKNOWN_LIGHTING_PENALTY


def parse_crime_time(value):
    """Parse the DATETIME column ('01/20/2025 05:05:00 PM'), or None."""
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    for fmt in ("%m/%d/%Y %I:%M:%S %p", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    return None


def local_now():
    """Current Oakland wall-clock time as a naive datetime, like the dataset."""
    return datetime.now(LOCAL_TZ).replace(tzinfo=None)


def utc_to_local(when):
    """Reports are stored with datetime.utcnow(), so shift them to local time."""
    if not isinstance(when, datetime):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(LOCAL_TZ).replace(tzinfo=None)


def crimes_from_records(crime_docs, report_docs):
    """Turn MongoDB crime and report documents into (lons, lats, types, times).

    Records without a usable location are skipped.
    """
    from heatmap import parse_point, _number, _valid_coordinates

    lons, lats, types, times = [], [], [], []
    for doc in crime_docs:
        point = parse_point(doc.get("Location"))
        if point is None:
            continue
        lons.append(point[0])
        lats.append(point[1])
        types.append(doc.get("CRIMETYPE"))
        times.append(parse_crime_time(doc.get("DATETIME")))
    for doc in report_docs:
        location = doc.get("location")
        if not isinstance(location, dict):
            continue
        lon, lat = _number(location.get("lon")), _number(location.get("lat"))
        if not _valid_coordinates(lon, lat):
            continue
        lons.append(lon)
        lats.append(lat)
        types.append(doc.get("incident_type"))
        times.append(utc_to_local(doc.get("timestamp")))
    return lons, lats, types, times


# WGS84 and UTM zone 10N, for the projection below.
_WGS84_A = 6378137.0
_WGS84_F = 1 / 298.257223563
_UTM_K0 = 0.9996
_UTM_FALSE_EASTING = 500000.0
_UTM_ZONE_10_MERIDIAN = np.radians(-123.0)


def _utm_series():
    n = _WGS84_F / (2 - _WGS84_F)
    rect = _WGS84_A / (1 + n) * (1 + n**2 / 4 + n**4 / 64)
    alphas = (
        n / 2 - 2 * n**2 / 3 + 5 * n**3 / 16,
        13 * n**2 / 48 - 3 * n**3 / 5,
        61 * n**3 / 240,
    )
    return n, rect, alphas


_UTM_N, _UTM_RECT, _UTM_ALPHAS = _utm_series()


def to_metric_xy(lons, lats):
    """Project WGS84 lon/lat lists to METRIC_CRS (UTM zone 10N) x/y in metres.

    This is the Krueger series for the transverse Mercator projection, which
    agrees with PROJ to well under a millimetre across the Bay Area
    (test_routing.py compares it with pyproj). Doing it in numpy keeps
    pyproj and its 35 MB of libraries and grid data out of the function.
    """
    lon = np.radians(np.atleast_1d(np.asarray(lons, dtype=float)))
    lat = np.radians(np.atleast_1d(np.asarray(lats, dtype=float)))
    e_term = 2 * np.sqrt(_UTM_N) / (1 + _UTM_N)
    t = np.sinh(np.arctanh(np.sin(lat)) - e_term * np.arctanh(e_term * np.sin(lat)))
    dlon = lon - _UTM_ZONE_10_MERIDIAN
    xi = np.arctan2(t, np.cos(dlon))
    eta = np.arctanh(np.sin(dlon) / np.sqrt(1 + t**2))
    easting, northing = eta.copy(), xi.copy()
    for j, alpha in enumerate(_UTM_ALPHAS, start=1):
        easting += alpha * np.cos(2 * j * xi) * np.sinh(2 * j * eta)
        northing += alpha * np.sin(2 * j * xi) * np.cosh(2 * j * eta)
    return _UTM_FALSE_EASTING + _UTM_K0 * _UTM_RECT * easting, _UTM_K0 * _UTM_RECT * northing


def to_metric_points(lons, lats):
    if not len(lons):
        return np.array([], dtype=object)
    xs, ys = to_metric_xy(lons, lats)
    return shapely.points(xs, ys)


@dataclass
class RouteResult:
    nodes: list
    coords: list  # [[lat, lon], ...]
    distance_m: float
    shortest_distance_m: float
    exposure: float
    shortest_exposure: float
    night: bool
    safety_weight: float

    def summary(self):
        reduction = 0.0
        if self.shortest_exposure > 0:
            reduction = max(0.0, 1 - self.exposure / self.shortest_exposure)
        return {
            "distance_m": round(self.distance_m),
            "shortest_distance_m": round(self.shortest_distance_m),
            "detour_ratio": round(self.distance_m / self.shortest_distance_m, 2)
            if self.shortest_distance_m
            else 1.0,
            "crime_exposure": round(self.exposure, 2),
            "shortest_crime_exposure": round(self.shortest_exposure, 2),
            "exposure_reduction": round(reduction, 2),
            "period": "night" if self.night else "day",
            "safety_weight_m": round(self.safety_weight),
        }


class NoRoute(Exception):
    """The two nodes are not connected by any walkable street."""


class SafetyRouter:
    """Holds per-street risk for a street_graph.StreetPack and finds routes.

    Scores live in arrays indexed like the pack's edges: ``hot_day`` and
    ``hot_night`` are log1p of each street's crime exposure. Routes take and
    return OSM node ids.
    """

    def __init__(self, pack, now=None):
        self.pack = pack
        self.now = now
        n_edges = pack.edge_count
        self.length = np.asarray(pack.length, dtype=float)
        self.dark = np.asarray(pack.dark, dtype=float)
        self.raw_day = np.zeros(n_edges)
        self.raw_night = np.zeros(n_edges)
        self.hot_day = np.zeros(n_edges)
        self.hot_night = np.zeros(n_edges)
        self._tree = None

        # Outgoing edges of every node as Python lists, which Dijkstra walks
        # much faster than numpy arrays.
        order = np.argsort(pack.edge_u, kind="stable")
        bounds = np.searchsorted(pack.edge_u[order], np.arange(pack.node_count + 1)).tolist()
        order = order.tolist()
        self._out = [order[bounds[i]:bounds[i + 1]] for i in range(pack.node_count)]
        self._head = pack.edge_v.tolist()

    @classmethod
    def from_pack(cls, pack, now=None):
        """Build a router from a street_graph.StreetPack."""
        return cls(pack, now=now)

    @property
    def edge_keys(self):
        return self.pack.edge_keys

    @property
    def metric_geoms(self):
        return self.pack.metric_geoms

    def hot(self, key, night=False):
        """Risk of the edge with this (u, v, key), mostly for tests."""
        i = self.edge_keys.index(tuple(key))
        return float((self.hot_night if night else self.hot_day)[i])

    def _now(self):
        return self.now or local_now()

    def add_records(self, lons, lats, crime_types, times):
        """Add crimes given as WGS84 lon/lat lists."""
        return self.add_crimes(to_metric_points(lons, lats), crime_types, times)

    def add_crimes(self, points_metric, crime_types, times):
        """Add crimes (points already in METRIC_CRS) and refresh edge risk."""
        if len(points_metric) == 0:
            return 0
        day_w, night_w = crime_weights(crime_types, times, self._now())
        point_idx, edge_idx, kernel = self._pairs(points_metric)
        return self.add_pairs(point_idx, edge_idx, kernel, day_w, night_w)

    def _pairs(self, points_metric):
        if self._tree is None:
            # Built once and kept, so each new report only costs a query.
            self._tree = shapely.STRtree(self.metric_geoms)
        return kernel_pairs(self.metric_geoms, points_metric, tree=self._tree)

    def record_shares(self, lons, lats, crime_types, times):
        """What each crime adds to each street, as (point_idx, edge_idx, day, night).

        Kept by whoever adds a report, so the same amounts can be taken off
        again when the report is deleted, however much time has passed.
        """
        if len(lons) == 0:
            empty = np.zeros(0)
            return empty.astype(int), empty.astype(int), empty, empty
        day_w, night_w = crime_weights(crime_types, times, self._now())
        point_idx, edge_idx, kernel = self._pairs(to_metric_points(lons, lats))
        return point_idx, edge_idx, day_w[point_idx] * kernel, night_w[point_idx] * kernel

    def add_shares(self, edge_idx, day, night, sign=1.0):
        """Add (or, with sign -1, take off) amounts from record_shares and refresh risk."""
        edge_idx = np.asarray(edge_idx, dtype=int)
        if len(edge_idx) == 0:
            return 0
        np.add.at(self.raw_day, edge_idx, sign * np.asarray(day, dtype=float))
        np.add.at(self.raw_night, edge_idx, sign * np.asarray(night, dtype=float))
        touched = np.unique(edge_idx)
        if sign < 0:
            # Rounding can leave a hair below zero once a street's last crime is gone.
            self.raw_day[touched] = np.maximum(self.raw_day[touched], 0.0)
            self.raw_night[touched] = np.maximum(self.raw_night[touched], 0.0)
        self.hot_day[touched] = np.log1p(self.raw_day[touched])
        self.hot_night[touched] = np.log1p(self.raw_night[touched])
        return len(touched)

    def add_crime_index(self, index):
        """Add crimes already matched to streets at deploy time (crime_index.py)."""
        from crime_index import crime_weights as index_weights

        if index.edge_count != self.pack.edge_count:
            raise ValueError("The crime index was built for another street graph")
        day_w, night_w = index_weights(index, self._now())
        return self.add_pairs(index.point_idx, index.edge_idx, index.kernel, day_w, night_w)

    def add_pairs(self, point_idx, edge_idx, kernel, day_w, night_w):
        """Add each crime's weight times its kernel onto its streets and refresh their risk."""
        np.add.at(self.raw_day, edge_idx, day_w[point_idx] * kernel)
        np.add.at(self.raw_night, edge_idx, night_w[point_idx] * kernel)
        touched = np.unique(edge_idx)
        self.hot_day[touched] = np.log1p(self.raw_day[touched])
        self.hot_night[touched] = np.log1p(self.raw_night[touched])
        return len(touched)

    def _costs(self, safety_weight, night):
        """Cost of walking every edge, as a list indexed by edge."""
        if night:
            cost = self.length * (1 + self.dark) + safety_weight * self.hot_night
        else:
            cost = self.length + safety_weight * self.hot_day
        return cost.tolist()

    def _path(self, orig, dest, cost):
        """Node indices of the cheapest path from orig to dest (Dijkstra)."""
        out, head = self._out, self._head
        dist = {orig: 0.0}
        prev = {}
        done = set()
        tie = count()  # equal costs pop in the order they were pushed
        heap = [(0.0, next(tie), orig)]
        while heap:
            d, _, u = heapq.heappop(heap)
            if u in done:
                continue
            if u == dest:
                break
            done.add(u)
            for e in out[u]:
                v = head[e]
                nd = d + cost[e]
                if v not in done and nd < dist.get(v, float("inf")):
                    dist[v] = nd
                    prev[v] = u
                    heapq.heappush(heap, (nd, next(tie), v))
        else:
            raise NoRoute(f"No walkable path between nodes {orig} and {dest}")
        path = [dest]
        while path[-1] != orig:
            path.append(prev[path[-1]])
        return path[::-1]

    def _walk(self, path, cost, night):
        """Pick the cheapest edge between each node pair and total it up."""
        hot = self.hot_night if night else self.hot_day
        coords, distance, risk = [], 0.0, 0.0
        for u, v in zip(path[:-1], path[1:]):
            e = min((e for e in self._out[u] if self._head[e] == v), key=cost.__getitem__)
            distance += float(self.length[e])
            risk += float(hot[e])
            coords.extend(self.pack.edge_line(e))
        return coords, distance, risk

    def route(self, orig, dest, night=False, safety_weight=DEFAULT_SAFETY_WEIGHT_M, max_detour=DEFAULT_MAX_DETOUR):
        orig_i, dest_i = self.pack.node_index(orig), self.pack.node_index(dest)
        plain = self._costs(0.0, False)
        shortest = self._path(orig_i, dest_i, plain)
        _, shortest_len, _ = self._walk(shortest, plain, False)
        _, _, shortest_risk = self._walk(shortest, self._costs(safety_weight, night), night)

        weight = safety_weight
        while True:
            cost = self._costs(weight, night)
            path = self._path(orig_i, dest_i, cost)
            coords, distance, risk = self._walk(path, cost, night)
            if distance <= max_detour * shortest_len or weight <= MIN_SAFETY_WEIGHT_M:
                break
            weight /= 2

        if distance > max_detour * shortest_len:
            # Even a small safety weight wanders too far, so take the shortest path.
            path, weight = shortest, 0.0
            coords, distance, risk = self._walk(path, self._costs(0.0, night), night)

        ids = self.pack.node_ids
        nodes = [ids[i].item() for i in path]
        return RouteResult(nodes, coords, distance, shortest_len, risk, shortest_risk, night, weight)
