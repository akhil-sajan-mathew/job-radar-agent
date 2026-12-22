import httpx
import respx

from job_radar.db import Db
from job_radar.main import run
from job_radar.notify import Notifier
from job_radar.sources.adzuna import Adzuna
from job_radar.sources.ashby import Ashby
from job_radar.sources.base import board_name
from job_radar.sources.greenhouse import Greenhouse
from job_radar.sources.jsearch import URL, JSearch, quota_period
from job_radar.sources.lever import Lever

NOW = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()  # stays within max age
JS = {"data": {"cursor": None, "jobs": [{"job_id": "j1", "job_title": "Graduate Engineer", "employer_name": "Acme",
                "job_city": "Dubai", "job_country": "AE", "job_apply_link": "http://apply",
                "job_description": "<p>Python</p>", "job_posted_at_datetime_utc": NOW}]}}


@respx.mock
def test_greenhouse_lever_ashby_parse():
    respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").respond(json={"jobs": [{
        "id": 1, "title": "Engineer", "location": {"name": "Dubai"}, "absolute_url": "http://g",
        "content": "&lt;p&gt;Hello&lt;/p&gt;", "first_published": NOW, "company_name": "Acme"}]})
    respx.get("https://api.lever.co/v0/postings/acme").respond(json=[{
        "id": "l1", "text": "Dev", "categories": {"location": "Pune"}, "hostedUrl": "http://l",
        "descriptionPlain": "Hi", "createdAt": 1760000000000,
        "lists": [{"text": "Job requirements", "content": "<li>Experience Range: 4-6 years</li>"}],
        "additionalPlain": "Location: Pune"}])
    respx.get("https://api.ashbyhq.com/posting-api/job-board/acme").respond(json={"jobs": [
        {"id": "a1", "title": "Dev", "location": "Abu Dhabi", "jobUrl": "http://a", "isRemote": False,
         "publishedAt": NOW, "descriptionPlain": "x"},
        {"id": "a2", "title": "Hidden", "location": "Abu Dhabi", "jobUrl": "http://a", "isListed": False}]})
    c = httpx.Client()
    g, lv, a = Greenhouse(["acme"], c).fetch(), Lever(["acme"], c).fetch(), Ashby(["acme"], c).fetch()
    assert (g[0].country, g[0].description, g[0].company) == ("AE", "Hello", "Acme")
    assert (lv[0].country, lv[0].posted_at.year) == ("IN", 2025)
    assert lv[0].description == "Hi Job requirements: Experience Range: 4-6 years Location: Pune"
    assert len(a) == 1 and a[0].country == "AE"
    assert board_name("brillio-2") == "Brillio" and board_name("harmattan-ai") == "Harmattan Ai"


@respx.mock
def test_board_failure_isolated():
    respx.get("https://api.lever.co/v0/postings/bad").respond(404)
    respx.get("https://api.lever.co/v0/postings/ok").respond(json=[])
    src = Lever(["bad", "ok"], httpx.Client())
    assert src.fetch() == [] and src.errors == 1


@respx.mock
def test_adzuna(cfg):
    route = respx.get("https://api.adzuna.com/v1/api/jobs/in/search/1").respond(json={"results": [{
        "id": 5, "title": "Dev", "company": {"display_name": "Z"}, "location": {"display_name": "Pune"},
        "redirect_url": "http://z", "description": "d", "created": NOW}]})
    jobs = Adzuna(cfg, "id", "key", httpx.Client()).fetch()
    assert route.call_count == 4 and jobs[0].country == "IN"  # "Remote India" skipped


