"""Load a city's walking graph from a small prebuilt file.

Downloading the graph from OpenStreetMap takes minutes and needs osmnx,
geopandas and their large native libraries. The deploy workflow builds the
graph once with

    python street_graph.py [city]

for each city in cities.py (Oakland without a name) and saves it as plain numpy arrays in an uncompressed ``.npz`` file: the
nodes with their positions, each street's two ends, length and night
darkness, its shape in metres for matching crimes, and the line drawn on the
map, already pointing from its start to its end. Reading that file needs only
numpy. There is no pickle, no networkx graph and no shapely object to
rebuild, which used to take 1.7 seconds of every cold start on Vercel. The
shapes in metres become shapely lines only when crimes have to be matched to
streets, in one vectorized call. A local checkout builds the file the first
time the server starts.
"""
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

GRAPH_PLACE = "Oakland, California, USA"
NETWORK_TYPE = "walk"
DEFAULT_GRAPH_PATH = Path(__file__).resolve().parent / "cache" / "oakland_walk.npz"
PACK_VERSION = 3

# The arrays a pack file holds, in the order StreetPack takes them.
PACK_ARRAYS = (
    "node_ids", "node_lonlat", "node_xy",
    "edge_u", "edge_v", "edge_key", "length", "dark",
    "metric_coords", "metric_offsets", "line_coords", "line_offsets",
)

# The files for every city ship inside one function with a size limit, so each
# array is saved in the smallest type that keeps what routing needs. Shapes in
# metres are good to half a metre, plenty for a risk that fades over 120 m.
SAVED_TYPES = {
    "edge_u": np.int32, "edge_v": np.int32, "edge_key": np.int16, "length": np.float32, "dark": np.float32,
    "metric_coords": np.float32, "metric_offsets": np.int32, "line_offsets": np.int32,
}
# Map lines are saved as whole numbers of this many per degree, about 1 cm.
LINE_UNITS = 1e7


