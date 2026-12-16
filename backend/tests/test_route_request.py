from types import SimpleNamespace

import networkx as nx
import pytest
from shapely.geometry import LineString

import route_request as RR
from cities import OAKLAND, SAN_FRANCISCO as SF_CITY
from city_runtime import CityUnavailable
from routing import SafetyRouter, to_metric_xy
from street_graph import StreetPack

# A short street in downtown Oakland, A - M - B, and a separate pair C - D
# about 1 km north that no street joins to it.
NODES = {
    "A": (-122.2711, 37.8044),
    "M": (-122.2690, 37.8044),
    "B": (-122.2669, 37.8044),
    "C": (-122.2711, 37.8134),
    "D": (-122.2690, 37.8134),
}
SAN_FRANCISCO = (37.7793, -122.4193)
BERKELEY = (37.8716, -122.2727)


def build():
    G = nx.MultiDiGraph()
    for name, (lon, lat) in NODES.items():
        G.add_node(name, x=lon, y=lat)
    keys, geoms = [], []
    for a, b in [("A", "M"), ("M", "B"), ("C", "D")]:
        for u, v in [(a, b), (b, a)]:
            xs, ys = to_metric_xy([NODES[u][0], NODES[v][0]], [NODES[u][1], NODES[v][1]])
            metric = LineString(zip(xs, ys))
            G.add_edge(u, v, 0, length=metric.length)
            keys.append((u, v, 0))
            geoms.append(metric)
    pack = StreetPack.from_graph(G, keys, geoms)
    return pack, SafetyRouter.from_pack(pack)


@pytest.fixture(scope="module")
def graph():
    return build()


class Geocoder:
    def __init__(self, places):
        self.places = places

    def geocode(self, query, **kwargs):
        if query not in self.places:
            return None
        lat, lon = self.places[query]
        return SimpleNamespace(latitude=lat, longitude=lon)


def only_oakland(pack, router):
    feed = SimpleNamespace(refresh=lambda: None)

    def runtime_for(city):
        if city is not OAKLAND:
            raise CityUnavailable(city.name)
        return SimpleNamespace(streets=pack, router=router, feed=feed)

    return runtime_for


def plan(graph, args, places=None, hour=12, limit=500):
    pack, router = graph
    return RR.plan_route(args, Geocoder(places or {}), only_oakland(pack, router), hour, snap_limit_m=limit)


def coords(start, end, **extra):
    args = {"start_lat": start[1], "start_lon": start[0], "end_lat": end[1], "end_lon": end[0]}
    args.update(extra)
    return {k: str(v) for k, v in args.items()}


def test_route_inside_oakland(graph):
    body, status = plan(graph, coords(NODES["A"], NODES["B"]))
    assert status == 200
    assert len(body["route"]) >= 2
    assert body["summary"]["period"] == "day"
    assert body["summary"]["distance_m"] == pytest.approx(369, abs=5)


def test_a_point_a_little_off_the_street_still_routes(graph):
    near_a = (NODES["A"][0], NODES["A"][1] + 0.002)  # about 220 m north
    body, status = plan(graph, coords(near_a, NODES["B"]))
    assert status == 200


def test_start_in_another_city_is_refused(graph):
    body, status = plan(graph, coords((-121.4944, 38.5816), NODES["B"]))  # Sacramento
    assert status == 422
    assert body["outside_area"] == "start"
    assert "Pick a starting point in Oakland, San Francisco or San Jose" in body["error"]


def test_a_start_in_the_box_but_far_from_any_street_is_refused(graph):
    body, status = plan(graph, coords((-122.2711, 37.8500), NODES["B"]))
    assert status == 422
    assert body["outside_area"] == "start"
    assert body["distance_m"] > 4_000
    assert body["error"].startswith("The starting point is 4.")


