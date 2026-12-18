"""Probe the live SafeStride site and report every endpoint that misbehaves.

Run it with the site address, for example

    python .github/scripts/live_check.py https://safe-stride-seven.vercel.app

Every request is read only or is rejected before it can write anything, so
the check is safe to run against the production database at any time. The
script prints one line per check and exits with status 1 when any fails.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import date
from dataclasses import dataclass, field
from typing import Callable

ROUTE_QUERY = "start_lat=37.8044&start_lon=-122.2712&end_lat=37.8100&end_lon=-122.2620&period=day"
# From Sacramento to downtown Oakland. No covered city holds the start, so the
# backend must refuse this instead of drawing a route from the nearest street.
OUTSIDE_ROUTE_QUERY = "start_lat=38.5816&start_lon=-121.4944&end_lat=37.8100&end_lon=-122.2620&period=day"


# Every city publishes within a few days. Two weeks means something broke.
MAX_DATA_AGE_DAYS = 14


@dataclass
class Response:
    status: int
    body: bytes
    seconds: float = 0.0

    def json(self):
        try:
            return json.loads(self.body or b"null")
        except ValueError:
            return None


@dataclass
class Check:
    name: str
    method: str
    path: str
    expect: tuple[int, ...]
    body: object = None
    headers: dict = field(default_factory=dict)
    content: Callable[[Response], str | None] | None = None
    timeout: float = 30
    # Extra lines printed under a passing check, such as startup timings.
    # Called with the reply and the replies to the checks before it, by name.
    details: Callable[[Response, dict[str, Response]], list[str]] | None = None


def refuses_outside_start(resp: Response) -> str | None:
    data = resp.json()
    if not isinstance(data, dict) or data.get("outside_area") != "start":
        return "reply does not name the start as outside the covered cities"
    if "Oakland" not in str(data.get("error", "")):
        return "reply has no message for the map"
    return None


def refuses_invalid_email(resp: Response) -> str | None:
    data = resp.json()
    if not isinstance(data, dict) or data.get("error") != "Enter a valid email address.":
        return "reply does not say the email is invalid"
    return None


def has_app_shell(resp: Response) -> str | None:
    return None if b'<div id="root">' in resp.body else "page has no app root"


def has_route(resp: Response) -> str | None:
    data = resp.json() or {}
    points = data.get("route") if isinstance(data, dict) else None
    return None if points and len(points) >= 2 else "no route points in the reply"


def is_list(resp: Response) -> str | None:
    return None if isinstance(resp.json(), list) else "reply is not a JSON list"


def has_hotspots(resp: Response) -> str | None:
    """The heatmap must send crime hotspots counted over the whole dataset."""
    points = resp.json()
    if not isinstance(points, list):
        return "reply is not a JSON list"
    counts = [p.get("properties", {}).get("count") for p in points if isinstance(p, dict)]
    counts = [c for c in counts if isinstance(c, int)]
    if len(counts) < 50:
        return f"only {len(counts)} crime hotspots in the reply"
    if max(counts) < 10:
        return "no hotspot holds more than a handful of crimes"
    return None


def has_startup_timings(resp: Response) -> str | None:
    data = resp.json()
    if not isinstance(data, dict) or data.get("status") != "ok":
        return "reply has no ok status"
    phases = data.get("startup_seconds")
    if not isinstance(phases, dict) or not phases:
        return "reply has no startup timings"
    # The route before this one reads the reports, so by now they must be in.
    if (data.get("reports") or {}).get("loaded") is not True:
        return "the backend could not read saved reports, so routes ignore them"
    return None


def has_alert_setting(resp: Response) -> str | None:
    data = resp.json()
    if not isinstance(data, dict) or not isinstance(data.get("email"), bool):
        return "reply does not say whether email alerts are on"
    return None


def alert_lines(resp: Response, earlier: dict[str, Response] | None = None) -> list[str]:
    if (resp.json() or {}).get("email"):
        return ["email alerts are on, so reports email the reporter's emergency contact"]
    return ["email alerts are OFF, so reports cannot reach emergency contacts "
            "(set the SMTP_USER and SMTP_PASSWORD secrets)"]


def startup_lines(resp: Response, earlier: dict[str, Response] | None = None) -> list[str]:
    """Show where this function instance spent its startup, slowest first.

    When the route just before was the instance's first request, also split
    the whole wait for that route into the app's own startup, the time the
    process ran before app.py, any machine boot after the request was sent,
    and the rest, which is the platform assigning an instance and the network.
    """
    data = resp.json() or {}
    phases = data.get("startup_seconds") or {}
    ranked = sorted(phases.items(), key=lambda item: item[1], reverse=True)
    lines = [f"startup {data.get('startup_total_seconds')}s, up {data.get('uptime_seconds')}s"]
    lines += [f"{seconds:6.2f}s  {name}" for name, seconds in ranked]
    lines.append(f"routes count {(data.get('reports') or {}).get('counted')} saved reports")
    boot = data.get("boot_seconds") or {}
    if boot:
        lines.append(f"when app.py started the machine was up {boot.get('machine up')}s "
                     f"and the process {boot.get('process up')}s")
    route = (earlier or {}).get("route")
    split = cold_start_split(data, route.seconds) if route else None
    if split:
        lines.append(f"first route waited {route.seconds:.1f}s")
        lines += [f"{seconds:6.2f}s  {name}" for name, seconds in split]
    return lines


def cold_start_split(health: dict, route_seconds: float) -> list[tuple[str, float]] | None:
    """Split a cold route's wait, or None when the route hit a warm instance."""
    boot = health.get("boot_seconds") or {}
    startup = health.get("startup_total_seconds")
    uptime = health.get("uptime_seconds")
    machine, process = boot.get("machine up"), boot.get("process up")
    numbers = (startup, uptime, machine, process)
    if not all(isinstance(n, (int, float)) for n in numbers):
        return None
    # An instance that was already up before the route started was warm.
    if uptime > route_seconds:
        return None
    # Only what happened after the request was sent belongs in the wait.
    # Vercel often hands a request to a machine it booted well before, so a
    # machine that was already up longer than the gap before app.py adds
    # nothing, and the process is capped by that gap the same way.
    before_app = max(route_seconds - startup, 0.0)
    process_part = min(max(process, 0.0), before_app)
    machine_part = max(machine - process, 0.0) if machine <= before_app else 0.0
    return [
        ("app startup in app.py", startup),
        ("process before app.py", process_part),
        ("machine boot before the process", machine_part),
        ("instance assignment and the network", before_app - process_part - machine_part),
    ]


