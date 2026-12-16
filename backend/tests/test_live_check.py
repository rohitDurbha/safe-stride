import importlib.util
import json
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "live_check.py"
spec = importlib.util.spec_from_file_location("live_check", SCRIPT)
live_check = importlib.util.module_from_spec(spec)
# Dataclasses look their module up by name, so register it before running it.
sys.modules["live_check"] = live_check
spec.loader.exec_module(live_check)

Response = live_check.Response


def check_named(name):
    return next(c for c in live_check.CHECKS if c.name == name)


def test_wrong_status_fails_with_the_reply():
    check = check_named("login with an unknown email")
    problem = live_check.evaluate(check, Response(500, b"Internal Server Error"))
    assert "answered 500, expected 401" in problem
    assert "Internal Server Error" in problem


def test_expected_status_passes():
    check = check_named("unauthenticated add_user route is gone")
    assert live_check.evaluate(check, Response(404, b"")) is None
    assert live_check.evaluate(check, Response(405, b"")) is None


def test_route_needs_points():
    check = check_named("route")
    good = Response(200, json.dumps({"route": [[1, 2], [3, 4]]}).encode())
    assert live_check.evaluate(check, good) is None
    assert live_check.evaluate(check, Response(200, b'{"route": []}')) == "no route points in the reply"
    assert live_check.evaluate(check, Response(200, b"not json")) == "no route points in the reply"


def test_page_needs_the_app_root():
    check = check_named("home page")
    assert live_check.evaluate(check, Response(200, b'<div id="root"></div>')) is None
    assert live_check.evaluate(check, Response(200, b"<html></html>")) == "page has no app root"


def test_every_check_is_read_only_or_rejected():
    # Writes only go to routes that must refuse them without a token or fields.
    for check in live_check.CHECKS:
        if check.method != "GET":
            assert check.expect and all(400 <= s < 500 for s in check.expect), check.name


def test_run_reports_each_failure(capsys):
    def fetcher(base, check):
        return Response(200, b'<div id="root">') if check.path == "/" else Response(500, b"boom")

    checks = [check_named("home page"), check_named("profile without a token")]
    results = live_check.run("https://example.test", checks, fetcher)
    assert [problem is None for _, problem in results] == [True, False]
    out = capsys.readouterr().out
    assert "ok   GET  /" in out and "FAIL GET  /api/me" in out


def test_heatmap_needs_hotspots_counted_over_the_dataset():
    check = check_named("heatmap")

    def reply(counts):
        points = [{"properties": {"count": c, "intensity": 0.5}} for c in counts]
        points.append({"properties": {"type": "ROBBERY", "intensity": 0.9}})
        return Response(200, json.dumps(points).encode())

    assert live_check.evaluate(check, reply([40] + [8] * 60)) is None
    assert live_check.evaluate(check, reply([3] * 10)) == "only 10 crime hotspots in the reply"
    assert live_check.evaluate(check, reply([2] * 60)) == "no hotspot holds more than a handful of crimes"
    assert live_check.evaluate(check, Response(200, b"{}")) == "reply is not a JSON list"


def test_the_crimes_dump_must_be_gone():
    check = check_named("full crimes dump is gone")
    assert live_check.evaluate(check, Response(404, b"")) is None
    assert "answered 200" in live_check.evaluate(check, Response(200, b"[]"))


