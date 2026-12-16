"""The cities SafeStride covers and how their files are named.

Oakland's files keep the names they had when it was the only city. The boxes
only decide which city a point belongs to. Whether a point can really be
routed still depends on how far it is from a street in that city.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

CACHE = Path(__file__).resolve().parent / "cache"


@dataclass(frozen=True)
class City:
    key: str  # used in URLs and file names
    name: str
    place: str  # what OpenStreetMap calls it
    south: float
    north: float
    west: float
    east: float
    source: str  # who publishes the records, in words the app can show

    def contains(self, lat, lon):
        return self.south <= lat <= self.north and self.west <= lon < self.east

    @property
    def viewbox(self):
        """Two corners as (lat, lon), the way geopy takes a Nominatim viewbox."""
        return [(self.north, self.west), (self.south, self.east)]

    @property
    def file_stem(self):
        return self.key.replace("-", "_")

    @property
    def graph_file(self):
        return CACHE / f"{self.file_stem}_walk.npz"

    @property
    def crimes_file(self):
        return CACHE / f"{self.file_stem}_crimes.csv"

    @property
    def index_file(self):
        return CACHE / f"{self.file_stem}_crime_index.pkl.gz"

    @property
    def heatmap_file(self):
        return CACHE / f"{self.file_stem}_heatmap.json"


OAKLAND = City("oakland", "Oakland", "Oakland, California, USA",
               37.70, 37.90, -122.35, -122.15, "Oakland Police Department crime reports")
SAN_FRANCISCO = City("san-francisco", "San Francisco", "San Francisco, California, USA",
                     37.70, 37.84, -122.52, -122.35, "San Francisco Police Department incident reports")
SAN_JOSE = City("san-jose", "San Jose", "San Jose, California, USA",
                37.12, 37.47, -122.05, -121.71,
                "San Jose Police Department calls that ended in a report, arrest or citation")

CITIES = (OAKLAND, SAN_FRANCISCO, SAN_JOSE)
BY_KEY = {city.key: city for city in CITIES}
NAMES = "Oakland, San Francisco and San Jose"


def city_at(lat, lon):
    """The city whose box holds this point, or None."""
    return next((city for city in CITIES if city.contains(lat, lon)), None)


def city_named(key):
    """The city with this key, or None for an empty or unknown one."""
    return BY_KEY.get((key or "").strip().lower())
