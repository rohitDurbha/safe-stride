"""Download recent police data for every city.

    python city_crimes.py [oakland] [san-francisco] [san-jose]

Each city publishes different columns, so every record is turned into one
format (a crime type from Oakland's list, a local time and a point) and
everything after that, scoring, routing and the heatmap, is shared. All of
them cover the last 90 days.

Oakland publishes its crime reports with a position for the block. The same
case can have a row for each offence and counts once. Its HOMICIDE type is
mostly unexplained deaths, which are left out with other records that are not
a crime someone did to another person or their property there.

San Francisco publishes every incident report with a position moved to the
nearest corner. Follow-up reports and unfounded incidents are left out, and
an incident with several offences counts once, as the most serious one.

San Jose publishes calls for service instead of crime reports. Most calls are
traffic stops, alarms or calls where nothing was found, so only calls about a
crime that ended in a report, an arrest or a citation are kept.

The deploy runs this every day. When a portal is down, the file from the last
good run is kept.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta

from cities import OAKLAND, SAN_FRANCISCO, SAN_JOSE, city_named
from routing import SEVERITY, local_now, severity
from sj_addresses import AddressBook

DAYS = 90
# Far fewer than either city records in 90 days. Less than this means the
# portal changed or sent part of the data, and the last good file is better.
MIN_CRIMES = 1000
MIN_PLACED_SHARE = 0.85
ADDRESS_BOOK_DAYS = 30
USER_AGENT = "SafeStride city data import (https://github.com/rohitDurbha/safe-stride)"

OAKLAND_REPORTS = "https://data.oaklandca.gov/resource/ym6k-rx7a.json"
SF_REPORTS = "https://data.sf.gov/resource/wg3w-h783.json"
PAGE = 50_000
# One file per year. The catalog lists them all, so next year's is found without
# a code change. The links below are only for a day when the catalog is down.
SJ_FILES = "https://data.sanjoseca.gov/api/3/action/package_show?id=police-calls-for-service"
SJ_CALLS = {
    2025: "https://data.sanjoseca.gov/dataset/c5929f1b-7dbe-445e-83ed-35cca0d3ca8b/resource/0bc5ea69-fcc7-4998-ab6c-70c3a0df778b/download/policecalls2025.csv",
    2026: "https://data.sanjoseca.gov/dataset/c5929f1b-7dbe-445e-83ed-35cca0d3ca8b/resource/dc0ec99c-0c6b-45fb-b1ec-faf072fe4833/download/policecalls2026.csv",
}
SJ_LAYERS = "https://geo.sanjoseca.gov/server/rest/services/OPN/OPN_OpenDataService/MapServer"
SJ_RANGES_LAYER, SJ_CORNERS_LAYER = 69, 276

# Oakland types that are not a crime at that place, such as a car found again
# or a warrant served.
OAKLAND_LEFT_OUT = {
    "RECOVERED O/S STOLEN", "RECOVERED VEHICLE - OAKLAND STOLEN", "FELONY WARRANT", "MISDEMEANOR WARRANT",
    "MISCELLANEOUS TRAFFIC CRIME", "ENVIRONMENTAL CRIME",
}
OAKLAND_RENAMED = {"ATTEMPTED RAPE": "FORCIBLE RAPE", "DRUNKENNESS": "DISORDERLY CONDUCT"}
# Offences that never count, whatever type they are filed under.
OAKLAND_NOT_CRIMES = ("UNEXPLAINED DEATH", "FAIL UPD", "FAIL TO REG")
# The OTHER type is mostly paperwork. These words pick out the real crimes.
OAKLAND_OTHER = (
    ("KIDNAP", "KIDNAPPING"), ("FALSE IMPRISONMENT", "KIDNAPPING"), ("FIREARM", "WEAPONS"),
    ("BATTERY", "MISDEMEANOR ASSAULT"), ("STALKING", "THREATS"), ("THREAT", "THREATS"),
    ("DOMESTIC VIOLENCE", "DOMESTIC VIOLENCE"), ("PROTECTIVE ORDER", "DOMESTIC VIOLENCE"), ("THEFT", "PETTY THEFT"),
)

# San Francisco category and subcategory to Oakland's crime types. Anything
# not listed (lost property, warrants, missing people, collisions, permits)
# is not a crime someone walking by could run into, so it is left out.
SF_SUBCATEGORIES = {
    "Robbery - Other": "ROBBERY", "Robbery - Commercial": "ROBBERY", "Robbery - Street": "ROBBERY",
    "Robbery - Carjacking": "ROBBERY", "Robbery - Residential": "ROBBERY",
    "Larceny Theft - Purse Snatch": "ROBBERY",
    "Homicide": "HOMICIDE", "Manslaughter": "HOMICIDE",
    "Rape": "FORCIBLE RAPE", "Sex Offense": "OTHER SEX OFFENSES",
    "Human Trafficking, Commercial Sex Acts": "OTHER SEX OFFENSES",
    "Kidnapping": "KIDNAPPING", "Stalking": "THREATS", "Intimidation": "THREATS", "Extortion-Blackmail": "THREATS",
    "Aggravated Assault": "FELONY ASSAULT", "Simple Assault": "MISDEMEANOR ASSAULT",
    "Weapons Offense": "WEAPONS", "Arson": "ARSON",
    "Larceny - From Vehicle": "BURG - AUTO", "Theft From Vehicle": "BURG - AUTO", "Larceny - Auto Parts": "BURG - AUTO",
    "Larceny Theft - Other": "PETTY THEFT", "Larceny Theft - Shoplifting": "PETTY THEFT",
    "Larceny Theft - From Building": "PETTY THEFT", "Larceny Theft - Bicycle": "PETTY THEFT",
    "Larceny Theft - Pickpocket": "PETTY THEFT",
    "Motor Vehicle Theft": "STOLEN VEHICLE", "Motor Vehicle Theft (Attempted)": "STOLEN VEHICLE",
    "Burglary - Residential": "BURG - RESIDENTIAL", "Burglary - Hot Prowl": "BURG - RESIDENTIAL",
    "Burglary - Commercial": "BURG - COMMERCIAL", "Burglary - Other": "BURG - OTHER",
    "Vandalism": "VANDALISM", "Drug Violation": "NARCOTICS", "Prostitution": "PROSTITUTION",
    "Stolen Property": "POSSESSION - STOLEN PROPERTY", "Disorderly Conduct": "DISORDERLY CONDUCT",
    "Drunkenness": "DISORDERLY CONDUCT", "Loitering": "CURFEW & LOITERING",
    "Fraud": "FRAUD", "Forgery And Counterfeiting": "FORGERY & COUNTERFEITING",
    "Embezzlement": "EMBEZZLEMENT", "Gambling": "GAMBLING",
}
SF_FIRST_REPORTS = {"Initial", "Vehicle Initial", "Coplogic Initial"}

# San Jose call type codes to Oakland's crime types. Codes are California
# penal code sections or police radio codes. G marks gang related calls and
# EMS ones sent with an ambulance, which sj_type strips.
SJ_CALL_TYPES = {
    "187": "HOMICIDE", "1071": "FELONY ASSAULT", "1072": "FELONY ASSAULT",
    "211": "ROBBERY", "211A": "ROBBERY", "211SA": "ROBBERY", "211PS": "ROBBERY",
    "245": "FELONY ASSAULT", "243D": "FELONY ASSAULT", "246": "FELONY ASSAULT",
    "240": "MISDEMEANOR ASSAULT", "241": "MISDEMEANOR ASSAULT", "242": "MISDEMEANOR ASSAULT",
    "243": "MISDEMEANOR ASSAULT", "243.2": "MISDEMEANOR ASSAULT", "240/242": "MISDEMEANOR ASSAULT",
    "415A": "MISDEMEANOR ASSAULT", "368": "MISDEMEANOR ASSAULT",
    "207": "KIDNAPPING", "236": "KIDNAPPING", "261": "FORCIBLE RAPE",
    "314": "OTHER SEX OFFENSES", "647.6": "OTHER SEX OFFENSES", "647A": "OTHER SEX OFFENSES", "288": "OTHER SEX OFFENSES",
    "417": "BRANDISHING", "415W": "BRANDISHING", "1066W": "WEAPONS", "1057": "WEAPONS",
    "12020": "WEAPONS", "12025": "WEAPONS",
    "422": "THREATS", "422.6": "THREATS", "646.9": "THREATS", "518": "THREATS",
    "273.5": "DOMESTIC VIOLENCE", "415F": "DOMESTIC VIOLENCE", "DVRO": "DOMESTIC VIOLENCE",
    "273A": "CHILD ABUSE", "273D": "CHILD ABUSE",
    "451": "ARSON", "487": "GRAND THEFT", "484": "PETTY THEFT", "488": "PETTY THEFT", "666": "PETTY THEFT",
    "THEFT": "PETTY THEFT", "484R": "PETTY THEFT",
    "10851": "STOLEN VEHICLE", "459VEH": "BURG - AUTO", "10852": "BURG - AUTO",
    "459": "BURG - OTHER", "459R": "BURG - OTHER", "BURG": "BURG - OTHER",
    "594": "VANDALISM", "23110": "VANDALISM",
    "11300": "NARCOTICS", "11350": "NARCOTICS", "11357": "NARCOTICS", "11377": "NARCOTICS", "11550": "NARCOTICS",
    "415": "DISORDERLY CONDUCT", "415J": "DISORDERLY CONDUCT", "415UNK": "DISORDERLY CONDUCT",
    "647F": "DISORDERLY CONDUCT", "647": "DISORDERLY CONDUCT", "1070": "DISORDERLY CONDUCT",
    "647B": "PROSTITUTION", "23152": "DUI", "23153": "DUI", "496": "POSSESSION - STOLEN PROPERTY",
    "470": "FORGERY & COUNTERFEITING", "537": "FRAUD", "503": "EMBEZZLEMENT",
}
# Report taken, arrest, arrest by warrant and criminal citation.
SJ_CONFIRMED = {"R", "A", "B", "C"}


def fetch(url, timeout=120, waits=(5, 20, 60), sleep=time.sleep):
    """Download a page, trying again when the server is slow or failing."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for wait in (*waits, None):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:
                return reply.read()
        except OSError as exc:  # covers timeouts, refused connections and HTTP errors
            refused = isinstance(exc, urllib.error.HTTPError) and exc.code < 500 and exc.code != 429
            if wait is None or refused:
                raise
            print(f"{urllib.parse.urlsplit(url).hostname} failed ({exc}), trying again in {wait} s")
            sleep(wait)


