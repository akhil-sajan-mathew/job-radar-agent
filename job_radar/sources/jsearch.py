import logging
from datetime import datetime, timedelta, timezone

from ..config import Config
from ..db import Db, now_iso
from ..models import make_job, parse_dt, search_link
from .base import get_json

log = logging.getLogger(__name__)
URL = "https://jsearch.p.rapidapi.com/search-v2"  # API v5; the old /search path no longer exists


def quota_period(cfg: Config) -> str:
    """First day of the current quota month. The plan renews on its own day, so counting from the 1st would stop
    calls while there is quota left, or keep calling when there is none."""
    day = cfg.jsearch.renews_on_day
    return (datetime.now(timezone.utc) - timedelta(days=day - 1)).strftime("%Y-%m-") + f"{day:02d}"


class JSearch:
    """RapidAPI JSearch, free plan (hard monthly cap). Every request is counted in SQLite."""

    name = "jsearch"

    def __init__(self, cfg: Config, key: str, client, db: Db, warn, force: bool = False):
        self.cfg, self.key, self.client, self.db, self.warn, self.force = cfg, key, client, db, warn, force
        self.errors = 0

    def _due(self) -> bool:
        last = self.db.get_meta("jsearch:last_run")
        if self.force or not last:
            return True
        age = datetime.now(timezone.utc) - datetime.fromisoformat(last)
        return age >= timedelta(hours=self.cfg.jsearch.min_hours_between_runs)

    def fetch(self):
        c = self.cfg.jsearch
        if not self._due():
            log.info("jsearch: not due yet, skipping")
            return []
        period = quota_period(self.cfg)
        jobs = []
        for q in c.queries:
            if self.db.usage(self.name, period) >= c.monthly_limit:
                log.warning("jsearch: monthly limit %d reached, not calling", c.monthly_limit)
                break
            used = self.db.add_usage(self.name, period)  # count before calling: failed calls may be billed too
            try:
                data = get_json(
                    self.client, URL, retry=False,  # a retry would burn quota unseen by the counter
                    headers={"X-RapidAPI-Key": self.key, "X-RapidAPI-Host": "jsearch.p.rapidapi.com"},
                    params={"query": q.query, "country": q.country, "date_posted": c.date_posted,
                            "language": "en", "num_pages": 1,
                            **({"job_requirements": c.job_requirements} if c.job_requirements else {})},
                )
            except Exception as e:
                self.errors += 1
                log.warning("jsearch query %r failed: %s", q.query, e)
                continue
            if used >= c.warn_at and self.db.get_meta("jsearch:warned") != period:
                self.warn(f"⚠️ JSearch quota: {used}/200 requests used since {period} (stops at {c.monthly_limit}).")
                self.db.set_meta("jsearch:warned", period)
            for j in data["data"]["jobs"]:  # v5: {"data": {"jobs": [...], "cursor": ...}}
                if url := self._link(j):
                    jobs.append(self._job(j, url))
                else:
                    log.info("jsearch: skipped %r, no usable apply link", j.get("job_title"))
        self.db.set_meta("jsearch:last_run", now_iso())
        return jobs

    def _link(self, j: dict) -> str:
        """Best apply link: the company's own, then LinkedIn, then any other publisher not in
        jsearch.blocked_publishers (paywalled or foreign-language aggregators), then a Google search for the exact job.
        shortcut: apply_options/is_direct/job_publisher are read defensively, not yet checked against a live reply."""
        blocked = [b.lower() for b in self.cfg.jsearch.blocked_publishers]
        options = [(o.get("apply_link") or "", o) for o in j.get("apply_options") or [] if isinstance(o, dict)]
        options.append((j.get("job_apply_link") or "", {"is_direct": j.get("job_apply_is_direct"),
                                                        "publisher": j.get("job_publisher")}))
        ok = [(url, o) for url, o in options if url and not any(
            b in url.lower() or b in str(o.get("publisher") or "").lower() for b in blocked)]
        ok.sort(key=lambda p: (not p[1].get("is_direct"), "linkedin." not in p[0].lower()))
        if ok:
            return ok[0][0]
        # Google's own job_google_link opens a general jobs list, so search for the exact job instead
        title = j.get("job_title")
        return search_link(j.get("employer_name") or "", title, j.get("job_city") or "") if title else ""

    def _job(self, j: dict, url: str):
        loc = ", ".join(p for p in (j.get("job_city"), j.get("job_state"), j.get("job_country")) if p) or (
            j.get("job_location") or "")
        sal = j.get("job_min_salary")
        return make_job(
            self.name, j["job_id"], j["job_title"], j.get("employer_name") or "", loc,
            url, j.get("job_description"),
            parse_dt(j.get("job_posted_at_datetime_utc")),
            salary=f"{sal}-{j.get('job_max_salary')} {j.get('job_salary_currency') or ''}".strip() if sal else None,
            remote=j.get("job_is_remote"),
        )
