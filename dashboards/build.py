"""Create or rebuild the Metabase dashboards in place (their links stay the same).
  python -m dashboards.build
Every card follows every filter at the top of its page; clicking a chart, a pin or a number opens the matching jobs."""
import os
import re
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx
import psycopg
from psycopg import sql as S

ROOT = Path(__file__).resolve().parents[1]
MB = "http://metabase:3000"
E = os.environ
SITE = "Australian Mining Jobs"
OVERVIEW, JOBS_, PAY, COMPANIES, TRENDS, SOURCES = SITE, f"{SITE}: job list", f"{SITE}: pay", f"{SITE}: companies", f"{SITE}: trends", f"{SITE}: data sources"
NOW, ALL, PAST = "Current jobs", "Current and past jobs", "Past jobs only"

FILTERS = {   # slug -> (label, SQL clause)
    "search": ("Search title and ad text", "[[AND v.search @@ websearch_to_tsquery('english', {{search}})]]"),
    "show": ("Show", f"[[AND CASE {{{{show}}}} WHEN '{NOW}' THEN v.live WHEN '{PAST}' THEN NOT v.live ELSE true END]]"),
    "category": ("Job category", "[[AND v.category = {{category}}]]"),
    "specialty": ("Specialty", "[[AND v.subcategory = {{specialty}}]]"),
    "state": ("State", "[[AND v.state = {{state}}]]"),
    "location": ("Mine site or town", "[[AND v.location = {{location}}]]"),
    "company": ("Company", "[[AND v.company = {{company}}]]"),
    "employer": ("Employer type", "[[AND v.employer_type = {{employer}}]]"),
    "commodity": ("Commodity", "[[AND v.commodity = {{commodity}}]]"),
    "pattern": ("FIFO / residential", "[[AND v.work_pattern = {{pattern}}]]"),
    "roster": ("Roster (days on:off)", "[[AND v.roster = {{roster}}]]"),
    "contract": ("Permanent / contract", "[[AND v.employment_type = {{contract}}]]"),
    "level": ("Level", "[[AND v.seniority = {{level}}]]"),
    "pay": ("Pay", "[[AND v.pay_stated = {{pay}}]]"),
}
COL = {"specialty": "subcategory", "employer": "employer_type", "pattern": "work_pattern", "contract": "employment_type", "level": "seniority", "pay": "pay_stated"}
TYPED = {"search"}
VF = "\n".join(c for _, c in FILTERS.values())


def q(select, where="", tail="", source="v_job v"):
    return f"SELECT {select}\nFROM {source}\nWHERE true {where}\n{VF}\n{tail}"


ADLINK = {'["name","title"]': {"view_as": "link", "link_url": "{{ad}}"}, '["name","ad"]': {"view_as": "link", "link_text": "Open ad", "link_url": "{{ad}}"}}
MONEY = lambda n, t: {f'["name","{n}"]': {"number_style": "currency", "currency": "AUD", "currency_style": "symbol", "decimals": 0, "column_title": t}}
PAYTXT = ("CASE WHEN v.pay_unit IS NULL THEN NULL ELSE CASE WHEN v.pay_min IS NULL THEN 'up to $' || to_char(v.pay_max, 'FM999,999,990.##') "
          "WHEN v.pay_min = v.pay_max THEN '$' || to_char(v.pay_max, 'FM999,999,990.##') ELSE '$' || to_char(v.pay_min, 'FM999,999,990.##') || ' – $' || "
          "to_char(v.pay_max, 'FM999,999,990.##') END || ' per ' || v.pay_unit END")
PAYTXT = f"regexp_replace({PAYTXT}, '\\.(?=\\D|$)', '', 'g')"
AD = f"CASE WHEN v.live THEN v.url ELSE '{E.get('SITE_URL', '')}/job/' || v.id END"      # closed jobs open our saved copy (pipeline/jobpage.py)
JOBCOLS = (f"v.title, v.company, v.location, v.state, {PAYTXT} AS pay, v.work_pattern, nullif(v.roster, 'Not stated') AS roster, v.category, v.subcategory AS specialty, "
           f"v.employment_type AS contract, v.commodity, v.seniority AS level, v.posted_on AS posted, v.closes_on AS closes, v.ad_updated, CASE WHEN NOT v.live AND v.details LIKE 'Title%' THEN 'Link only: we never had the ad text' ELSE v.details END AS details, CASE WHEN v.live THEN 'Open' ELSE 'Closed' END AS status, {AD} AS ad")
