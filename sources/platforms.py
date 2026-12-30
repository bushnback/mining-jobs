"""One loader per careers system. Each takes (client, cfg, known) and returns a Listing.

known = ids already stored with a description, so their ad pages are not fetched again (refreshed every few days by
pipeline/update.py leaving some out of the set). Such jobs come back as {"source_job_id": ..., "seen": True}.
Listing.complete is True only when the whole list was read: only then may missing ads be marked as removed.
"""
import csv
import json
from html import unescape as html_unescape
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import urljoin, unquote

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from pipeline.enrich import SWINGS
from .http import Blocked, Client
from .text import to_date, to_text


@dataclass
class Listing:
    jobs: list = field(default_factory=list)
    complete: bool = True
    failed: int = 0
    note: str = ""

    def fail(self, what, e):
        self.failed += 1
        self.note = f"{what}: {type(e).__name__} {e}"[:300]


AU = re.compile(r"\b(australia|WA|QLD|NSW|VIC|SA|TAS|NT|ACT|AU|western australia|queensland|new south wales|perth|brisbane|mackay|kalgoorlie|"
                r"moranbah|newman|pilbara|karratha|port hedland|townsville|mount isa|emerald|rockhampton|gladstone|weipa)\b")
AU_I = re.compile(AU.pattern, re.I)
ABROAD = re.compile(r"\b(usa|united states|canada|chile|peru|brazil|ghana|tanzania|guinea|botswana|zambia|south africa|india|indonesia|mongolia|"
                    r"philippines|china|singapore|sweden|finland|mexico|colombia|argentina|papua new guinea|png|mali|burkina faso|senegal|"
                    r"kazakhstan|turkey|germany|spain|poland|norway|united kingdom|malaysia|laos|suriname|dr congo|namibia|ecuador|new zealand|"
                    r"cote d'ivoire|c.te d.ivoire|serbia|austria|france|egypt|saudi arabia|oman|japan|korea|colorado|nevada|wyoming|indiana|"
                    r"illinois|alabama|virginia|new mexico|missouri|st\.? louis|ontario|quebec|british columbia)\b", re.I)


def is_au(loc: str | None, default: bool = True) -> bool:
    loc = loc or ""
    parts = [p.strip() for p in loc.split(";")[0].split(",")]
    codes = [p for p in parts[1:] if re.fullmatch(r"[A-Z]{2}", p)]
    if codes and codes[-1] not in ("AU", "WA", "SA", "NT"):          # "Maraba, PA, BR, 68501-000"
        return False
    if codes and codes[-1] == "AU":
        return True
    if loc.strip() == "NZ":
        return False
    if re.search(r"australia|, AU\b", loc, re.I):
        return True
    if ABROAD.search(loc) or re.search(r", (?!AU\b)[A-Z]{2},? ?\d*$", loc) and not AU.search(loc):
        return False
    return True if AU_I.search(loc) else default


def rmk(c: Client, cfg, known) -> Listing:
    """SuccessFactors career sites: /sitemal.xml is the complete job feed with full descriptions."""
    base = f"https://{cfg['host']}"
    raw = c.get(f"{base}/sitemal.xml").content
    out = Listing()
    ns = "{http://base.google.com/ns/1.0}"
    for it in ET.fromstring(raw).iter("item"):
        g = lambda k: (it.findtext(ns + k) or it.findtext(k) or "").strip()
        loc = g("location")
        if not is_au(loc, cfg.get("default_au", True)):
            continue
        title = re.sub(r"\s+", " ", g("title"))
        m = re.search(r"\s*\(([^()]*)\)$", title)         # the feed appends "(location)" to the title
        if m and (m[1].strip().lower() in loc.lower() or loc.lower().startswith(m[1].strip().lower()[:12])):
            title = title[:m.start()]
        jid = g("id") or g("guid")
        # g:expiration_date is only "today + 30 days"; the job page has the real dates and often a better location
        job = dict(source_job_id=jid, title=title, url=g("link"), description=to_text(g("description")),
                   location_raw=loc, category_raw=g("job_function") or None, brand=g("employer") or None)
        if jid in known:
            job.pop("location_raw")                       # keep the fuller one read from the page earlier
        else:
            try:
                page = c.get(job["url"]).text
                meta = {k: v for k, v in re.findall(r'<meta itemprop="(\w+)" content="([^"]*)"', page)}
                job["posted_on"], job["closes_on"] = to_date(meta.get("datePosted")), to_date(meta.get("validThrough"))
                body = to_text(page)
                extra = [m[1].strip() for k in ("Job Location/Region", "Job State/Province", "Work Location", "Location")
                         if (m := re.search(rf"(?m)^[ \t]*{k}:[ \t]*(\S.{{1,79}})$", body))]
                job["location_raw"] = "; ".join(dict.fromkeys([loc] + extra))
            except Blocked as e:
                out.fail(jid, e)
            except Exception as e:
                out.fail(jid, e)
        out.jobs.append(job)
    return out