@respx.mock
def test_jsearch_budget_and_schedule(cfg):
    route = respx.get(URL).respond(json=JS)
    db = Db(":memory:")
    warnings = []
    period = quota_period(cfg)

    js = JSearch(cfg, "k", httpx.Client(), db, warnings.append)
    jobs = js.fetch()
    assert route.call_count == 3 and db.usage("jsearch", period) == 3 and jobs[0].country == "AE"
    assert route.calls[0].request.url.params["date_posted"] == "3days"
    assert route.calls[0].request.url.params["language"] == "en"
    assert JSearch(cfg, "k", httpx.Client(), db, warnings.append).fetch() == []  # not due again
    assert route.call_count == 3

    db.add_usage("jsearch", period, 184)  # 187 used; next call hits 188 -> one warning
    JSearch(cfg, "k", httpx.Client(), db, warnings.append, force=True).fetch()
    assert len(warnings) == 1 and "188/200" in warnings[0]
    JSearch(cfg, "k", httpx.Client(), db, warnings.append, force=True).fetch()
    assert len(warnings) == 1  # warned once per month

    before = route.call_count  # at the 190 cap
    JSearch(cfg, "k", httpx.Client(), db, warnings.append, force=True).fetch()
    assert route.call_count == before


def test_jsearch_quota_month_starts_on_the_renewal_day(cfg, monkeypatch):
    from datetime import datetime, timezone

    from job_radar.sources import jsearch

    def period_on(*date):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(*date, 9, tzinfo=timezone.utc)
        monkeypatch.setattr(jsearch, "datetime", Clock)
        return quota_period(cfg)
    assert cfg.jsearch.renews_on_day == 22
    assert period_on(2026, 12, 21) == "2026-11-22" and period_on(2026, 12, 22) == "2026-12-22"
    assert period_on(2027, 1, 1) == "2026-12-22" and period_on(2027, 3, 21) == "2027-02-22"
    cfg.jsearch.renews_on_day = 1
    assert period_on(2027, 1, 31) == "2027-01-01"


@respx.mock
def test_jsearch_failure_still_counts_and_no_retry(cfg):
    route = respx.get(URL).respond(500)
    db = Db(":memory:")
    js = JSearch(cfg, "k", httpx.Client(), db, print)
    assert js.fetch() == [] and route.call_count == 3 and js.errors == 3


@respx.mock
def test_pipeline_dedupes_across_runs(cfg):
    respx.get(URL).respond(json=JS)
    respx.get("https://api.telegram.org/botT/getUpdates").respond(json={"ok": True, "result": []})
    tg = respx.post("https://api.telegram.org/botT/sendMessage").respond(json={"ok": True})
    db, client = Db(":memory:"), httpx.Client()
    env = {"RAPIDAPI_KEY": "k"}
    n = Notifier("T", "C", client)
    s1 = run(cfg, env, db, n, client, only="jsearch")
    s2 = run(cfg, env, db, n, client, only="jsearch")
    assert s1["notified"] == 1 and s2["notified"] == 0 and s2["already_seen"] == 1  # same id from 3 queries is 1 job
    assert tg.call_count == 1


@respx.mock
def test_failed_send_is_retried_next_run(cfg):
    respx.get(URL).respond(json=JS)
    respx.get("https://api.telegram.org/botT/getUpdates").respond(json={"ok": True, "result": []})
    tg = respx.post("https://api.telegram.org/botT/sendMessage").respond(500)
    db, client = Db(":memory:"), httpx.Client()
    n = Notifier("T", "C", client)
    assert run(cfg, {"RAPIDAPI_KEY": "k"}, db, n, client, only="jsearch")["notified"] == 0
    tg.respond(json={"ok": True})
    assert run(cfg, {"RAPIDAPI_KEY": "k"}, db, n, client, only="jsearch")["notified"] == 1