def oakland_type(row):
    """The crime type to score one Oakland row as, or None to leave it out."""
    kind = (row.get("crimetype") or "").strip().upper()
    words = (row.get("description") or "").upper()
    if kind in OAKLAND_LEFT_OUT or any(w in words for w in OAKLAND_NOT_CRIMES):
        return None
    if kind == "OTHER":
        return next((real for word, real in OAKLAND_OTHER if word in words), None)
    kind = OAKLAND_RENAMED.get(kind, kind)
    return kind if kind in SEVERITY else None


def oakland_crimes(rows):
    """One crime per case, the most serious offence in it."""
    worst = {}
    for row in rows:
        kind = oakland_type(row)
        try:
            lon, lat = (float(n) for n in row["location_1"]["coordinates"])
            when = datetime.fromisoformat(row["datetime"]).replace(tzinfo=None)
        except (KeyError, TypeError, ValueError):
            continue
        if kind is None or not OAKLAND.contains(lat, lon):
            continue
        key = row.get("casenumber") or (kind, when, lon, lat)
        if key not in worst or severity(kind) > severity(worst[key]["CRIMETYPE"]):
            worst[key] = _crime(kind, when, lon, lat)
    return list(worst.values())


def sf_type(row):
    """Oakland's crime type for one San Francisco report row, or None."""
    category = row.get("incident_category") or ""
    words = (row.get("incident_description") or "").lower()
    kind = SF_SUBCATEGORIES.get(row.get("incident_subcategory") or "")
    # Their vandalism is split over two subcategories.
    if kind is None and category == "Malicious Mischief":
        kind = "VANDALISM"
    if kind is None:
        return None
    if "battery, sexual" in words or "indecent exposure" in words:
        return "OTHER SEX OFFENSES"
    if "spouse" in words or "domestic violence" in words:
        return "DOMESTIC VIOLENCE"
    if kind == "WEAPONS" and "exhibiting" in words:
        return "BRANDISHING"
    if kind == "PETTY THEFT" and ">$950" in words.replace(" ", ""):
        return "GRAND THEFT"
    return kind


