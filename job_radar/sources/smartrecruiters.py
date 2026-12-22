import logging
from datetime import datetime, timedelta, timezone

from ..models import parse_dt
from .base import Details, get_json

log = logging.getLogger(__name__)
API = "https://api.smartrecruiters.com/v1/companies"
COUNTRIES = ["ae", "in"]  # UAE first
MAX_AGE_DAYS = 3
MAX_DETAILS = 8  # description requests per company per run
SECTIONS = ("jobDescription", "qualifications", "additionalInformation")  # companyDescription is boilerplate


class SmartRecruiters:
    """Public Posting API (no key). The list is newest first and has no description, so one more request per
    new posting fetches it. shortcut: one page of 100 per country; Bosch, the busiest, posts ~40 in two days."""

    name = "smartrecruiters"

    def __init__(self, tokens: list[str], client, db, unwanted=lambda job: None):
        self.tokens, self.client, self.db, self.unwanted, self.errors = tokens, client, db, unwanted, 0

    def fetch(self):
        jobs = []
        cutoff = datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)
        for token in self.tokens:
            details = Details(self.db, MAX_DETAILS, self.unwanted)
            for country in COUNTRIES:
                try:
                    data = get_json(self.client, f"{API}/{token}/postings", params={"limit": 100, "country": country})
                    for j in data["content"]:
                        when, loc = parse_dt(j.get("releasedDate")), j.get("location") or {}
                        if when and when < cutoff:
                            break
                        job = details.fill(
                            lambda token=token, j=j: {"description": self.description(token, j)},
                            source=self.name, source_id=f"{token}/{j['id']}", title=j["name"],
                            company=(j.get("company") or {}).get("name", token),
                            location=", ".join(x for x in loc.get("fullLocation", "").split(", ") if x),
                            url=f"https://jobs.smartrecruiters.com/{token}/{j['id']}", posted_at=when,
                            remote=loc.get("remote"))
                        if job:
                            jobs.append(job)
                except Exception as e:
                    self.errors += 1
                    log.warning("smartrecruiters/%s/%s failed: %s", token, country, e)
        return jobs

    def description(self, token, j):
        sections = get_json(self.client, f"{API}/{token}/postings/{j['id']}")["jobAd"]["sections"]
        level = (j.get("experienceLevel") or {}).get("label", "")
        return " ".join([f"Experience level: {level}."] + [(sections.get(s) or {}).get("text") or "" for s in SECTIONS])
