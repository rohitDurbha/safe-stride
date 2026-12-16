import json,collections,urllib.request,urllib.parse
rows=json.loads(urllib.request.urlopen(urllib.request.Request("https://data.oaklandca.gov/resource/ym6k-rx7a.json?$limit=50000",headers={"User-Agent":"SafeStride"}),timeout=120).read())
for t in sorted({r["crimetype"] for r in rows}): print("\n##",t,collections.Counter(r.get("description") for r in rows if r["crimetype"]==t).most_common(14))