def ld_job(page: str) -> dict | None:
    for m in re.finditer(r"<script[^>]*ld\+json[^>]*>(.*?)</script>", page, re.S):
        try:
            d = json.loads(m[1], strict=False)
        except ValueError:
            continue
        for x in (d if isinstance(d, list) else d.get("@graph", [d])):
            if isinstance(x, dict) and x.get("@type") == "JobPosting":
                return x
    return None


def ld_fields(d: dict) -> dict:
    locs, country = [], None
    jl = d.get("jobLocation") or []
    for l in jl if isinstance(jl, list) else [jl]:
        a = l.get("address") or {}
        if isinstance(a, str):
            locs.append(a); continue
        co = a.get("addressCountry"); co = co.get("name") if isinstance(co, dict) else co
        country = country or co
        locs.append(", ".join(dict.fromkeys(str(x) for x in (a.get("addressLocality"), a.get("addressRegion"), co) if x)))
    et = d.get("employmentType"); et = ", ".join(et) if isinstance(et, list) else et
    sal, bs = None, d.get("baseSalary")
    if isinstance(bs, dict):
        v = bs.get("value"); v = v if isinstance(v, dict) else {"value": v}
        lo, hi = v.get("minValue") or v.get("value"), v.get("maxValue") or v.get("value")
        if lo or hi:
            sal = f"${lo} - ${hi} per {str(v.get('unitText') or 'YEAR').lower()}"
    org = d.get("hiringOrganization"); ident = d.get("identifier")
    return dict(title=to_text(d.get("title")), description=to_text(d.get("description")), location_raw="; ".join(dict.fromkeys(filter(None, locs))),
                employment_raw=et, salary_raw=sal, posted_on=to_date(d.get("datePosted")), closes_on=to_date(d.get("validThrough")),
                category_raw=d.get("occupationalCategory") or d.get("industry"),
                brand=(org or {}).get("name") if isinstance(org, dict) else org,
                requisition_id=str(ident.get("value")) if isinstance(ident, dict) and ident.get("value") else None, _country=country)


STATE_SLUG = r"(wa|qld|nsw|sa|nt|vic|tas|act|western-australia|queensland|new-south-wales|south-australia|northern-territory|victoria|tasmania)"
UPPER = {"Hv", "Lv", "Fifo", "Dido", "It", "Ai", "Ug", "Hse", "Mc", "Hd", "Eoi", "Hr", "Wa", "Qld", "Nsw", "Nt", "Sa", "Chpp", "Rom", "Ndt", "Ot", "Ess", "Npi", "Mem", "Hseq", "Cctv"}
SWING = re.compile(r"(?<!Level )(?<!Grade )(?<!Stage )(?<!Class )(?<!Zone )\b([1-9]|1[0-9]|2[0-8]) ([1-9]|1[0-9]|2[0-1])\b(?! \d{1,2}\b)")


@lru_cache
def place_slugs():
    root = Path(__file__).parent.parent
    names = {"regional", "wa-regional", "qld-regional", "nsw-regional", "nt-regional", "sa-regional", "pilbara", "goldfields", "bowen-basin", "osborne-park", "cape-preston", "groote-eylandt"}
    with open(root / "config/mine_sites.csv") as f:
        for r in csv.DictReader(f):
            names |= {a for x in [r["name"]] + r["aliases"].split("|") for a in (x, x + " mine")}
    if (root / "data/AU.txt").exists():
        with open(root / "data/AU.txt") as f:
            for line in f:
                r = line.split("\t")
                if r[6] == "P":
                    names |= {r[1], r[1] + " cbd"}
    return {re.sub(r"[^a-z0-9]+", "-", n.lower()).strip("-") for n in names}


def from_link(jid, url):
    """Title and place from a Clinch job link: title-place-state-australia[-more places][-id]"""
    slug = re.sub(r"-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f-]+$", "", jid)
    m = re.match(rf"(.+?)-{STATE_SLUG}-australia(?:-|$)", slug)
    words, place, state = (m[1] if m else slug).split("-"), "", m[2] if m else None
    for n in range(min(4, len(words) - 1), 0, -1) if m else ():
        if "-".join(words[-n:]) in place_slugs():
            place, words = " ".join(words[-n:]).title(), words[:-n]
            break
    title = " ".join(w.upper() if w.capitalize() in UPPER else w.capitalize() for w in words)
    # links drop punctuation: "2 2 Roster" was 2:2 in the ad's title
    title = SWING.sub(lambda m: f"{m[1]}:{m[2]}" if (int(m[1]), int(m[2])) in SWINGS else m[0], title)
    st = (state.upper() if len(state) < 4 else state.replace("-", " ").title()) if state else None
    return dict(source_job_id=jid, title=title, url=url, location_raw=", ".join(filter(None, (place, st, "Australia"))), stub=True)


