"""Try sources without saving: python -m sources.dryrun slug [slug...]. Reads the full job list but opens only a few ads per company."""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import platforms
from .http import Client


class Sample(Client):
    left = 7                                              # list pages plus a few ads

    def request(self, *a, **k):
        if self.left <= 0:
            raise platforms.Blocked("sample limit")
        self.left -= 1
        return super().request(*a, **k)


def one(c):
    t = time.time()
    try:
        r = getattr(platforms, c["loader"])(Sample(), c["cfg"], set())
        rows = [f"   {j.get('title')} | {j.get('location_raw')} | {j.get('employment_raw')} | {j.get('posted_on')} | {j.get('closes_on')} | {len(j.get('description') or '')} chars: "
                f"{(j.get('description') or '')[:110]!r} ... {(j.get('description') or '')[-60:]!r}" for j in r.jobs if not j.get("seen")][:4]
        return "\n".join([f"{c['slug']}: {len(r.jobs)} read, failed {r.failed} {r.note[:160]} ({time.time() - t:.0f}s)"] + rows)
    except Exception as e:
        return f"{c['slug']}: {type(e).__name__} {str(e)[:200]}"


todo = [c for c in json.loads((Path(__file__).parent.parent / "config/companies.json").read_text()) if c["slug"] in sys.argv[1:]]
with ThreadPoolExecutor(12) as pool:
    for x in pool.map(one, todo):
        print(x)
