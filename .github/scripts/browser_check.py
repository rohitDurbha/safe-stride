"""Open the live SafeStride site in a real browser and walk through it.

The HTTP probe in live_check.py only sees the HTML shell, so a broken bundle,
a crash while rendering or a map that never draws would still pass it. This
check loads the built app in headless Chromium and does what a visitor does.

    python .github/scripts/browser_check.py https://safe-stride-seven.vercel.app

On a phone sized screen it waits for the map and its tiles, picks a start and
a destination in the directions card, asks the real backend for a route and
waits for the route card and the drawn line, then turns on the heatmap. On a
desktop sized screen it opens the sign in page, the profile page without an
account and an unknown path. Any uncaught error, console error, failed
request to the site or broken map tile counts as a failure.

Address suggestions are answered by the check itself with two fixed Oakland
places, so the run never sends searches to the public Nominatim server. Every
other request goes to the live site, and nothing is written to the database.
"""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

# Fixed answers for the address search, close to the probe route in
# live_check.py so the backend has a downtown route to find.
PLACES = {
    "oakland city hall": {
        "display_name": "Oakland City Hall, 1 Frank H. Ogawa Plaza, Downtown Oakland, Oakland, California",
        "lat": "37.8044",
        "lon": "-122.2712",
    },
    "lake merritt": {
        "display_name": "Lake Merritt, Grand Avenue, Adams Point, Oakland, California",
        "lat": "37.8100",
        "lon": "-122.2620",
    },
}

NOMINATIM_PATTERN = re.compile(r"^https://nominatim\.openstreetmap\.org/")
TILE_PATTERN = re.compile(r"tile\.openstreetmap\.org|basemaps\.cartocdn\.com|cartocdn\.com/")
ROUTE_TEXT = re.compile(r"less reported crime|Already the safest way")
# Chromium logs every failed load as a console error without the address.
# Those loads are already judged by address in response() and request_failed().
RESOURCE_ERROR = re.compile(r"^Failed to load resource")

PHONE = {
    "viewport": {"width": 412, "height": 915},
    "device_scale_factor": 2.625,
    "is_mobile": True,
    "has_touch": True,
}
DESKTOP = {"viewport": {"width": 1440, "height": 900}}


def places_reply(url: str) -> list[dict]:
    """Answer a Nominatim search with the fixed places whose name matches."""
    query = parse_qs(urlparse(url).query).get("q", [""])[0].strip().lower()
    if len(query) < 3:
        return []
    return [place for key, place in PLACES.items() if query in key or key in query]


@dataclass
class Collector:
    """Everything the browser reported that points at a broken page."""

    site_host: str
    problems: list[str] = field(default_factory=list)
    # Console errors a step expects, such as the not found page logging the path.
    allowed_console: list[re.Pattern] = field(default_factory=list)
    tiles_loaded: int = 0
    tiles_failed: int = 0

    def is_site(self, url: str) -> bool:
        return urlparse(url).hostname == self.site_host

    def add(self, problem: str) -> None:
        if problem not in self.problems:
            self.problems.append(problem)

    def page_error(self, message: str) -> None:
        self.add(f"uncaught error: {message}")

    def console(self, kind: str, text: str) -> None:
        if kind != "error":
            return
        if RESOURCE_ERROR.search(text) or any(p.search(text) for p in self.allowed_console):
            return
        self.add(f"console error: {text[:300]}")

    def response(self, url: str, status: int) -> None:
        if TILE_PATTERN.search(url):
            if status >= 400:
                self.tiles_failed += 1
            else:
                self.tiles_loaded += 1
            return
        if self.is_site(url) and status >= 400:
            self.add(f"{urlparse(url).path} answered {status}")

    def request_failed(self, url: str, reason: str) -> None:
        if TILE_PATTERN.search(url):
            self.tiles_failed += 1
            return
        # A request the app cancels on purpose, such as the heatmap fetch on
        # unmount, is not a failure.
        if self.is_site(url) and "ERR_ABORTED" not in (reason or ""):
            self.add(f"{urlparse(url).path} failed: {reason}")

    def tile_problem(self) -> str | None:
        if self.tiles_loaded == 0:
            return "no map tile loaded"
        if self.tiles_failed > self.tiles_loaded:
            return f"{self.tiles_failed} map tiles failed and only {self.tiles_loaded} loaded"
        return None

    def take(self) -> list[str]:
        found, self.problems = self.problems, []
        return found


@dataclass
class Step:
    name: str
    problem: str | None
    seconds: float


def merge(problem: str | None, reported: list[str]) -> str | None:
    """Join a step's own problem with what the browser reported, once each."""
    parts = [problem] if problem else []
    parts += [r for r in reported if r not in parts]
    return "; ".join(parts) or None


def summarize(steps: list[Step]) -> tuple[list[str], int]:
    """Lines to print for each step and the exit status."""
    lines = []
    for step in steps:
        mark = "ok  " if step.problem is None else "FAIL"
        line = f"{mark} {step.seconds:5.1f}s  {step.name}"
        if step.problem:
            line += f"  ({step.problem})"
        lines.append(line)
    failed = sum(1 for s in steps if s.problem)
    lines.append(f"{len(steps) - failed} of {len(steps)} browser steps passed")
    return lines, 1 if failed else 0


