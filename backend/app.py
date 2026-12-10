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
    from flask import Flask, request, jsonify
    from flask_pymongo import PyMongo

    from config import (
        check_required_settings, get_cors_origins, get_jwt_expiration, get_mongo_uri, get_secret_key,
        get_smtp_settings,
    )
    from prefetch import Prefetch

# Stop right away when a required setting is missing, before anything slow.
check_required_settings()

app = Flask(__name__)
app.config["MONGO_URI"] = get_mongo_uri()
mongo = PyMongo(app)

# The first query waits for a fresh TLS connection to Atlas, so start reading
# the saved reports now and let that wait overlap the imports and the street
# graph below. The connection it opens is reused by later requests.
REPORT_FIELDS = {"_id": 0, "incident_type": 1, "location": 1, "timestamp": 1}
reports_read = Prefetch(lambda: list(mongo.db.incident_reports.find({}, REPORT_FIELDS)), name="read-reports")

with startup.phase("import numpy and shapely"):
    import numpy  # noqa: F401
    import shapely  # noqa: F401

with startup.phase("import the rest"):
    from flask_cors import CORS

    from accounts import TokenSigner, create_accounts_blueprint
    from crime_index import load_index as load_crime_index
    from geocoding import EndpointError, LazyGeocoder, resolve_endpoints
    from heatmap import crime_cells, heatmap_points
    from gemini_budget import GeminiBudget
    from mailer import send_email
    from report_classifier import classify_incident
    from rate_limit import RateLimiter
    from reports import create_reports_blueprint
    from routing import SafetyRouter, crimes_from_records, is_night, local_now
    from street_graph import load_street_graph

# === Street graph and safety scores ===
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
# Only the part of the report read that the work above did not cover.
with startup.phase("wait for reports from MongoDB"):
    report_docs = reports_read.result(timeout=60)
with startup.phase("score streets"):
    scored = router.add_records(*crimes_from_records(crime_docs, report_docs))
    if crime_index is not None:
        scored += router.add_crime_index(crime_index)
print(f"Scored {scored} street segments from crime data")

# The heatmap counts the same crimes per grid cell once, so each request only
# has to read the newest reports.
with startup.phase("count heatmap cells"):
    heatmap_cells = crime_cells(crime_docs) if crime_index is None else crime_index.heatmap_cells
del crime_docs, report_docs, crime_index, reports_read
print(f"Heatmap has {len(heatmap_cells)} crime cells")

HEATMAP_REPORTS = 100


signer = TokenSigner(get_secret_key(), get_jwt_expiration())
# One set of counters for every running copy of the function, so reports,
# alert emails, sign ups and failed logins stay capped site wide.
limiter = RateLimiter(mongo.db.api_usage)
app.register_blueprint(create_accounts_blueprint(mongo.db.users, signer, send_email, limiter=limiter))


def rescore_report(lon, lat, incident_type):
    updated = router.add_records([float(lon)], [float(lat)], [incident_type], [local_now()])
    print(f"Graph updated, {updated} street segments rescored.")


# Every running copy of the function shares one Gemini allowance through
# this collection, so a busy day falls back to keywords instead of 429s.
gemini_budget = GeminiBudget(mongo.db.api_usage)


def classify_report(transcript):
    return classify_incident(transcript, budget=gemini_budget)


app.register_blueprint(create_reports_blueprint(
    mongo.db, signer, classify_report, rescore_report, send_email,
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
        # Set by the deploy workflow, so it can wait for the new code to answer.
        "commit": os.getenv("DEPLOY_COMMIT", "").strip()[:12],
    })


@app.route("/safe_path", methods=["GET"])
def get_route():
    try:
        (start_lat, start_lon), (end_lat, end_lon) = resolve_endpoints(request.args, geolocator)
    except EndpointError as e:
        return jsonify({"error": str(e)}), e.status
    except Exception as e:
        return jsonify({"error": f"Geocoding error: {str(e)}"}), 502

    try:
        orig = streets.nearest_node(start_lon, start_lat)
        dest = streets.nearest_node(end_lon, end_lat)

        # Night routes weigh night-time crimes more and avoid unlit
        # streets. The client can force a period with ?period=day|night.
        period = (request.args.get("period") or "").strip().lower()
        night = is_night(local_now().hour) if period not in ("day", "night") else period == "night"

        result = router.route(orig, dest, night=night)
        return jsonify({
            "route": result.coords,
            "start": [start_lat, start_lon],
            "end": [end_lat, end_lon],
            "summary": result.summary(),
        })
    except Exception as e:
        return jsonify({"error": f"Error finding path: {str(e)}"}), 500


@app.route("/heatmap_data", methods=["GET"])
def heatmap_data():
    # Newest reports first, so a fresh report always shows up on the map.
    reports = mongo.db.incident_reports.find(
        {}, {"_id": 0, "incident_type": 1, "location": 1}
    ).sort("timestamp", -1).limit(HEATMAP_REPORTS)
    return jsonify(heatmap_points(heatmap_cells, reports))

if __name__ == "__main__":
    app.run(debug=True)