CHECKS = [
    Check("home page", "GET", "/", (200,), content=has_app_shell),
    Check("login page", "GET", "/login", (200,), content=has_app_shell),
    Check("route", "GET", f"/api/safe_path?{ROUTE_QUERY}", (200,), content=has_route, timeout=300),
    # Right after the first route, so it reports the cold start that route paid for.
    Check("backend startup timings", "GET", "/api/health", (200,), content=has_startup_timings,
          details=startup_lines),
    Check("heatmap", "GET", "/api/heatmap_data", (200,), content=has_hotspots, timeout=120),
    Check("route that starts outside every city", "GET", f"/api/safe_path?{OUTSIDE_ROUTE_QUERY}", (422,),
          content=refuses_outside_start),
    Check("emergency contact alerts", "GET", "/api/alerts", (200,), content=has_alert_setting,
          details=alert_lines),
    # A new address each run, because failed logins lock an address for a
    # while and a fixed one could be locked by anyone to break this check.
    Check("login with an unknown email", "POST", "/api/login", (401,),
          body={"email": f"nobody-live-check-{uuid.uuid4().hex[:12]}@example.invalid", "password": "wrong"}),
    Check("login with an empty body", "POST", "/api/login", (400, 401), body={}),
    Check("signup with no fields", "POST", "/api/signup", (400,), body={}),
    # Refused before anything is saved or counted, so this never makes an account.
    Check("signup with an email that cannot receive mail", "POST", "/api/signup", (400,),
          body={"email": "live-check-not-an-email", "password": "live check password",
                "emergency_contact": {"name": "Nobody", "email": "nobody@example.invalid"}},
          content=refuses_invalid_email),
    Check("profile without a token", "GET", "/api/me", (401,)),
    Check("profile with a malformed token", "GET", "/api/me", (401,),
          headers={"Authorization": "Bearer not-a-real-token"}),
    Check("profile update without a token", "PUT", "/api/update_profile", (401,), body={}),
    Check("incident report without a token", "POST", "/api/report_audio", (401,), body={}),
    Check("account deletion without a token", "POST", "/api/delete_account", (401,), body={}),
    Check("unauthenticated add_user route is gone", "POST", "/api/add_user", (404, 405), body={}),
    Check("full crimes dump is gone", "GET", "/api/crimes", (404,)),
]