JOBVIZ = {"column_settings": ADLINK | {'["name","work_pattern"]': {"column_title": "FIFO / residential"}, '["name","details"]': {"column_title": "What we could read"}, '["name","ad"]': ADLINK['["name","ad"]']},
          "table.column_widths": [340, 190, 210, 65, 200, 130, 110, 210, 210, 150, 130, 160, 100, 100, 110, 230, 70, 85]}


def bar(dim, metric="jobs", display="row", **kw):
    d = [dim] if isinstance(dim, str) else dim
    return {"graph.dimensions": d, "graph.metrics": [metric] if isinstance(metric, str) else metric, "graph.show_values": len(d) == 1, "graph.max_categories_enabled": False,
            "graph.x_axis.title_text": "", "graph.y_axis.title_text": "", **({"stackable.stack_type": "stacked"} if len(d) > 1 else {}), **kw}


def pie(dim):
    return {"pie.dimension": dim, "pie.metric": "jobs", "pie.show_legend": True, "pie.show_total": True, "pie.percent_visibility": "legend"}


L = lambda slug, val=None, target=JOBS_: (target, {slug: val} if slug else {})
cnt = lambda col, alias, extra="": q(f"v.{col} AS {alias}, count(*) AS jobs", extra, "GROUP BY 1 ORDER BY jobs DESC")
PAID = "AND v.salary_mid IS NOT NULL"
MED = "round(percentile_cont(0.5) WITHIN GROUP (ORDER BY v.salary_mid)::numeric, -2)"
YEAR_NOTE = " Yearly figures: hourly pay x 1,976 hours (38 a week), daily pay x 230 days, so shift work with longer hours will really earn more."

