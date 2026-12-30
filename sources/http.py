"""One polite HTTP client for every loader: obeys robots.txt (with wildcards and Crawl-delay), waits between requests
to the same host, backs off on 429/5xx, and stops at bot-protection pages instead of working around them."""
import re
import time
from urllib.parse import urlsplit

import httpx

AGENT = "mining-jobs-prototype"
UA = f"Mozilla/5.0 (compatible; {AGENT}/0.1)"
PAUSE = 1.0


class Blocked(Exception):
    """The site refuses automated access; the source must stop."""


class Robots:
    def __init__(self, text: str):
        self.rules, self.delay = [], None
        groups, agents, fresh = {}, [], True
        for line in text.lstrip("\ufeff").splitlines():
            line = line.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            k, v = (x.strip() for x in line.split(":", 1))
            k = k.lower()
            if k == "user-agent":
                if not fresh:
                    agents = []
                agents.append(v.lower()); groups.setdefault(v.lower(), []); fresh = True
            elif k in ("allow", "disallow", "crawl-delay"):
                fresh = False
                for a in agents:
                    groups[a].append((k, v))
        for k, v in groups.get(AGENT, groups.get("*", [])):
            if k == "crawl-delay":
                try:
                    self.delay = float(v)
                except ValueError:
                    pass
            elif v:
                rx = re.escape(v).replace(r"\*", ".*")
                rx = rx[:-2] + "$" if rx.endswith(r"\$") else rx
                self.rules.append((len(v), k == "allow", re.compile(rx)))

    def allowed(self, path: str) -> bool:
        hits = [(n, ok) for n, ok, rx in self.rules if rx.match(path)]
        return max(hits)[1] if hits else True      # longest rule wins; Allow wins a tie


class Client:
    def __init__(self, ignore_robots=False):
        self.ignore_robots = ignore_robots                # the owner's choice, per company; Crawl-delay is still kept
        self.c = httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": UA, "Accept-Language": "en-AU,en"})
        self.robots, self.last = {}, {}
        self.requests = 0

    def _wait(self, host, delay):
        gap = delay - (time.monotonic() - self.last.get(host, -1e9))
        if gap > 0:
            time.sleep(gap)
        self.last[host] = time.monotonic()

    def _rules(self, url) -> Robots:
        p = urlsplit(url)
        if p.netloc not in self.robots:
            self._wait(p.netloc, PAUSE)
            try:
                r = self.c.get(f"{p.scheme}://{p.netloc}/robots.txt")
                ok = r.status_code == 200 and "<html" not in r.text[:500].lower()
                self.robots[p.netloc] = Robots(r.text if ok else "")
            except httpx.HTTPError:
                self.robots[p.netloc] = Robots("")
        return self.robots[p.netloc]

    def request(self, method, url, **kw) -> httpx.Response:
        p = urlsplit(url)
        rules = self._rules(url)
        if not self.ignore_robots and not rules.allowed(p.path + (f"?{p.query}" if p.query else "")):
            raise Blocked(f"robots.txt disallows {p.path}")
        delay = min(max(3.0 if p.netloc.endswith("myworkdayjobs.com") else PAUSE, rules.delay or 0), 10)     # Workday limits quickly
        err = None
        for attempt in range(4):
            self._wait(p.netloc, delay)
            self.requests += 1
            try:
                r = self.c.request(method, url, **kw)
            except httpx.HTTPError as e:
                err = e; time.sleep(5 * (attempt + 1)); continue
            if r.headers.get("x-amzn-waf-action") or (r.status_code == 202 and not r.content):
                raise Blocked("bot-protection challenge")
            if r.status_code == 429 and attempt:             # asked twice to slow down: leave this site alone until the next update
                raise Blocked(f"HTTP 429 (too many requests) from {p.netloc}")
            if r.status_code == 429 or r.status_code >= 500:
                err = RuntimeError(f"HTTP {r.status_code} from {p.netloc}")
                ra = r.headers.get("retry-after", "")
                time.sleep(min(int(ra), 180) if ra.isdigit() else 20 * (attempt + 1)); continue
            if r.status_code in (401, 403):
                raise Blocked(f"HTTP {r.status_code} from {p.netloc}")
            r.raise_for_status()
            return r
        raise err

    def get(self, url, **kw): return self.request("GET", url, **kw)
    def post(self, url, **kw): return self.request("POST", url, **kw)
