"""End to end tests for the whole backend against a real MongoDB.

CI starts a throwaway MongoDB service, seeds it from crime_rate.csv with
seed_crimes.py and runs

    E2E_MONGO_URI=mongodb://localhost:27017/safestride_e2e python -m pytest -m e2e

The app is imported through api/index.py, the same entry point Vercel runs,
so requests use the /api prefix. The street graph is a small downtown
Oakland grid written to a temporary file, which keeps the run offline and
fast. Gemini and SMTP are switched off, so reports use the keyword rules and
no email leaves the runner. Only local addresses are accepted, so these tests
can never write to MongoDB Atlas.
"""
import importlib
import importlib.util
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import networkx as nx
import numpy as np
import pytest
from shapely.geometry import LineString

from routing import to_metric_xy
from seed_crimes import check_local_uri
from street_graph import StreetPack, save_pack

pytestmark = pytest.mark.e2e

REPO = Path(__file__).resolve().parents[3]
LIVE_CHECK = REPO / ".github" / "scripts" / "live_check.py"

# A 4 by 4 grid covering the live check's downtown route, from 12th Street
# BART (37.8044, -122.2712) to near Lake Merritt (37.8100, -122.2620).
LATS = np.linspace(37.8040, 37.8104, 4)
LONS = np.linspace(-122.2716, -122.2616, 4)


def grid_pack():
    g = nx.MultiDiGraph(crs="epsg:4326")
    nodes = {}
    for i, lat in enumerate(LATS):
        for j, lon in enumerate(LONS):
            n = i * 10 + j + 1
            nodes[n] = (float(lon), float(lat))
            g.add_node(n, x=float(lon), y=float(lat))
    keys, geoms = [], []
    for i in range(4):
        for j in range(4):
            n = i * 10 + j + 1
            for m in (n + 1 if j < 3 else None, n + 10 if i < 3 else None):
                if m is None:
                    continue
                xs, ys = to_metric_xy([nodes[n][0], nodes[m][0]], [nodes[n][1], nodes[m][1]])
                line = LineString(zip(xs, ys))
                for u, v in ((n, m), (m, n)):
                    g.add_edge(u, v, 0, length=float(line.length), lit="yes")
                    keys.append((u, v, 0))
                    geoms.append(line)
    ids = np.array(list(nodes))
    xs, ys = to_metric_xy([nodes[n][0] for n in ids], [nodes[n][1] for n in ids])
    return StreetPack.from_graph(g, keys, geoms)


def load_live_check():
    spec = importlib.util.spec_from_file_location("live_check", LIVE_CHECK)
    module = importlib.util.module_from_spec(spec)
    sys.modules["live_check"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mongo_uri():
    uri = os.environ.get("E2E_MONGO_URI", "").strip()
    if not uri:
        pytest.skip("E2E_MONGO_URI is not set, start a local MongoDB to run the end to end tests")
    check_local_uri(uri)
    return uri


@pytest.fixture(scope="module")
def db(mongo_uri):
    from pymongo import MongoClient

    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=10_000)
    database = client[check_local_uri(mongo_uri)]
    if database.crimes.count_documents({}) == 0:
        pytest.fail("The crimes collection is empty, run python seed_crimes.py first")
    yield database
    client.close()


@pytest.fixture(scope="module")
def client(mongo_uri, db, tmp_path_factory):
    graph = tmp_path_factory.mktemp("graph") / "grid.npz"
    save_pack(grid_pack(), graph)

    patch = pytest.MonkeyPatch()
    patch.setenv("MONGO_URI", mongo_uri)
    patch.setenv("SECRET_KEY", "e2e-" + uuid.uuid4().hex + uuid.uuid4().hex)
    patch.setenv("STREET_GRAPH_PATH", str(graph))
    for name in ("GOOGLE_API_KEY", "SMTP_USER", "SMTP_PASSWORD"):
        patch.setenv(name, "")
    patch.syspath_prepend(str(REPO))
    for name in ("app", "api.index"):
        sys.modules.pop(name, None)

    # Sign ups and failed logins in earlier local runs share this test
    # client's address, so start every run with no limit counters.
    db.api_usage.delete_many({"_id": {"$regex": "^limit:"}})
    index = importlib.import_module("api.index")
    index.app.config["TESTING"] = True
    yield index.app.test_client()
    patch.undo()


