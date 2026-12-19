import os
import time

# Started before the heavy imports below, so /health can report how long they took.
_BOOT_STARTED = time.perf_counter()

from timing import Timer, boot_ages  # noqa: E402

# How long the machine and this process were up before app.py started, so
# the live check can tell a slow platform boot from a slow app startup.
BOOT_AGES = boot_ages()
startup = Timer()
startup.add("import timing", time.perf_counter() - _BOOT_STARTED)

with startup.phase("import Flask and pymongo"):
    import pymongo
    from flask import Flask, request, jsonify
    from flask_pymongo import PyMongo

    from config import (
        check_required_settings, get_cors_origins, get_jwt_expiration, get_mongo_uri, get_secret_key,
        get_smtp_settings,
    )
    from prefetch import Prefetch
    from report_feed import ON_MAP, REPORT_FIELDS

# Stop right away when a required setting is missing, before anything slow.
check_required_settings()

app = Flask(__name__)
app.config["MONGO_URI"] = get_mongo_uri()
mongo = PyMongo(app)

# The first query waits for a fresh TLS connection to Atlas, so start reading
# the saved reports now and let that wait overlap the imports and the street
# graph below. The connection it opens is reused by later requests.
REPORTS_WAIT_SECONDS = float(os.getenv("REPORTS_WAIT_SECONDS", "").strip() or 8)
reports_read = Prefetch(lambda: list(mongo.db.incident_reports.find(ON_MAP, REPORT_FIELDS)), name="read-reports")

with startup.phase("import numpy and shapely"):
    import numpy  # noqa: F401
    import shapely  # noqa: F401

with startup.phase("import the rest"):
    from flask_cors import CORS

    from accounts import TokenSigner, create_accounts_blueprint
    from cities import CITIES, OAKLAND, city_named
    from city_runtime import CityRuntime, CityRuntimes, read_heatmap
    from crime_index import load_index as load_crime_index
    from geocoding import LazyGeocoder
    from heatmap import crime_cells, heatmap_points
    from gemini_budget import GeminiBudget
    from mailer import send_email
    from report_classifier import classify_incident
    from rate_limit import RateLimiter
    from reports import create_reports_blueprint
    from route_request import covered, plan_route
    from routing import SafetyRouter, crimes_from_records, local_now
    from street_graph import load_street_graph

# === Street graph and safety scores ===
# This is Oakland, which is ready as soon as the server is. The other cities
# are loaded when someone first needs them (city_runtime.py).
# Read the walking graph from the file baked into the image (or built on the
# first local start) instead of downloading it from OpenStreetMap every time.
with startup.phase("read packed street graph"):
    streets, _graph_source = load_street_graph()
with startup.phase("build router"):
    router = SafetyRouter.from_pack(streets)

CORS(app, resources={r"/*": {"origins": get_cors_origins()}}, supports_credentials=True)

# Score every street from the crime dataset plus the reports people have
# already sent, so reported incidents still count after a restart. The deploy
# matches the crime dataset to streets ahead of time (crime_index.py), so
# only reports are read from MongoDB when that index is there.
with startup.phase("read crime index"):
    crime_index = load_crime_index(streets.edge_count)
crime_docs = []
if crime_index is None:
    with startup.phase("read crimes from MongoDB"):
        crime_docs = list(mongo.db.crimes.find({}, {"_id": 0, "CRIMETYPE": 1, "Location": 1, "DATETIME": 1}))
# Only the part of the report read that the work above did not cover. When it
# fails, start without reports, because directions do not need MongoDB, and
# let the report feed catch up once it answers again.
with startup.phase("wait for reports from MongoDB"):
    try:
        report_docs, reports_loaded = reports_read.result(timeout=REPORTS_WAIT_SECONDS), True
    except Exception as exc:
        print(f"Starting without saved reports: {type(exc).__name__}")
        report_docs, reports_loaded = [], False
with startup.phase("score streets"):
    scored = router.add_records(*crimes_from_records(crime_docs, []))
    if crime_index is not None:
        scored += router.add_crime_index(crime_index)
print(f"Scored {scored} street segments from crime data")


# Every running copy of the function has its own scores, so each one reads the
# reports the others saved before it answers a route. Reports are scored here
# rather than with the crimes, so a deleted one can be taken off again.
oakland = CityRuntime(OAKLAND, streets, router, mongo.db.incident_reports)
if reports_loaded:
    with startup.phase("score saved reports"):
        oakland.feed.prime(report_docs)