CARDS = {   # key: (title, display, sql, settings, click, description)
    "k_jobs": ("Jobs (click for the list)", "scalar", q("count(*) AS jobs"), {}, L(None), None),
    "k_wa": ("Western Australia", "scalar", q("count(*) FILTER (WHERE v.state = 'WA') AS wa"), {}, L("state", "WA"), None),
    "k_qld": ("Queensland", "scalar", q("count(*) FILTER (WHERE v.state = 'QLD') AS qld"), {}, L("state", "QLD"), None),
    "k_it": ("IT & Data jobs", "scalar", q("count(*) FILTER (WHERE v.category = 'IT & Data') AS it"), {}, L("category", "IT & Data"), None),
    "k_con": ("Contract jobs", "scalar", q("count(*) FILTER (WHERE v.employment_type = 'Contract / fixed term') AS contract"), {}, L("contract", "Contract / fixed term"), "Ads that say contract, fixed term, maximum term or temporary."),
    "k_paid": ("Pay stated in the ad", "scalar", q("count(*) FILTER (WHERE v.pay_unit IS NOT NULL) AS paid"), {}, L(None, None, PAY), "Most mining ads do not say what they pay."),
    "k_upd": ("Data updated", "scalar", "SELECT to_char(max(finished_at) AT TIME ZONE 'Europe/Helsinki', 'DD Mon YYYY HH24:MI') AS updated FROM load_run", {}, None, "Finnish time."),
    "map": ("Where the jobs are (click a pin to see the jobs)", "map", q("v.location, count(*) AS jobs, count(*) FILTER (WHERE v.pay_unit IS NOT NULL) AS with_pay, v.lat AS latitude, v.lon AS longitude",
            "AND v.lat IS NOT NULL", "GROUP BY v.location, v.lat, v.lon ORDER BY jobs DESC"),
            {"map.type": "pin", "map.latitude_column": "latitude", "map.longitude_column": "longitude", "map.pin_type": "markers",
             "map.center_latitude": -25.5, "map.center_longitude": 133.5, "map.zoom": 4}, L("location"),
            "At the mine when the ad names it, otherwise at the town. Ads that only give a region or a state share one pin, labelled 'site not stated' or 'place not stated'. Mine positions are approximate."),
    "t_loc": ("Jobs by mine site or town (click to see the jobs)", "table", q("v.location, v.state, count(*) AS jobs, string_agg(DISTINCT v.company, ', ') AS companies", "", "GROUP BY 1, 2 ORDER BY jobs DESC"),
              {"table.column_widths": [230, 60, 60, 260]}, L("location", "{{location}}"), None),
    "b_state": ("Jobs by state, and how you would work there", "bar", q("coalesce(v.state, 'Not stated') AS state, v.work_pattern, count(*) AS jobs", "", "GROUP BY v.state, 2 ORDER BY sum(count(*)) OVER (PARTITION BY v.state) DESC, 2"),
                bar(["state", "work_pattern"]), L("state", "{{state}}"), None),
    "b_cat": ("Jobs by category", "row", cnt("category", "category"), bar("category"), L("category"), None),
    "b_it": ("IT & Data jobs by specialty", "row", cnt("subcategory", "specialty", "AND v.category = 'IT & Data'"), bar("specialty"), L("specialty"), "Includes automation and control systems."),
    "t_it": ("IT & Data jobs", "table", q(JOBCOLS, "AND v.category = 'IT & Data'", "ORDER BY v.posted DESC LIMIT 500"), JOBVIZ, None, "Newest first. Click a title for the ad. To include closed jobs, set Show to 'Current and past jobs'; those open our saved copy."),
    "b_comp": ("Top 25 companies (click to see the jobs)", "row", q("v.company, count(*) AS jobs", "", "GROUP BY 1 ORDER BY jobs DESC LIMIT 25"), bar("company"), L("company"), None),
    "b_com": ("Jobs by commodity", "row", cnt("commodity", "commodity"), bar("commodity"), L("commodity"), None),
    "p_pat": ("FIFO, drive-in or residential", "pie", cnt("work_pattern", "pattern"), pie("pattern"), L("pattern"), None),
    "p_con": ("Permanent or contract", "pie", cnt("employment_type", "contract"), pie("contract"), L("contract"), "Only what the ad says; many do not."),
    "p_lev": ("Level", "pie", cnt("seniority", "level"), pie("level"), L("level"), "Worked out from the job title."),
    "b_ros": ("Most common rosters (days on:off)", "row", q("v.roster, count(*) AS jobs", "AND v.roster <> 'Not stated'", "GROUP BY 1 ORDER BY jobs DESC LIMIT 15"), bar("roster"), L("roster"), "The first roster an ad mentions. 2:1 and 1:1 are usually weeks."),
    # job list
    "j_n": ("Jobs matching the filters", "scalar", q("count(*) AS jobs"), {}, None, None),
    "j_p": ("of which state their pay", "scalar", q("count(*) FILTER (WHERE v.pay_unit IS NOT NULL) AS paid"), {}, L("pay", "Stated in the ad"), None),
    "j_t": ("Jobs, newest first (click a title for the ad)", "table", q(JOBCOLS, "", "ORDER BY v.posted DESC, v.company, v.title LIMIT 2000"), JOBVIZ, None, "Up to 2,000 ads; narrow the filters to see others. To include closed jobs, set Show to 'Current and past jobs': those open our saved copy. Pay is shown only when the ad states it."),
    # pay
    "y_n": ("Jobs that state their pay", "scalar", q("count(*) AS jobs", PAID), {}, None, None),
    "y_pc": ("Share of all matching jobs", "scalar", q("count(*) FILTER (WHERE v.salary_mid IS NOT NULL)::float / nullif(count(*), 0) AS share"), {"column_settings": {'["name","share"]': {"number_style": "percent", "decimals": 1}}}, None, None),
    "y_med": ("Typical pay (per year)", "scalar", q(f"{MED} AS median", PAID), {"column_settings": MONEY("median", "Median")}, None, "Median of the advertised pay." + YEAR_NOTE),
    "y_cat": ("Typical pay by job category (per year)", "row", q(f"v.category || ' (' || count(*) || ')' AS category, {MED} AS median_pay", PAID, "GROUP BY v.category ORDER BY median_pay DESC"),
              bar("category", "median_pay", column_settings=MONEY("median_pay", "Median pay")), None, "Number of ads in brackets: few ads means a rough figure." + YEAR_NOTE),
    "y_st": ("Typical pay by state (per year)", "row", q(f"coalesce(v.state, 'Not stated') || ' (' || count(*) || ')' AS state, {MED} AS median_pay", PAID, "GROUP BY v.state ORDER BY median_pay DESC"),
             bar("state", "median_pay", column_settings=MONEY("median_pay", "Median pay")), None, "Number of ads in brackets." + YEAR_NOTE),
    "y_t": ("Jobs with pay, highest first (click a title for the ad)", "table",
            q(f"v.title, v.company, v.location, {PAYTXT} AS pay, v.salary_min AS per_year_from, v.salary_max AS per_year_to, v.pay_text AS words_in_ad, v.work_pattern, nullif(v.roster, 'Not stated') AS roster, v.employment_type AS contract, v.category, v.posted_on AS posted, {AD} AS ad",
              PAID, "ORDER BY v.salary_max DESC LIMIT 2000"),
            {"column_settings": ADLINK | MONEY("per_year_from", "Per year from") | MONEY("per_year_to", "Per year to"), "table.column_widths": [330, 190, 210, 210, 120, 120, 240, 130, 100, 150, 210, 100, 85]}, None,
            "'Words in ad' is the exact text the figure came from." + YEAR_NOTE),
    # companies
    "c_t": ("Companies (click one to list its jobs)", "table", q("v.company, v.employer_type, count(*) AS jobs, count(*) FILTER (WHERE v.state = 'WA') AS wa, count(*) FILTER (WHERE v.state = 'QLD') AS qld, "
            "count(*) FILTER (WHERE v.state NOT IN ('WA', 'QLD') OR v.state IS NULL) AS elsewhere, count(*) FILTER (WHERE v.category = 'IT & Data') AS it_and_data, "
            "count(*) FILTER (WHERE v.work_pattern LIKE 'FIFO%') AS fifo, count(*) FILTER (WHERE v.pay_unit IS NOT NULL) AS with_pay, max(v.posted_on) AS latest_ad", "", "GROUP BY 1, 2 ORDER BY jobs DESC"), {}, L("company", "{{company}}"), None),
    "c_m": ("Jobs by mine site", "table", q("v.mine_site, v.state, v.commodity, v.company, count(*) AS jobs", "AND v.mine_site IS NOT NULL", "GROUP BY 1, 2, 3, 4 ORDER BY jobs DESC"), {}, L("company", "{{company}}"), None),
    # trends
    "r_w": ("Jobs by the week they were posted", "bar", q("date_trunc('week', v.posted_on)::date AS week, count(*) AS jobs", "AND v.posted_on > current_date - 365", "GROUP BY 1 ORDER BY 1"), bar("week"), None,
            "Until the site has run for a while this shows only ads that are still open, so older weeks look low."),
    "r_n": ("New and removed ads per day", "line", "SELECT d::date AS day, (SELECT count(*) FROM v_job v WHERE v.first_seen::date = d) AS new_ads, (SELECT count(*) FROM v_job v WHERE v.removed_at::date = d) AS removed_ads "
            "FROM generate_series((SELECT min(first_seen)::date FROM job), current_date, interval '1 day') d ORDER BY 1", bar("day", ["new_ads", "removed_ads"]), None, "Starts on the day the site was built. The first day is the initial load. Does not follow the filters."),
    # sources
    "s_t": ("Where the data comes from", "table", "SELECT company, employer_type, live_jobs, source_status AS source, last_result, listed, failed, to_char(finished_at AT TIME ZONE 'Europe/Helsinki', 'DD Mon HH24:MI') AS last_read, coalesce(note, message) AS note, careers_url "
            "FROM v_source ORDER BY source_status DESC, live_jobs DESC", {"column_settings": {'["name","careers_url"]': {"view_as": "link", "link_text": "Careers site", "link_url": "{{careers_url}}"}}, "table.column_widths": [280, 160, 90, 80, 100, 70, 70, 120, 520, 110]}, None,
            "'skipped' = the company does not allow automated reading; check its careers site yourself. Town positions: GeoNames (CC BY 4.0)."),
}
LAYOUT = {
    OVERVIEW: [("k_jobs", 0, 0, 4, 3), ("k_wa", 4, 0, 4, 3), ("k_qld", 8, 0, 4, 3), ("k_it", 12, 0, 3, 3), ("k_con", 15, 0, 3, 3), ("k_paid", 18, 0, 3, 3), ("k_upd", 21, 0, 3, 3),
               ("map", 0, 3, 15, 13), ("t_loc", 15, 3, 9, 13), ("b_cat", 0, 16, 12, 11), ("b_state", 12, 16, 12, 11), ("b_it", 0, 27, 8, 9), ("t_it", 8, 27, 16, 9),
               ("b_comp", 0, 36, 12, 15), ("b_com", 12, 36, 12, 8), ("b_ros", 12, 44, 12, 7), ("p_pat", 0, 51, 8, 8), ("p_con", 8, 51, 8, 8), ("p_lev", 16, 51, 8, 8)],
    JOBS_: [("j_n", 0, 0, 12, 3), ("j_p", 12, 0, 12, 3), ("j_t", 0, 3, 24, 24)],
    PAY: [("y_n", 0, 0, 8, 3), ("y_pc", 8, 0, 8, 3), ("y_med", 16, 0, 8, 3), ("y_cat", 0, 3, 14, 10), ("y_st", 14, 3, 10, 10), ("y_t", 0, 13, 24, 20)],
    COMPANIES: [("c_t", 0, 0, 24, 26), ("c_m", 0, 26, 24, 24)],
    TRENDS: [("r_w", 0, 0, 24, 10), ("r_n", 0, 10, 24, 9)],
    SOURCES: [("s_t", 0, 0, 24, 30)],
}
NAV = [(OVERVIEW, "Overview"), (JOBS_, "Job list"), (PAY, "Pay"), (COMPANIES, "Companies"), (TRENDS, "Trends"), (SOURCES, "Data sources")]


