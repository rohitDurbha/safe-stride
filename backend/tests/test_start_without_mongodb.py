"""Directions must keep working when MongoDB cannot be reached.

Starts the real app in its own process against a closed port, the way a new
copy of the function would start during an Atlas outage.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from crime_index import build_index, save_index
from startup_profile import ROUTE_END, ROUTE_START
from street_graph import save_pack
from test_startup_profile import CRIMES, grid_pack

BACKEND = Path(__file__).resolve().parents[1]

SCRIPT = f"""
import json
from app import app
client = app.test_client()
route = client.get("/safe_path?start_lat={ROUTE_START[0]}&start_lon={ROUTE_START[1]}"
                   "&end_lat={ROUTE_END[0]}&end_lon={ROUTE_END[1]}&period=day")
heatmap = client.get("/heatmap_data")
health = client.get("/health").get_json()
print("RESULT " + json.dumps([route.status_code, len(route.get_json().get("route", [])),
                              heatmap.status_code, len(heatmap.get_json()), health["reports"]]))
"""


def test_routes_and_crime_hotspots_survive_a_start_without_mongodb(tmp_path):
    pack = grid_pack()
    save_pack(pack, tmp_path / "grid.npz")
    save_index(build_index(pack, CRIMES), tmp_path / "index.pkl.gz")
    env = {
        **os.environ,
        "MONGO_URI": "mongodb://127.0.0.1:9/safestride_down",
        "SECRET_KEY": "start-without-mongodb-" + "x" * 40,
        "STREET_GRAPH_PATH": str(tmp_path / "grid.npz"),
        "CRIME_INDEX_PATH": str(tmp_path / "index.pkl.gz"),
        "GOOGLE_API_KEY": "", "SMTP_USER": "", "SMTP_PASSWORD": "",
        "REPORTS_WAIT_SECONDS": "1",
    }
    done = subprocess.run([sys.executable, "-c", SCRIPT], cwd=BACKEND, env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(line for line in done.stdout.splitlines() if line.startswith("RESULT "))
    route_status, points, heatmap_status, hotspots, reports = json.loads(line[len("RESULT "):])
    assert (route_status, heatmap_status) == (200, 200)
    assert points >= 2
    assert hotspots == 2
    assert reports == {"loaded": False, "counted": 0}
    assert "Starting without saved reports" in done.stdout
