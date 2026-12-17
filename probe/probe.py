"""Read what San Jose's open data catalog says about its police call files."""
import json
import urllib.request

UA = {"User-Agent": "SafeStride city data import (https://github.com/rohitDurbha/safe-stride)"}


def get(url, n=None):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return r.status, dict(r.headers), r.read(n) if n else r.read()


for name in ("police-calls-for-service", "c5929f1b-7dbe-445e-83ed-35cca0d3ca8b"):
    try:
        status, headers, body = get(f"https://data.sanjoseca.gov/api/3/action/package_show?id={name}")
        reply = json.loads(body)
        result = reply["result"]
        print(status, headers.get("Content-Type"), len(body), reply["success"], result["id"], result["name"], result["title"])
        for r in result["resources"]:
            print(json.dumps({k: r.get(k) for k in ("name", "format", "state", "position", "created", "last_modified", "datastore_active", "url")}))
    except Exception as exc:
        print(name, "failed", repr(exc), getattr(exc, "read", lambda: b"")()[:300])