def sitemap_ld(c: Client, cfg, known) -> Listing:
    """Clinch / PageUp career pages and Phenom: job pages listed in the sitemap, each with JobPosting data."""
    base = f"https://{cfg['host']}"
    xml = c.get(base + cfg.get("sitemap", "/sitemap.xml")).text
    urls = [u.replace("&amp;", "&").strip() for u in re.findall(r"<loc>([^<]+)", xml)]
    urls = [u for u in urls if re.search(cfg.get("job_url", r"/jobs/(?!search)"), u)]
    if cfg.get("url_filter"):
        urls = [u for u in urls if re.search(cfg["url_filter"], u, re.I)]
    changed = {a.replace("&amp;", "&").strip(): to_date(b[:10]) for a, b in re.findall(r"<loc>([^<]+)</loc>\s*<lastmod>([^<]+)", xml)}
    stub = lambda jid, u: from_link(jid, u) | dict(ad_updated=changed.get(u))
    out, blocked = Listing(), False
    for u in dict.fromkeys(urls):
        jid = re.search(cfg.get("id_rx", r"/jobs/([^/?]+)"), u)[1][:200]
        if jid in known:
            out.jobs.append(dict(source_job_id=jid, seen=True)); continue
        if re.search(ABROAD.pattern.replace(" ", "-"), u.replace("%20", "-"), re.I) and "australia" not in u:
            continue
        if blocked:
            out.jobs.append(stub(jid, u)); continue
        try:
            d = ld_job(c.get(u).text)
            if not d:
                continue                                 # talent pools and info pages carry no JobPosting
            f = ld_fields(d); country = f.pop("_country")
            if not is_au(f"{f['location_raw']}", default=not country):
                continue
            out.jobs.append(dict(source_job_id=jid, url=u, **f))
        except Blocked as e:
            # the ad pages are closed to us, but the public sitemap still names the job and its place: list those, linked to the ad
            blocked = True; out.fail(u, e); out.jobs.append(stub(jid, u))
        except Exception as e:
            out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(u, e)
    return out


def workday(c: Client, cfg, known) -> Listing:
    root = f"https://{cfg['host']}/wday/cxs/{cfg['tenant']}/{cfg['site']}"
    ask = lambda facets, off: c.post(f"{root}/jobs", json={"appliedFacets": facets, "limit": 20, "offset": off, "searchText": ""}).json()
    first = ask({}, 0)
    facets, want = {}, cfg.get("facet", r"^Australia$")

    def walk(fs, param):
        for f in fs:
            p = f.get("facetParameter") or param
            if f.get("id") and re.search(want, f.get("descriptor", "")):
                facets.setdefault(p, []).append(f["id"])
            walk(f.get("values") or [], p)
    walk(first.get("facets") or [], None)
    if len(facets) > 1:                                  # one country filter is enough
        k = next(iter(facets)); facets = {k: facets[k]}
    page = ask(facets, 0) if facets else first
    total, posts, off = page["total"], list(page["jobPostings"]), 20
    while off < total:
        posts += ask(facets, off)["jobPostings"]; off += 20
    out = Listing(complete=len(posts) >= total, note=f"filter={list(facets)}")
    stopped = False
    for p in posts:
        path = p.get("externalPath")
        if not path:
            continue
        jid = path.rsplit("_", 1)[-1]
        if jid in known:
            out.jobs.append(dict(source_job_id=jid, seen=True)); continue
        if not facets and not is_au(p.get("locationsText")):
            continue
        if stopped:                                      # new ads wait for the next update
            continue
        try:
            j = c.get(root + path).json()["jobPostingInfo"]
            country = (j.get("country") or {}).get("descriptor") or ""
            if not facets and country and country != "Australia":
                continue
            locs = [j.get("location")] + (j.get("additionalLocations") or [])
            out.jobs.append(dict(source_job_id=jid, requisition_id=j.get("jobReqId"), title=j["title"], url=j.get("externalUrl"),
                                 description=to_text(j.get("jobDescription")), location_raw="; ".join(filter(None, locs)),
                                 employment_raw=j.get("timeType"), posted_on=to_date(j.get("startDate") or j.get("postedOn")),
                                 closes_on=to_date(j.get("endDate"))))
        except Blocked as e:
            out.complete = False; stopped = True; out.fail(path, e)
        except Exception as e:
            out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(path, e)
    return out