def test_health_needs_startup_timings_and_prints_them_slowest_first(capsys):
    check = check_named("backend startup timings")
    body = {
        "status": "ok",
        "uptime_seconds": 0.4,
        "startup_seconds": {"import modules": 1.2, "read crimes and reports from MongoDB": 4.5},
        "startup_total_seconds": 5.7,
        "reports": {"loaded": True, "counted": 4},
    }
    good = Response(200, json.dumps(body).encode())
    assert live_check.evaluate(check, good) is None
    assert live_check.evaluate(check, Response(200, b'{"status": "ok"}')) == "reply has no startup timings"
    assert live_check.evaluate(check, Response(200, b"[]")) == "reply has no ok status"
    unread = {**body, "reports": {"loaded": False, "counted": 0}}
    assert "could not read saved reports" in live_check.evaluate(check, Response(200, json.dumps(unread).encode()))

    live_check.run("https://example.test", [check], lambda base, c: good)
    out = capsys.readouterr().out.splitlines()
    assert out[1].strip() == "startup 5.7s, up 0.4s"
    assert out[2].strip() == "4.50s  read crimes and reports from MongoDB"
    assert out[3].strip() == "1.20s  import modules"
    assert out[4].strip() == "routes count 4 saved reports"


def test_health_comes_right_after_the_route_that_pays_for_the_cold_start():
    names = [c.name for c in live_check.CHECKS]
    assert names.index("backend startup timings") == names.index("route") + 1


def test_a_failing_check_prints_no_details(capsys):
    check = check_named("backend startup timings")
    live_check.run("https://example.test", [check], lambda base, c: Response(500, b"boom"))
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_health_after_a_cold_route_splits_the_whole_wait(capsys):
    route, health = check_named("route"), check_named("backend startup timings")
    body = {
        "status": "ok",
        "uptime_seconds": 0.1,
        "startup_seconds": {"import Flask and pymongo": 1.0, "score streets": 0.4},
        "startup_total_seconds": 2.4,
        "boot_seconds": {"machine up": 1.5, "process up": 0.9},
        "reports": {"loaded": True, "counted": 4},
    }
    replies = {
        "route": Response(200, json.dumps({"route": [[1, 2], [3, 4]]}).encode(), seconds=5.8),
        "backend startup timings": Response(200, json.dumps(body).encode()),
    }
    live_check.run("https://example.test", [route, health], lambda base, c: replies[c.name])
    out = [line.strip() for line in capsys.readouterr().out.splitlines()]
    assert "when app.py started the machine was up 1.5s and the process 0.9s" in out
    assert "first route waited 5.8s" in out
    split = out[out.index("first route waited 5.8s") + 1:]
    assert split == [
        "2.40s  app startup in app.py",
        "0.90s  process before app.py",
        "0.60s  machine boot before the process",
        "1.90s  instance assignment and the network",
    ]


def test_a_machine_booted_before_the_request_adds_nothing_to_the_wait():
    # The December 6, 2026 Live check. Vercel had booted the machine a minute
    # before the request, so none of its 60 s of uptime belongs in a 3.5 s wait.
    health = {"startup_total_seconds": 2.29, "uptime_seconds": 0.4,
              "boot_seconds": {"machine up": 60.42, "process up": 0.19}}
    split = dict(live_check.cold_start_split(health, 3.5))
    assert split["machine boot before the process"] == 0.0
    assert split["process before app.py"] == 0.19
    assert round(split["instance assignment and the network"], 2) == 1.02
    assert round(sum(split.values()), 2) == 3.5


def test_the_split_never_exceeds_the_wait():
    # A process that was up longer than the gap before app.py is capped too.
    health = {"startup_total_seconds": 1.0, "uptime_seconds": 0.1,
              "boot_seconds": {"machine up": 9.0, "process up": 5.0}}
    split = dict(live_check.cold_start_split(health, 2.0))
    assert split["process before app.py"] == 1.0
    assert split["machine boot before the process"] == 0.0
    assert split["instance assignment and the network"] == 0.0
    assert round(sum(split.values()), 2) == 2.0


def test_no_split_when_the_route_hit_a_warm_instance_or_boot_ages_are_missing():
    health = {"startup_total_seconds": 2.4, "uptime_seconds": 300.0,
              "boot_seconds": {"machine up": 1.5, "process up": 0.9}}
    assert live_check.cold_start_split(health, 0.3) is None
    assert live_check.cold_start_split({**health, "uptime_seconds": 0.1, "boot_seconds": {}}, 5.0) is None


