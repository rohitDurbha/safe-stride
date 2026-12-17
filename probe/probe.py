"""List the confirmed San Jose calls from the last 90 days that the import leaves out."""
import csv
import io
import sys
from collections import Counter
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import city_crimes as CC  # noqa: E402
from routing import local_now  # noqa: E402

since = (local_now() - timedelta(days=90)).strftime("%Y-%m-%d")
rows = list(csv.DictReader(io.StringIO(CC.fetch(CC.SJ_CALLS[2026]).decode("utf-8-sig", "replace"))))
rows = [r for r in rows if r["OFFENSE_DATE"] >= since]
left, kept, words = Counter(), Counter(), {}
for r in rows:
    if r["FINAL_DISPO_CODE"].strip() in CC.SJ_CONFIRMED:
        code = r["CALLTYPE_CODE"].strip()
        words[code] = r["CALL_TYPE"]
        (kept if CC.sj_type(code) else left)[code] += 1
print(len(rows), "calls", sum(kept.values()), "kept", sum(left.values()), "left out")
for label, counts in (("LEFT", left), ("KEPT", kept)):
    for code, n in counts.most_common():
        print(label, n, code, "|", words[code], "|", CC.sj_type(code))
