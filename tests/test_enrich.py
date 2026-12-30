from html import escape as html_escape
import pytest
from pipeline import enrich as E

BHP = dict(slug="bhp", kind="Miner", commodities=["Iron ore", "Coal", "Copper"], scope="all")
CON = dict(slug="macmahon", kind="Contractor", commodities=[], scope="all")
E.PLACES.update({"kalgoorlie": [("Kalgoorlie", "WA", -30.75, 121.47, 29072)], "perth": [("Perth", "WA", -31.95, 115.86, 2000000)], "newman": [("Newman", "WA", -23.36, 119.73, 4500)], "moranbah": [("Moranbah", "QLD", -22.0, 148.05, 9000)]})


@pytest.mark.parametrize("text,unit,lo,hi", [
    ("$55.00 p/h - $62.00 p/h", "hour", 55, 62), ("Earn $85 per hour (temp to perm)", "hour", 85, 85), ("$150K-$180K OTE", "year", 150000, 180000),
    ("$230,000 + super (Based on 2:1)", "year", 230000, 230000), ("a day rate of $950 per day", "day", 950, 950), ("Salaries starting from $93,073.30 + super", "year", 93073.3, 93073.3),
    ("From $97k + 12% Super", "year", 97000, 97000),
    ("$10,000 sign on bonus", None, None, None), ("Quarterly STI bonus up to $18K per annum", None, None, None), ("a $2.5 billion project", None, None, None),
    ("$5,000 relocation allowance per year", None, None, None), ("novated lease worth $60,000 per year", None, None, None), ("Share $8,000 with your mate!", None, None, None)])
def test_pay(text, unit, lo, hi):
    assert E.pay("", text)[:3] == (unit, lo, hi)


@pytest.mark.parametrize("text,want", [("8/6 Residential roster", "8:6"), ("FIFO 8:6 (Dayshift Only)", "8:6"), ("7 days on / 7 days off", "7:7"), ("Roster: 4D/3R/4D/3R", "4:3"),
                                       ("Monday to Friday", "Monday to Friday"), ("5:2, 4:3 roster", "5:2, 4:3"), ("available 24/7", None), ("01/02/2027", None)])
def test_roster(text, want):
    assert E.roster("", text) == want


@pytest.mark.parametrize("title,want", [("Senior Data Scientist", "IT & Data"), ("Control Systems Engineer", "IT & Data"), ("Senior Network Engineer", "IT & Data"), ("Autonomous Dozer Operators", "Mining operators & production"), ("Lead Mechanical Designer", "Engineering & projects"), ("HD Fitter", "Maintenance & trades"),
                                        ("Electrical Engineer", "Engineering & projects"), ("Dump Truck Operator", "Mining operators & production"), ("Underground Bogger Operator", "Mining operators & production"),
                                        ("Mine Geologist", "Geology & exploration"), ("Graduate Mining Engineer", "Graduate & entry programs"), ("Chef", "Camp & hospitality"), ("Payroll Officer", "Corporate, finance & people")])
def test_category(title, want):
    assert E.categorise(title, None)[0] == want


def test_location():
    assert E.locate("Fitter | South Flank | FIFO", "Australia", "", BHP)[1] == "South Flank / Mining Area C"
    assert E.locate("Analyst", "Perth, WA, AU", "We operate Jimblebar and Yandi.", BHP)[1] == "Perth"
    assert E.locate("Operator", "Moranbah, QLD, AU", "", CON)[:2] == ("QLD", "Moranbah")
    assert E.locate("Operator", "WA, AU", "", CON)[4] == "State only"
    assert E.locate("Nipper", "Kalgoorlie-Boulder, WA, AU", "", CON)[1] == "Kalgoorlie"
    assert E.locate("Technician", "Wangara, Australia", "", CON)[:2] == ("WA", "Perth")


def test_pattern_and_contract():
    assert E.work_pattern("Fitter", "This is not a FIFO role. Residential position in Emerald") == "Residential"
    assert E.work_pattern("Fitter - FIFO", "") == "FIFO"
    assert E.employment("Planner", "", "12 month fixed term contract") == "Contract / fixed term"
    assert E.employment("Contracts Administrator", "Full time", "") == "Not stated"


def test_camp_scope():
    camp = dict(slug="sodexo", kind="Camp & facilities", commodities=[], scope="mining")
    text = "We serve mine sites and mining villages."
    assert E.enrich(dict(title="Chef | Newman", description=text, location_raw="Newman, WA, AU"), camp)["mining_related"]
    assert not E.enrich(dict(title="Boardroom Waiter", description=text, location_raw="Melbourne, VIC, AU"), camp)["mining_related"]


