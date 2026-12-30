"""Work out location, mine site, pay, roster, work pattern, contract type and category from what an ad says.
Nothing is guessed: a value the ad does not support stays empty ("Not stated" on the dashboards)."""
import csv
import re
from pathlib import Path

CFG = Path(__file__).resolve().parents[1] / "config"
STATES = {"western australia": "WA", "queensland": "QLD", "new south wales": "NSW", "south australia": "SA", "northern territory": "NT",
          "victoria": "VIC", "tasmania": "TAS", "australian capital territory": "ACT"}
ABBR = ("WA", "QLD", "NSW", "SA", "NT", "VIC", "TAS", "ACT")
CITIES = {"Perth", "Brisbane", "Sydney", "Melbourne", "Adelaide", "Darwin", "Hobart", "Canberra", "Newcastle", "Gold Coast", "Wollongong"}
SUBURBS = {"West Perth": "Perth", "Subiaco": "Perth", "East Perth": "Perth", "Osborne Park": "Perth", "Perth Airport": "Perth", "Perth CBD": "Perth",
           "South Perth": "Perth", "Welshpool": "Perth", "Belmont": "Perth", "Henderson": "Perth", "Guildford": "Perth", "South Guildford": "Perth",
           "Hazelmere": "Perth", "Forrestfield": "Perth", "Bibra Lake": "Perth", "Kewdale": "Perth", "Canning Vale": "Perth", "Burswood": "Perth",
           "Brisbane City": "Brisbane", "Brisbane CBD": "Brisbane", "South Brisbane": "Brisbane", "Milton": "Brisbane", "Archerfield": "Brisbane",
           "Rocklea": "Brisbane", "Eagle Farm": "Brisbane", "Fortitude Valley": "Brisbane", "Perth Workshop": "Perth", "Perth City": "Perth",
           "Kalgoorlie-Boulder": "Kalgoorlie", "Wangara": "Perth", "Balcatta": "Perth", "Balcatta Support Centre": "Perth", "Balcatta Support": "Perth",
           "Guildford PDC": "Perth", "Seven Hills": "Sydney", "Fairfield": "Sydney", "Sherwood": "Brisbane", "Mayfield": "Newcastle"}


