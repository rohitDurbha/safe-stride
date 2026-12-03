import networkx as nx
import numpy as np
import pytest
from shapely.geometry import LineString

import startup_profile
from routing import to_metric_xy
from startup_profile import ROUTE_END, ROUTE_START, Timer, profile
from street_graph import StreetPack, save_pack

# A 3 by 3 grid around the live check's downtown route.
LATS = np.linspace(ROUTE_START[0] - 0.001, ROUTE_END[0] + 0.001, 3)
LONS = np.linspace(ROUTE_START[1] - 0.001, ROUTE_END[1] + 0.001, 3)


def grid_pack():
    g = nx.MultiDiGraph(crs="epsg:4326")
    nodes = {}
    for i, lat in enumerate(LATS):
        for j, lon in enumerate(LONS):
            n = i * 10 + j + 1
            nodes[n] = (float(lon), float(lat))
            g.add_node(n, x=float(lon), y=float(lat))
    keys, geoms = [], []
    for i in range(3):
        for j in range(3):
            n = i * 10 + j + 1
            for m in (n + 1 if j < 2 else None, n + 10 if i < 2 else None):
                if m is None:
                    continue
                xs, ys = to_metric_xy([nodes[n][0], nodes[m][0]], [nodes[n][1], nodes[m][1]])
                line = LineString(zip(xs, ys))
                for u, v in ((n, m), (m, n)):
                    g.add_edge(u, v, 0, length=float(line.length))
                    keys.append((u, v, 0))
                    geoms.append(line)
    ids = np.array(list(nodes))
    xs, ys = to_metric_xy([nodes[n][0] for n in ids], [nodes[n][1] for n in ids])
    return StreetPack(g, keys, np.asarray(geoms, dtype=object), ids, np.column_stack([xs, ys]))


CRIMES = [
    {"CRIMETYPE": "ROBBERY", "DATETIME": "01/20/2025 05:05:00 PM", "Location": f"POINT ({ROUTE_START[1]} {ROUTE_START[0]})"},
    {"CRIMETYPE": "PETTY THEFT", "DATETIME": "01/21/2025 11:00:00 PM", "Location": f"POINT ({ROUTE_END[1]} {ROUTE_END[0]})"},
    {"CRIMETYPE": "FRAUD", "DATETIME": "", "Location": ""},
]


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 0.5
        return self.now


def test_profile_times_every_startup_phase_and_three_routes(tmp_path):
    path = tmp_path / "grid.pkl.gz"
    save_pack(grid_pack(), path)

    timer = profile(path, crime_docs=CRIMES, imports=("numpy",))

    names = [name for name, _ in timer.phases]
    assert names == [
        "import numpy",
        "read packed street graph",
        "build router",
        "match crimes to streets (deploy only)",
        "read crime index",
        "score streets",
        "nearest nodes",
        "first day route",
        "second day route",
        "night route",
    ]
    assert all(seconds >= 0 for _, seconds in timer.phases)
    assert timer.graph_size == (9, 24)


def test_report_adds_up_the_cold_start_through_the_first_route():
    timer = Timer(clock=FakeClock())
    for name in ("read graph", "first day route", "second day route"):
        with timer.phase(name):
            pass

    report = timer.report(cold_until="first day route")

    assert "read graph" in report
    assert report.splitlines()[-1].startswith("cold start through first day route")
    assert report.splitlines()[-1].endswith("1.00s")
    assert timer.total() == pytest.approx(1.5)


def test_a_missing_graph_stops_with_a_hint_instead_of_downloading(tmp_path):
    with pytest.raises(SystemExit, match="street_graph.py"):
        profile(tmp_path / "missing.pkl.gz", crime_docs=CRIMES, imports=())


def test_main_prints_the_graph_size_and_the_cold_start_total(tmp_path, capsys):
    path = tmp_path / "grid.pkl.gz"
    save_pack(grid_pack(), path)
    real_profile = startup_profile.profile

    startup_profile.profile = lambda graph_file: real_profile(graph_file, crime_docs=CRIMES, imports=())
    try:
        startup_profile.main([str(path)])
    finally:
        startup_profile.profile = real_profile

    out = capsys.readouterr().out
    assert "Street graph has 9 nodes and 24 edges" in out
    assert "cold start through the first day route, without the deploy only step" in out
