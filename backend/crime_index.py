"""Match every crime to the streets near it once, at deploy time.

    python crime_index.py [city or path/to/oakland_walk.npz]

On a cold start the backend used to read all 10,685 crimes from MongoDB Atlas
and run the spatial query that spreads each one over nearby streets. On the
live function that took about three seconds of a 7.4 second start. The
crimes never change (the Atlas collection is a straight import of
crime_rate.csv, which seed_crimes.py also loads for the tests), and which
streets a crime touches, and how strongly, does not depend on the time
either. Only the recency weight does, since old crimes fade.

So the deploy workflow builds this index right after it restores the street
graph. It holds the crime and street pairs with their kernel values, each
crime's severity, time and period, and the heatmap cells. On start the
server only has to turn the times into recency weights and add them up,
which is a few vector operations. Reports people file still come from
MongoDB and are scored the old way.

When the index is missing, or was built for a different street graph, the
server falls back to reading the crimes from MongoDB.
"""
from __future__ import annotations

import gzip
import json
import os
import pickle
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

import routing
from heatmap import crime_cells

INDEX_VERSION = 1
DEFAULT_INDEX_PATH = Path(__file__).resolve().parent / "cache" / "oakland_crime_index.pkl.gz"
EPOCH = datetime(1970, 1, 1)

UNKNOWN_PERIOD, DAY, NIGHT = -1, 0, 1


@dataclass
class CrimeIndex:
    edge_count: int  # how many streets the graph had, so a stale index is caught
    severity: np.ndarray  # per crime
    seconds: np.ndarray  # per crime, naive local time in seconds since 1970, NaN when unknown
    period: np.ndarray  # per crime, DAY, NIGHT or UNKNOWN_PERIOD
    point_idx: np.ndarray  # crime of each crime and street pair
    edge_idx: np.ndarray  # street of each pair, numbered like the pack's edges
    kernel: np.ndarray  # how strongly the crime counts on that street
    heatmap_cells: list = field(default_factory=list)

    @property
    def crime_count(self):
        return len(self.severity)


def index_path(environ=None):
    environ = os.environ if environ is None else environ
    raw = environ.get("CRIME_INDEX_PATH", "").strip()
    return Path(raw) if raw else DEFAULT_INDEX_PATH


def build_index(pack, crime_docs):
    """Match crime documents (as Atlas or the CSV holds them) to the pack's streets."""
    lons, lats, types, times = routing.crimes_from_records(crime_docs, [])
    point_idx, edge_idx, kernel = routing.kernel_pairs(pack.metric_geoms, routing.to_metric_points(lons, lats))
    return CrimeIndex(
        edge_count=pack.edge_count,
        severity=np.array([routing.severity(t) for t in types], dtype=float),
        seconds=np.array([np.nan if t is None else (t - EPOCH).total_seconds() for t in times], dtype=float),
        period=np.array(
            [UNKNOWN_PERIOD if t is None else NIGHT if routing.is_night(t.hour) else DAY for t in times],
            dtype=np.int8,
        ),
        point_idx=np.asarray(point_idx, dtype=np.int32),
        edge_idx=np.asarray(edge_idx, dtype=np.int32),
        kernel=np.asarray(kernel, dtype=float),
        heatmap_cells=crime_cells(crime_docs),
    )


def crime_weights(index, now):
    """Vector version of routing.crime_weights for every crime in the index."""
    age_days = np.maximum(((now - EPOCH).total_seconds() - index.seconds) / 86400.0, 0.0)
    recency = routing.RECENCY_FLOOR + (1 - routing.RECENCY_FLOOR) * 0.5 ** (age_days / routing.HALF_LIFE_DAYS)
    recency = np.where(np.isnan(index.seconds), routing.RECENCY_FLOOR, recency)
    base = index.severity * recency

    same, other = routing.SAME_PERIOD_WEIGHT, routing.OTHER_PERIOD_WEIGHT
    either = (same + other) / 2
    day = np.where(index.period == NIGHT, other, same)
    night = np.where(index.period == NIGHT, same, other)
    unknown = index.period == UNKNOWN_PERIOD
    day = np.where(unknown, either, day)
    night = np.where(unknown, either, night)
    return base * day, base * night


def save_index(index, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with gzip.open(tmp, "wb", compresslevel=6) as fh:
        pickle.dump({"version": INDEX_VERSION, "index": index}, fh, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, path)


def save_heatmap(index, path):
    """The hotspots and the dates they cover, small enough to read on their own.

    The heatmap of a city can then be drawn without loading its streets.
    """
    known = index.seconds[~np.isnan(index.seconds)]
    days = [(EPOCH + timedelta(seconds=float(s))).date().isoformat() for s in (known.min(), known.max())] if len(known) else [None, None]
    path.write_text(json.dumps({"crimes": index.crime_count, "first_day": days[0], "last_day": days[1],
                                "cells": index.heatmap_cells}), encoding="utf-8")


def load_index(edge_count, path=None, log=print):
    """Return the saved index for a graph with ``edge_count`` streets, or None."""
    path = Path(path) if path is not None else index_path()
    if not path.is_file():
        log(f"No crime index at {path}, reading crimes from MongoDB")
        return None
    try:
        # Built by our own deploy workflow, never uploaded by users.
        with gzip.open(path, "rb") as fh:
            payload = pickle.load(fh)
    except Exception as exc:
        log(f"Could not read the crime index at {path} ({exc}), reading crimes from MongoDB")
        return None
    if not isinstance(payload, dict):
        payload = {}
    index = payload.get("index")
    if payload.get("version") != INDEX_VERSION or not isinstance(index, CrimeIndex):
        log(f"The crime index at {path} is from an older version, reading crimes from MongoDB")
        return None
    if index.edge_count != edge_count:
        log(f"The crime index at {path} was built for another street graph, reading crimes from MongoDB")
        return None
    return index


def main(argv=None):
    from cities import OAKLAND, city_named
    from seed_crimes import read_crimes
    from street_graph import load_street_graph

    argv = sys.argv[1:] if argv is None else argv
    city = city_named(argv[0]) if argv else None
    # Without a city this is Oakland with the older crimes kept in the
    # repository, which tests and a first local start use.
    graph_file = city.graph_file if city else Path(argv[0]) if argv else None

    def no_build():
        raise SystemExit("No packed street graph found, build it first with python street_graph.py")

    pack, _ = load_street_graph(graph_file, build=no_build, log=lambda _msg: None)
    crimes = read_crimes(city.crimes_file) if city else read_crimes()
    index = build_index(pack, crimes)
    path = city.index_file if city else index_path()
    save_index(index, path)
    save_heatmap(index, path.with_name((city or OAKLAND).heatmap_file.name))
    print(
        f"Matched {index.crime_count} crimes to streets in {len(index.edge_idx)} pairs and "
        f"{len(index.heatmap_cells)} heatmap cells, saved to {path} ({path.stat().st_size / 1e6:.1f} MB)"
    )


if __name__ == "__main__":
    # Run through the importable module so the pickle names crime_index.CrimeIndex.
    import crime_index

    crime_index.main()
