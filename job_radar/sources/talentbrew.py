import json
import logging
import re
import time

from ..models import parse_dt, strip_html
from .base import PACE, Details, get_json

log = logging.getLogger(__name__)
COUNTRIES = ["United Arab Emirates", "India"]  # UAE first
MAX_DETAILS = 8  # job pages fetched per site per run
PER_PAGE = 50
XHR = {"X-Requested-With": "XMLHttpRequest"}
FACET = re.compile(r'data-facet-type="2" data-id="(\d+)" data-count="(\d+)" data-display="([^"]+)"')
ITEM = re.compile(r'<a href="(/job/[^"]+)" data-job-id="(\d+)".*?<h2>(.*?)</h2>'
                  r'.*?class="job-location[^"]*">(.*?)</span>', re.S)


class TalentBrew:
    """Career sites built on Radancy TalentBrew (careers.unitedhealthgroup.com for Optum) through the
    search endpoint their pages call (/search-jobs/results), which returns HTML inside JSON. Results are
    sorted newest first but carry no date, so each new posting's page is fetched for its description
    and posting date; the rule filter then drops the old ones."""

    name = "talentbrew"

    def __init__(self, sites, client, db, unwanted=lambda job: None):
        self.sites, self.client, self.db, self.unwanted, self.errors = sites, client, db, unwanted, 0

    def fetch(self):
        jobs = []
        for site in self.sites:
            try:
                jobs += self.fetch_site(site)
            except Exception as e:
                self.errors += 1
                log.warning("talentbrew/%s failed: %s", site.company, e)
        return jobs

    def fetch_site(self, site):
        base = site.url.rstrip("/")
        common = {"RecordsPerPage": PER_PAGE, "CurrentPage": 1, "SortCriteria": 1, "SortDirection": 1,
                  "SearchResultsModuleName": "Search Results", "SearchFiltersModuleName": "Search Filters"}
        first = get_json(self.client, f"{base}/search-jobs/results", headers=XHR,
                         params=common | {"SearchType": 1, "RecordsPerPage": 1})
        facets = {name: (fid, n) for fid, n, name in FACET.findall(first["filters"])}
        details, jobs = Details(self.db, MAX_DETAILS, self.unwanted), []
        for country in COUNTRIES:
            if country not in facets:
                continue  # no openings there right now
            fid, n = facets[country]
            data = get_json(self.client, f"{base}/search-jobs/results", headers=XHR, params=common | {
                "SearchType": 5, "ActiveFacetID": fid, "FacetFilters[0].ID": fid, "FacetFilters[0].FacetType": 2,
                "FacetFilters[0].Count": n, "FacetFilters[0].Display": country, "FacetFilters[0].IsApplied": "true",
                "FacetFilters[0].FieldName": ""})
            for path, job_id, title, place in ITEM.findall(data["results"]):
                job = details.fill(lambda path=path: self.page(f"{base}{path}"),
                                   source=self.name, source_id=f"{site.company}/{job_id}", title=strip_html(title),
                                   company=site.company, location=f"{strip_html(place)}, {country}",
                                   url=f"{base}{path}", posted_at=None)
                if job:
                    jobs.append(job)
        return jobs

    def page(self, url):
        time.sleep(PACE)
        r = self.client.get(url)
        r.raise_for_status()
        for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', r.text, re.S):
            data = json.loads(block, strict=False)  # descriptions carry raw newlines
            if isinstance(data, dict) and data.get("@type") == "JobPosting":
                return {"description": data.get("description"),
                        "posted_at": parse_dt(data.get("datePosted"))}
        raise ValueError("no JobPosting data on the job page")