runtimes = CityRuntimes(mongo.db.incident_reports)
runtimes.add(oakland)

# The heatmap counts the same crimes per grid cell once, so each request only
# has to read the newest reports.
with startup.phase("count heatmap cells"):
    heatmap_cells = crime_cells(crime_docs) if crime_index is None else crime_index.heatmap_cells
del crime_docs, report_docs, crime_index, reports_read
print(f"Heatmap has {len(heatmap_cells)} crime cells")

HEATMAP_REPORTS = 100
HEATMAP_TIMEOUT_SECONDS = 5


signer = TokenSigner(get_secret_key(), get_jwt_expiration())
# One set of counters for every running copy of the function, so reports,
# alert emails, sign ups and failed logins stay capped site wide.
limiter = RateLimiter(mongo.db.api_usage)
app.register_blueprint(create_accounts_blueprint(mongo.db.users, signer, send_email, limiter=limiter,
                                                 reports=mongo.db.incident_reports,
                                                 on_reports_deleted=runtimes.expire_reports))


# Every running copy of the function shares one Gemini allowance through
# this collection, so a busy day falls back to keywords instead of 429s.
gemini_budget = GeminiBudget(mongo.db.api_usage)


def classify_report(transcript):
    return classify_incident(transcript, budget=gemini_budget)


app.register_blueprint(create_reports_blueprint(
    mongo.db, signer, classify_report, send_email,
    on_saved=runtimes.expire_reports,
    covers=lambda lat, lon: covered(lat, lon, runtimes.get),
    alerts_enabled=lambda: get_smtp_settings().configured,
    limiter=limiter,
))

# Addresses are looked up through Nominatim, which is only imported the
# first time a route arrives as text instead of coordinates.
geolocator = LazyGeocoder(user_agent="safestride", timeout=10)

STARTED_AT = time.monotonic()
print("Startup took " + ", ".join(f"{name} {seconds:.2f}s" for name, seconds in startup.phases))


@app.route("/health", methods=["GET"])
def health():
    """How long this instance took to start and how long it has been up.

    Holds no secrets. The live checks print it, so a slow first route can be
    traced to the phase that caused it on the real function.
    """
    return jsonify({
        "status": "ok",
        "uptime_seconds": round(time.monotonic() - STARTED_AT, 1),
        "startup_seconds": startup.as_dict(),
        "startup_total_seconds": round(startup.total(), 2),
        "boot_seconds": BOOT_AGES,
        # Whether this copy has read the saved reports, and how many it counts.
        "reports": oakland.feed.status(),
        "cities_loaded": runtimes.keys(),
        # Set by the deploy workflow, so it can wait for the new code to answer.
        "commit": os.getenv("DEPLOY_COMMIT", "").strip()[:12],
    })


@app.route("/safe_path", methods=["GET"])
def get_route():
    body, status = plan_route(request.args, geolocator, runtimes.get, local_now().hour)
    return jsonify(body), status


@app.route("/heatmap_data", methods=["GET"])
def heatmap_data():
    city = city_named(request.args.get("city")) or OAKLAND
    if city is OAKLAND:
        cells = heatmap_cells
    else:
        saved = read_heatmap(city)
        if saved is None:
            return jsonify({"error": f"Crime data for {city.name} is not available right now."}), 503
        cells = saved["cells"]
    nearby = {**ON_MAP, "location.lat": {"$gte": city.south, "$lte": city.north},
              "location.lon": {"$gte": city.west, "$lt": city.east}}
    # Newest reports first, so a fresh report always shows up on the map.
    try:
        with pymongo.timeout(HEATMAP_TIMEOUT_SECONDS):
            reports = list(mongo.db.incident_reports.find(
                nearby, {"_id": 0, "incident_type": 1, "location": 1}
            ).sort("timestamp", -1).limit(HEATMAP_REPORTS))
    except Exception as exc:
        # The crime hotspots are in memory, so still show those.
        print(f"Heatmap sent without reports: {type(exc).__name__}")
        reports = []
    return jsonify(heatmap_points(cells, reports))


@app.route("/cities", methods=["GET"])
def cities():
    """The cities covered, with where their crime data comes from and how recent it is."""
    reply = []
    for city in CITIES:
        saved = read_heatmap(city) or {}
        reply.append({"key": city.key, "name": city.name, "source": city.source,
                      "crimes": saved.get("crimes"), "first_day": saved.get("first_day"),
                      "last_day": saved.get("last_day")})
    return jsonify(reply)


if __name__ == "__main__":
    app.run(debug=True)