def _point(lon, lat):
    return f"POINT ({lon:.6f} {lat:.6f})"


def _crime(kind, when, lon, lat):
    return {"CRIMETYPE": kind, "DATETIME": when.strftime("%m/%d/%Y %I:%M:%S %p"), "Location": _point(lon, lat)}


def sf_crimes(rows):
    """One crime per incident, the most serious offence in it."""
    worst = {}
    for row in rows:
        if row.get("report_type_description") not in SF_FIRST_REPORTS or row.get("resolution") == "Unfounded":
            continue
        kind = sf_type(row)
        try:
            lon, lat = float(row["longitude"]), float(row["latitude"])
            when = datetime.fromisoformat(row["incident_datetime"]).replace(tzinfo=None)
        except (KeyError, TypeError, ValueError):
            continue
        if kind is None or not SAN_FRANCISCO.contains(lat, lon):
            continue
        key = row.get("incident_id") or row.get("row_id")
        if key not in worst or severity(kind) > severity(worst[key]["CRIMETYPE"]):
            worst[key] = _crime(kind, when, lon, lat)
    return list(worst.values())


def sj_type(code):
    code = (code or "").strip().upper()
    if code.endswith("EMS"):
        code = code[:-3]
    return SJ_CALL_TYPES.get(code) or (SJ_CALL_TYPES.get(code[:-1]) if code.endswith("G") else None)


