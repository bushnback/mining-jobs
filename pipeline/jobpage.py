"""Public job pages: GET /job/<id>. An open job goes to the company's own ad; a closed one shows our saved copy, so past
jobs stay readable after the company takes the ad down. Read-only; reached through public/Caddyfile."""
import html
import re
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg
from psycopg.rows import dict_row

PORT = 8097
LINK_ONLY = ("We don't have the text of this ad. The company's site only let us see the link to it, so all we know is what the link said: "
             "the details above.")
PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>{title} - {company}</title><style>
body {{ font-family: sans-serif; max-width: 48rem; margin: 2rem auto; padding: 0 1rem; line-height: 1.5; color: #222; }}
table {{ border-collapse: collapse; margin: 1rem 0; }} td {{ padding: .2rem .8rem .2rem 0; vertical-align: top; }} td:first-child {{ color: #555; white-space: nowrap; }}
.desc {{ white-space: pre-wrap; overflow-wrap: anywhere; }} .closed {{ background: #f3f3f3; border-left: 4px solid #999; padding: .6rem 1rem; }}
h2 {{ font-size: 1.15rem; border-top: 1px solid #ccc; padding-top: 1rem; }} .note {{ color: #666; font-size: .9em; overflow-wrap: anywhere; }}
</style></head><body>
<p class="closed"><strong>This job is closed.</strong> {why}</p>
<h1>{title}</h1>
<table>{rows}</table>
<h2>The ad</h2>
{text}
<p class="note">Original link (may no longer work): <a href="{url}" rel="nofollow noreferrer">{url}</a></p>
</body></html>"""


def render(j):
    esc = lambda v: html.escape(str(v))
    day = lambda v: f"{v:%-d %B %Y}" if v else None
    full = bool((j["description"] or "").strip())
    stated = lambda v: None if v in (None, "", "Not stated") else v
    rows = [("Company", j["company"]), ("Location", j["location"]), ("Category", j["category"]), ("Roster", stated(j["roster"])), ("FIFO / residential", stated(j["work_pattern"])),
            ("Contract", stated(j["employment_type"])), ("Pay in the ad", j["pay_text"]), ("Posted", day(j["posted_on"])), ("Ad updated", day(j["ad_updated"])),
            ("First seen by us", day(j["first_seen"])), ("Last seen by us", day(j["last_seen"])), ("Closing date", day(j["closes_on"]))]
    why = "This is our saved copy of the ad." if full else "It was listed from its link only."
    text = f'<div class="desc">{esc(j["description"].strip())}</div>' if full else f"<p>{LINK_ONLY}</p>"
    url = j["url"] if re.match(r"https?://", j["url"]) else ""
    return PAGE.format(title=esc(j["title"]), company=esc(j["company"]), why=why, text=text, url=esc(url),
                       rows="".join(f"<tr><td>{k}</td><td>{esc(v)}</td></tr>" for k, v in rows if v))


def find(jid):
    with psycopg.connect(connect_timeout=3, row_factory=dict_row, options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
        return conn.execute("SELECT v.*, j.description FROM v_job v JOIN job j ON j.id = v.id WHERE v.id = %s", (jid,)).fetchone()


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def reply(self, code, body, kind="text/plain", **headers):
        body = body.encode()
        self.send_response(code)
        for k, v in {"Content-Type": f"{kind}; charset=utf-8", "Content-Length": len(body), "Cache-Control": "no-store", **headers}.items():
            self.send_header(k, str(v))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        m = re.fullmatch(r"/job/([0-9]{1,12})", self.path.split("?")[0])
        if not m:
            return self.reply(404, "Not found")
        try:
            j = find(int(m[1]))
        except psycopg.Error as e:
            print(f"database error for job {m[1]}: {e}", flush=True)
            return self.reply(503, "The job database can't be reached just now. Please try again in a minute.")
        if not j:
            return self.reply(404, "We don't have this job.")
        if j["live"]:
            return self.reply(302, "", Location=urllib.parse.quote(j["url"], safe=":/?#[]@!$&'()*+,;=%~"))
        self.reply(200, render(j), "text/html", **{"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    do_HEAD = do_GET

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"job pages on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