# San Francisco City Hall to the Ferry Building, and San Jose's Diridon
# Station to City Hall. Kept apart because the end to end tests, which run the
# checks above, only have a small Oakland street map.
CITY_ROUTES = {
    "san-francisco": ("San Francisco", "start_lat=37.7793&start_lon=-122.4193&end_lat=37.7955&end_lon=-122.3937"),
    "san-jose": ("San Jose", "start_lat=37.3297&start_lon=-121.9020&end_lat=37.3377&end_lon=-121.8863"),
}


def fresh_data(resp: Response) -> str | None:
    """Every daily feed must be there and still be moving."""
    data = resp.json()
    cities = {c.get("key"): c for c in data} if isinstance(data, list) else {}
    for key, name in {"oakland": "Oakland", **{k: n for k, (n, _) in CITY_ROUTES.items()}}.items():
        last = cities.get(key, {}).get("last_day")
        if not last:
            return f"{name} has no crime data"
        age = (date.today() - date.fromisoformat(last)).days
        if age > MAX_DATA_AGE_DAYS:
            return f"{name}'s newest crime is {age} days old, so its daily import is stuck"
    return None


def city_lines(resp: Response, earlier=None) -> list[str]:
    return [f"{c.get('name')}: {c.get('crimes')} crimes, {c.get('first_day')} to {c.get('last_day')}"
            for c in resp.json() or []]


CITY_CHECKS = [
    Check("cities and their data", "GET", "/api/cities", (200,), content=fresh_data, details=city_lines),
    *(Check(f"{what} in {name}", "GET", path, (200,), content=content, timeout=120)
      for key, (name, query) in CITY_ROUTES.items()
      for what, path, content in (("route", f"/api/safe_path?{query}&period=day", has_route),
                                  ("heatmap", f"/api/heatmap_data?city={key}", has_hotspots))),
]


def fetch(base: str, check: Check) -> Response:
    data = None
    headers = dict(check.headers)
    if check.body is not None:
        data = json.dumps(check.body).encode()
        headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(base.rstrip("/") + check.path, data=data,
                                 method=check.method, headers=headers)
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=check.timeout) as res:
            return Response(res.status, res.read(), time.monotonic() - start)
    except urllib.error.HTTPError as err:
        return Response(err.code, err.read(), time.monotonic() - start)
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        return Response(0, str(err).encode(), time.monotonic() - start)


def evaluate(check: Check, resp: Response) -> str | None:
    """Return why the check failed, or None when it passed."""
    if resp.status not in check.expect:
        wanted = " or ".join(str(s) for s in check.expect)
        snippet = resp.body[:200].decode("utf-8", "replace").strip()
        return f"answered {resp.status}, expected {wanted}: {snippet}"
    if check.content:
        return check.content(resp)
    return None


def run(base: str, checks=CHECKS, fetcher=fetch) -> list[tuple[Check, str | None]]:
    results = []
    seen: dict[str, Response] = {}
    for check in checks:
        resp = fetcher(base, check)
        problem = evaluate(check, resp)
        mark = "ok  " if problem is None else "FAIL"
        print(f"{mark} {check.method:<4} {check.path.split('?')[0]:<22} {resp.status} "
              f"{resp.seconds:5.1f}s  {check.name}" + (f"  ({problem})" if problem else ""))
        if problem is None and check.details:
            for line in check.details(resp, seen):
                print(f"       {line}")
        seen[check.name] = resp
        results.append((check, problem))
    return results


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: live_check.py SITE_URL", file=sys.stderr)
        return 2
    results = run(argv[1], CHECKS + CITY_CHECKS)
    failed = [c.name for c, problem in results if problem]
    print(f"{len(results) - len(failed)} of {len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
