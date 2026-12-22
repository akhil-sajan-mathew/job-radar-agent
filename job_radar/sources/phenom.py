import logging
from datetime import datetime, timedelta, timezone

from ..models import parse_dt
from .base import Details, get_json

log = logging.getLogger(__name__)
COUNTRIES = ["United Arab Emirates", "India"]  # UAE first
MAX_AGE_DAYS = 3
MAX_DETAILS = 8  # description requests per site per run
PAGE = 50


class Phenom:
    """Career sites built on Phenom (jobs.adnoc.ae, careers.g42.ai) through the widget API their search
    pages call (POST /widgets). Undocumented. The site URL carries the locale: https://jobs.adnoc.ae/us/en
    means lang "en_us" and country "us". Results are newest first with a date but only a teaser, so one
    more request per new posting fetches the description."""

    name = "phenom"

    def __init__(self, sites, client, db, unwanted=lambda job: None):
        self.sites, self.client, self.db, self.unwanted, self.errors = sites, client, db, unwanted, 0

    def fetch(self):
        jobs = []
        for site in self.sites:
            root, region, lang = site.url.rstrip("/").rsplit("/", 2)
            ctx = {"lang": f"{lang}_{region}", "deviceType": "desktop", "country": region}
            details = Details(self.db, MAX_DETAILS, self.unwanted)
            cutoff = datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)
            for country in COUNTRIES:
                try:
                    data = get_json(self.client, f"{root}/widgets", method="POST", json=ctx | {
                        "pageName": "search-results", "ddoKey": "refineSearch", "sortBy": "Most recent",
                        "subsearch": "", "from": 0, "size": PAGE, "jobs": True, "counts": True,
                        "all_fields": ["country"], "pageType": "landingPage", "clearAll": False,
                        "jdsource": "facets", "isSliderEnable": False, "keywords": "", "global": True,
                        "selected_fields": {"country": [country]}, "locationData": {}})
                    for p in data["refineSearch"].get("data", {}).get("jobs", []):
                        when = parse_dt(p.get("postedDate"))
                        if when and when < cutoff:
                            continue  # "Most recent" isn't strictly by date on every site, so check each
                        job = details.fill(lambda root=root, ctx=ctx, seq=p["jobSeqNo"]:
                                           self.description(root, ctx, seq),
                                           source=self.name, source_id=f"{site.company}/{p['jobId']}",
                                           title=p["title"], company=site.company,
                                           location=p.get("location") or country,
                                           url=f"{site.url.rstrip('/')}/job/{p['jobId']}", posted_at=when)
                        if job:
                            jobs.append(job)
                except Exception as e:
                    self.errors += 1
                    log.warning("phenom/%s/%s failed: %s", site.company, country, e)
        return jobs

    def description(self, root, ctx, seq):
        data = get_json(self.client, f"{root}/widgets", method="POST",
                        json=ctx | {"pageName": "job", "ddoKey": "jobDetail", "jobSeqNo": seq})
        job = data["jobDetail"]["data"]["job"]
        return {"description": job.get("description")}
