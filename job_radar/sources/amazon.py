import logging
from datetime import datetime, timezone

from ..models import make_job
from .base import get_json

log = logging.getLogger(__name__)
URL = "https://www.amazon.jobs/en/search.json"
COUNTRIES = ["ARE", "IND"]  # UAE first
# shortcut: tech job families only; Amazon India alone lists ~2,000 jobs, most of them operations and sales
CATEGORIES = ["software-development", "machine-learning-science", "data-science"]


def posted(text: str | None) -> datetime | None:
    try:  # "December  4, 2026"
        return datetime.strptime(" ".join((text or "").split()), "%B %d, %Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class Amazon:
    """The JSON feed behind amazon.jobs search. Undocumented, but it carries the full description and
    the qualifications, so experience requirements are checked before scoring."""

    name = "amazon"

    def __init__(self, client):
        self.client, self.errors = client, 0

    def fetch(self):
        jobs = []
        for code in COUNTRIES:
            try:
                data = get_json(self.client, URL, params={"normalized_country_code[]": code, "category[]": CATEGORIES,
                                                          "result_limit": 100, "sort": "recent"})
                for j in data["jobs"]:
                    text = (f"{j.get('description') or ''} Basic qualifications: {j.get('basic_qualifications') or ''}"
                            f" Preferred qualifications: {j.get('preferred_qualifications') or ''}")
                    jobs.append(make_job(self.name, j["id_icims"], j["title"], "Amazon",
                                         j.get("normalized_location") or j.get("location") or code,
                                         f"https://www.amazon.jobs{j['job_path']}", text, posted(j.get("posted_date"))))
            except Exception as e:
                self.errors += 1
                log.warning("amazon/%s failed: %s", code, e)
        return jobs
