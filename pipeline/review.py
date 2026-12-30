"""Quality report: money in ads that was not read as pay, uncategorised jobs, possible IT jobs filed elsewhere, jobs without a place."""
import re
import psycopg
from . import enrich as E

with psycopg.connect() as c:
    J = c.execute("SELECT company_slug, title, category, subcategory, description, pay_unit, location_raw, place, location_source, state FROM job WHERE removed_at IS NULL").fetchall()
print(len(J), "jobs; pay stated", sum(1 for j in J if j[5]))
seen = set()
print("== money not read as pay")
for j in J:
    if not j[5]:
        for m in re.finditer(r"[^\n]{0,60}\$ ?\d[\d,.]*[kK]?[^\n]{0,40}", j[4] or ""):
            if not E.NOT_PAY.search(m[0]) and not re.search(r"bn\b|\d ?m\b|\d ?[bB]\b", m[0]) and (j[0], m[0][-50:]) not in seen:
                seen.add((j[0], m[0][-50:])); print("  ", j[0], "|", m[0].strip())
print("== other"); [print("  ", j[0], "|", j[1]) for j in J if j[2] == "Other" and j[3] == "Other"]
print("== maybe IT"); [print("  ", j[0], "|", j[1], "|", j[2]) for j in J if j[2] != "IT & Data" and re.search(r"system|data|digital|technolog|\bIT\b|comput|automat|control|analy", j[1], re.I)]
print("== no place"); [print("  ", j[0], "|", j[1][:60], "|", (j[6] or "")[:60], "|", j[9]) for j in J if j[8] in ("State only", "Not stated") and "Regional" not in (j[6] or "")]
