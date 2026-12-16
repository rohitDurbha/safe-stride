import sys,time,os,collections; sys.path.insert(0,'backend')
import city_crimes, street_graph, crime_index, cities
for c in (cities.SAN_FRANCISCO, cities.SAN_JOSE):
    t=time.time(); city_crimes.main([c.key]); print(c.key,"crimes",round(time.time()-t))
    t=time.time(); street_graph.main([c.key]); print("graph",round(time.time()-t)); crime_index.main([c.key])
    import numpy as np
    with np.load(c.graph_file) as d: [print("  ",n,d[n].dtype,d[n].shape,round(d[n].nbytes/1e6,1)) for n in d.files]
    for f in os.listdir(cities.CACHE): print(f, round(os.path.getsize(cities.CACHE/f)/1e6,1))
    os.system(f"cd backend && python startup_profile.py cache/{c.graph_file.name} | tail -30")
    import json; h=json.load(open(c.heatmap_file)); print(h["crimes"],h["first_day"],h["last_day"],len(h["cells"])); [print(x["geometry"]["coordinates"],x["properties"]) for x in h["cells"][:8]]
import urllib.request,json
for u in ("https://data.oaklandca.gov/resource/ym6k-rx7a.json?$select=min(datetime),max(datetime),count(*)","https://data.oaklandca.gov/resource/ym6k-rx7a.json?$limit=1&$order=datetime%20DESC"):
    try: print(urllib.request.urlopen(urllib.request.Request(u,headers={"User-Agent":city_crimes.USER_AGENT}),timeout=60).read()[:900])
    except Exception as e: print(repr(e))
