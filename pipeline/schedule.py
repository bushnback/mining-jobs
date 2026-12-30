"""Runs an update at start and then every UPDATE_HOURS hours (skipped if the last one finished recently)."""
import os
import time
import traceback

import psycopg

from .update import log, main

HOURS = float(os.environ.get("UPDATE_HOURS", "24"))

while True:
    try:
        with psycopg.connect() as c:
            has = c.execute("SELECT to_regclass('load_run')").fetchone()[0]
            age = c.execute("SELECT extract(epoch FROM now() - max(finished_at)) / 3600 FROM (SELECT finished_at FROM load_run r JOIN company c ON c.slug = r.company_slug AND c.status = 'active' WHERE r.status IN ('ok','partial') "
                            "ORDER BY r.id DESC LIMIT 1) x").fetchone()[0] if has else None
        if age is None or age >= HOURS - 1:
            main([])
            age = 0
        time.sleep(max(600, (HOURS - float(age)) * 3600))
    except Exception:
        traceback.print_exc(); log("update failed; trying again in 30 minutes"); time.sleep(1800)
