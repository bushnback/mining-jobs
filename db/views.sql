-- What the dashboards read. Plain views: always up to date.
ALTER TABLE job ADD COLUMN IF NOT EXISTS search tsvector GENERATED ALWAYS AS
  (setweight(to_tsvector('english', title), 'A') || to_tsvector('english', coalesce(description, ''))) STORED;
CREATE INDEX IF NOT EXISTS job_search ON job USING gin (search);
DROP VIEW IF EXISTS v_job CASCADE;
CREATE VIEW v_job AS
SELECT j.id, c.slug AS company_slug, c.name AS company, c.kind AS employer_type, j.title, j.url, j.state,
       coalesce(j.place, 'Not stated') AS place, CASE WHEN j.place ~ 'place not stated| WA$|NSW$|Queensland$' THEN j.place ELSE coalesce(j.place, 'Not stated') || coalesce(' ' || j.state, '') END AS location,
       j.lat, j.lon, j.location_source, j.mine_site, j.location_raw, coalesce(j.commodity, 'Not stated') AS commodity,
       j.category, j.subcategory, j.seniority, j.employment_type, j.work_pattern, coalesce(j.roster, 'Not stated') AS roster, j.setting,
       j.pay_text, j.pay_unit, j.pay_min, j.pay_max, j.salary_min, j.salary_max,
       (coalesce(j.salary_min, j.salary_max) + j.salary_max) / 2 AS salary_mid,
       CASE WHEN j.pay_unit IS NULL THEN 'Not stated' ELSE 'Stated in the ad' END AS pay_stated,
       coalesce(j.posted_on, j.ad_updated, j.first_seen::date) AS posted, j.ad_updated,
       CASE WHEN coalesce(j.description, '') = '' THEN 'Title and place only: open the ad' ELSE 'Full ad read' END AS details, j.posted_on, j.closes_on, j.first_seen, j.last_seen, j.removed_at, j.search,
       (j.removed_at IS NULL AND j.last_seen > now() - CASE WHEN c.status = 'skipped' THEN interval '30 days' ELSE interval '7 days' END   -- skipped: list read by hand
       
        AND (j.closes_on IS NULL OR j.closes_on >= (now() AT TIME ZONE 'Australia/Perth')::date)) AS live
FROM job j JOIN company c ON c.slug = j.company_slug WHERE j.mining_related;
DROP VIEW IF EXISTS v_source;
CREATE VIEW v_source AS
SELECT c.name AS company, c.kind AS employer_type, c.careers_url, c.platform, c.status AS source_status, c.note, r.finished_at, r.status AS last_result, r.listed, r.added,
       r.changed, r.removed, r.failed, r.message, (SELECT count(*) FROM v_job v WHERE v.company_slug = c.slug AND v.live) AS live_jobs
FROM company c LEFT JOIN LATERAL (SELECT * FROM load_run r WHERE r.company_slug = c.slug AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1) r ON true;