def test_a_walk_between_two_cities_is_refused(graph):
    body, status = plan(graph, coords((SAN_FRANCISCO[1], SAN_FRANCISCO[0]), NODES["B"]))
    assert status == 422
    assert "starts in San Francisco and ends in Oakland" in body["error"]


def test_a_city_without_its_files_answers_503(graph):
    body, status = plan(graph, coords((SAN_FRANCISCO[1], SAN_FRANCISCO[0]), (-122.41, 37.78)))
    assert status == 503
    assert "San Francisco" in body["error"]


def test_typed_addresses_are_looked_up_in_the_city_on_screen():
    assert RR.search_city({"city": "san-francisco"}) is SF_CITY
    assert RR.search_city({"start_lat": "37.7793", "start_lon": "-122.4193"}) is SF_CITY
    assert RR.search_city({"city": "atlantis", "start_lat": "x"}) is OAKLAND


def test_covered_needs_a_known_street_nearby(graph):
    runtime_for = only_oakland(*graph)
    assert RR.covered(NODES["A"][1], NODES["A"][0], runtime_for)
    assert not RR.covered(37.85, -122.2711, runtime_for)
    assert not RR.covered(*SAN_FRANCISCO, runtime_for)
    assert not RR.covered(40.7, -74.0, runtime_for)


def test_destination_geocoded_outside_oakland_is_refused(graph):
    args = {"start_lat": str(NODES["A"][1]), "start_lon": str(NODES["A"][0]), "destination": "Berkeley"}
    body, status = plan(graph, args, places={"Berkeley": BERKELEY})
    assert status == 422
    assert body["outside_area"] == "end"
    assert "destination is 6." in body["error"]  # inside the box, far from a street


def test_both_ends_on_the_same_corner(graph):
    body, status = plan(graph, coords(NODES["A"], (NODES["A"][0] + 0.0001, NODES["A"][1])))
    assert status == 422
    assert "same spot" in body["error"]


def test_unconnected_streets_answer_422_not_500(graph):
    body, status = plan(graph, coords(NODES["A"], NODES["D"]))
    assert status == 422
    assert body["error"].startswith("No walking route connects")


def test_period_and_hour(graph):
    assert plan(graph, coords(NODES["A"], NODES["B"]), hour=23)[0]["summary"]["period"] == "night"
    assert plan(graph, coords(NODES["A"], NODES["B"], period="day"), hour=23)[0]["summary"]["period"] == "day"
    assert plan(graph, coords(NODES["A"], NODES["B"], period="night"), hour=12)[0]["summary"]["period"] == "night"


def test_endpoint_errors_keep_their_status(graph):
    assert plan(graph, {"start_lat": "1", "start_lon": "2"})[1] == 400
    body, status = plan(graph, {"start_lat": "37.8", "start_lon": "-122.27", "destination": "Nowhere"})
    assert status == 404


def test_geocoder_failure_is_502(graph):
    class Broken:
        def geocode(self, *a, **k):
            raise TimeoutError("slow")

    pack, router = graph
    body, status = RR.plan_route({"start_lat": "37.8", "start_lon": "-122.27", "destination": "x"}, Broken(), only_oakland(pack, router), 12)
    assert status == 502


@pytest.mark.parametrize("raw, expected", [("", 500.0), ("800", 800.0), ("nope", 500.0), ("-5", 500.0)])
def test_snap_limit_setting(monkeypatch, raw, expected):
    monkeypatch.setenv("MAX_ROUTE_SNAP_M", raw)
    assert RR.max_snap_m() == expected


@pytest.mark.parametrize("metres, text", [(420.4, "420 m"), (13_456, "13.5 km"), (4_100_000, "4,100 km")])
def test_describe_distance(metres, text):
    assert RR.describe_distance(metres) == text


def test_nearest_node_and_distance(graph):
    pack, _ = graph
    node, distance = pack.nearest_node_and_distance(*NODES["M"])
    assert node == "M" and distance == pytest.approx(0, abs=0.01)
    assert pack.nearest_node(*NODES["M"]) == "M"
