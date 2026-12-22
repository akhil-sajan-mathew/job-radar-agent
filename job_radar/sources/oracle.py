import logging
from datetime import datetime, timedelta, timezone

from ..models import parse_dt
from .base import Details, get_json

log = logging.getLogger(__name__)
COUNTRIES = ["United Arab Emirates", "India"]  # UAE first
MAX_AGE_DAYS = 3
MAX_DETAILS = 8  # description requests per site per run
PAGE = 25


class OracleHCM:
    """Career sites on Oracle Cloud HCM (JPMorgan Chase, Oracle, ...) through the public REST API their
    pages call (recruitingCEJobRequisitions). The list has a one-line summary; one more request per new
    posting fetches the full description."""

    name = "oracle"

    def __init__(self, sites, client, db, unwanted=lambda job: None):
        self.sites, self.client, self.db, self.unwanted, self.errors = sites, client, db, unwanted, 0

    def fetch(self):
        jobs = []
        for site in self.sites:
            try:
                jobs += self.fetch_site(site)
            except Exception as e:
                self.errors += 1
                log.warning("oracle/%s failed: %s", site.company, e)
        return jobs

    def fetch_site(self, site):
        base = site.url.rstrip("/")
        api = f"{base}/hcmRestApi/resources/latest"
        finder = f"findReqs;siteNumber={site.site}"
        first = get_json(self.client, f"{api}/recruitingCEJobRequisitions",
                         params={"onlyData": "true", "finder": f"{finder},facetsList=LOCATIONS,limit=1"})
        ids = {f["Name"]: f["Id"] for f in first["items"][0].get("locationsFacet") or []}
        cutoff = (datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)).date()
        details, jobs = Details(self.db, MAX_DETAILS, self.unwanted), []
        for country in COUNTRIES:
            if country not in ids:
                continue  # no openings there right now
            data = get_json(self.client, f"{api}/recruitingCEJobRequisitions", params={
                "onlyData": "true", "expand": "requisitionList",
                "finder": f"{finder},locationId={ids[country]},limit={PAGE},sortBy=POSTING_DATES_DESC"})
            for r in data["items"][0]["requisitionList"]:
                when = parse_dt(r.get("PostedDate"))
                if when and when.date() < cutoff:
                    break  # newest first
                job = details.fill(
                    lambda r=r: {"description": self.description(api, site.site, r["Id"])},
                    source=self.name, source_id=f"{site.site}/{r['Id']}", title=r["Title"], company=site.company,
                    location=r.get("PrimaryLocation") or country,
                    url=f"{base}/hcmUI/CandidateExperience/en/sites/{site.site}/job/{r['Id']}", posted_at=when)
                if job:
                    jobs.append(job)
        return jobs

    def description(self, api, site, req_id):
        d = get_json(self.client, f"{api}/recruitingCEJobRequisitionDetails", params={
            "onlyData": "true", "expand": "all", "finder": f'ById;Id="{req_id}",siteNumber={site}'})["items"][0]
        parts = ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr")
        return " ".join(d[p] for p in parts if d.get(p))