@dataclass
class StreetPack:
    """Everything the router needs, as numpy arrays.

    Edges are numbered 0 to edge_count - 1. ``edge_u`` and ``edge_v`` hold
    the index of each edge's start and end node in ``node_ids``. Edge ``i``
    has its shape in metres at ``metric_coords[metric_offsets[i]:metric_offsets[i + 1]]``
    and its map line, as lon and lat from start to end, at the same slice of
    ``line_coords`` and ``line_offsets``.
    """

    node_ids: np.ndarray  # OSM node ids
    node_lonlat: np.ndarray  # (n, 2) WGS84 lon and lat
    node_xy: np.ndarray  # (n, 2) positions in metres, for nearest-node lookups
    edge_u: np.ndarray
    edge_v: np.ndarray
    edge_key: np.ndarray  # osmnx key that tells parallel edges apart
    length: np.ndarray  # metres
    dark: np.ndarray  # routing.darkness of the OSM lit tag
    metric_coords: np.ndarray
    metric_offsets: np.ndarray
    line_coords: np.ndarray
    line_offsets: np.ndarray
    _cache: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def node_count(self):
        return len(self.node_ids)

    @property
    def edge_count(self):
        return len(self.edge_u)

    @property
    def edge_keys(self):
        """(u, v, key) with OSM node ids for every edge, in edge order."""
        if "edge_keys" not in self._cache:
            ids = self.node_ids.tolist()
            self._cache["edge_keys"] = [
                (ids[u], ids[v], k)
                for u, v, k in zip(self.edge_u.tolist(), self.edge_v.tolist(), self.edge_key.tolist())
            ]
        return self._cache["edge_keys"]

    @property
    def metric_geoms(self):
        """Each edge as a shapely LineString in metres, built in one call."""
        if "metric_geoms" not in self._cache:
            import shapely

            self._cache["metric_geoms"] = shapely.from_ragged_array(
                shapely.GeometryType.LINESTRING, self.metric_coords, (self.metric_offsets,)
            )
        return self._cache["metric_geoms"]

    def node_index(self, node_id):
        """Position of an OSM node id in node_ids."""
        if "node_index" not in self._cache:
            self._cache["node_index"] = {n: i for i, n in enumerate(self.node_ids.tolist())}
        return self._cache["node_index"][node_id]

    def edge_line(self, i):
        """Map line of edge i as [[lat, lon], ...] from its start to its end."""
        pts = self.line_coords[self.line_offsets[i]:self.line_offsets[i + 1]]
        return pts[:, ::-1].tolist()

    def nearest_node(self, lon, lat):
        """Return the graph node closest to a WGS84 point."""
        return self.nearest_node_and_distance(lon, lat)[0]

    def nearest_node_and_distance(self, lon, lat):
        """Return (node id, metres) for the graph node closest to a WGS84 point."""
        from routing import to_metric_xy

        x, y = to_metric_xy([lon], [lat])
        d2 = (self.node_xy[:, 0] - x[0]) ** 2 + (self.node_xy[:, 1] - y[0]) ** 2
        i = int(np.argmin(d2))
        return self.node_ids[i].item(), float(np.sqrt(d2[i]))

    @classmethod
    def from_graph(cls, graph, edge_keys, metric_geoms):
        """Pack a networkx MultiDiGraph whose node x and y are lon and lat.

        ``edge_keys`` lists the (u, v, key) of each edge and ``metric_geoms``
        its shape in metres, in the same order. Edges read ``length``, ``lit``
        and an optional WGS84 ``geometry``. Without one, the map line is
        straight between the two nodes.
        """
        import shapely
        from shapely.geometry import LineString

        from routing import darkness, to_metric_xy

        ids = list(graph.nodes)
        index = {n: i for i, n in enumerate(ids)}
        lonlat = np.array([[graph.nodes[n]["x"], graph.nodes[n]["y"]] for n in ids], dtype=float).reshape(-1, 2)
        xs, ys = to_metric_xy(lonlat[:, 0], lonlat[:, 1]) if len(ids) else (np.array([]), np.array([]))

        lines, lengths, darks = [], [], []
        for u, v, k in edge_keys:
            data = graph.edges[u, v, k]
            lengths.append(float(data.get("length", 0.0)))
            darks.append(darkness(data.get("lit")))
            lines.append(_line_from_u_to_v(data.get("geometry"), lonlat[index[u]], lonlat[index[v]], LineString))

        metric_type, metric_coords, (metric_offsets,) = shapely.to_ragged_array(
            np.asarray(metric_geoms, dtype=object)
        ) if len(edge_keys) else (None, np.zeros((0, 2)), (np.zeros(1, dtype=np.int64),))
        line_offsets = np.concatenate([[0], np.cumsum([len(p) for p in lines])]).astype(np.int64)
        return cls(
            node_ids=np.array(ids),
            node_lonlat=lonlat,
            node_xy=np.column_stack([xs, ys]),
            edge_u=np.array([index[u] for u, _, _ in edge_keys], dtype=np.int32),
            edge_v=np.array([index[v] for _, v, _ in edge_keys], dtype=np.int32),
            edge_key=np.array([k for _, _, k in edge_keys], dtype=np.int64),
            length=np.array(lengths, dtype=float),
            dark=np.array(darks, dtype=float),
            metric_coords=np.asarray(metric_coords, dtype=float)[:, :2],
            metric_offsets=np.asarray(metric_offsets, dtype=np.int64),
            line_coords=np.concatenate(lines).astype(float) if lines else np.zeros((0, 2)),
            line_offsets=line_offsets,
        )


def _line_from_u_to_v(geom, start, end, line_type):
    """The edge's lon and lat points, flipped when OSM stored them backwards."""
    pts = np.asarray(geom.coords, dtype=float)[:, :2] if isinstance(geom, line_type) else np.array([start, end], dtype=float)
    if ((pts[0] - start) ** 2).sum() > ((pts[-1] - start) ** 2).sum():
        pts = pts[::-1]
    return pts


def graph_path(environ=None):
    """Return where the packed graph lives, from STREET_GRAPH_PATH if set."""
    environ = os.environ if environ is None else environ
    raw = environ.get("STREET_GRAPH_PATH", "").strip()
    return Path(raw) if raw else DEFAULT_GRAPH_PATH


def _osmnx():
    import osmnx as ox

    # Keep the OSM "lit" tag on streets so night routes can prefer lit streets.
    ox.settings.useful_tags_way = sorted(set(ox.settings.useful_tags_way) | {"lit"})
    # osmnx would otherwise save every raw Overpass reply under ./cache, which
    # is the folder the deploy uploads with the function.
    ox.settings.use_cache = False
    return ox


