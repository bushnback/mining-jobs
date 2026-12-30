-- Mining jobs data model. Applied on every run; safe to repeat.
CREATE TABLE IF NOT EXISTS company (
  slug        text PRIMARY KEY,
  name        text NOT NULL,
  kind        text NOT NULL CHECK (kind IN ('Miner','Contractor','Equipment & services','Camp & facilities')),
  commodities text[] NOT NULL DEFAULT '{}',
  scope       text NOT NULL DEFAULT 'all' CHECK (scope IN ('all','mining')),  -- 'mining': keep only mining-related ads
  platform    text,
  careers_url text,
  status      text NOT NULL DEFAULT 'active' CHECK (status IN ('active','skipped')),
  note        text
);
CREATE TABLE IF NOT EXISTS mine_site (
  name text PRIMARY KEY, company_slug text REFERENCES company, state text, commodity text,
  lat double precision, lon double precision, aliases text[] NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS job (
  id             bigserial PRIMARY KEY,
  company_slug   text NOT NULL REFERENCES company,
  source_job_id  text NOT NULL,             -- the id the careers system uses
  requisition_id text,
  brand          text,                      -- hiring business when a site covers several (e.g. Barminco at Perenti)
  title          text NOT NULL,
  url            text NOT NULL,
  description    text,                      -- plain text
  -- as published
  location_raw text, category_raw text, employment_raw text, salary_raw text,
  posted_on date, closes_on date,
  -- derived by pipeline/enrich.py; can be rebuilt at any time from the columns above
  state text, place text, lat double precision, lon double precision, location_source text,
  mine_site text REFERENCES mine_site, commodity text, category text, seniority text,
  employment_type text, work_pattern text, roster text, setting text, entry_level boolean,
  -- pay: only what the ad states. pay_* as advertised; salary_* the same per year (hourly x 1,976 h, daily x 230 days)
  pay_unit text, pay_min numeric, pay_max numeric, salary_min numeric, salary_max numeric, pay_text text,
  subcategory text,
  mining_related boolean NOT NULL DEFAULT true,
  -- lifecycle
  first_seen timestamptz NOT NULL DEFAULT now(),
  last_seen  timestamptz NOT NULL DEFAULT now(),
  removed_at timestamptz,                   -- set when a COMPLETE listing no longer has the ad
  detail_at timestamptz,                    -- when the full ad was last read
  content_hash text NOT NULL,
  UNIQUE (company_slug, source_job_id)
);
ALTER TABLE job ADD COLUMN IF NOT EXISTS ad_updated date;   -- sitemap date, for ads we can only list from their link; not the posting date
CREATE INDEX IF NOT EXISTS job_live ON job (company_slug) WHERE removed_at IS NULL;
CREATE TABLE IF NOT EXISTS job_change (
  id bigserial PRIMARY KEY, job_id bigint NOT NULL REFERENCES job ON DELETE CASCADE,
  changed_at timestamptz NOT NULL DEFAULT now(), field text NOT NULL, old text, new text
);
CREATE TABLE IF NOT EXISTS load_run (
  id bigserial PRIMARY KEY, company_slug text NOT NULL REFERENCES company,
  started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
  status text NOT NULL DEFAULT 'running',   -- running / ok / partial / failed
  listed int, added int, changed int, removed int, failed int, message text
);
CREATE TABLE IF NOT EXISTS place (
  name text NOT NULL, state text NOT NULL, lat double precision NOT NULL, lon double precision NOT NULL,
  population int, PRIMARY KEY (name, state)
);