@pytest.fixture
def account(client, db):
    # Every test signs up from the same address, and the app allows five an hour.
    db.api_usage.delete_many({"_id": {"$regex": "^limit:signup"}})
    email = f"e2e-{uuid.uuid4().hex[:12]}@example.invalid"
    body = {
        "email": email,
        "password": "correct horse battery staple",
        "name": "End To End",
        "emergency_contact": {"name": "Contact", "email": "contact@example.invalid"},
    }
    resp = client.post("/api/signup", json=body)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    yield {"email": email, "password": body["password"], "token": resp.get_json()["token"]}
    user = db.users.find_one({"email": email})
    if user:
        db.incident_reports.delete_many({"user_id": user["_id"]})
    db.users.delete_many({"email": email})


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_every_live_api_probe_passes_against_the_seeded_database(client):
    live_check = load_live_check()

    def fetch(_base, check):
        resp = client.open(check.path, method=check.method, json=check.body, headers=check.headers)
        return live_check.Response(resp.status_code, resp.get_data())

    api_checks = [c for c in live_check.CHECKS if c.path.startswith("/api/")]
    assert len(api_checks) >= 10
    results = live_check.run("", api_checks, fetcher=fetch)
    assert [(c.name, problem) for c, problem in results if problem] == []


def test_a_route_through_the_grid_compares_with_the_shortest_path(client):
    resp = client.get("/api/safe_path?start_lat=37.8044&start_lon=-122.2712&end_lat=37.8100&end_lon=-122.2620&period=night")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json()
    assert len(data["route"]) >= 2
    assert data["start"] == [37.8044, -122.2712]
    summary = data["summary"]
    assert summary["distance_m"] > 0
    assert summary["distance_m"] <= 1.5 * summary["shortest_distance_m"] + 1


def test_the_heatmap_counts_every_seeded_crime(client, db):
    resp = client.get("/api/heatmap_data")
    assert resp.status_code == 200
    points = resp.get_json()
    cells = [p for p in points if "count" in p["properties"]]
    assert len(cells) >= 100
    lon, lat = cells[0]["geometry"]["coordinates"]
    assert -122.4 < lon < -122.1 and 37.6 < lat < 37.9
    # The busiest cell is first and stands for many crimes, which the old
    # 150 row sample could never show.
    assert cells[0]["properties"]["count"] >= 20
    assert cells[0]["properties"]["intensity"] == 1.0