def sj_crimes(rows, book, since):
    """Confirmed crimes with a position, and how many addresses were not found."""
    crimes, lost, seen = [], Counter(), set()
    for row in rows:
        kind = sj_type(row.get("CALLTYPE_CODE"))
        if kind is None or (row.get("FINAL_DISPO_CODE") or "").strip() not in SJ_CONFIRMED:
            continue
        day, clock = (row.get("OFFENSE_DATE") or "").split(" ")[0], (row.get("OFFENSE_TIME") or "").strip()
        try:
            when = datetime.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if when < since or row.get("EID") in seen:
            continue
        seen.add(row.get("EID"))
        place = book.locate(row.get("ADDRESS"))
        if place is None or not SAN_JOSE.contains(place[1], place[0]):
            lost[(row.get("ADDRESS") or "").strip()] += 1
            continue
        crimes.append(_crime(kind, when, *place))
    return crimes, lost


def recent_rows(url, select, when, now, get):
    """Every row of a Socrata dataset from the last DAYS days, page by page."""
    since = (now - timedelta(days=DAYS)).strftime("%Y-%m-%dT00:00:00")
    rows = []
    while True:
        query = urllib.parse.urlencode({
            "$select": select, "$where": f"{when} >= '{since}'", "$order": ":id",
            "$limit": PAGE, "$offset": len(rows),
        })
        page = json.loads(get(f"{url}?{query}"))
        rows += page
        if len(page) < PAGE:
            return rows


def fetch_oakland(now, get=fetch):
    return oakland_crimes(recent_rows(
        OAKLAND_REPORTS, "crimetype,datetime,casenumber,description,location_1", "datetime", now, get))


def fetch_sf(now, get=fetch):
    return sf_crimes(recent_rows(
        SF_REPORTS, "row_id,incident_id,incident_datetime,report_type_description,incident_category,"
                    "incident_subcategory,incident_description,resolution,latitude,longitude",
        "incident_datetime", now, get))


def layer_rows(layer, fields, geometry, get=fetch):
    """Every feature of one of San Jose's map layers, page by page."""
    features = []
    while True:
        query = urllib.parse.urlencode({
            "where": "1=1", "outFields": fields, "returnGeometry": str(geometry).lower(), "outSR": 4326,
            "orderByFields": "OBJECTID", "resultOffset": len(features), "resultRecordCount": 2000, "f": "json",
        })
        page = json.loads(get(f"{SJ_LAYERS}/{layer}/query?{query}"))
        if "features" not in page:
            raise ValueError(f"San Jose layer {layer} answered {str(page)[:200]}")
        features += page["features"]
        if not page["features"] or not page.get("exceededTransferLimit"):
            return features


def load_address_book(get=fetch, path=None, today=None):
    """San Jose's streets and corners, downloaded once a month.

    They hardly change, and keeping them means the daily import does not
    depend on the city's map server being up.
    """
    path = path or SAN_JOSE.crimes_file.with_name("san_jose_addresses.json")
    today = today or local_now().date()
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = None
    if saved is None or (today - date.fromisoformat(saved["saved"])).days >= ADDRESS_BOOK_DAYS:
        try:
            segments, corners = fetch_addresses(get)
            saved = {"saved": today.isoformat(), "segments": segments, "corners": corners}
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(saved), encoding="utf-8")
        except (OSError, ValueError) as exc:
            if saved is None:
                raise
            print(f"::warning::Could not refresh San Jose's streets, keeping those from {saved['saved']}: {exc}")
    return AddressBook(saved["segments"], saved["corners"])