def test_jsearch_prefers_direct_then_linkedin_and_skips_blocked_publishers(cfg):
    js = JSearch(cfg, "k", httpx.Client(), Db(":memory:"), print)
    base = {"job_apply_link": "https://www.jobleads.com/ae/job/x", "job_publisher": "JobLeads",
            "job_google_link": "https://www.google.com/search?q=x"}
    opt = lambda url, direct=False: {"publisher": "p", "apply_link": url, "is_direct": direct}  # noqa: E731
    named = {**base, "job_title": "Software Development", "employer_name": "Maseera Pvt Ltd", "job_city": "Dubai"}
    assert js._link(named) == (  # only a blocked one: a search for the exact job, not Google's general jobs list
        "https://www.google.com/search?q=%22Maseera%22+%22Software+Development%22+Dubai")
    li, own = "https://www.linkedin.com/jobs/view/1", "https://acme.com/careers/1"
    assert js._link({**base, "apply_options": [opt("https://ae.talent.com/x"), opt(li), opt(own, True)]}) == own
    assert js._link({**base, "apply_options": [opt("https://bayt.com/x"), opt(li)]}) == li
    assert js._link({"job_apply_link": "https://trabajo.org/x"}) == ""


@respx.mock
def test_workable_widget():
    from job_radar.sources.workable import Workable
    respx.get("https://apply.workable.com/api/v1/widget/accounts/acme").respond(json={"name": "Acme", "jobs": [{
        "title": "AI Engineer", "shortcode": "AB1", "url": "https://apply.workable.com/j/AB1", "city": "Dubai",
        "country": "United Arab Emirates", "published_on": "2026-11-07", "description": "<p>LLMs</p>"}]})
    [j] = Workable(["acme"], httpx.Client()).fetch()
    assert (j.company, j.country, j.description, j.url) == ("Acme", "AE", "LLMs", "https://apply.workable.com/j/AB1")


def test_jobspy_is_optional_and_maps_rows(cfg, monkeypatch):
    import sys
    import types

    from job_radar.config import JobSpySearch
    from job_radar.sources.jobspy import JobSpy
    cfg = cfg.model_copy(deep=True)
    cfg.jobspy.searches = [JobSpySearch(term="graduate engineer", location="Dubai")]
    monkeypatch.setitem(sys.modules, "jobspy", None)  # not installed: warns, no crash
    src = JobSpy(cfg)
    assert src.fetch() == [] and src.errors == 1

    class Frame:
        def to_dict(self, orient):
            return [{"site": "linkedin", "id": "li-1", "title": "Graduate Engineer", "company": "Acme",
                     "location": "Dubai, UAE", "job_url": "https://linkedin.com/jobs/view/1",
                     "job_url_direct": float("nan"), "description": "Python", "date_posted": __import__(
                         "datetime").date(2026, 11, 25), "is_remote": False}]
    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=lambda **kw: Frame()))
    [j] = JobSpy(cfg).fetch()
    assert (j.source, j.url, j.country, j.posted_at.day) == ("jobspy:linkedin", "https://linkedin.com/jobs/view/1",
                                                             "AE", 25)


@respx.mock
def test_sources_run_at_the_same_time_and_a_crash_stops_nothing(cfg, monkeypatch):
    import threading

    from job_radar.models import make_job
    respx.post("https://api.telegram.org/botT/sendMessage").respond(json={"ok": True})
    together = threading.Barrier(2, timeout=5)  # opens only if both sources are fetching at once

    class Good:
        errors = 0

        def __init__(self, name):
            self.name = name

        def fetch(self):
            together.wait()
            title = f"Graduate Engineer {self.name}"
            return [make_job(self.name, "1", title, "Acme", "Dubai", "http://a", "x" * 500, None)]

    class Bad:
        name, errors = "bad", 0

        def fetch(self):
            raise RuntimeError("boom")

    monkeypatch.setattr("job_radar.main.build_sources", lambda *a, **k: [Good("lever"), Bad(), Good("ashby")])
    db = Db(":memory:")
    stats = run(cfg, {}, db, Notifier("T", "C", httpx.Client()), httpx.Client())
    assert stats["notified"] == 2 and stats["errors"] == 1 and db.failing() == {"bad": 1}