def test_the_newest_report_shows_even_with_many_older_ones(client, db, account):
    user = db.users.find_one({"email": account["email"]})
    old = datetime(2020, 1, 1, tzinfo=timezone.utc)
    db.incident_reports.insert_many([
        {"incident_type": "VANDALISM", "location": {"lat": 37.79, "lon": -122.25},
         "timestamp": old, "user_id": user["_id"]}
        for _ in range(150)
    ])
    resp = client.post(
        "/api/report_audio",
        headers=auth(account["token"]),
        json={"transcript": "Someone smashed a car window", "lat": 37.8071, "lon": -122.2691},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    points = client.get("/api/heatmap_data").get_json()
    assert any(p["geometry"]["coordinates"] == [-122.2691, 37.8071] for p in points)


def test_sign_up_log_in_and_update_the_profile(client, db, account):
    login = client.post("/api/login", json={"email": account["email"], "password": account["password"]})
    assert login.status_code == 200
    token = login.get_json()["token"]

    me = client.get("/api/me", headers=auth(token))
    assert me.status_code == 200
    profile = me.get_json()
    assert profile["email"] == account["email"]
    assert profile["emergency_contact"]["email"] == "contact@example.invalid"
    assert "password_hash" not in profile

    update = client.put(
        "/api/update_profile",
        headers=auth(token),
        json={"email": account["email"],
              "emergency_contact": {"name": "New Contact", "email": "new@example.invalid"}},
    )
    assert update.status_code == 200, update.get_data(as_text=True)
    stored = db.users.find_one({"email": account["email"]})
    assert stored["emergency_contact"]["email"] == "new@example.invalid"

    wrong = client.post("/api/login", json={"email": account["email"], "password": "not it"})
    assert wrong.status_code == 401
    taken = client.post("/api/signup", json={
        "email": account["email"].upper(), "password": "another long password",
        "emergency_contact": {"name": "C", "email": "c@example.invalid"},
    })
    assert taken.status_code == 409


def test_deleting_an_account_removes_its_reports_from_the_database_and_the_map(client, db, account):
    spot = {"lat": 37.8071, "lon": -122.2667}
    resp = client.post("/api/report_audio", headers=auth(account["token"]),
                       json={"transcript": "Someone pulled a gun and took my phone", **spot})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    user_id = db.users.find_one({"email": account["email"]})["_id"]

    wrong = client.post("/api/delete_account", headers=auth(account["token"]), json={"password": "not it"})
    assert wrong.status_code == 401
    assert db.users.count_documents({"_id": user_id}) == 1

    resp = client.post("/api/delete_account", headers=auth(account["token"]),
                       json={"password": account["password"]})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json() == {"deleted": True, "reports_deleted": 1}
    assert db.users.count_documents({"_id": user_id}) == 0
    assert db.incident_reports.count_documents({"user_id": user_id}) == 0
    assert client.get("/api/me", headers=auth(account["token"])).status_code == 401

    points = client.get("/api/heatmap_data").get_json()
    assert not any(p["geometry"]["coordinates"] == [spot["lon"], spot["lat"]] for p in points)


def test_a_report_is_saved_classified_and_shown_on_the_heatmap(client, db, account):
    resp = client.post(
        "/api/report_audio",
        headers=auth(account["token"]),
        json={"transcript": "Someone pulled a gun and took my phone", "lat": 37.8060, "lon": -122.2680},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["incident_type"] == "ROBBERY"
    # SMTP is switched off, so the contact is not emailed.
    assert body["contact_notified"] is False
    assert body["contact_status"] == "alerts_off"
    assert client.get("/api/alerts").get_json() == {"email": False}
    # The deploy waits for this to match the pushed commit. No DEPLOY_COMMIT here.
    assert client.get("/api/health").get_json()["commit"] == ""

    user = db.users.find_one({"email": account["email"]})
    saved = db.incident_reports.find_one({"user_id": user["_id"]})
    assert saved["incident_type"] == "ROBBERY"
    assert saved["location"] == {"lat": 37.8060, "lon": -122.2680}

    points = client.get("/api/heatmap_data").get_json()
    assert any(
        p["geometry"]["coordinates"] == [-122.2680, 37.8060] and p["properties"]["type"] == "ROBBERY"
        for p in points
    )


def settled_exposure(client):
    """night_exposure once this copy has caught up on reports saved and deleted so far.

    Earlier tests delete their reports straight from the database, and the
    copy only checks for that every DELETED_CHECK_SECONDS, which could
    otherwise land in the middle of a test.
    """
    sys.modules["app"].runtimes.expire_reports()
    return night_exposure(client)


def night_exposure(client):
    """Crime exposure of the shortest walk, which no report can reroute."""
    resp = client.get("/api/safe_path?start_lat=37.8044&start_lon=-122.2712"
                      "&end_lat=37.8100&end_lon=-122.2620&period=night")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()["summary"]["shortest_crime_exposure"]


def robberies_at_every_corner(user_id):
    """Reports on every street corner, as another running copy of the function would save them."""
    return [
        {"incident_type": "ROBBERY", "location": {"lat": float(lat), "lon": float(lon)},
         "timestamp": datetime.now(timezone.utc), "user_id": user_id}
        for lat in LATS for lon in LONS
    ]


def test_a_report_saved_by_another_copy_counts_toward_routes_once(client, db, account):
    import time

    from report_feed import REFRESH_SECONDS

    user = db.users.find_one({"email": account["email"]})
    before = settled_exposure(client)
    db.incident_reports.insert_many(robberies_at_every_corner(user["_id"]))
    time.sleep(REFRESH_SECONDS + 0.5)
    counted = night_exposure(client)
    assert counted > before
    time.sleep(REFRESH_SECONDS + 0.5)
    assert night_exposure(client) == counted


def test_deleting_an_account_takes_its_reports_off_the_next_route(client, db, account):
    import time

    from report_feed import REFRESH_SECONDS

    user = db.users.find_one({"email": account["email"]})
    before = settled_exposure(client)
    counted_before = client.get("/api/health").get_json()["reports"]["counted"]
    db.incident_reports.insert_many(robberies_at_every_corner(user["_id"]))
    time.sleep(REFRESH_SECONDS + 0.5)
    assert night_exposure(client) > before

    resp = client.post("/api/delete_account", headers=auth(account["token"]),
                       json={"password": account["password"]})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["reports_deleted"] == len(LATS) * len(LONS)
    assert night_exposure(client) == pytest.approx(before, rel=1e-9, abs=1e-6)
    assert client.get("/api/health").get_json()["reports"]["counted"] == counted_before


def test_a_report_filed_here_counts_in_the_very_next_route(client, account):
    settled_exposure(client)
    before = client.get("/api/health").get_json()["reports"]
    assert before["loaded"] is True
    resp = client.post("/api/report_audio", headers=auth(account["token"]),
                       json={"transcript": "Someone robbed me with a knife", "lat": 37.8044, "lon": -122.2712})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    night_exposure(client)
    assert client.get("/api/health").get_json()["reports"]["counted"] > before["counted"]


def test_a_report_with_only_the_map_pin_stays_off_the_map(client, db, account):
    settled_exposure(client)
    before = client.get("/api/health").get_json()["reports"]["counted"]
    for place in ({"lat": 37.8051, "lon": -122.2703, "location_source": "map"},
                  {"lat": 38.5816, "lon": -121.4944, "location_source": "device"}):
        resp = client.post("/api/report_audio", headers=auth(account["token"]),
                           json={"transcript": "Someone robbed me", **place})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert resp.get_json()["counts_toward_routes"] is False
        drawn = [p["geometry"]["coordinates"] for p in client.get("/api/heatmap_data").get_json()]
        assert [place["lon"], place["lat"]] not in drawn
    user = db.users.find_one({"email": account["email"]})
    assert db.incident_reports.count_documents({"user_id": user["_id"], "on_map": False}) == 2
    night_exposure(client)
    assert client.get("/api/health").get_json()["reports"]["counted"] == before


def test_the_gemini_budget_is_shared_through_the_real_database(db):
    """Two copies of the budget, like two Vercel instances, share one allowance."""
    from datetime import timedelta

    from gemini_budget import GeminiBudget

    usage = db[f"api_usage_{uuid.uuid4().hex[:8]}"]
    # A date in the future, so MongoDB's TTL monitor never removes a minute
    # counter while the test is still counting it.
    year = datetime.now(timezone.utc).year + 1
    now = datetime(year, 12, 2, 18, 30, tzinfo=timezone.utc)
    first = GeminiBudget(usage, daily_requests=3, minute_requests=2, daily_tokens=5_000, now=lambda: now)
    second = GeminiBudget(usage, daily_requests=3, minute_requests=2, daily_tokens=5_000, now=lambda: now)
    try:
        assert first.reserve() and second.reserve()
        assert not first.reserve()  # the minute is full for both
        assert usage.find_one({"_id": f"gemini:day:{year}-12-02"})["requests"] == 2

        later = now + timedelta(minutes=1)
        first.now = second.now = lambda: later
        assert second.reserve()
        assert not first.reserve()  # three requests is the whole day

        assert any("expireAfterSeconds" in i for i in usage.index_information().values())
    finally:
        usage.drop()


def test_reports_and_failed_logins_are_limited_through_the_real_database(client, db, account):
    """The app's own limiter, on MongoDB, stops a sixth report in an hour."""
    for i in range(5):
        resp = client.post("/api/report_audio", headers=auth(account["token"]),
                           json={"transcript": f"Report number {i}", "lat": 37.8065, "lon": -122.2685})
        assert resp.status_code == 200, resp.get_data(as_text=True)
    resp = client.post("/api/report_audio", headers=auth(account["token"]),
                       json={"transcript": "One too many", "lat": 37.8065, "lon": -122.2685})
    assert resp.status_code == 429
    assert int(resp.headers["Retry-After"]) > 0
    user = db.users.find_one({"email": account["email"]})
    assert db.incident_reports.count_documents({"user_id": user["_id"]}) == 5
    counter = db.api_usage.find_one({"_id": {"$regex": f"^limit:reports:{user['_id']}:3600:"}})
    # pymongo hands back naive UTC times.
    assert counter["count"] == 5
    assert counter["expires_at"] > datetime.now(timezone.utc).replace(tzinfo=None)

    # Earlier tests failed logins from this same client address.
    db.api_usage.delete_many({"_id": {"$regex": "^limit:login"}})
    try:
        for _ in range(10):
            wrong = client.post("/api/login", json={"email": account["email"], "password": "not it"})
            assert wrong.status_code == 401
        locked = client.post("/api/login", json={"email": account["email"], "password": account["password"]})
        assert locked.status_code == 429
    finally:
        # The failures also lock this client's address, which other tests share.
        db.api_usage.delete_many({"_id": {"$regex": "^limit:login"}})