def rows(name):
    with open(CFG / name, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def word(s):
    return re.compile(r"(?<![\w-])" + re.escape(s).replace(r"\ ", r"[ \-]+") + r"(?![\w])")


MINES = [dict(r, lat=float(r["lat"]), lon=float(r["lon"]), rx=[word(a) for a in r["aliases"].split("|") if a]) for r in rows("mine_sites.csv")]
REGIONS = [dict(r, lat=float(r["lat"]), lon=float(r["lon"]), rx=[word(a) for a in r["aliases"].split("|") if a]) for r in rows("regions.csv")]
RULES = [(r["category"], r["subcategory"], re.compile(r["pattern"], re.I)) for r in rows("category_rules.csv")]
PLACES: dict[str, list] = {}      # lower-case name -> [(name, state, lat, lon, population)]; filled by load_places()


def load_places(conn):
    PLACES.clear()
    vague = {a.lower() for r in REGIONS for a in r["aliases"].split("|")} | {"australia", "head", "perth airport"}
    for n, s, la, lo, p in conn.execute("SELECT name, state, lat, lon, coalesce(population, 0) FROM place"):
        if n.lower() not in vague:
            PLACES.setdefault(n.lower(), []).append((n, s, la, lo, p))


# ---- location
def find_state(text):
    for m in re.finditer(r"\b(Western Australia|Queensland|New South Wales|South Australia|Northern Territory|Victoria|Tasmania)\b", text or "", re.I):
        return STATES[m[1].lower()]
    m = re.search(r"(?<![\w.])(WA|QLD|Qld|NSW|NT|VIC|TAS|SA|ACT)(?![\w])", text or "")
    return m[1].upper() if m else None


def find_place(text, state):
    """A town named in a location field or title. Only names of real towns; the state must agree when known."""
    best = None
    for part in re.split(r"[;,/|()]| - | – |\band\b|&", text or ""):
        p = re.sub(r"\s+", " ", re.sub(r"\b([Oo]ffice|Workshop|Facility|Precinct|Region|CBD|Australia|AU|WA|QLD|NSW|SA|NT|VIC|TAS|ACT|\d{4})\b", " ", part)).strip(" .-")
        if len(p) < 3:
            continue
        for k, v in SUBURBS.items():
            if p.lower() == k.lower():
                p = v
        p = re.sub(r"(?i)^mt\.? ", "Mount ", p)
        c = [x for x in PLACES.get(p.lower(), []) if not state or x[1] == state]
        if c:
            x = max(c, key=lambda q: q[4])
            if not state and x[4] < 3000 and len({q[1] for q in c}) > 1:
                continue
            if best is None:
                best = x
    if best and best[4] < 0:                             # a suburb: use its city when close (about 40 km)
        for city in CITIES:
            for q in PLACES.get(city.lower(), []):
                if q[1] == best[1] and q[4] > 50000 and abs(q[2] - best[2]) < 0.4 and abs(q[3] - best[3]) < 0.45:
                    return q
    return best


def find_mine(texts, company, state, weak=""):
    """Mine named in the location or title; failing that, the only mine of this company named in the ad text."""
    def hits(t, own_only):
        out = []
        for m in MINES:
            if state and m["state"] != state or own_only and m["company_slug"] != company["slug"]:
                continue
            pos = [x.start() for rx in m["rx"] if (x := rx.search(t))]
            if pos:
                out.append((min(pos), -max(len(a) for a in m["aliases"].split("|") if a in t or True), m))
        return [m for *_, m in sorted(out, key=lambda x: x[:2])]
    miner = company["kind"] == "Miner"
    for t in texts:
        h = hits(t or "", miner)
        own = [m for m in h if m["company_slug"] == company["slug"]]
        if own or h:
            return (own or h)[0]
    if weak:
        h = hits(weak, miner)
        if len(h) == 1:
            return h[0]
    return None


def locate(title, loc, desc, company):
    loc = re.sub(r"\b(Perth|Brisbane|Sydney|Melbourne|Adelaide) Metro(politan)?\b", r"\1", loc or "", flags=re.I)     # not the Metropolitan mine
    desc = re.sub(r"Solomon Islands?", "", desc)         # not Fortescue's Solomon mine
    if company.get("head_office") and (not loc or company["head_office"] in loc) and not desc:
        loc = company["head_office_state"] + ", Australia"      # lists mine jobs under its head office or without a place: only the state is certain
    line = re.search(r"(?im)^[-• ]*(?:work |job |site )?location\s*[:|]\s*(.{3,90})$", desc)
    line = line[1] if line else ""
    state = find_state(loc) or find_state(title) or find_state(line)
    if re.fullmatch(r"\W*(WA|QLD|NSW|SA|NT|VIC|TAS)\W+(AU|Australia)?\W*", loc) and find_state(title):
        state = find_state(title)                       # "Offsider NSW" filed under the head office's state
    place, known = find_place(loc, state), state
    miner = company["kind"] == "Miner"
    if not state:                                       # many towns share a name: prefer the states where this company has mines
        home = sorted({m["state"] for m in MINES if m["company_slug"] == company["slug"]})
        place = next((p for p in (find_place(loc, h) for h in home) if p), place)
        if place:
            state = place[1]
    if not miner:
        known = state                                   # contractors' ads often mention mines elsewhere: keep to the town's state
    in_city = bool(place and place[0] in CITIES)
    fly = work_pattern(title, desc)
    # a swing roster or FIFO means the job is at a mine even when the ad is listed under the departure city
    ros = roster(title, desc)
    on_site = "FIFO" in fly or fly == "DIDO" or bool(ros and re.match(r"(8:6|7:7|14:|15:|2:1|2:2|3:1|1:1|Even)", ros))
    mine = (find_mine([title, line], company, known if not in_city else None)
            or find_mine([loc], company, known, weak="" if in_city and not on_site else desc)
            or (find_mine([desc[:220]], company, None) if in_city and company["kind"] == "Miner" and re.search(r"\|", desc[:220]) else None))
    if mine:
        return mine["state"], mine["name"], mine["lat"], mine["lon"], "Mine site", mine
    tp = find_place(title, state) or find_place(line, state)
    if tp and (not place or in_city and tp[0] not in CITIES):
        place = tp
    if place and not (place[0] in CITIES and fly in ("FIFO", "DIDO") and region_of(f"{title} {line} {desc[:1500]}", state)):
        return place[1], place[0], place[2], place[3], "Town or city", None
    state = state or find_state(desc[:3000])
    r = region_of(f"{loc} {title} {line}", state) or region_of(desc[:2500], state)
    if r:
        return r["state"], r["name"], r["lat"], r["lon"], "Region", None
    for r in REGIONS:
        if state and r["state"] == state and "place not stated" in r["name"]:
            return state, r["name"], r["lat"], r["lon"], "State only", None
    return state, None, None, None, "Not stated", None


def region_of(text, state):
    for r in REGIONS:
        if r["aliases"] and (not state or r["state"] == state) and any(x.search(text) for x in r["rx"]):
            return r
    return None


# ---- pay
MONEY = r"(?:AU?D?\s?)?\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,3})?\s?([kK]\b)?"
PAY = re.compile(MONEY + r"(?:(?:\s?(?:p/?hr?|/hr|/hour|per hour|per day|/day))?\s*(?:-|–|—|to|and)\s*" + MONEY.replace(r"\$\s?", r"\$?\s?") + ")?")
UNIT = [("hour", r"(?:per|an|/|p/?|\bp\.)\s?h(?:ou)?r?\b|hourly|\bph\b|/hr|flat (?:rate|loading)"), ("day", r"(?:per|a|/)\s?day|daily rate|\bday rate"),
        ("week", r"(?:per|a|/)\s?week|weekly"), ("year", r"per annum|\bp\.?\s?a\b\.?|per year|annual|annually|/yr|/year|\bsalary|\bpackage|\bbase\b|\btrp\b|\bote\b|\btfr\b|remuneration|\bearn|\+?\s?(?:\d+% )?\bsuper(?:annuation)?\b|salaries")]
NOT_PAY = re.compile(r"bonus|incentive|sign[- ]?on|allowance|relocat|refer|insurance|discount|reimburs|subsid|housing|rent|retention|\bsti\b|\blti\b|million|billion|"
                     r"\bvalue|revenue|budget|turnover|save|saving|voucher|novated|scholarship|donat|invest|worth|contribut|assistance|study|payment of|gift|"
                     r"uniform|leave|health|gym|fitness|wellbeing|wellness|project|shares|capital|asset|fund|flights|travel", re.I)
LIMITS = {"hour": (25, 260), "day": (250, 3500), "week": (900, 12000), "year": (45000, 650000)}
FACTOR = {"hour": 1976, "day": 230, "week": 52, "year": 1}


def pay(title, desc, raw=None):
    """(unit, min, max, yearly min, yearly max, text) of the first amount that is clearly the job's pay."""
    for src in filter(None, (raw, title, desc)):
        for m in PAY.finditer(src):
            before, after = src[max(0, m.start() - 60):m.start()], src[m.end():m.end() + 45]
            before = re.split(r"[\n.;!•|]", before)[-1]; after = re.split(r"[\n;!•|]|\.\s", after)[0]
            if src is not raw and (NOT_PAY.search(before) or NOT_PAY.search(after[:32]) or re.match(r"\s?(m|b|bn|mil)\b", after, re.I)):
                continue
            v = []
            for a, d, k in (m.group(1, 2, 3), m.group(4, 5, 6)):
                if a:
                    v.append(float(a.replace(",", "") + (d or "")) * (1000 if k else 1))
            if len(v) == 2 and m[6] and not m[3] and v[0] < 1000:        # "$150-170k"
                v[0] *= 1000
            lo, hi = min(v), max(v)
            unit = next((u for u, rx in UNIT if re.search(rx, after[:30], re.I)), None) or next((u for u, rx in UNIT if re.search(rx, before, re.I)), None)
            if not unit and src is raw:
                unit = "year" if lo > 20000 else "hour"
            if not unit and lo >= 70000 and len(v) == 2:
                unit = "year"                                            # a bare range this size is a salary
            if not unit or not (LIMITS[unit][0] <= lo and hi <= LIMITS[unit][1]) or hi > 3 * lo:
                continue
            if re.search(r"up to\s*$", before, re.I) and len(v) == 1:
                lo = None
            f = FACTOR[unit]
            return unit, lo, hi, lo and round(lo * f), round(hi * f), re.sub(r"\s+", " ", m[0] + after[:22]).strip()
    return None, None, None, None, None, None


# ---- roster, work pattern, contract, seniority, setting
def work_pattern(title, desc):
    fifo = r"\bFIFO\b|fly[- ]in|fly in,? fly out"; dido = r"\bDIDO\b|\bBIBO\b|drive[- ]in|bus in"
    for t in (title, desc):
        t = re.sub(r"(?i)\b(not|no|non|isn't|without)[- ](a |an )?(FIFO|fly[- ]in)[^.\n]*", " ", t or "")
        f, d, r = re.search(fifo, t, re.I), re.search(dido, t, re.I), re.search(r"\bresidential (role|roster|position|opportunit|based|lifestyle|basis)|\bresidential\b(?! (village|property|house|care|construct|sub))", t, re.I)
        if f and r:
            return "FIFO or residential"
        if f:
            return "FIFO"
        if d:
            return "DIDO"
        if r:
            return "Residential"
    return "Not stated"


ROSTER = [
    re.compile(r"\b(\d{1,2})\s?(?:days?|D)?\s?(?:on|work)?\s?[/:,&x-]?\s?(?:and |by )?(\d{1,2})\s?(?:days?|R)?\s?(?:off|rest)\b", re.I),
    re.compile(r"\b(\d{1,2})\s?[:/x-]\s?(\d{1,2})(?:\s?[,&+/]\s?(\d{1,2})\s?[:/x-]\s?(\d{1,2}))?(?=[^\n]{0,28}\b(?:roster|FIFO|DIDO|DS|residential|swing|shift|even time|lifestyle|DIDO|day ?shift)\b)", re.I),
    re.compile(r"\broster\w*\s?(?:is|of|[:|–-])?\s?(?:an? )?(?:[a-z -]{0,18})?(\d{1,2})\s?[:/x-]\s?(\d{1,2})(?:\s?[,&+/]\s?(\d{1,2})\s?[:/x-]\s?(\d{1,2}))?", re.I),
    re.compile(r"\b(\d{1,2})D\s?/\s?(\d{1,2})R(?:\s?/\s?(\d{1,2})D\s?/\s?(\d{1,2})R)?")]
SWINGS = {(a, b) for a in range(1, 29) for b in range(1, 22) if a >= b - 1 and a + b in (3, 4, 5, 6, 7, 9, 12, 14, 15, 21, 28, 35, 42)} | {(1, 1), (2, 1), (3, 1), (2, 2), (4, 4), (5, 5), (3, 3)}


def roster(title, desc):
    m = re.search(r"\b(\d{1,2}):(\d{1,2})\b(?!:)", title or "")
    if m and (int(m[1]), int(m[2])) in SWINGS:
        return f"{int(m[1])}:{int(m[2])}"
    for t in (title, desc):
        for rx in ROSTER:
            for m in rx.finditer(t or ""):
                g = [int(x) for x in m.groups() if x]
                if (g[0], g[1]) in SWINGS:
                    s = f"{g[0]}:{g[1]}"
                    if len(g) == 4 and (g[2], g[3]) in SWINGS and g[2:] != g[:2]:
                        s += f", {g[2]}:{g[3]}"
                    return s
        if re.search(r"even[- ]time", t or "", re.I):
            return "Even time"
        if re.search(r"(9|nine)[- ]day fortnight", t or "", re.I):
            return "9-day fortnight"
        if re.search(r"monday\s?(to|-|–)\s?friday|\bmon\s?(-|to)\s?fri", t or "", re.I):
            return "Monday to Friday"
    return None


def employment(title, raw, desc):
    raw = raw or ""
    for t in (title, raw):
        if re.search(r"casual", t, re.I): return "Casual"
        if re.search(r"contract\b(?!s|or| manage| admin| lead| advis| special| engin| super)|temporary|fixed[- ]term|max(imum)?[- ]term|\bFTC\b|parental leave|maternity", t, re.I): return "Contract / fixed term"
    d = desc or ""
    if re.search(r"fixed[- ]term|max(imum)?[- ]term|\bcontract (role|position|opportunit|basis)|\d+[- ]?(month|week)s?[- ](\w+[- ])?(contract|position|role|assignment)|temporary (role|position|contract)|labour hire (role|position)|parental leave cover", d, re.I):
        return "Contract / fixed term"
    if re.search(r"permanent", raw + " " + d, re.I): return "Permanent"
    if re.search(r"\bcasual (role|position|basis|opportunit|contract|employment|rate)", d, re.I): return "Casual"
    return "Not stated"


def seniority(title):
    for name, rx in (("Entry level", r"graduate|trainee|apprentice|vacation|intern\b|internship|entry level|cadet|undergraduate|no experience|new to industry|newcomer"),
                     ("Executive & manager", r"\bmanager\b|head of|director|vice president|general manager|\bvp\b|\bgm\b|chief"),
                     ("Superintendent", r"superintendent"), ("Supervisor & leading hand", r"supervisor|leading hand|team lead|foreman|deput(y|ies)|crew lead|\blead\b|coordinator|undermanager"),
                     ("Principal & specialist", r"principal|specialist|expert"), ("Senior", r"\bsenior\b|\bsnr\b|\bsr\b")):
        if re.search(rx, title, re.I):
            return name
    return "Standard"


def categorise(title, raw):
    t = title
    for c, s, rx in RULES:
        if rx.search(t):
            return c, s
    for c, s, rx in RULES:
        if raw and rx.search(raw):
            return c, s
    return "Other", "Other"


COMMODITY = [("Iron ore", r"iron ore"), ("Coal", r"\bcoal\b|longwall|\bCHPP\b"), ("Gold", r"\bgold\b(?! coast)"), ("Lithium", r"lithium|spodumene"), ("Copper", r"\bcopper\b"),
             ("Bauxite & alumina", r"bauxite|alumina"), ("Nickel", r"\bnickel\b"), ("Zinc & lead", r"\bzinc\b"), ("Mineral sands & rare earths", r"mineral sands|rare earth"),
             ("Manganese", r"manganese"), ("Uranium", r"uranium"), ("Phosphate", r"phosphate")]


def commodity(mine, company, title, desc):
    if mine:
        return mine["commodity"]
    if len(company["commodities"]) == 1:
        return company["commodities"][0]
    for t in (title, re.sub(r"(?i)gold (sponsor|standard|coast)", "", desc)):
        h = [n for n, rx in COMMODITY if re.search(rx, t, re.I) and (not company["commodities"] or n in company["commodities"])]
        if len(h) == 1:
            return h[0]
        if len(h) > 1:
            return "Several / not specific"
    return "Several / not specific" if company["commodities"] else "Not stated"


MINING = re.compile(r"\bmin(e|es|ing|ers?)\b|\bFIFO\b|\bDIDO\b|underground|open[- ]?cut|\bcoal\b|iron ore|\bore\b|pilbara|goldfields|bowen basin|\bLNG\b(?!.)|drill rig|resources (sector|industry)|mineral|assay", re.I)


def is_mining(title, loc, desc):
    return bool(MINING.search(f"{title} {loc}") or len(MINING.findall(desc)) >= 2)


def enrich(j, company):
    title, desc, loc = j["title"], j.get("description") or "", j.get("location_raw") or ""
    st, place, lat, lon, src, mine = locate(title, loc, desc, company)
    u, pmin, pmax, smin, smax, ptxt = pay(title, desc, j.get("salary_raw"))
    cat, sub = categorise(title, j.get("category_raw"))
    wp = work_pattern(title, desc)
    setting = ("Mine site" if mine or wp in ("FIFO", "DIDO", "FIFO or residential") else "City" if place in CITIES else "Regional" if src != "Not stated" else "Not stated")
    sen = seniority(title)
    return dict(state=st, place=place, lat=lat, lon=lon, location_source=src, mine_site=mine["name"] if mine else None,
                commodity=commodity(mine, company, title, desc), category=cat, subcategory=sub, seniority=sen, entry_level=sen == "Entry level",
                employment_type=employment(title, j.get("employment_raw"), desc), work_pattern=wp, roster=roster(title, desc), setting=setting,
                pay_unit=u, pay_min=pmin, pay_max=pmax, salary_min=smin, salary_max=smax, pay_text=ptxt,
                mining_related=company["scope"] == "all" or is_mining(title, loc, desc)
                and (company["kind"] != "Camp & facilities" or st in ("WA", "QLD", "NT") or bool(MINING.search(f"{title} {loc}"))))   # not city office catering