def smartrecruiters(c: Client, cfg, known) -> Listing:
    root = f"https://api.smartrecruiters.com/v1/companies/{cfg['company']}/postings"
    rows, off, total = [], 0, 1
    while off < total:
        d = c.get(f"{root}?country=au&limit=100&offset={off}").json()
        rows += d["content"]; total = d["totalFound"]; off += 100
    out = Listing(complete=len(rows) >= total)
    for r in rows:
        if cfg.get("filter") and not re.search(cfg["filter"], json.dumps(r), re.I):
            continue
        if r["id"] in known:
            out.jobs.append(dict(source_job_id=r["id"], seen=True)); continue
        try:
            d = c.get(f"{root}/{r['id']}").json(); s = (d.get("jobAd") or {}).get("sections") or {}
            L = r.get("location") or {}
            out.jobs.append(dict(
                source_job_id=r["id"], requisition_id=r.get("refNumber"), title=r["name"], url=d.get("postingUrl") or d.get("applyUrl"),
                description="\n\n".join(filter(None, (to_text((s.get(k) or {}).get("text")) for k in ("jobDescription", "qualifications", "additionalInformation")))),
                location_raw="; ".join(filter(None, (L.get("fullLocation"), L.get("address")))),
                category_raw=(r.get("function") or {}).get("label"), employment_raw=(r.get("typeOfEmployment") or {}).get("label"),
                posted_on=to_date(r.get("releasedDate"))))
        except Blocked:
            raise
        except Exception as e:
            out.jobs.append(dict(source_job_id=r["id"], seen=True)); out.fail(r["id"], e)
    return out


