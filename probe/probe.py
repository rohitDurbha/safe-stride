"""Compare San Jose's old download links with the ones its catalog lists now."""
import csv
import hashlib
import io
import json
import urllib.request

UA = {"User-Agent": "SafeStride city data import (https://github.com/rohitDurbha/safe-stride)"}
BASE = "https://data.sanjoseca.gov/dataset/c5929f1b-7dbe-445e-83ed-35cca0d3ca8b/resource/"
OLD = {
    2025: BASE + "0bc5ea69-fcc7-4998-ab6c-70c3a0df778b/download/policecalls2025.csv",
    2026: BASE + "dc0ec99c-0c6b-45fb-b1ec-faf072fe4833/download/policecalls2026.csv",
}


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=180) as r:
        return r.status, r.url, dict(r.headers), r.read()


catalog = json.loads(get("https://data.sanjoseca.gov/api/3/action/package_show?id=police-calls-for-service")[3])
links = {r["name"]: r["url"] for r in catalog["result"]["resources"]}
for year, old in OLD.items():
    for label, url in (("old", old), ("new", links[f"Police Calls {year}"])):
        try:
            status, final, headers, body = get(url)
            rows = list(csv.DictReader(io.StringIO(body.decode("utf-8-sig", "replace"))))
            days = sorted(r["OFFENSE_DATE"] for r in rows if r.get("OFFENSE_DATE"))
            print(year, label, status, final[:160], headers.get("Content-Type"), headers.get("Last-Modified"),
                  len(body), hashlib.sha256(body).hexdigest()[:12], len(rows), days[:1], days[-1:])
            print("  columns", list(rows[0]))
            print("  first", json.dumps(rows[0]))
            print("  last", json.dumps(rows[-1]))
        except Exception as exc:
            print(year, label, "failed", repr(exc))