def database():
    with psycopg.connect(autocommit=True) as c:
        c.execute((ROOT / "db" / "views.sql").read_text())
        if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'metabase_ro'").fetchone():
            c.execute(S.SQL("CREATE ROLE metabase_ro LOGIN PASSWORD {}").format(S.Literal(E["MB_RO_PASSWORD"])))
        c.execute("GRANT USAGE ON SCHEMA public TO metabase_ro; GRANT SELECT ON ALL TABLES IN SCHEMA public TO metabase_ro")


def ok(r):
    if r.status_code >= 300:
        sys.exit(f"{r.request.method} {r.request.url.path}: HTTP {r.status_code} {r.text[:600]}")
    return r.json() if r.content else None


def login():
    c = httpx.Client(base_url=MB, timeout=300)
    for _ in range(40):
        try:
            if c.get("/api/health").json().get("status") == "ok":
                break
        except Exception:
            pass
        time.sleep(3)
    p = ok(c.get("/api/session/properties"))
    if not p.get("has-user-setup"):
        ok(c.post("/api/setup", json={"token": p["setup-token"], "user": {"email": E["MB_ADMIN_EMAIL"], "password": E["MB_ADMIN_PASSWORD"], "first_name": "Site", "last_name": "Admin", "site_name": SITE},
                                      "prefs": {"site_name": SITE, "site_locale": "en", "allow_tracking": False}}))
    c.headers["X-Metabase-Session"] = ok(c.post("/api/session", json={"username": E["MB_ADMIN_EMAIL"], "password": E["MB_ADMIN_PASSWORD"]}))["id"]
    ok(c.put("/api/setting/enable-public-sharing", json={"value": True}))
    return c


