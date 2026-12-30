"""One update: read every company's careers feed, save ads, mark removed ones, derive the dashboard fields.
  python -m pipeline.update                 all companies
  python -m pipeline.update --only bhp pls  some of them
  python -m pipeline.update --enrich        no downloads, only rebuild the derived fields
"""
import argparse
import csv
import hashlib
import json
import re
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from sources import platforms
from sources.http import Client
from . import enrich as E

ROOT = Path(__file__).resolve().parents[1]
RAW = ("title", "url", "description", "location_raw", "category_raw", "employment_raw", "salary_raw", "posted_on", "closes_on", "brand", "requisition_id")
WATCH = ("title", "description", "location_raw", "closes_on")
DERIVED = ("state", "place", "lat", "lon", "location_source", "mine_site", "commodity", "category", "subcategory", "seniority", "entry_level", "employment_type",
           "work_pattern", "roster", "setting", "pay_unit", "pay_min", "pay_max", "salary_min", "salary_max", "pay_text", "mining_related")


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


def companies():
    return json.loads((ROOT / "config" / "companies.json").read_text(encoding="utf-8"))


def prepare(conn):
    conn.execute((ROOT / "db" / "schema.sql").read_text(encoding="utf-8"))
    for c in companies():
        conn.execute("""INSERT INTO company (slug,name,kind,commodities,scope,platform,careers_url,status,note) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (slug) DO UPDATE SET name=excluded.name, kind=excluded.kind, commodities=excluded.commodities, scope=excluded.scope,
            platform=excluded.platform, careers_url=excluded.careers_url, status=excluded.status, note=excluded.note""",
                     (c["slug"], c["name"], c["kind"], c["commodities"], c["scope"], c["loader"], c["careers_url"], "skipped" if c.get("skip") else "active", c.get("skip")))
    for m in E.MINES:
        conn.execute("""INSERT INTO mine_site VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (name) DO UPDATE SET company_slug=excluded.company_slug,
            state=excluded.state, commodity=excluded.commodity, lat=excluded.lat, lon=excluded.lon, aliases=excluded.aliases""",
                     (m["name"], m["company_slug"] or None, m["state"], m["commodity"], m["lat"], m["lon"], [a for a in m["aliases"].split("|") if a]))
    if not conn.execute("SELECT 1 FROM place WHERE population = -1 LIMIT 1").fetchone():
        conn.execute("DELETE FROM place")
        load_geonames(conn)
    conn.commit()
    E.load_places(conn)


def load_geonames(conn):
    """Towns from GeoNames (CC BY 4.0), data/AU.txt. Admin code -> state."""
    st = {"01": "ACT", "02": "NSW", "03": "NT", "04": "QLD", "05": "SA", "06": "TAS", "07": "VIC", "08": "WA"}
    best = {}
    with open(ROOT / "data" / "AU.txt", encoding="utf-8") as f:
        for r in csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
            if r[6] == "P" and r[10] in st and r[7] not in ("PPLQ", "PPLH"):
                k, pop = (r[1], st[r[10]]), int(r[14] or 0) if r[7] != "PPLX" else -1    # a town beats a suburb of the same name
                if k not in best or pop > best[k][2]:
                    best[k] = (float(r[4]), float(r[5]), pop)
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO place VALUES (%s,%s,%s,%s,%s)", [(*k, *v) for k, v in best.items()])
    log(f"places loaded: {len(best)}")


def clean(j):
    """Contact details of recruiters are not needed here."""
    if j.get("description"):
        d = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[email]", j["description"])
        j["description"] = re.sub(r"(?<![\d$,])(?:\+?61[ -]?|\(?0)[2-478]\)?(?:[ -]?\d){8}(?!\d)", "[phone]", d)
    return j


def save(conn, c, listing, known_rows):
    n = dict(added=0, changed=0)
    ids = []
    for j in listing.jobs:
        jid = j["source_job_id"]; ids.append(jid)
        updated = j.pop("ad_updated", None)
        if j.pop("stub", False) and known_rows.get(jid) and known_rows[jid]["description"]:
            j = dict(seen=True)                          # we already hold the full ad
        if j.get("seen"):
            conn.execute("UPDATE job SET last_seen=now(), removed_at=NULL WHERE company_slug=%s AND source_job_id=%s", (c["slug"], jid))
            continue
        if not j.get("title") or not j.get("url"):
            continue
        clean(j)
        old = known_rows.get(jid)
        if old:
            for k in RAW:
                if j.get(k) is None:
                    j[k] = old[k]
        h = hashlib.sha256("\x1f".join(str(j.get(k)) for k in RAW).encode()).hexdigest()
        d = E.enrich(j, c)
        cols = RAW + DERIVED
        vals = [j.get(k) for k in RAW] + [d[k] for k in DERIVED]
        full = "location_raw" in j and (not old or j.get("posted_on") is not None)
        jobid = conn.execute(f"""INSERT INTO job (company_slug, source_job_id, content_hash, detail_at, {','.join(cols)}) VALUES (%s,%s,%s,now(),{','.join(['%s'] * len(cols))})
            ON CONFLICT (company_slug, source_job_id) DO UPDATE SET last_seen=now(), removed_at=NULL, content_hash=excluded.content_hash,
            detail_at=CASE WHEN %s THEN now() ELSE job.detail_at END, {','.join(f'{k}=excluded.{k}' for k in cols)} RETURNING id""",
                             [c["slug"], jid, h] + vals + [full]).fetchone()["id"]
        if updated:
            conn.execute("UPDATE job SET ad_updated=%s WHERE id=%s", (updated, jobid))
        if not old:
            n["added"] += 1
        elif old["content_hash"] != h:
            n["changed"] += 1
            for k in WATCH:
                if str(old[k]) != str(j.get(k)):
                    conn.execute("INSERT INTO job_change (job_id, field, old, new) VALUES (%s,%s,%s,%s)", (jobid, k, str(old[k])[:2000], str(j.get(k))[:2000]))
    live = conn.execute("SELECT count(*) n FROM job WHERE company_slug=%s AND removed_at IS NULL", (c["slug"],)).fetchone()["n"]
    removed, warn = 0, ""
    if listing.complete:
        if live - n["added"] >= 10 and len(ids) < 0.4 * live:
            warn = f"only {len(ids)} of {live} known jobs listed: nothing marked as removed"
        else:
            removed = conn.execute("UPDATE job SET removed_at=now() WHERE company_slug=%s AND removed_at IS NULL AND NOT source_job_id = ANY(%s)", (c["slug"], ids)).rowcount
    return n["added"], n["changed"], removed, warn, len(ids)