def test_from_link():
    from sources.platforms import from_link
    f = lambda u: (lambda j: (j["title"], j["location_raw"]))(from_link(u, "x"))
    assert f("dozer-operator-cape-preston-wa-australia-c8799c0f-5927-4265-b5e7-e1b5f0fa6b8d") == ("Dozer Operator", "Cape Preston, WA, Australia")
    assert f("principal-cybersecurity-engineer-osborne-park-wa-australia") == ("Principal Cybersecurity Engineer", "Osborne Park, WA, Australia")
    assert f("backfill-engineer-dugald-river-mine-qld-australia") == ("Backfill Engineer", "Dugald River Mine, QLD, Australia")


def test_state_from_company():
    E.PLACES.update({"laverton": [("Laverton", "VIC", -37.86, 144.77, 5001), ("Laverton", "WA", -28.63, 122.40, 2121)], "christmas creek": [("Christmas Creek", "QLD", -28.16, 152.99, 58)]})
    regis = dict(slug="regis", kind="Miner", commodities=["Gold"], scope="all")
    fmg = dict(slug="fortescue", kind="Miner", commodities=["Iron ore"], scope="all")
    assert E.locate("Loader Operator", "Laverton", "", regis)[:2] == ("WA", "Laverton")
    assert E.locate("Superintendent", "Christmas Creek - mine; Australia", "", fmg)[:2] == ("WA", "Christmas Creek")
    E.PLACES.update({"mackay": [("Mackay", "QLD", -21.14, 149.19, 80000)]})
    hd = dict(slug="hastings-deering", kind="Equipment & services", commodities=[], scope="all")
    assert E.locate("Diesel Fitter", "Australia | CQ | Mackay", "Offices in Queensland, PNG and the Solomon Islands", hd)[:2] == ("QLD", "Mackay")


def test_perth_metropolitan_is_not_the_mine():
    E.PLACES.update({"perth": [("Perth", "WA", -31.95, 115.86, 2000000)]})
    nrw = dict(slug="nrw-civil-mining", kind="Contractor", commodities=[], scope="all")
    assert E.locate("Payroll Officer", "Perth Metropolitan", "", nrw)[:2] == ("WA", "Perth")


def test_link_only_details(monkeypatch):
    from sources import platforms
    from sources.platforms import from_link
    monkeypatch.setattr(platforms, "place_slugs", lambda: {"kambalda", "pilbara"})   # the full town list (data/AU.txt) is not in the repository
    t = lambda u: from_link(u, "x")["title"]
    assert t("electricians-2-2-roster-bald-hill-kambalda-wa-australia") == "Electricians 2:2 Roster Bald Hill"
    assert t("eoi-hd-fitter-2-1-2027-pilbara-wa-australia") == "EOI HD Fitter 2:1 2027"
    assert E.roster("FIFO Aircon Technician 14:14", "") == "14:14"
    assert E.roster("Site Administrator", "") is None
    for x in ("Senior OT Security Engineer", "Senior Network Security Technician", "Senior Wintel & Security Engineer"):
        assert E.categorise(x, None)[0] == "IT & Data"
    for x in ("Security Officer", "Security Supervisor", "Security Guard"):
        assert E.categorise(x, None)[0] != "IT & Data"


def test_closed_job_page():
    from pipeline.jobpage import render, LINK_ONLY
    j = dict(title="Fitter <b>", company="X", location="Perth WA", category="Maintenance & trades", roster="2:1", work_pattern="Not stated", employment_type="Not stated", pay_text=None,
             posted_on=None, ad_updated=None, first_seen=None, last_seen=None, closes_on=None, url="javascript:alert(1)", description="")
    p = render(j)
    assert html_escape(LINK_ONLY) in p or LINK_ONLY in p
    assert "Fitter &lt;b&gt;" in p and "javascript:" not in p and "Not stated" not in p
    assert "<script>" not in render(j | dict(description="<script>x</script>")) and "saved copy" in render(j | dict(description="text"))


def test_list_read_by_hand():
    from pipeline.import_list import listing
    x = listing(dict(read_on="2026-12-30", complete=True, jobs=[dict(id="JR1-1", title="Bogger Operator", url="https://x", location="Perth, WA", days_ago=21), dict(id="JR2", title="Trainer", url="https://y", days_ago=None)]))
    assert str(x.jobs[0]["posted_on"]) == "2026-12-09" and x.jobs[0]["requisition_id"] == "JR1" and x.jobs[1]["posted_on"] is None
    wg = dict(slug="westgold", kind="Miner", commodities=["Gold"], scope="all", head_office="Perth", head_office_state="WA")
    for loc in ("Perth, WA", "Perth Office", None):              # head office is not where a bogger works
        r = E.locate("Bogger Operator", loc, "", wg)
        assert r[0] == "WA" and r[4] == "State only"


def test_successfactors_dates():
    from sources.text import to_date
    assert str(to_date("Wed Dec 16 00:00:00 UTC 2026")) == "2026-12-16"
    assert str(to_date("Fri Jan 15 13:00:00 UTC 2027")) == "2027-01-15"
    assert str(to_date("2026-12-16")) == "2026-12-16"