def test_alert_setting_must_be_a_boolean_and_says_when_alerts_are_off(capsys):
    check = next(c for c in live_check.CHECKS if c.path == "/api/alerts")
    assert live_check.evaluate(check, live_check.Response(200, b'{"email": false}')) is None
    assert live_check.evaluate(check, live_check.Response(200, b'{"email": true}')) is None
    assert live_check.evaluate(check, live_check.Response(200, b'{}'))
    assert live_check.evaluate(check, live_check.Response(404, b'')).startswith("answered 404")

    live_check.run("", [check], fetcher=lambda base, c: live_check.Response(200, b'{"email": false}'))
    out = capsys.readouterr().out
    assert "email alerts are OFF" in out and "SMTP_USER" in out


def test_the_failed_login_probe_uses_a_new_address_each_run():
    """Failed logins lock an address, so a fixed one could be locked by anyone."""
    probe = next(c for c in live_check.CHECKS if c.name == "login with an unknown email")
    assert probe.body["email"].startswith("nobody-live-check-")
    assert probe.body["email"].endswith("@example.invalid")
    assert probe.body["email"] != "nobody-live-check@example.invalid"


def test_a_route_from_outside_oakland_must_be_refused_with_a_message():
    check = check_named("route that starts outside every city")
    assert check.expect == (422,)
    good = Response(422, json.dumps({"error": "The starting point is 13.5 km from the nearest Oakland street.",
                                      "outside_area": "start"}).encode())
    assert live_check.evaluate(check, good) is None
    assert live_check.evaluate(check, Response(422, b'{"error": "x"}')) == "reply does not name the start as outside the covered cities"
    assert live_check.evaluate(check, Response(422, b'{"outside_area": "start"}')) == "reply has no message for the map"
    assert live_check.evaluate(check, Response(200, b'{"route": [[1, 2], [3, 4]]}')) is not None


def test_every_city_needs_fresh_data():
    from datetime import date, timedelta

    check = next(c for c in live_check.CITY_CHECKS if c.path == "/api/cities")

    def reply(sf_age, sj_age, oakland_age=2):
        return Response(200, json.dumps([
            {"key": key, "name": key, "crimes": 5000, "first_day": "2026-01-01",
             "last_day": (date.today() - timedelta(days=age)).isoformat()}
            for key, age in (("oakland", oakland_age), ("san-francisco", sf_age), ("san-jose", sj_age))]).encode())

    assert live_check.evaluate(check, reply(2, 2)) is None
    assert live_check.evaluate(check, reply(2, 30)) == "San Jose's newest crime is 30 days old, so its daily import is stuck"
    assert live_check.evaluate(check, Response(200, b"[]")) == "Oakland has no crime data"
    assert "Oakland's newest crime is 20 days old" in live_check.evaluate(check, reply(2, 2, 20))


def test_every_new_city_has_a_route_and_a_heatmap_check():
    paths = [c.path for c in live_check.CITY_CHECKS]
    for key in ("san-francisco", "san-jose"):
        assert f"/api/heatmap_data?city={key}" in paths
    assert sum("/api/safe_path" in p for p in paths) == 2


def test_signup_with_an_invalid_email_must_be_refused_by_the_email_check():
    probe = next(c for c in live_check.CHECKS if c.name == "signup with an email that cannot receive mail")
    assert probe.expect == (400,)
    assert "@" not in probe.body["email"]
    # Every other field is valid, so only the email check can refuse it.
    assert len(probe.body["password"]) >= 8 and probe.body["emergency_contact"]["email"].endswith(".invalid")
    good = Response(400, json.dumps({"error": "Enter a valid email address."}).encode())
    assert live_check.evaluate(probe, good) is None
    missing = Response(400, json.dumps({"error": "Email and password are required"}).encode())
    assert live_check.evaluate(probe, missing) == "reply does not say the email is invalid"
    # The old backend made the account, which must fail the check.
    assert "answered 200" in live_check.evaluate(probe, Response(200, b'{"token": "x"}'))
