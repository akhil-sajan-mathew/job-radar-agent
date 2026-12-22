import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from ..models import make_job, parse_dt
from .base import get_json

log = logging.getLogger(__name__)
PAGE = 20  # Workday's largest page size
MAX_PAGES = 5
EXTRA_PACE = 4  # Workday sits behind Cloudflare, which answers 429 after a handful of quick requests
MAX_DETAILS = 6  # description requests per site per run; the rest wait for the next run


def posted_days(text: str) -> int | None:
    """'Posted Today' -> 0, 'Posted Yesterday' -> 1, 'Posted 4 Days Ago' -> 4, 'Posted 30+ Days Ago' -> 30."""
    t = (text or "").lower()
    if "today" in t:
        return 0
    if "yesterday" in t:
        return 1
    m = re.search(r"(\d+)", t)
    return int(m.group(1)) if m else None


class Workday:
    """Workday career sites through the JSON API their own pages call (/wday/cxs/{tenant}/{site}).
    Undocumented, and many Workday sites block non-browser clients outright, so add only sites
    that were checked to answer. Lists newest first, keeps the last `max_age_days`, and fetches the
    full description only for postings not seen before and not `unwanted` (filter.listing_reject): at most
    MAX_DETAILS a run (the rest wait for the next run). Once the site refuses a description request (429), the
    remaining new postings this run go out title-only, like alert-email jobs, rather than being held back."""

    name = "workday"

    def __init__(self, sites, client, db, unwanted=lambda job: None):
        self.sites, self.client, self.db, self.unwanted, self.errors = sites, client, db, unwanted, 0

    def call(self, url: str, **kwargs):
        time.sleep(EXTRA_PACE)
        return get_json(self.client, url, retry=False, **kwargs)  # retrying a 429 at once only extends the block

    def fetch(self):
        jobs = []
        for site in self.sites:
            try:
                jobs += self.fetch_site(site)
            except Exception as e:
                self.errors += not site.often_blocked  # an expected refusal mustn't hide the others' real failures
                log.warning("workday/%s failed: %s", site.company, e)
        return jobs

    def fetch_site(self, site):
        u = urlparse(site.url)
        tenant = u.netloc.split(".")[0]
        board = u.path.rstrip("/").split("/")[-1]  # "/en-US/External_Careers" -> "External_Careers"
        api = f"https://{u.netloc}/wday/cxs/{tenant}/{board}"
        body = {"appliedFacets": {}, "limit": PAGE, "offset": 0, "searchText": ""}
        first = self.call(f"{api}/jobs", method="POST", json=body)
        if site.country:  # every office (Genpact: "locations") or country (DXC: "locationCountry") that matches
            facets: dict[str, list[str]] = {}
            for f in first.get("facets", []):
                if f.get("facetParameter") != "locationMainGroup":
                    continue
                for g in f.get("values", []):
                    for v in g.get("values", []):
                        if site.country.lower() in v.get("descriptor", "").lower():
                            facets.setdefault(g.get("facetParameter") or "locations", []).append(v["id"])
            if not facets:
                raise ValueError(f"no offices matching {site.country!r}")
            body["appliedFacets"] = facets
            first = None
        recent = []  # (posting, age in days): list pages first, then descriptions
        for page in range(MAX_PAGES):
            body["offset"] = page * PAGE
            try:
                data = first if page == 0 and first else self.call(f"{api}/jobs", method="POST", json=body)
            except Exception:
                if not recent:
                    raise
                log.warning("workday/%s stopped at page %d; keeping earlier pages", site.company, page + 1)
                break
            postings = data.get("jobPostings", [])
            ages = [posted_days(p.get("postedOn", "")) for p in postings]
            recent += [(p, a) for p, a in zip(postings, ages, strict=True) if a is None or a <= site.max_age_days]
            if len(postings) < PAGE or (ages and all(a is not None and a > site.max_age_days for a in ages[-3:])):
                break  # newest first: once the tail of a page is too old, so is the rest
        self.budget, self.refused = MAX_DETAILS, False
        return [job for p, a in recent if (job := self.job(site, api, p, a))]

    def job(self, site, api, p, days):
        path = p["externalPath"]
        url = f"{site.url.rstrip('/')}{path}"
        posted = datetime.now(timezone.utc) - timedelta(days=days) if days is not None else None
        office = re.sub(r"^[\w-]*\s*:\s*", "", p.get("locationsText", ""))  # "1401-G-India: Noida" -> "Noida"
        args = ["workday", f"{site.company}{path}", p["title"], site.company, p.get("locationsText", ""), url]
        job = make_job(*args, "", posted)  # country read from the raw text, which names it
        job = job.model_copy(update={"location": office or job.location})
        if self.db.seen(job.id) or self.unwanted(job):
            return job  # the pipeline drops it, so skip the description request
        if self.refused:
            return job
        if self.budget <= 0:
            return None
        try:
            info = self.call(f"{api}{path}")["jobPostingInfo"]
            self.budget -= 1
        except Exception as e:  # refused: stop asking this run and send the rest title-only
            log.warning("workday/%s descriptions refused, sending title-only: %s", site.company, e)
            self.refused = True
            return job
        place = re.sub(r"^[\w-]*\s*:\s*", "", info.get("location") or p.get("locationsText", ""))
        country = (info.get("country") or {}).get("descriptor", "")
        args[4] = place if not country or country in place else f"{place}, {country}"
        args[5] = info.get("externalUrl") or url
        return make_job(*args, info.get("jobDescription"), parse_dt(info.get("startDate")) or posted)
