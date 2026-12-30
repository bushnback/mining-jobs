"""Run every card of every public dashboard as a visitor would, plain and with each filter set. Exit 1 on any error."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor

import psycopg

from . import build as B

c = B.login()
col = next(x for x in c.get("/api/collection").json() if x.get("name") == B.SITE)
bad = n = 0
with psycopg.connect() as pg:
    vals = {s: pg.execute(f"SELECT {B.COL.get(s, s)} FROM v_job WHERE live AND {B.COL.get(s, s)} IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC LIMIT 1").fetchone()[0] for s in B.FILTERS if s not in ("search", "show")}
vals |= {"search": "engineer", "show": B.ALL}
todo = []
for it in c.get(f"/api/collection/{col['id']}/items?limit=1000").json()["data"]:
    if it["model"] != "dashboard":
        continue
    d = c.get(f"/api/dashboard/{it['id']}").json(); slugs = [p["slug"] for p in d["parameters"]]
    for dc in d["dashcards"]:
        if dc["card_id"]:
            for s in [None] + slugs:
                ps = [{"id": f"p_{s}", "value": [vals[s]]}] if s else []
                todo.append((it["name"], dc["card"]["name"], s, f"/api/public/dashboard/{d['public_uuid']}/dashcard/{dc['id']}/card/{dc['card_id']}?parameters=" + B.quote(json.dumps(ps))))


def run(t):
    r = c.get(t[3])
    j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    return t, None if r.status_code in (200, 202) and j.get("status") == "completed" else (j.get("error") or r.text[:200]), len((j.get("data") or {}).get("rows") or [])


with ThreadPoolExecutor(6) as p:
    for t, err, rows in p.map(run, todo):
        n += 1
        if err:
            bad += 1; print("FAIL", *t[:3], err)
        elif t[2] is None:
            print(f"{rows:5} rows  {t[0]} / {t[1]}")
print(f"{n} checks, {bad} failed")
sys.exit(bool(bad))
