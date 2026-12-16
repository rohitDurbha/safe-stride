"""Work out the start and end of a route from the request.

Each end can be given as coordinates (``start_lat``/``start_lon`` or
``end_lat``/``end_lon``), which the frontend sends when a suggestion is
picked, or as text (``source`` or ``destination``), which is geocoded.
Text wins over coordinates for the start, because the start coordinates
are the user's own location and only a fallback when no starting point
was typed.
"""
import math

from cities import OAKLAND


class LazyGeocoder:
    """Nominatim, imported the first time an address has to be looked up.

    geopy pulls in requests and urllib3, about a fifth of every module the
    function loads, and routes picked from suggestions arrive as coordinates
    that never need it. Importing it on first use keeps it out of the cold
    start before the first route.
    """

    def __init__(self, factory=None, **options):
        self._factory = factory or _nominatim
        self._options = options
        self._geolocator = None

    def geocode(self, query, **kwargs):
        if self._geolocator is None:
            self._geolocator = self._factory(**self._options)
        return self._geolocator.geocode(query, **kwargs)


def _nominatim(**options):
    from geopy.geocoders import Nominatim

    return Nominatim(**options)


class EndpointError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _coordinate(args, lat_key, lon_key):
    raw_lat, raw_lon = args.get(lat_key), args.get(lon_key)
    if raw_lat in (None, "") and raw_lon in (None, ""):
        return None
    try:
        lat, lon = float(raw_lat), float(raw_lon)
    except (TypeError, ValueError):
        raise EndpointError(f"{lat_key} and {lon_key} must both be numbers")
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise EndpointError(f"{lat_key} and {lon_key} are out of range")
    return lat, lon


def geocode(geolocator, query, label, city=OAKLAND):
    location = geolocator.geocode(query, viewbox=city.viewbox, bounded=True)
    if not location:
        location = geolocator.geocode(query)
    if not location:
        raise EndpointError(f"{label} not found: {query}", status=404)
    return location.latitude, location.longitude


def resolve_endpoints(args, geolocator, city=OAKLAND):
    """Return ((start_lat, start_lon), (end_lat, end_lon)) for a route request.

    Typed addresses are looked up in ``city`` first.
    """
    source = (args.get("source") or "").strip()
    destination = (args.get("destination") or "").strip()

    end = _coordinate(args, "end_lat", "end_lon")
    if end is None:
        if not destination:
            raise EndpointError("A destination is required")
        end = geocode(geolocator, destination, "Destination", city)

    if source:
        start = geocode(geolocator, source, "Starting point", city)
    else:
        start = _coordinate(args, "start_lat", "start_lon")
        if start is None:
            raise EndpointError("A starting point or the current location is required")

    return start, end