def fetch_addresses(get=fetch):
    segments = []
    for feature in layer_rows(SJ_RANGES_LAYER, "FULLNAME,FROMLEFT,TOLEFT,FROMRIGHT,TORIGHT,MUNILEFT,MUNIRIGHT", True, get):
        a = feature["attributes"]
        ranges = [(a[s], a[e]) for s, e in (("FROMLEFT", "TOLEFT"), ("FROMRIGHT", "TORIGHT")) if a[s] and a[e]]
        for path in (feature.get("geometry") or {}).get("paths", []):
            segments.append({"name": a["FULLNAME"], "ranges": ranges, "line": [tuple(p[:2]) for p in path],
                             "in_city": "SJ" in (a["MUNILEFT"], a["MUNIRIGHT"])})
    corners = [(f["attributes"]["INTNAME"], f["geometry"]["x"], f["geometry"]["y"])
               for f in layer_rows(SJ_CORNERS_LAYER, "INTNAME", True, get) if f.get("geometry")]
    return segments, corners


def sj_links(get=fetch):
    """The download link of each year's police calls, from the city's catalog."""
    reply = json.loads(get(SJ_FILES))
    try:
        files = [(f["name"], f["format"], f["url"]) for f in reply["result"]["resources"]]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"the catalog answered {str(reply)[:200]}") from exc
    host = urllib.parse.urlsplit(SJ_FILES).netloc
    links = {}
    for name, kind, url in files:
        year = re.fullmatch(r"Police Calls (20\d\d)", (name or "").strip(), re.IGNORECASE)
        parts = urllib.parse.urlsplit(url or "")
        if year and (kind or "").upper() == "CSV" and (parts.scheme, parts.netloc) == ("https", host):
            links[int(year[1])] = url
    if not links:
        raise ValueError("the catalog lists no police call files")
    return links


def fetch_sj(now, get=fetch):
    since = now - timedelta(days=DAYS)
    years = range(since.year, now.year + 1)
    try:
        links = sj_links(get)
    except (OSError, ValueError) as exc:
        links = SJ_CALLS
        unknown = [year for year in years if year not in links]
        if unknown:
            # Going on without this year would replace newer data with older.
            raise ValueError(f"no link for San Jose's {unknown[0]} police calls, because {exc}") from exc
        print(f"::warning::Could not read San Jose's list of files, using the known links: {exc}")
    rows = []
    for year in years:
        if year not in links:
            # Normal for the first days of January. If it lasts, the live
            # check fails once the newest crime is two weeks old.
            print(f"::warning::San Jose has not published its {year} police calls yet")
            continue
        text = get(links[year]).decode("utf-8-sig", "replace")
        rows += csv.DictReader(io.StringIO(text))
    crimes, lost = sj_crimes(rows, load_address_book(get), since)
    missing = sum(lost.values())
    share = len(crimes) / max(len(crimes) + missing, 1)
    print(f"Placed {share:.1%} of San Jose's crimes, {missing} addresses not found, such as "
          + "; ".join(a for a, _ in lost.most_common(12)))
    if share < MIN_PLACED_SHARE:
        raise ValueError(f"Only {share:.0%} of San Jose's addresses could be placed")
    return crimes


FETCHERS = {OAKLAND.key: fetch_oakland, SAN_FRANCISCO.key: fetch_sf, SAN_JOSE.key: fetch_sj}


def save_crimes(crimes, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, ["CRIMETYPE", "DATETIME", "Location"])
        writer.writeheader()
        writer.writerows(crimes)
    os.replace(tmp, path)


def update(city, now=None, fetchers=FETCHERS, path=None):
    """Refresh one city's file. Returns False when the last good one was kept."""
    path = path or city.crimes_file
    try:
        crimes = fetchers[city.key](now or local_now())
        if len(crimes) < MIN_CRIMES:
            raise ValueError(f"only {len(crimes)} crimes came back")
    except Exception as exc:
        if not path.is_file():
            raise
        print(f"::warning::Could not refresh {city.name}, keeping the last file: {exc}")
        return False
    save_crimes(crimes, path)
    print(f"{city.name}: {len(crimes)} crimes in the last {DAYS} days")
    for kind, number in Counter(c["CRIMETYPE"] for c in crimes).most_common():
        print(f"  {number:6d}  {kind}")
    return True


def main(argv=None):
    keys = (sys.argv[1:] if argv is None else argv) or list(FETCHERS)
    for key in keys:
        if key not in FETCHERS:
            raise SystemExit(f"No police data import for {key}, choose from {', '.join(FETCHERS)}")
        update(city_named(key))


if __name__ == "__main__":
    main()
