import logging
from datetime import date, datetime, timezone

from ..config import Config
from ..models import make_job

log = logging.getLogger(__name__)


def _v(x):
    """pandas leaves NaN in empty cells"""
    return None if x is None or x != x else x


class JobSpy:
    """Optional: LinkedIn, Indeed, Glassdoor, Naukri and Bayt through the python-jobspy library, which calls
    the boards' own back ends without logging in. Off by default (jobspy.enabled): this is scraping, against
    those sites' terms, and from GitHub's servers it is often blocked. Not in requirements.txt:
    `pip install python-jobspy` (and add it to the workflow) before turning it on."""

    name = "jobspy"

    def __init__(self, cfg: Config):
        self.cfg, self.errors = cfg, 0

    def fetch(self):
        try:
            from jobspy import scrape_jobs
        except ImportError:
            self.errors += 1
            log.warning("jobspy enabled but python-jobspy is not installed")
            return []
        c, jobs = self.cfg.jobspy, []
        for s in c.searches:
            try:
                rows = scrape_jobs(site_name=c.sites, search_term=s.term, location=s.location,
                                   results_wanted=c.results_wanted, hours_old=c.hours_old,
                                   country_indeed=s.country_indeed, fetch_description=c.fetch_description)
            except Exception as e:  # a blocked board or a changed page
                self.errors += 1
                log.warning("jobspy %r failed: %s", s.term, e)
                continue
            for r in rows.to_dict("records"):
                posted = _v(r.get("date_posted"))
                if isinstance(posted, date) and not isinstance(posted, datetime):
                    posted = datetime(posted.year, posted.month, posted.day, tzinfo=timezone.utc)
                jobs.append(make_job(
                    f"jobspy:{r.get('site')}", str(_v(r.get("id")) or ""), r.get("title") or "",
                    _v(r.get("company")) or "", _v(r.get("location")) or s.location,
                    _v(r.get("job_url_direct")) or r.get("job_url") or "", _v(r.get("description")), posted,
                    remote=_v(r.get("is_remote")),
                ))
        return jobs