def link(target_uuid, fixed, col=None):
    parts = [f"{s}=" + (f"{{{{{col or s}}}}}" if s in fixed and fixed[s] is None else fixed[s] if s in fixed and fixed[s].startswith("{{") else quote(fixed[s]) if s in fixed else f"{{{{{s}}}}}") for s in FILTERS]
    return f"/public/dashboard/{target_uuid}?" + "&".join(parts)


def main():
    database()
    c = login()
    dbs = ok(c.get("/api/database"))["data"]
    db = next((d for d in dbs if d["name"] == SITE), None) or ok(c.post("/api/database", json={"engine": "postgres", "name": SITE, "details": {
        "host": "postgres", "port": 5432, "dbname": "mining", "user": "metabase_ro", "password": E["MB_RO_PASSWORD"], "ssl": False}}))
    cols = ok(c.get("/api/collection"))
    col = next((x for x in cols if x.get("name") == SITE and not x.get("archived")), None) or ok(c.post("/api/collection", json={"name": SITE}))
    old, dash = [], {}
    for it in ok(c.get(f"/api/collection/{col['id']}/items?limit=1000"))["data"]:
        if it["model"] == "dashboard" and it["name"] in LAYOUT: dash[it["name"]] = it["id"]
        elif it["model"] == "card": old.append(it["id"])
    uuids = {}
    for name in LAYOUT:
        dash.setdefault(name, None)
        dash[name] = dash[name] or ok(c.post("/api/dashboard", json={"name": name, "collection_id": col["id"]}))["id"]
        d = ok(c.get(f"/api/dashboard/{dash[name]}"))
        uuids[name] = d.get("public_uuid") or ok(c.post(f"/api/dashboard/{dash[name]}/public_link"))["uuid"]

    def card(name, display, sql, viz, desc=None):
        used = [t for t in dict.fromkeys(re.findall(r"\{\{(\w+)\}\}", sql)) if t in FILTERS]
        tags = {t: {"id": str(uuid.uuid4()), "name": t, "display-name": FILTERS[t][0], "type": "text"} for t in used}
        return ok(c.post("/api/card", json={"name": name, "display": display, "description": desc, "collection_id": col["id"], "visualization_settings": viz,
                                            "dataset_query": {"type": "native", "database": db["id"], "native": {"query": sql, "template-tags": tags}}}))["id"], used

    params = []
    for s, (label, _) in FILTERS.items():
        p = {"id": f"p_{s}", "name": label, "slug": s, "type": "string/=", "sectionId": "string", "values_query_type": "none" if s in TYPED else "list"}
        if s == "show":
            p |= {"default": [NOW], "values_source_type": "static-list", "values_source_config": {"values": [NOW, ALL, PAST]}}
        elif s not in TYPED:
            f = COL.get(s, s)
            # "Specialty" lists only the chosen category's specialties, "Mine site or town" only the chosen state's
            narrow = {"specialty": "category", "location": "state"}.get(s)
            vid, _u = card(f"Filter values: {label}", "table", f"SELECT DISTINCT {f} AS value FROM v_job v WHERE {f} IS NOT NULL" + (f" {FILTERS[narrow][1]}" if narrow else "") + " ORDER BY 1", {})
            p |= {"values_source_type": "card", "values_source_config": {"card_id": vid, "value_field": ["field", "value", {"base-type": "type/Text"}]}}
            if narrow:
                p["filteringParameters"] = [f"p_{narrow}"]
        params.append(p)

    made = {k: card(*v[:4], v[5]) for k, v in CARDS.items()}
    keep = "".join(f"[[&{s}={{{{{s}}}}}]]" for s in FILTERS)
    for name, layout in LAYOUT.items():
        use = [] if name == SOURCES else params
        cards, w = [], 24 // (len(NAV) + 1)
        items = [(f"**{lab}**" if d == name else f"[{lab}](</public/dashboard/{uuids[d]}?{keep if use else ''}>)") for d, lab in NAV] + [f"[Reset filters](</public/dashboard/{uuids[name]}>)"]
        for i, t in enumerate(items):
            cards.append({"id": -(900 + i), "col": i * w, "row": 0, "size_x": w if i < len(items) - 1 else 24 - i * w, "size_y": 1, "card_id": None,
                          "parameter_mappings": [{"parameter_id": f"p_{s}", "card_id": None, "target": ["text-tag", s]} for s in FILTERS] if "{{" in t else [],
                          "visualization_settings": {"virtual_card": {"name": None, "display": "text", "visualization_settings": {}, "dataset_query": {}, "archived": False},
                                                     "text": t, "text.align_vertical": "middle", "text.align_horizontal": "center"}})
        for i, (k, x, y, wd, h) in enumerate(layout):
            (cid, used), (_n, disp, _s, v, click, _d) = made[k], CARDS[k]
            viz = {}
            if click:
                target, fixed = click
                b = {"type": "link", "linkType": "url", "linkTemplate": link(uuids[target], fixed)}
                if disp == "table":
                    cs = {a: dict(z) for a, z in v.get("column_settings", {}).items()}
                    colname = next(iter(fixed.values())).strip("{}")
                    cs.setdefault(f'["name","{colname}"]', {})["click_behavior"] = b
                    viz = {"column_settings": cs}
                else:
                    viz = {"click_behavior": b}
            cards.append({"id": -(i + 1), "col": x, "row": y + 1, "size_x": wd, "size_y": h, "card_id": cid, "visualization_settings": viz,
                          "parameter_mappings": [{"parameter_id": f"p_{t}", "card_id": cid, "target": ["variable", ["template-tag", t]]} for t in used]})
        ok(c.put(f"/api/dashboard/{dash[name]}", json={"name": name, "parameters": use, "dashcards": cards, "width": "full"}))
        print(f"{name}: {len(cards)} cards  {E.get('SITE_URL', '')}/public/dashboard/{uuids[name]}")
    for i in old:                                        # cards of the previous build
        c.delete(f"/api/card/{i}")


if __name__ == "__main__":
    main()
