"""Time each part of a backend cold start against the real street graph.

    python startup_profile.py [path/to/oakland_walk.pkl.gz]

The first route request after the Vercel function goes idle takes about
eleven seconds, while a warm one takes two. This repeats the work app.py does
when it starts (imports, reading the packed graph, building the router,
scoring every crime and counting heatmap cells) and then asks for the same
routes the live checks use, printing how long each phase took. Crimes come
from crime_rate.csv, which holds the same rows as the Atlas collection, so
the run needs no database. The deploy workflow runs it right after the graph
is restored, which keeps the numbers in every deploy log.
"""
from __future__ import annotations

import importlib
import sys
import time
from contextlib import contextmanager
from pathlib import Path

# The start and end of the route the live checks ask for, downtown Oakland.
ROUTE_START = (37.8044, -122.2712)
ROUTE_END = (37.8100, -122.2620)

# Heavy modules app.py pulls in before it serves anything, slowest last.
IMPORTS = ("numpy", "shapely", "pyproj", "networkx", "flask", "pymongo", "google.genai")


class Timer:
    def __init__(self, clock=time.perf_counter):
        self.clock = clock
        self.phases: list[tuple[str, float]] = []

    @contextmanager
    def phase(self, name):
        start = self.clock()
        try:
            yield
        finally:
            self.phases.append((name, self.clock() - start))

    def total(self, upto=None):
        names = [n for n, _ in self.phases]
        stop = names.index(upto) + 1 if upto in names else len(names)
        return sum(s for _, s in self.phases[:stop])

    def report(self, cold_until=None):
        width = max((len(n) for n, _ in self.phases), default=0)
        lines = [f"{name.ljust(width)}  {seconds:6.2f}s" for name, seconds in self.phases]
        if cold_until:
            lines.append(f"{'cold start through ' + cold_until:<{width}}  {self.total(cold_until):6.2f}s")
        return "\n".join(lines)


def profile(graph_file=None, crime_docs=None, timer=None, imports=IMPORTS):
    """Run every startup phase once and return the Timer that measured them."""
    timer = timer or Timer()
    for module in imports:
        with timer.phase(f"import {module}"):
            importlib.import_module(module)

    from heatmap import crime_cells
    from routing import SafetyRouter, crimes_from_records
    from street_graph import load_street_graph

    if crime_docs is None:
        from seed_crimes import read_crimes

        crime_docs = read_crimes()

    with timer.phase("read packed street graph"):
        streets, _ = load_street_graph(graph_file, build=_no_build, log=lambda _msg: None)
    with timer.phase("build router"):
        router = SafetyRouter.from_pack(streets)
    with timer.phase("parse crime records"):
        records = crimes_from_records(crime_docs, [])
    with timer.phase("score streets"):
        router.add_records(*records)
    with timer.phase("count heatmap cells"):
        crime_cells(crime_docs)

    with timer.phase("nearest nodes"):
        orig = streets.nearest_node(ROUTE_START[1], ROUTE_START[0])
        dest = streets.nearest_node(ROUTE_END[1], ROUTE_END[0])
    with timer.phase("first day route"):
        router.route(orig, dest, night=False)
    with timer.phase("second day route"):
        router.route(orig, dest, night=False)
    with timer.phase("night route"):
        router.route(orig, dest, night=True)
    timer.graph_size = (streets.graph.number_of_nodes(), streets.graph.number_of_edges())
    return timer


def _no_build():
    raise SystemExit("No packed street graph found, build it first with python street_graph.py")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    graph_file = Path(argv[0]) if argv else None
    timer = profile(graph_file)
    nodes, edges = timer.graph_size
    print(f"Street graph has {nodes} nodes and {edges} edges")
    print(timer.report(cold_until="first day route"))


if __name__ == "__main__":
    main()
