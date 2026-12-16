import csv, io, json, collections, urllib.request, urllib.parse, datetime as dt
UA={"User-Agent":"SafeStride city data import (github.com/rohitDurbha/safe-stride)"}
def get(u,t=180):
    with urllib.request.urlopen(urllib.request.Request(u,headers=UA),timeout=t) as r: return r.read()
def top(n,c,k=60): print(f"\n## {n} ({len(c)} distinct)"); [print(f"{v:7d} {x}") for x,v in c.most_common(k)]
since=(dt.date.today()-dt.timedelta(days=90)).isoformat()
for host in ("data.sf.gov","data.sfgov.org"):
    try:
        q=urllib.parse.urlencode({"$where":f"incident_datetime >= '{since}T00:00:00'","$limit":"60000","$order":"row_id"})
        rows=json.loads(get(f"https://{host}/resource/wg3w-h783.json?{q}")); print(host,len(rows)); break
    except Exception as e: print(host,repr(e))
print(json.dumps(rows[0],indent=1))
print("span",min(r["incident_datetime"] for r in rows),max(r["incident_datetime"] for r in rows),"no lat",sum("latitude" not in r for r in rows),"incidents",len({r["incident_id"] for r in rows}))
top("report type",collections.Counter(r.get("report_type_description") for r in rows))
top("cat/sub",collections.Counter((r.get("incident_category"),r.get("incident_subcategory")) for r in rows),110)
top("res",collections.Counter(r.get("resolution") for r in rows))
top("assault desc",collections.Counter(r.get("incident_description") for r in rows if r.get("incident_category") in("Assault","Weapons Offense","Weapons Carrying Etc","Sex Offense","Other Offenses","Offences Against The Family And Children")),70)
b=get("https://data.sanjoseca.gov/dataset/c5929f1b-7dbe-445e-83ed-35cca0d3ca8b/resource/dc0ec99c-0c6b-45fb-b1ec-faf072fe4833/download/policecalls2026.csv",400)
sj=list(csv.DictReader(io.StringIO(b.decode("utf-8-sig","replace")))); print("\nSJ",len(b),len(sj)); [print(x) for x in sj[:2]+sj[-3:]]
def d(r):
    for f in("%m/%d/%Y %I:%M:%S %p","%m/%d/%Y","%Y-%m-%d"):
        try:return dt.datetime.strptime(r["OFFENSE_DATE"].strip().split(" ")[0],f).date().isoformat()
        except ValueError:pass
    return ""
print("dates",min(filter(None,map(d,sj))),max(map(d,sj)))
sj=[r for r in sj if d(r)>=since]; print("recent",len(sj), "unique EID",len({r['EID'] for r in sj}),"unique CALL",len({r['CALL_NUMBER'] for r in sj}))
top("calltype",collections.Counter((r["CALLTYPE_CODE"],r["CALL_TYPE"]) for r in sj),220)
top("dispo",collections.Counter((r["FINAL_DISPO_CODE"],r["FINAL_DISPO"]) for r in sj))
top("city",collections.Counter(r["CITY"] for r in sj),5)
import random; random.seed(3); print([r["ADDRESS"] for r in random.sample(sj,60)])
def layer(n,fields,geo):
    q=urllib.parse.urlencode({"where":"1=1","outFields":fields,"returnGeometry":geo,"outSR":4326,"f":"json","resultRecordCount":2000})
    return json.loads(get(f"https://geo.sanjoseca.gov/server/rest/services/OPN/OPN_OpenDataService/MapServer/{n}/query?{q}"))
a=layer(69,"FULLNAME,FROMLEFT,TOLEFT,FROMRIGHT,TORIGHT,MUNILEFT,MUNIRIGHT","true"); print(a.get("error"),len(a["features"]),a.get("exceededTransferLimit")); print(json.dumps(a["features"][:4])); print([f["attributes"]["FULLNAME"] for f in a["features"][::40]])
i=layer(276,"INTNAME,ASTREETNAME,BSTREETNAME,LONGITUDE,LATITUDE","true"); print(len(i["features"]),json.dumps(i["features"][:5])); print([f["attributes"]["INTNAME"] for f in i["features"][::60]])
