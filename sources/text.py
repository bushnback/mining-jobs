"""HTML to readable plain text, and dates."""
import html
import re
from datetime import date, datetime, timedelta, timezone

from selectolax.lexbor import LexborHTMLParser as HTMLParser


def to_text(s: str | None) -> str:
    if not s:
        return ""
    for _ in range(2):                       # feeds often escape their HTML twice
        if "&lt;" in s or "&amp;" in s:
            s = html.unescape(s)
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)<li[^>]*>", "\n- ", s)
    s = re.sub(r"(?i)</(p|div|h\d|ul|ol|tr|li|table)>", "\n", s)
    t = HTMLParser(f"<body>{s}</body>")
    for n in t.css("script,style"):
        n.decompose()
    out = html.unescape(t.body.text() if t.body else "").replace("\xa0", " ").replace("\u200b", "")
    out = re.sub(r"[ \t\r]+", " ", out)
    out = re.sub(r" ?\n ?", "\n", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def to_date(s) -> date | None:
    if not s:
        return None
    s = str(s).strip()
    if m := re.search(r"/Date\((\d+)", s):
        return datetime.fromtimestamp(int(m[1]) / 1000, timezone.utc).date()
    if m := re.match(r"(\d{4})-(\d\d)-(\d\d)", s):
        return date(*map(int, m.groups()))
    if m := re.match(r"[A-Z][a-z]{2} ([A-Z][a-z]{2} \d{1,2}) [\d:]{8} \w+ (\d{4})$", s):      # SuccessFactors: "Wed Dec 16 00:00:00 UTC 2026"
        return datetime.strptime(f"{m[1]} {m[2]}", "%b %d %Y").date()
    s2 = re.sub(r"\b(\d+)(st|nd|rd|th)\b", r"\1", s)
    for f in ("%d %b %Y", "%d-%b-%Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%d/%m/%Y", "%a, %d %b %Y"):
        try:
            return datetime.strptime(s2[:40].split(" 00:")[0].strip(), f).date()
        except ValueError:
            pass
    if m := re.search(r"(\d+)\+? days? ago", s, re.I):
        return None if "+" in s else date.today() - timedelta(days=int(m[1]))
    if re.search(r"today", s, re.I):
        return date.today()
    if re.search(r"yesterday", s, re.I):
        return date.today() - timedelta(days=1)
    return None