def run(base: str) -> list[Step]:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    base = base.rstrip("/")
    collector = Collector(site_host=urlparse(base).hostname or "")
    steps: list[Step] = []

    def step(name, action, allow_console=()):
        collector.allowed_console = [re.compile(p) for p in allow_console]
        start = time.monotonic()
        problem = None
        try:
            problem = action()
        except (PlaywrightError, AssertionError) as err:
            problem = str(err).splitlines()[0][:300]
        # Let late errors from this step land before reading them.
        time.sleep(0.5)
        problem = merge(problem, collector.take())
        steps.append(Step(name, problem, time.monotonic() - start))

    def watch(page):
        page.on("pageerror", lambda err: collector.page_error(str(err)))
        page.on("console", lambda msg: collector.console(msg.type, msg.text))
        page.on("response", lambda res: collector.response(res.url, res.status))
        page.on("requestfailed", lambda req: collector.request_failed(req.url, req.failure))
        page.route(NOMINATIM_PATTERN, lambda route: route.fulfill(
            status=200, content_type="application/json",
            headers={"Access-Control-Allow-Origin": "*"},
            body=json.dumps(places_reply(route.request.url))))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()

        phone = browser.new_context(**PHONE)
        page = phone.new_page()
        watch(page)

        def open_map():
            page.goto(base + "/", wait_until="domcontentloaded", timeout=60_000)
            page.locator("#map-container.leaflet-container").wait_for(timeout=30_000)
            page.locator("img.leaflet-tile-loaded").first.wait_for(timeout=30_000)
            return collector.tile_problem()

        def fits_phone():
            overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            return f"page is {overflow}px wider than the screen" if overflow > 0 else None

        def pick(field_label, text):
            page.get_by_label(field_label, exact=True).fill(text)
            places = page.get_by_role("list", name="Suggested places")
            places.get_by_role("button").first.click(timeout=15_000)

        def find_route():
            page.get_by_text("Where are you walking to?").click()
            pick("Starting point", "Oakland City Hall")
            pick("Destination", "Lake Merritt")
            page.get_by_role("radio", name="Daytime").click()
            with page.expect_response(lambda r: "/api/safe_path" in r.url, timeout=300_000) as info:
                page.get_by_role("button", name="Find safer route").click()
            reply = info.value
            if reply.status != 200:
                return f"/api/safe_path answered {reply.status}"
            page.get_by_text(ROUTE_TEXT).first.wait_for(timeout=15_000)
            if page.locator(".leaflet-overlay-pane path").count() == 0:
                return "the route card showed but no line was drawn"
            return None

        def show_heatmap():
            page.get_by_role("button", name="Clear route").click()
            before = page.locator(".leaflet-overlay-pane path").count()
            with page.expect_response(lambda r: "/api/heatmap_data" in r.url, timeout=120_000) as info:
                page.get_by_role("button", name="Show heatmap").click()
            if info.value.status != 200:
                return f"/api/heatmap_data answered {info.value.status}"
            points = info.value.json()
            if not points:
                return "the heatmap reply was empty"
            page.wait_for_function(
                f"document.querySelectorAll('.leaflet-overlay-pane path').length > {before}",
                timeout=15_000)
            return None

        def switch_city(name, key):
            def action():
                with page.expect_response(lambda r: f"/api/heatmap_data?city={key}" in r.url, timeout=120_000) as info:
                    page.get_by_role("radio", name=name, exact=True).click()
                if info.value.status != 200:
                    return f"the {name} heatmap answered {info.value.status}"
                page.wait_for_function(
                    "document.querySelectorAll('.leaflet-overlay-pane path').length > 50", timeout=15_000)
                page.get_by_text(f"{name} Police Department").first.wait_for(timeout=15_000)
                return None
            return action

        step("phone: map and tiles load on /", open_map)
        step("phone: nothing wider than the screen", fits_phone)
        step("phone: directions card finds a route", find_route)
        step("phone: heatmap draws its hotspots", show_heatmap)
        step("phone: San Francisco shows its hotspots", switch_city("San Francisco", "san-francisco"))
        step("phone: San Jose shows its hotspots", switch_city("San Jose", "san-jose"))
        phone.close()

        desktop = browser.new_context(**DESKTOP)
        page = desktop.new_page()
        watch(page)

        def sign_in_page():
            page.goto(base + "/login", wait_until="domcontentloaded", timeout=60_000)
            page.locator("input[type=email]").first.wait_for(timeout=20_000)
            page.locator("input[type=password]").first.wait_for(timeout=5_000)
            return None

        def profile_needs_account():
            page.goto(base + "/profile", wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_url(re.compile(r"/login$"), timeout=20_000)
            return None

        def unknown_path():
            page.goto(base + "/no-such-page", wait_until="domcontentloaded", timeout=60_000)
            page.get_by_text("Page not found").wait_for(timeout=20_000)
            return None

        step("desktop: sign in page renders", sign_in_page)
        step("desktop: profile sends a visitor to sign in", profile_needs_account)
        step("desktop: unknown path shows the not found page", unknown_path,
             allow_console=[r"404 Error: User attempted to access non-existent route"])
        desktop.close()
        browser.close()

    return steps


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: browser_check.py SITE_URL", file=sys.stderr)
        return 2
    lines, status = summarize(run(argv[1]))
    print("\n".join(lines))
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv))
