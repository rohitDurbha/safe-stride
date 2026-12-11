"""Answer a /safe_path request.

The street graph and the crime data only cover Oakland. Before this module,
an end outside Oakland (a visitor's own location in another city, or an
address the geocoder found elsewhere) was quietly moved to the nearest
Oakland street, so the app drew a route from somewhere the person never
asked for. Each end must now lie within ``MAX_SNAP_M`` of a street in the
graph, and a route between two ends that meet at the same street corner or
are not connected is refused with a message the map can show as it is.
"""
import os

from geocoding import EndpointError, resolve_endpoints
from routing import NoRoute, is_night

# Half a kilometre leaves room for parks and the lake, while a point in
# another city is kilometres from the nearest Oakland street.
DEFAULT_MAX_SNAP_M = 500.0

OUTSIDE_MESSAGE = (
    "The {label} is {distance} from the nearest Oakland street. "
    "SafeStride only has streets and crime data for Oakland, so pick a {label} in Oakland."
)


def max_snap_m():
    """Largest distance from an end to the street graph (``MAX_ROUTE_SNAP_M``)."""
    raw = os.getenv("MAX_ROUTE_SNAP_M", "").strip()
    try:
        value = float(raw) if raw else DEFAULT_MAX_SNAP_M
    except ValueError:
        return DEFAULT_MAX_SNAP_M
    return value if value > 0 else DEFAULT_MAX_SNAP_M


def describe_distance(metres):
    if metres < 1000:
        return f"{round(metres)} m"
    km = metres / 1000
    return f"{km:.1f} km" if km < 100 else f"{round(km):,} km"


def plan_route(args, geolocator, streets, router, hour, snap_limit_m=None):
    """Return (JSON body, HTTP status) for one route request."""
    limit = max_snap_m() if snap_limit_m is None else snap_limit_m
    try:
        (start_lat, start_lon), (end_lat, end_lon) = resolve_endpoints(args, geolocator)
    except EndpointError as e:
        return {"error": str(e)}, e.status
    except Exception as e:
        return {"error": f"Geocoding error: {e}"}, 502

    nodes = {}
    for end, label, lat, lon in (("start", "starting point", start_lat, start_lon),
                                 ("end", "destination", end_lat, end_lon)):
        node, distance = streets.nearest_node_and_distance(lon, lat)
        if distance > limit:
            return {
                "error": OUTSIDE_MESSAGE.format(label=label, distance=describe_distance(distance)),
                "outside_area": end,
                "distance_m": round(distance),
            }, 422
        nodes[end] = node

    if nodes["start"] == nodes["end"]:
        return {"error": "The starting point and destination are at the same spot. Pick a destination farther away."}, 422

    # Night routes weigh night-time crimes more and avoid unlit streets.
    # The client can force a period with ?period=day|night.
    period = (args.get("period") or "").strip().lower()
    night = is_night(hour) if period not in ("day", "night") else period == "night"

    try:
        result = router.route(nodes["start"], nodes["end"], night=night)
    except NoRoute:
        return {"error": "No walking route connects those two places. Try a nearby street instead."}, 422
    except Exception as e:
        return {"error": f"Error finding path: {e}"}, 500

    return {
        "route": result.coords,
        "start": [start_lat, start_lon],
        "end": [end_lat, end_lon],
        "summary": result.summary(),
    }, 200