# Public Overpass servers, tried in order. The main one sometimes refuses
# connections from cloud runners, and the mirrors serve the same data.
OVERPASS_URLS = (
    "https://overpass-api.de/api",
    "https://overpass.private.coffee/api",
    "https://overpass.kumi.systems/api",
    "https://maps.mail.ru/osm/tools/overpass/api",
)


def download_graph(place=GRAPH_PLACE, urls=OVERPASS_URLS, ox=None, log=print):
    ox = ox or _osmnx()
    errors = []
    for url in urls:
        ox.settings.overpass_url = url
        try:
            return ox.graph_from_place(place, network_type=NETWORK_TYPE)
        except Exception as exc:  # network errors differ between servers
            log(f"Overpass server {url} failed: {exc}")
            errors.append(f"{url}: {exc}")
    raise RuntimeError("Every Overpass server failed:\n" + "\n".join(errors))


def pack_graph(graph):
    """Turn an osmnx graph into a StreetPack. Needs osmnx and geopandas."""
    from routing import METRIC_CRS

    ox = _osmnx()
    edges = ox.graph_to_gdfs(graph, nodes=False).to_crs(METRIC_CRS)
    return StreetPack.from_graph(
        graph,
        [tuple(key) for key in edges.index.tolist()],
        np.asarray(edges.geometry.values, dtype=object),
    )


def _to_saved(name, array):
    if name == "line_coords":
        return np.round(np.asarray(array) * LINE_UNITS).astype(np.int32)
    return np.asarray(array, dtype=SAVED_TYPES[name]) if name in SAVED_TYPES else array


def save_pack(pack, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write to a temporary name first so an interrupted build never leaves a
    # half written file that the next start would try to read. Passing an
    # open file keeps numpy from adding its own .npz suffix. The file is left
    # uncompressed because reading it is the part a cold start waits for.
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        np.savez(fh, version=np.array(PACK_VERSION), **{name: _to_saved(name, getattr(pack, name)) for name in PACK_ARRAYS})
    os.replace(tmp, path)


def read_pack(path):
    # allow_pickle stays off, so the file can only ever hold plain arrays.
    with np.load(path, allow_pickle=False) as data:
        version = int(data["version"]) if "version" in data.files else None
        if version != PACK_VERSION:
            raise ValueError(f"{path} was built by an older version, rebuild it with python street_graph.py")
        arrays = {name: data[name] for name in PACK_ARRAYS}
    arrays["line_coords"] = arrays["line_coords"] / LINE_UNITS
    return StreetPack(**arrays)


def build_pack(place=GRAPH_PLACE):
    return pack_graph(download_graph(place))


def load_street_graph(path=None, build=build_pack, save=save_pack, read=read_pack, log=print):
    """Read the packed graph, or build and save it when the file is missing.

    Returns ``(pack, source)`` where ``source`` is ``"cache"`` or ``"download"``.
    """
    path = Path(path) if path is not None else graph_path()
    if path.is_file():
        log(f"Loading street graph from {path}")
        return read(path), "cache"
    log(f"No street graph at {path}, downloading {GRAPH_PLACE} from OpenStreetMap")
    pack = build()
    try:
        save(pack, path)
        log(f"Saved street graph to {path}")
    except OSError as exc:
        # A read only disk should not stop the server, it only costs the
        # next start another download.
        log(f"Could not save street graph to {path}: {exc}")
    return pack, "download"


def main(argv=None):
    from cities import city_named

    argv = sys.argv[1:] if argv is None else argv
    city = city_named(argv[0]) if argv else None
    if city:
        path, pack = city.graph_file, build_pack(city.place)
    else:
        path, pack = Path(argv[0]) if argv else graph_path(), build_pack()
    save_pack(pack, path)
    size_mb = path.stat().st_size / 1e6
    print(
        f"Saved {pack.node_count} nodes and {pack.edge_count} edges "
        f"to {path} ({size_mb:.1f} MB)"
    )


if __name__ == "__main__":
    # Run through the importable module, so there is only one StreetPack class.
    import street_graph

    street_graph.main()
