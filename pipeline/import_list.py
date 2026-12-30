"""Save a job list that a person opened in their own browser, for companies whose site keeps programs out:
python -m pipeline.import_list westgold data/westgold.json

The file: {"read_on": "2026-12-30", "complete": true, "jobs": [{"id", "title", "url", "location", "days_ago", "work_type", "closes_in"}]}. Jobs are saved as link-only.
Not part of the daily update: repeat it to refresh. The jobs stay current for 30 days after the list was read (db/views.sql)."""
import json
import sys
from datetime import date, timedelta

import psycopg
from psycopg.rows import dict_row

from sources.platforms import Listing

from . import update as U


def listing(data):
    day = date.fromisoformat(data["read_on"])
    return Listing(complete=bool(data["complete"]), jobs=[
        dict(source_job_id=j["id"], requisition_id=j["id"].split("-")[0], title=j["title"], url=j["url"], location_raw=j.get("location"), stub=True,
             employment_raw=j.get("work_type"), closes_on=day + timedelta(days=j["closes_in"]) if j.get("closes_in") is not None else None,
             posted_on=day - timedelta(days=j["days_ago"]) if j.get("days_ago") is not None else None) for j in data["jobs"]])


def main(slug, path):
    c = next(c for c in U.companies() if c["slug"] == slug)
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if data["read_on"] != date.today().isoformat():
        sys.exit("import the list on the day it was read: jobs are marked as seen today")
    lock = psycopg.connect(autocommit=True)
    if not lock.execute("SELECT pg_try_advisory_lock(420815)").fetchone()[0]:
        sys.exit("another update is running")
    with psycopg.connect() as conn:                       # plain rows: the town list is read by position
        U.prepare(conn)
    with psycopg.connect(row_factory=dict_row) as conn:
        rows = {r["source_job_id"]: r for r in conn.execute("SELECT * FROM job WHERE company_slug=%s", (slug,))}
        added, changed, removed, warn, n = U.save(conn, c, listing(data), rows)
        conn.execute("INSERT INTO load_run (company_slug, finished_at, status, listed, added, changed, removed, failed, message) VALUES (%s,now(),%s,%s,%s,%s,%s,0,%s)",
                     (slug, "partial" if warn else "ok", n, added, changed, removed, warn or "read by hand in a browser"))
    print(f"{slug}: listed {n}, new {added}, changed {changed}, removed {removed} {warn}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
