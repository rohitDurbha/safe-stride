"""Answer a /safe_path request.

Streets and police data only cover the cities in cities.py. An end anywhere
else used to be quietly moved to the nearest Oakland street, so the app drew
a route from somewhere the person never asked for. Each end must now lie in
one of the cities, within ``MAX_SNAP_M`` of one of its streets, and both ends
in the same city. Two ends that meet at the same street corner or are not
connected are refused too. Every refusal has a message the map can show as it
is.
"""
import os

from cities import NAMES, OAKLAND, city_at, city_named
from city_runtime import CityUnavailable
from geocoding import EndpointError, resolve_endpoints
from routing import NoRoute, is_night

# Half a kilometre leaves room for parks and lakes, while a point in another
# city is kilometres from the nearest street.
DEFAULT_MAX_SNAP_M = 500.0

FAR_MESSAGE = (
    "The {label} is {distance} from the nearest {city} street SafeStride knows. "
    "Pick a {label} in {names}."
)
OUTSIDE_MESSAGE = "The {label} is outside the cities SafeStride covers. Pick a {label} in {names}."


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


def search_city(args):
    """The city typed addresses are looked up in.

    The app names the one on screen. Otherwise it is the city the given
    coordinates are in, and Oakland when there are none.
    """
    named = city_named(args.get("city"))
    if named:
        return named
    for lat, lon in (("start_lat", "start_lon"), ("end_lat", "end_lon")):
        try:
            city = city_at(float(args.get(lat)), float(args.get(lon)))
        except (TypeError, ValueError):
            continue
        if city:
            return city
    return OAKLAND


def plan_route(args, geolocator, runtime_for, hour, snap_limit_m=None):
    """Return (JSON body, HTTP status) for one route request.

    runtime_for(city) returns the city's CityRuntime.
    """
    limit = max_snap_m() if snap_limit_m is None else snap_limit_m
    try:
        start, end = resolve_endpoints(args, geolocator, search_city(args))
    except EndpointError as e:
        return {"error": str(e)}, e.status
    except Exception as e:
        return {"error": f"Geocoding error: {e}"}, 502

    ends = (("start", "starting point", start), ("end", "destination", end))
    cities = {}
    for which, label, point in ends:
        cities[which] = city_at(*point)
        if cities[which] is None:
            return {"error": OUTSIDE_MESSAGE.format(label=label, names=NAMES), "outside_area": which}, 422
    city = cities["start"]
    if cities["end"] is not city:
        return {
            "error": f"That walk starts in {city.name} and ends in {cities['end'].name}. "
                     "SafeStride plans walks inside one city, so pick both places in the same one.",
            "outside_area": "end",
        }, 422

    try:
        runtime = runtime_for(city)
    except CityUnavailable as e:
        print(e)
        return {"error": f"Routes in {city.name} are not available right now. Please try again later."}, 503

    nodes = {}
    for which, label, (lat, lon) in ends:
        node, distance = runtime.streets.nearest_node_and_distance(lon, lat)
        if distance > limit:
            return {
                "error": FAR_MESSAGE.format(label=label, distance=describe_distance(distance), city=city.name, names=NAMES),
                "outside_area": which,
                "distance_m": round(distance),
            }, 422
        nodes[which] = node

    if nodes["start"] == nodes["end"]:
        return {"error": "The starting point and destination are at the same spot. Pick a destination farther away."}, 422

    # Reports other copies of the server saved since the last route.
    runtime.feed.refresh()

    # Night routes weigh night-time crimes more and avoid unlit streets.
    # The client can force a period with ?period=day|night.
    period = (args.get("period") or "").strip().lower()
    night = is_night(hour) if period not in ("day", "night") else period == "night"

    try:
        result = runtime.router.route(nodes["start"], nodes["end"], night=night)
    except NoRoute:
        return {"error": "No walking route connects those two places. Try a nearby street instead."}, 422
    except Exception as e:
        return {"error": f"Error finding path: {e}"}, 500

    return {
        "city": city.key,
        "route": result.coords,
        "start": list(start),
        "end": list(end),
        "summary": result.summary(),
    }, 200


def covered(lat, lon, runtime_for):
    """Whether a street SafeStride knows is close to this place."""
    city = city_at(lat, lon)
    if city is None:
        return False
    try:
        streets = runtime_for(city).streets
    except CityUnavailable:
        return False
    return streets.nearest_node_and_distance(lon, lat)[1] <= max_snap_m()
