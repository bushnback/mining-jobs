# Australian Mining Jobs (prototype)

Collects current job ads straight from the careers systems of Australian miners and their major contractors, works out
where each job is, what it pays, the roster and the kind of work, and shows them on Metabase dashboards.

Live site: https://miningjobs.infusion-dev.party

Self-contained: own database, own Metabase, own Docker network. Nothing is shared with any other project.

```
 careers sites --> sources/platforms.py --> PostgreSQL (db/schema.sql) --> views (db/views.sql) --> Metabase (dashboards/build.py)
                   one loader per system     pipeline/update.py saves ads, marks removed ones;
                                             pipeline/enrich.py derives place, pay, roster, category
```

| Container | What it does |
|---|---|
| `mining-jobs-postgres` | database, 127.0.0.1:5434 |
| `mining-jobs-metabase` | dashboards, 127.0.0.1:3001 |
| `mining-jobs-public` | public front door, 127.0.0.1:8096: passes on only the read-only dashboards (`public/Caddyfile`) |
| `mining-jobs-jobpage` | `/job/<id>` on the public site: saved copy of a closed job, or a redirect to the ad while open (`pipeline/jobpage.py`) |
| `mining-jobs-updater` | an update every `UPDATE_HOURS` hours (24) |
| `mining-jobs-backup` | weekly database backup in `backups/`, newest two kept |

## Commands (in this folder, with sudo)

```bash
docker compose up -d                                              # start everything
docker compose run --rm app python -m pipeline.update             # update now (all, or --only <company> ...)
docker compose run --rm app python -m pipeline.update --enrich    # re-derive place, pay, category... without downloading
docker compose run --rm app python -m sources.dryrun <company>          # try sources without saving anything
docker compose run --rm app python -m pipeline.review             # quality report: missed pay, uncategorised jobs, no place
docker compose run --rm app python -m dashboards.build            # rebuild the dashboards (links stay the same)
docker compose run --rm app python -m dashboards.check            # run every card with every filter
docker compose run --rm app python -m pytest -q tests
```

## Data model (db/schema.sql)

- `company`: employer, type (Miner, Contractor, Equipment & services, Camp & facilities), commodities, careers system, active or skipped and why
- `job`: one row per ad: what was published (`*_raw`, dates, full text), what was derived from it, and first seen / last seen / removed
- `job_change`: old and new value when an ad's title, text, location or closing date changes
- `mine_site`, `place`: positions; `load_run`: the result of every read of every company

A job is **current** while it is still listed, was seen in the last 7 days, and its closing date has not passed. Ads are marked removed
only after a complete listing without them, and never when a listing suddenly shrinks by more than 60%.

## Rules

- **Reading:** at least 1 second between requests to a site, longer if its robots.txt asks for it; stops at bot protection. Settings per company, including
  whether a robots.txt block applies, are in `config/companies.json`. Full ad pages are re-read after 7 days, otherwise only new ones.
- **Bot protection:** Cloudflare answers with a security check page (HTTP 403 or 429), Amazon's web firewall often with an empty page and HTTP 202.
  Both count as blocked, never as an empty job list, so no jobs are closed by mistake (`sources/http.py`).
- **Lists read by hand:** for a site that keeps programs out, a person can open the job list in their own browser and save it with
  `python -m pipeline.import_list <company> data/<company>.json` (format in the script). These are link-only and stay current for 30 days.
- **Blocked ad pages:** where a site offers its sitemap but blocks the ad pages, jobs are listed by title and place from the sitemap links, without pay or details.
- **Pay:** only what the ad says. Yearly figures: hourly x 1,976 h, daily x 230 days. Bonuses and allowances are ignored.
- **Place:** the mine if the title, location or text names it, else the town, else a region, else the state (labelled "not stated").
- Recruiters' e-mail addresses and phone numbers are removed from the stored text.

## Changing things

- Add a company on a known system: one line in `config/companies.json`. New system: a function in `sources/platforms.py`.
- Categories: `config/category_rules.csv`, first match on the title wins. Mines: `config/mine_sites.csv` (positions are approximate).
  Regions: `config/regions.csv`. Then run `--enrich`.

New machine: copy `.env.example` to `.env`, put GeoNames' `AU.txt` (CC BY 4.0) in `data/`, `docker compose up -d postgres`, create the
database `metabase`, start the rest, then run `pipeline.update` and `dashboards.build`.
