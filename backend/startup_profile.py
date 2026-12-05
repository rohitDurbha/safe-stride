"""Time each part of a backend cold start against the real street graph.

    python startup_profile.py [path/to/oakland_walk.npz]

The first route request after the Vercel function goes idle takes about
eleven seconds, while a warm one takes two. This repeats the work app.py does
when it starts (imports, reading the packed graph, building the router,
reading the crime index and scoring every street) and then asks for the same
routes the live checks use, printing how long each phase took. Crimes come
from crime_rate.csv, which holds the same rows as the Atlas collection, so
the run needs no database. The deploy workflow runs it right after the graph
is restored, which keeps the numbers in every deploy log.
"""
from __future__ import annotations

import importlib
import sys
import tempfile
from pathlib import Path

from timing import Timer

# The start and end of the route the live checks ask for, downtown Oakland.
ROUTE_START = (37.8044, -122.2712)
ROUTE_END = (37.8100, -122.2620)

# How many crimes stand in for the reports app.py reads from MongoDB.
REPORT_STAND_INS = 50

# Heavy modules app.py pulls in before it serves anything, slowest last.
IMPORTS = ("numpy", "shapely", "pyproj", "flask", "pymongo", "geopy.geocoders")


def profile(graph_file=None, crime_docs=None, timer=None, imports=IMPORTS):
    """Run every startup phase once and return the Timer that measured them."""
    timer = timer or Timer()
    for module in imports:
        with timer.phase(f"import {module}"):
            importlib.import_module(module)

    from crime_index import build_index, load_index, save_index
    from routing import SafetyRouter, crimes_from_records
    from street_graph import load_street_graph

    if crime_docs is None:
        from seed_crimes import read_crimes

        crime_docs = read_crimes()

    with timer.phase("read packed street graph"):
        streets, _ = load_street_graph(graph_file, build=_no_build, log=lambda _msg: None)
    with timer.phase("build router"):
        router = SafetyRouter.from_pack(streets)
    # app.py matches the reports people filed to streets on start, which
    # builds the street shapes and their spatial index once. A few crimes
    # stand in for those reports here.
    with timer.phase("match reports to streets"):
        router.add_records(*crimes_from_records(crime_docs[:REPORT_STAND_INS], []))
    # The deploy builds the crime index once, so this phase is not part of a
    # cold start. Writing and reading it back times the file the server reads.
    with timer.phase("match crimes to streets (deploy only)"):
        index = build_index(streets, crime_docs)
    with tempfile.TemporaryDirectory() as tmp:
        save_index(index, Path(tmp) / "index.pkl.gz")
        with timer.phase("read crime index"):
            index = load_index(streets.edge_count, Path(tmp) / "index.pkl.gz", log=lambda _msg: None)
    with timer.phase("score streets"):
        router.add_crime_index(index)

    with timer.phase("nearest nodes"):
        orig = streets.nearest_node(ROUTE_START[1], ROUTE_START[0])
        dest = streets.nearest_node(ROUTE_END[1], ROUTE_END[0])
    with timer.phase("first day route"):
        router.route(orig, dest, night=False)
    with timer.phase("second day route"):
        router.route(orig, dest, night=False)
    with timer.phase("night route"):
        router.route(orig, dest, night=True)
    timer.graph_size = (streets.node_count, streets.edge_count)
    return timer


def _no_build():
    raise SystemExit("No packed street graph found, build it first with python street_graph.py")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    graph_file = Path(argv[0]) if argv else None
    timer = profile(graph_file)
    nodes, edges = timer.graph_size
    print(f"Street graph has {nodes} nodes and {edges} edges")
    print(timer.report())
    cold = timer.total("first day route") - dict(timer.phases)["match crimes to streets (deploy only)"]
    print(f"cold start through the first day route, without the deploy only step  {cold:.2f}s")


if __name__ == "__main__":
    main()
