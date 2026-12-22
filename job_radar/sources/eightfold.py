import logging
from datetime import datetime, timedelta, timezone

from .base import Details, get_json

log = logging.getLogger(__name__)
COUNTRIES = ["United Arab Emirates", "India"]  # UAE first
MAX_AGE_DAYS = 3
MAX_DETAILS = 8  # description requests per site per run


class Eightfold:
    """Career sites run on Eightfold (Qualcomm, NVIDIA, Micron, ...) through the search API their pages
    call (/api/pcsx/search). Undocumented. Results are newest first and have no description, so one more
    request per new posting fetches it."""

    name = "eightfold"

    def __init__(self, sites, client, db, unwanted=lambda job: None):
        self.sites, self.client, self.db, self.unwanted, self.errors = sites, client, db, unwanted, 0

    def fetch(self):
        jobs = []
        for site in self.sites:
            base, details = site.url.rstrip("/"), Details(self.db, MAX_DETAILS, self.unwanted)
            cutoff = datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)
            for country in COUNTRIES:
                try:
                    data = get_json(self.client, f"{base}/api/pcsx/search", params={
                        "domain": site.domain, "query": "", "location": country, "start": 0, "sort_by": "timestamp"})
                    for p in data["data"]["positions"]:
                        when = datetime.fromtimestamp(int(p["postedTs"]), timezone.utc)
                        if when < cutoff:
                            break  # newest first
                        job = details.fill(
                            lambda base=base, domain=site.domain, pid=p["id"]: self.description(base, domain, pid),
                            source=self.name, source_id=f"{site.domain}/{p['id']}", title=p["name"],
                            company=site.company, location="; ".join(p.get("locations") or [country]),
                            url=f"{base}{p['positionUrl']}", posted_at=when)
                        if job:
                            jobs.append(job)
                except Exception as e:
                    self.errors += 1
                    log.warning("eightfold/%s/%s failed: %s", site.company, country, e)
        return jobs

    def description(self, base, domain, position_id):
        data = get_json(self.client, f"{base}/api/pcsx/position_details",
                        params={"domain": domain, "position_id": position_id})["data"]
        return {"description": data["jobDescription"]}