def oracle(c: Client, cfg, known) -> Listing:
    api = f"https://{cfg['host']}/hcmRestApi/resources/latest"
    rows, off, total = [], 0, 1
    while off < total:
        d = c.get(f"{api}/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations"
                  f"&finder=findReqs;siteNumber={cfg['site']},limit=25,offset={off},sortBy=POSTING_DATES_DESC").json()["items"][0]
        rows += d["requisitionList"]; total = d["TotalJobsCount"]; off += 25
    out = Listing(complete=len(rows) >= total)
    for r in rows:
        if (r.get("PrimaryLocationCountry") or "AU") != "AU":
            continue
        jid = str(r["Id"])
        if jid in known:
            out.jobs.append(dict(source_job_id=jid, seen=True)); continue
        try:
            d = c.get(f'{api}/recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder=ById;Id="{jid}",siteNumber={cfg["site"]}').json()["items"][0]
            text = "\n\n".join(filter(None, (to_text(d.get(k)) for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr"))))
            out.jobs.append(dict(source_job_id=jid, title=r["Title"], url=f"https://{cfg['host']}/hcmUI/CandidateExperience/en/sites/{cfg['site']}/job/{jid}",
                                 description=text or r.get("ShortDescriptionStr"), location_raw=r.get("PrimaryLocation"), category_raw=d.get("Category"),
                                 employment_raw=d.get("JobSchedule"), posted_on=to_date(r.get("PostedDate")), closes_on=to_date(r.get("PostingEndDate"))))
        except Exception as e:
            out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(jid, e)
    return out


def elmo(c: Client, cfg, known) -> Listing:
    base = f"https://{cfg['host']}"
    out, page, seen = Listing(), 1, set()
    while page < 20:
        t = HTMLParser(c.get(f"{base}/careers/{cfg['portal']}/jobs" + (f"?page={page}" if page > 1 else "")).text)
        new = 0
        for li in t.css("li.list-group-item"):
            a = li.css_first("a[href*='job/view']")
            if not a:
                continue
            jid = a.attributes["href"].rsplit("/", 1)[-1]
            if jid in seen:
                continue
            seen.add(jid); new += 1
            info = {}
            for row in li.css("div.row div.row"):
                icon = row.css_first("[class*=glyphicon-]"); val = row.css_first(".col-md-10")
                if icon and val:
                    info[icon.attributes["class"].split("glyphicon-")[-1].split()[0]] = re.sub(r"\s+", " ", val.text()).strip()
            url = urljoin(base, a.attributes["href"])
            if jid in known:
                out.jobs.append(dict(source_job_id=jid, seen=True)); continue
            try:
                d = HTMLParser(c.get(url).text)
                blocks = [n for n in d.css(".rt-editor, .job-description, .break_word") if len(n.text()) > 200]
                body = max(blocks, key=lambda n: len(n.text())).html if blocks else (d.css_first("body").html if d.css_first("body") else "")
                out.jobs.append(dict(source_job_id=jid, title=re.sub(r"\s+", " ", a.text()).strip(), url=url, description=to_text(body),
                                     location_raw=info.get("map-marker"), employment_raw=info.get("pencil"), closes_on=to_date(info.get("calendar"))))
            except Exception as e:
                out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(url, e)
        if not new:
            break
        page += 1
    return out


def pageup(c: Client, cfg, known) -> Listing:
    """Classic PageUp listing pages."""
    base = cfg["listing"]
    out, page, seen = Listing(), 1, set()
    while page < 40:
        t = HTMLParser(c.get(f"{base}?page={page}&page-items=100").text)
        links = [a for a in t.css("a.job-link, a[href*='/job/']") if re.search(r"/job/(\d+)", a.attributes.get("href") or "")]
        new = 0
        for a in links:
            jid = re.search(r"/job/(\d+)", a.attributes["href"])[1]
            if jid in seen:
                continue
            seen.add(jid); new += 1
            if jid in known:
                out.jobs.append(dict(source_job_id=jid, seen=True)); continue
            url = urljoin(base, a.attributes["href"])
            try:
                d = HTMLParser(c.get(url).text)
                f = lambda s: re.sub(r"\s+", " ", d.css_first(s).text()).strip() if d.css_first(s) else None
                body = d.css_first("#job-details") or d.css_first("#job-content") or d.css_first("#content") or d.body
                loc = f(".location")
                if not is_au(loc):
                    continue
                out.jobs.append(dict(source_job_id=jid, title=f("#job-content h2") or f("h2") or a.text().strip(), url=url, description=to_text(body.html),
                                     location_raw=loc, category_raw=f(".categories"), employment_raw=f(".work-type"),
                                     posted_on=to_date(f(".open-date time") or f(".open-date")), closes_on=to_date(f(".close-date time") or f(".close-date"))))
            except Exception as e:
                out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(url, e)
        if not new:
            break
        page += 1
    return out


def glencore(c: Client, cfg, known) -> Listing:
    crit = "%7B%22country%22:%5B%22Australia%22%5D%7D"
    rows, off, total = [], 0, 1
    while off < total:
        d = c.get(f"https://www.glencore.com/.rest/api/v2/careers/?locale=en&sortBy=title-asc&offset={off}&limit=100&searchCriteria={crit}&keyword=").json()
        rows += d["data"]; total = d["totalResults"]; off += 100
    out = Listing(complete=len(rows) >= total)
    for r in rows:
        hl = " | ".join(r.get("highlights") or [])
        out.jobs.append(dict(source_job_id=str(r["jobId"]), title=to_text(r["title"]), url=r.get("url") or r.get("applyUrl") or r.get("applicationUrl") or r.get("link")
                             or "https://www.glencore.com/en/careers/jobs", description=(hl + "\n\n" + to_text(r.get("description"))).strip(),
                             location_raw=", ".join(filter(None, (r.get("city"), r.get("region"), r.get("country")))),
                             category_raw=r.get("category") or r.get("function"), employment_raw=r.get("contractType") or r.get("employmentType"),
                             posted_on=to_date(r.get("startDate") or r.get("postedDate") or r.get("publishDate")), closes_on=to_date(r.get("endDate") or r.get("closingDate")),
                             brand=r.get("company") or r.get("businessUnit")))
    return out


def fortescue(c: Client, cfg, known) -> Listing:
    """The jobs page and the home page's featured jobs are plain links; each job page embeds its data as JSON."""
    base = "https://careers.fortescue.com"
    listing = c.get(f"{base}/en/jobs").text
    paths = dict.fromkeys(re.findall(r"/en/jobs/[\w%,.-]+-jobId_\d+", listing + c.get(f"{base}/en").text))
    out = Listing(complete=bool(re.search(r"AVAILABLE\s+JOBS", to_text(listing), re.I)) or bool(paths))
    for path in paths:
        jid = path.rsplit("_", 1)[-1]
        if jid in known:
            out.jobs.append(dict(source_job_id=jid, seen=True)); continue
        try:
            m = re.search(r"__NEXT_DATA__[^>]*>(.*?)</script>", c.get(base + path).text, re.S)
            i = m[1].find('"jobDetails":')
            d = json.JSONDecoder(strict=False).raw_decode(m[1], i + len('"jobDetails":'))[0] if i > 0 else None
            if not d or not d.get("title"):
                continue
            text = to_text(d.get("description"))
            wl = re.search(r"Work Location:\s*([^\n]+)", text)
            loc = "; ".join(filter(None, ((wl[1].strip() if wl else None), *[str(d[k]) for k in d if re.search("location|site|country", k, re.I) and isinstance(d[k], str)])))
            if not is_au(loc):
                continue
            out.jobs.append(dict(source_job_id=jid, title=d["title"], url=base + path, description=text, location_raw=loc,
                                 category_raw=next((d[k] for k in d if re.search("categor|function", k, re.I) and isinstance(d[k], str)), None),
                                 posted_on=to_date(d.get("createdDateTime"))))
        except Exception as e:
            out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(path, e)
    return out


def golding(c: Client, cfg, known) -> Listing:
    base = "https://jobs.golding.com.au/careers/jobs.pma/"
    t = HTMLParser(c.get(base + "default.html").text)
    out = Listing()
    for rec in t.css(".JobRecord"):
        a = rec.css_first("a[href*=jobid]"); jid = re.search(r"jobid=(\d+)", a.attributes["href"])[1]
        txt = lambda s: re.sub(r"\s+", " ", rec.css_first(s).text()).strip() if rec.css_first(s) else ""
        if jid in known:
            out.jobs.append(dict(source_job_id=jid, seen=True)); continue
        url = f"{base}PreviewJob?OpenPage&jobid={jid}"
        try:
            d = HTMLParser(c.get(url).text); jt = txt(".JobType").split(" - ", 1)
            parts = [d.css_first(s) for s in (".JobTeaserPreview", ".JobDetailPreview")]
            m = re.search(r"\d\d/\d\d/\d{4}", txt(".JobDate"))
            out.jobs.append(dict(source_job_id=jid, title=a.text().strip(), url=url, description="\n\n".join(to_text(x.html) for x in parts if x),
                                 location_raw=jt[1] if len(jt) > 1 else None, employment_raw=jt[0], closes_on=to_date(m[0]) if m else None))
        except Exception as e:
            out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(url, e)
    return out


def livehire(c: Client, cfg, known) -> Listing:
    page = c.get(f"https://www.livehire.com/widgets/job-listings/{cfg['company']}").text
    out = Listing(); m = re.search(r"Showing\s+(\d+)\s+of\s+(\d+)", to_text(page))
    out.complete = bool(m and m[1] == m[2])
    for path in dict.fromkeys(re.findall(rf"/careers/{cfg['company']}/job/\w+/\w+/[\w-]+", page)):
        jid = path.split("/")[4]
        if jid in known:
            out.jobs.append(dict(source_job_id=jid, seen=True)); continue
        url = "https://www.livehire.com" + path
        try:
            html = c.get(url).text; d = ld_job(html)
            f = ld_fields(d); f.pop("_country")
            m = re.search(r"Category:\s*([^\n]+)", to_text(html))
            f["category_raw"] = f["category_raw"] or (m[1] if m else None)
            out.jobs.append(dict(source_job_id=jid, url=url, **f))
        except Exception as e:
            out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(url, e)
    return out


def sr_page(c: Client, cfg, known) -> Listing:
    """SmartRecruiters' public careers page (its API host disallows robots, the public pages do not). Search results
    can be cut off, so this never claims a complete list: jobs no longer seen simply age out after 7 days."""
    paths = {}
    for word in cfg["searches"]:
        page = c.get(f"https://careers.smartrecruiters.com/{cfg['company']}?search={word}").text
        for m in re.finditer(rf"https://jobs\.smartrecruiters\.com/{cfg['company']}/(\d+)-[^\"?]+", page):
            paths[m[1]] = m[0]
    out = Listing(complete=False, note="public search pages")
    for jid, url in paths.items():
        if jid in known:
            out.jobs.append(dict(source_job_id=jid, seen=True)); continue
        try:
            page = c.get(url).text; t = HTMLParser(page)
            meta = dict(re.findall(r'<meta itemprop="(\w+)" content="([^"]*)"', page))
            loc = ", ".join(filter(None, (meta.get("streetAddress"), meta.get("addressLocality"), meta.get("addressRegion"), meta.get("addressCountry"))))
            sp = t.css_first("spl-job-location")
            loc = loc or (sp.attributes.get("formattedaddress") if sp else "") or ""
            if not is_au(loc, default=False):
                continue
            body = t.css_first("[itemprop=description]") or t.css_first("main") or t.body
            h1 = t.css_first("h1.job-title") or t.css_first("h1[itemprop=title]")
            et = t.css_first("[itemprop=employmentType]")
            out.jobs.append(dict(source_job_id=jid, title=h1.text().strip(), url=url, description=to_text(body.html), location_raw=loc,
                                 employment_raw=et.text().strip() if et else None, posted_on=to_date(meta.get("datePosted")), closes_on=to_date(meta.get("validThrough"))))
        except Exception as e:
            out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(url, e)
    return out


def links(c: Client, cfg, known) -> Listing:
    """Simple careers pages: list page(s) linking to one page per job. Uses JobPosting data when the page has it, else the page text between
    cfg['start'] and cfg['end'] (regular expressions). cfg['step'] pages through the list with cfg['offset'] as the parameter name."""
    out, urls, off = Listing(), [], 0
    while off < 2000:
        page = cfg["page"] + (f"&{cfg['offset']}={off}" if cfg.get("step") and off else "")
        found = [urljoin(page, u.replace("&amp;", "&")) for u in re.findall(r'href="([^"]+)"', c.get(page).text)]
        new = [u for u in dict.fromkeys(found) if re.search(cfg["link"], u) and u not in urls]
        urls += new
        if not cfg.get("step") or not new:
            break
        off += cfg["step"]
    for u in urls:
        jid = re.search(cfg["id"], u)[1][:200]
        if jid in known:
            out.jobs.append(dict(source_job_id=jid, seen=True)); continue
        try:
            html = c.get(u).text
            d = None if cfg.get("page_text") else ld_job(html)
            if d:
                f = ld_fields(d); f.pop("_country")
            else:
                t = HTMLParser(html)
                for n in t.css("script, style, nav, header, footer, form"):
                    n.decompose()
                text = to_text(t.body.html)
                h = t.css_first(cfg.get("title", "h1"))
                title = re.sub(r"\s+", " ", h.text()).strip() if h else ""
                if cfg.get("start") and (m := re.search(cfg["start"], text)):
                    text = text[m.start():]
                if cfg.get("end") and (m := re.search(cfg["end"], text)):
                    text = text[:m.start()]
                g = lambda k: (m[1].strip() if (m := re.search(cfg[k], text)) else None) if cfg.get(k) else None
                f = dict(title=title, description=text, location_raw=g("loc") or cfg.get("default_loc"), posted_on=to_date(g("posted")), employment_raw=g("type"))
            if cfg.get("title_cut"):
                f["title"] = re.sub(cfg["title_cut"], "", f["title"])
            if cfg.get("title_as"):
                f["title"] = cfg["title_as"].format(f["title"])
            if f["title"] and is_au(f.get("location_raw")):
                out.jobs.append(dict(source_job_id=jid, url=u, **f))
        except Blocked as e:
            out.complete = False; out.fail(u, e); break
        except Exception as e:
            out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(u, e)
    return out


def taleo(c: Client, cfg, known) -> Listing:
    """Taleo Enterprise: the sitemap lists the jobs; the job page carries its fields in one '!|!'-separated, URL-encoded value."""
    base = f"https://{cfg['host']}/careersection"
    ids = list(dict.fromkeys(re.findall(r"job=(\w+)", c.get(f"{base}/sitemap.jss?portalCode={cfg['portal']}&lang=en").text)))
    out = Listing()
    for jid in ids:
        if jid in known:
            out.jobs.append(dict(source_job_id=jid, seen=True)); continue
        u = f"{base}/{cfg['portal']}/jobdetail.ftl?job={jid}&lang=en"
        try:
            m = re.search(r'initialHistory"[^>]*value="([^"]*)"', c.get(u).text)
            v = [x.replace("\\:", ":") for x in unquote(html_unescape(m[1])).split("!|!")] if m else []
            i = v.index(jid, 10)
            body = [x[3:] for x in v if x.startswith("!*!")]
            loc = next((x for x in v[i + 1:i + 14] if re.match(r"[A-Z][\w &]+-[A-Z]", x) and len(x) < 90), None)
            typ = next((x for x in v[i + 1:i + 24] if x in ("Full-time", "Part-time", "Casual", "Contract")), None)
            if is_au(loc):
                out.jobs.append(dict(source_job_id=jid, title=v[i - 1], url=u, description="\n\n".join(map(to_text, body)), location_raw=loc, employment_raw=typ))
        except Blocked as e:
            out.complete = False; out.fail(u, e); break
        except Exception as e:
            out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(u, e)
    return out


def datakiosk(c: Client, cfg, known) -> Listing:
    t = HTMLParser(c.get(cfg["page"]).text)
    out = Listing()
    for a in t.css("li.job-list > a[href*='careers_job.aspx']"):
        if not a.css_first(".inner-list"):
            continue                                     # the same job again, for the grid view
        u = urljoin(cfg["page"], a.attributes["href"])
        jid = re.search(r"(?i)[?&]guid=([\w-]+)", u)[1]
        if jid in known:
            out.jobs.append(dict(source_job_id=jid, seen=True)); continue
        v = [re.sub(r"\s+", " ", s.text()).strip() for s in a.css("span")] + ["", ""]
        try:
            d = HTMLParser(c.get(u).text)
            for n in d.css("script, style, form"):
                n.decompose()
            m = re.search(r"Post Date\s*:\s*(\d{4}-\d\d-\d\d)", a.parent.text())
            out.jobs.append(dict(source_job_id=jid, title=v[0], url=u, location_raw=v[1], employment_raw=v[2].replace("FullTime", "Full time"),
                                 description=to_text(d.body.html).replace("[BULLET_POINT] -->", ""), posted_on=to_date(m[1]) if m else None))
        except Blocked as e:
            out.complete = False; out.fail(u, e); break
        except Exception as e:
            out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(u, e)
    return out


def martian(c: Client, cfg, known) -> Listing:
    """MyRecruitment+ job boards (Martian Logic): the board's own search; the full ad opens only in the application form, so the summary is kept."""
    out, page, n = Listing(), 1, 0
    while True:
        d = c.get(f"https://{cfg['host']}/api/search?clientCode={cfg['client']}&page={page}&filter=&systemFilter=").json()
        for j in d["jobAds"]:
            n += 1
            if not is_au(j.get("location"), default=False) and not re.search(r"Western Australia|Queensland|New South Wales|Victoria|South Australia|Northern Territory|Tasmania", j.get("location") or ""):
                continue
            out.jobs.append(dict(source_job_id=str(j["id"]), title=j["title"], url=f"https://form.myrecruitmentplus.com/applicationform?jobAdId={j['id']}",
                                 description=to_text(j.get("description")), location_raw=(j.get("location") or "").replace(" | ", ", "),
                                 employment_raw=j.get("type"), category_raw=j.get("classification"), salary_raw=j.get("pay") or None,
                                 closes_on=datetime.fromtimestamp(j["closeDate"], timezone.utc).date() if j.get("closeDate") else None))
        if n >= d["total"] or not d["jobAds"]:
            break
        page += 1
    out.complete = n >= d["total"]
    return out


def jobadder(c: Client, cfg, known) -> Listing:
    """JobAdder's job widget, as embedded in the company's own page (its robots.txt allows /widgets/v1/)."""
    ask = lambda what, q: (lambda t: json.loads(t[t.index("(") + 1:t.rindex(")")]))(c.get(f"https://apps.jobadder.com/widgets/v1/Jobs/{what}?key={cfg['key']}&{q}&callback=x").text)
    out, page, seen = Listing(), 1, set()
    while page < 30:
        jobs = HTMLParser(ask("RenderJobList", f"jobsPerPage=100&pageNumber={page}&showDatePosted=true&showClassifications=true")).css(".job")
        new = 0
        for n in jobs:
            a = n.css_first("a[data-job-id]"); jid = a.attributes["data-job-id"]
            if jid in seen:
                continue
            seen.add(jid); new += 1
            if jid in known:
                out.jobs.append(dict(source_job_id=jid, seen=True)); continue
            tags = [re.sub(r"\s+", " ", x.text()).strip() for x in n.css(".classifications li")]
            try:
                d = HTMLParser(ask("RenderJobDetails", f"jobID={jid}&showBulletPoints=true"))
                body = "\n\n".join(to_text(x.html) for x in d.css(".bullet-points, .description"))
                date = n.css_first(".date-posted")
                out.jobs.append(dict(source_job_id=jid, title=a.text().strip(), url=f"{cfg['page']}?ja-job={jid}", description=body, location_raw=cfg.get("loc"),
                                     category_raw=" / ".join(tags[:2]) or None, employment_raw=next((t for t in tags if re.search(r"permanent|contract|casual|time", t, re.I)), None),
                                     posted_on=to_date(date.text()) if date else None))
            except Blocked as e:
                out.complete = False; out.fail(jid, e); return out
            except Exception as e:
                out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(jid, e)
        if new < 100:
            break
        page += 1
    return out


def bigredsky(c: Client, cfg, known) -> Listing:
    """BigRedSky job boards: one table of closing date, title, division and location, and a plain page per ad."""
    base, out = f"https://{cfg['host']}", Listing()
    for row in HTMLParser(c.get(base + cfg["list"]).text).css("tr.evenrow, tr.oddrow"):
        a = row.css_first("a[href*=AdvertID]")
        if not a:
            continue
        jid = re.search(r"AdvertID=(\d+)", a.attributes["href"])[1]
        if jid in known:
            out.jobs.append(dict(source_job_id=jid, seen=True)); continue
        cells = [re.sub(r"\s+", " ", x.text()).strip() for x in row.css("td")]
        url = f"{base}/page.php?pageID=160&windowUID=0&AdvertID={jid}"
        try:
            text = to_text(re.sub(r"(?s)<!--.*?-->|<(script|style|head)\b.*?</\1>", " ", c.get(url).text))
            text = re.split(r"Closing date:\s*[\d/]*", text, maxsplit=1)[-1].strip()       # drop the menu above the ad
            out.jobs.append(dict(source_job_id=jid, title=a.text().strip(), url=url, description=text, location_raw=cells[-1], closes_on=to_date(cells[0])))
        except Blocked as e:
            out.complete = False; out.fail(jid, e); return out
        except Exception as e:
            out.jobs.append(dict(source_job_id=jid, seen=True)); out.fail(jid, e)
    if not out.jobs:
        out.complete = False                             # an empty table more likely means the page changed
    return out


def dayforce(c: Client, cfg, known) -> Listing:
    """Dayforce candidate portals: the same anonymous search request the public page makes."""
    base, out, start, seen = "https://jobs.dayforcehcm.com", Listing(), 0, set()
    page = f"{base}/en-AU/{cfg['client']}/{cfg['board']}"
    c.get(page)
    tok = c.get(base + "/api/auth/csrf").json()["csrfToken"]
    while start < 2000:
        d = c.post(f"{base}/api/geo/{cfg['client']}/jobposting/search", headers={"X-CSRF-TOKEN": tok},
                   json=dict(clientNamespace=cfg["client"], jobBoardCode=cfg["board"], cultureCode="en-AU", distanceUnit=0, paginationStart=start)).json()
        rows = [j for j in d["jobPostings"] if j["jobPostingId"] not in seen]
        for j in rows:
            seen.add(j["jobPostingId"]); jid = str(j["jobPostingId"]); locs = j.get("postingLocations") or []
            if locs and not any(x.get("isoCountryCode") == "AU" for x in locs):
                continue
            out.jobs.append(dict(source_job_id=jid, title=j["jobTitle"].strip(), url=f"{page}/jobs/{jid}", description=to_text((j.get("jobDescription") or "").replace("\n", "<br>")),
                                 location_raw="; ".join(x["formattedAddress"] for x in locs if x.get("isoCountryCode") == "AU") or None,
                                 posted_on=to_date((j.get("postingStartTimestampUTC") or "")[:10]), closes_on=to_date((j.get("postingExpiryTimestampUTC") or "")[:10])))
        if not rows:
            break
        start += len(rows)
    return out
