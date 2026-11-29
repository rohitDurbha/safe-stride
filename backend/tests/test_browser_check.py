import importlib.util
import re
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "browser_check.py"
spec = importlib.util.spec_from_file_location("browser_check", SCRIPT)
browser_check = importlib.util.module_from_spec(spec)
# Dataclasses look their module up by name, so register it before running it.
sys.modules["browser_check"] = browser_check
spec.loader.exec_module(browser_check)

Collector = browser_check.Collector
Step = browser_check.Step

SITE = "safe-stride-seven.vercel.app"
NOMINATIM = "https://nominatim.openstreetmap.org/search?format=json&q={}&bounded=1"
TILE = "https://tile.openstreetmap.org/16/10507/25325.png"


def test_playwright_is_only_imported_when_the_check_runs():
    # The backend test job does not install Playwright.
    assert "playwright" not in vars(browser_check)


def test_places_reply_answers_the_two_fixed_places():
    hall = browser_check.places_reply(NOMINATIM.format("Oakland%20City%20Hall"))
    assert [p["lat"] for p in hall] == ["37.8044"]
    lake = browser_check.places_reply(NOMINATIM.format("lake+merr"))
    assert lake[0]["display_name"].startswith("Lake Merritt")


def test_places_reply_ignores_short_and_unknown_queries():
    assert browser_check.places_reply(NOMINATIM.format("la")) == []
    assert browser_check.places_reply(NOMINATIM.format("Berkeley%20Marina")) == []
    assert browser_check.places_reply("https://nominatim.openstreetmap.org/search") == []


def test_fixed_places_are_in_oakland_and_parse_like_the_app_expects():
    for place in browser_check.PLACES.values():
        lat, lon = float(place["lat"]), float(place["lon"])
        assert 37.70 <= lat <= 37.90 and -122.35 <= lon <= -122.15
        assert ", " in place["display_name"]


def test_site_errors_count_but_other_hosts_do_not():
    c = Collector(site_host=SITE)
    c.response(f"https://{SITE}/api/safe_path?x=1", 502)
    c.response(f"https://{SITE}/assets/index.js", 200)
    c.response("https://fonts.googleapis.com/css2?family=Geist", 403)
    assert c.take() == ["/api/safe_path answered 502"]
    assert c.take() == []


def test_failed_requests_skip_cancelled_ones():
    c = Collector(site_host=SITE)
    c.request_failed(f"https://{SITE}/api/heatmap_data", "net::ERR_ABORTED")
    c.request_failed(f"https://{SITE}/assets/index.js", "net::ERR_CONNECTION_RESET")
    assert c.take() == ["/assets/index.js failed: net::ERR_CONNECTION_RESET"]


def test_console_errors_count_unless_expected_or_a_bare_load_failure():
    c = Collector(site_host=SITE)
    c.console("warning", "Address suggestions are unavailable right now")
    c.console("error", "Failed to load resource: the server responded with a status of 404 ()")
    c.console("error", "Route error: TypeError: x is undefined")
    c.console("error", "Route error: TypeError: x is undefined")
    c.allowed_console = [re.compile("404 Error: User attempted")]
    c.console("error", "404 Error: User attempted to access non-existent route: /nope")
    assert c.take() == ["console error: Route error: TypeError: x is undefined"]


def test_uncaught_errors_count():
    c = Collector(site_host=SITE)
    c.page_error("ReferenceError: L is not defined")
    assert c.take() == ["uncaught error: ReferenceError: L is not defined"]


def test_tiles_are_counted_apart_from_site_requests():
    c = Collector(site_host=SITE)
    assert c.tile_problem() == "no map tile loaded"
    c.response(TILE, 200)
    c.response(TILE, 200)
    c.response(TILE, 403)
    c.request_failed(TILE, "net::ERR_TIMED_OUT")
    assert c.take() == []
    assert c.tile_problem() is None
    c.response(TILE, 429)
    assert c.tile_problem() == "3 map tiles failed and only 2 loaded"


def test_carto_tiles_are_tiles_too():
    c = Collector(site_host=SITE)
    c.response("https://a.basemaps.cartocdn.com/rastertiles/light_all/16/1/2.png?api_key=k", 200)
    assert c.tiles_loaded == 1


def test_merge_keeps_each_problem_once():
    assert browser_check.merge(None, []) is None
    assert browser_check.merge("no line", []) == "no line"
    assert browser_check.merge("/api/x answered 500", ["/api/x answered 500", "uncaught error: e"]) \
        == "/api/x answered 500; uncaught error: e"


def test_summarize_prints_each_step_and_fails_on_any_problem():
    lines, status = browser_check.summarize([
        Step("phone: map and tiles load on /", None, 2.04),
        Step("phone: directions card finds a route", "/api/safe_path answered 500", 9.6),
    ])
    assert lines[0] == "ok     2.0s  phone: map and tiles load on /"
    assert lines[1] == "FAIL   9.6s  phone: directions card finds a route  (/api/safe_path answered 500)"
    assert lines[-1] == "1 of 2 browser steps passed"
    assert status == 1
    assert browser_check.summarize([Step("a", None, 0.1)])[1] == 0


def test_main_needs_the_site_address(capsys):
    assert browser_check.main(["browser_check.py"]) == 2
    assert "usage" in capsys.readouterr().err
