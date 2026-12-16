import json,collections,urllib.request,urllib.parse
UA={"User-Agent":"SafeStride city data import (https://github.com/rohitDurbha/safe-stride)"}
def get(u):
    with urllib.request.urlopen(urllib.request.Request(u,headers=UA),timeout=120) as r: return json.loads(r.read())
H="https://data.oaklandca.gov"
import datetime as dt
for i in ("ym6k-rx7a","ppgh-7dqv"):
    print("=====",i)
    try:
        m=get(f"{H}/api/views/{i}.json"); print(m["name"],"|",m.get("description"),"| license",m.get("licenseId"),m.get("license"),"| rows updated",dt.datetime.fromtimestamp(m["rowsUpdatedAt"])); print([(c["fieldName"],c["dataTypeName"]) for c in m["columns"]])
    except Exception as e: print("meta",repr(e))
    try:
        n=get(f"{H}/resource/{i}.json?"+urllib.parse.urlencode({"$select":"min(datetime),max(datetime),count(*)"})); print(n)
        rows=get(f"{H}/resource/{i}.json?"+urllib.parse.urlencode({"$limit":50000,"$order":"datetime DESC"})); print(len(rows)); print(json.dumps(rows[:3],indent=1)); print("last",rows[-1])
        print("per month",sorted(collections.Counter((r.get("datetime") or "")[:7] for r in rows).items())[-14:])
        print("per day",sorted(collections.Counter((r.get("datetime") or "")[:10] for r in rows).items())[-20:])
        keys=collections.Counter(k for r in rows for k in r); print("filled",keys)
        loc=next((k for k in rows[0] if "location" in k),None); print("with location",sum(bool(r.get(loc)) for r in rows))
        print("cases",len({r.get("casenumber") for r in rows}))
        print(collections.Counter(r.get("crimetype") for r in rows[:12000]).most_common(70))
        print(collections.Counter(r.get("city") for r in rows).most_common(5))
        if i=="ym6k-rx7a": print("no type",collections.Counter(r.get("description") for r in rows if not r.get("crimetype")).most_common(30))
    except Exception as e: print("rows",repr(e))