def run_company(c):
    t = time.time()
    with psycopg.connect(row_factory=dict_row) as conn:
        run = conn.execute("INSERT INTO load_run (company_slug) VALUES (%s) RETURNING id", (c["slug"],)).fetchone()["id"]
        conn.commit()
        rows = {r["source_job_id"]: r for r in conn.execute("SELECT * FROM job WHERE company_slug=%s", (c["slug"],))}
        conn.commit()
        fresh = {k for k, r in rows.items() if r["description"] and r["detail_at"] and (datetime.now(r["detail_at"].tzinfo) - r["detail_at"]).days < 7}
        try:
            listing = getattr(platforms, c["loader"])(Client(bool(c.get("ignore_robots"))), c["cfg"], fresh)
            a, ch, rem, warn, listed = save(conn, c, listing, rows)
            conn.commit()
            blocked = listing.failed and "Blocked" in listing.note
            status = "partial" if listing.failed or warn or blocked else "ok"
            msg = "; ".join(filter(None, (warn, listing.note if listing.failed else "")))
        except Exception as e:
            conn.rollback()
            status, msg, a, ch, rem, listed = "failed", f"{type(e).__name__}: {e}"[:400], 0, 0, 0, 0
            listing = platforms.Listing()
            if not isinstance(e, platforms.Blocked):
                traceback.print_exc()
        conn.execute("UPDATE load_run SET finished_at=now(), status=%s, listed=%s, added=%s, changed=%s, removed=%s, failed=%s, message=%s WHERE id=%s",
                     (status, listed, a, ch, rem, listing.failed, msg or None, run))
        conn.commit()
    log(f"{c['slug']:<20} {status:<8} listed {listed:>4}  new {a:>4}  changed {ch:>3}  removed {rem:>3}  failed {listing.failed}  {time.time() - t:4.0f}s  {msg}")
    return status


def re_enrich():
    by = {c["slug"]: c for c in companies()}
    with psycopg.connect(row_factory=dict_row) as conn:
        rows = conn.execute("SELECT id, company_slug, title, description, location_raw, category_raw, employment_raw, salary_raw FROM job").fetchall()
        with conn.cursor() as cur:
            cur.executemany(f"UPDATE job SET {','.join(k + '=%s' for k in DERIVED)} WHERE id=%s",
                            [[d[k] for k in DERIVED] + [r["id"]] for r in rows for d in [E.enrich(r, by[r["company_slug"]])]])
    log(f"derived fields rebuilt for {len(rows)} jobs")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*"); ap.add_argument("--enrich", action="store_true")
    a = ap.parse_args(argv)
    lock = psycopg.connect(autocommit=True)
    if not lock.execute("SELECT pg_try_advisory_lock(420815)").fetchone()[0]:
        log("another update is running"); return 0
    with psycopg.connect() as conn:
        prepare(conn)
    if a.enrich:
        re_enrich(); return 0
    todo = [c for c in companies() if c.get("loader") and (not a.only or c["slug"] in a.only)]
    # different companies = different sites, so they run side by side; the companies on Workday, SmartRecruiters and Clinch
    # share those systems' servers, so each of these groups is read one company at a time
    lanes = {}
    for c in todo:
        lanes.setdefault(c["loader"] if c["loader"] in ("workday", "sr_page", "sitemap_ld") else c["slug"], []).append(c)
    with ThreadPoolExecutor(12) as pool:
        res = [s for lane in pool.map(lambda l: [run_company(c) for c in l], lanes.values()) for s in lane]
    log(f"finished: {len(res)} sources, {res.count('ok')} ok, {res.count('partial')} partial, {res.count('failed')} failed")
    if not a.only:
        re_enrich()                                   # so improved rules also reach ads that did not change
    return 0


if __name__ == "__main__":
    sys.exit(main())
