import html
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
import respx

from job_radar.db import Db
from job_radar.filter import company_key, listing_reject, min_years_required, reject_reason
from job_radar.models import make_job
from job_radar.notify import format_job
from job_radar.sources.parks import Infopark, Technopark

NOW = datetime.now(timezone.utc)
SOON = date.today() + timedelta(days=20)
TEXT = "Python and SQL work for a fresher. " + "Details. " * 60


def card(slug, title, days_ago, exp="", company="Saints &amp; Masters"):
    """The parts of an infopark.in job card that matter, in the site's own markup."""
    label = f'<li><img src="/img/icons/job.svg" alt="icon">\n <span>\n {exp}\n </span></li>' if exp else ""
    return (f'<div class="company-area job-area"><p class="comp-name mb-1" title="x">\n {title}\n </p>'
            f'<p class="job-comp-name mb-0" title="x">\n {company}\n </p>'
            f'<img src="/img/icons/location.svg"><span class="text-truncate"> Infopark Cherthala </span>{label}'
            f'<li><img src="/img/icons/offline.svg"><span>Onsite</span></li>'
            f'<span>Created Date: {NOW - timedelta(days=days_ago):%d-%b-%Y}</span>'
            f'<span>End Date: {SOON:%d-%b-%Y}</span>'
            f'<a href="https://infopark.in/jobs/{slug}" class="job-apply"><span>Apply Now</span></a></div>')


def job_page(email, text=TEXT):
    copy = html.escape(f'<p>{text} <a href="mailto:someone@else.com">x</a></p>')  # the site repeats the text, escaped
    return (f'<div class="job-description"><p>{text}</p></div><div class="job-description d-none">{copy}</div>'
            f'<div class="line"></div>share your resume at <a href="mailto:{email}">{email}</a>'
            f'<footer><a href="mailto:info@infopark.in">info@infopark.in</a></footer>')


def infopark(pages, details):
    """Mock the site: `pages` are lists of cards, `details` maps a slug to its page or an HTTP error code."""
    respx.get("https://infopark.in/companies-job").mock(
        side_effect=lambda r: httpx.Response(200, text="".join(pages[int(r.url.params["page"]) - 1])))
    return {slug: respx.get(f"https://infopark.in/jobs/{slug}").mock(
        return_value=httpx.Response(page) if isinstance(page, int) else httpx.Response(200, text=page))
        for slug, page in details.items()}


@respx.mock
def test_infopark_reads_new_entry_level_jobs_with_email_and_closing_date(cfg):
    pages = [[card("a/devops-intern-2", "DevOps Intern", 9, "0-1"), card("a/dev", "Python Developer", 9, "3 - 7")],
             [card("b/driver", "Office Driver", 10, "Freshers"), card("b/old", "Software Engineer", 40)],
             [card("c/older", "Software Engineer", 50)],
             None]  # a fourth request would fail the test
    routes = infopark(pages, {"a/devops-intern-2": job_page("careers@saints.com"), "a/dev": 500, "b/driver": 500})
    src = Infopark(httpx.Client(), Db(":memory:"), lambda j: listing_reject(j, cfg))
    jobs = {j.title: j for j in src.fetch()}
    assert src.errors == 0 and set(jobs) == {"DevOps Intern", "Python Developer", "Office Driver"}
    assert not routes["a/dev"].called and not routes["b/driver"].called  # the card already rules them out
    assert reject_reason(jobs["Python Developer"], cfg) == "requires 3+ years"
    assert reject_reason(jobs["Office Driver"], cfg) == "no include keyword in title"
    intern = jobs["DevOps Intern"]
    assert reject_reason(intern, cfg) is None  # 9 days old, but still open
    assert (intern.company, intern.country, intern.closes) == ("Saints & Masters", "IN", SOON)
    assert intern.apply_email == "careers@saints.com" and intern.description.startswith("Experience: 0-1 years. Python")
    text = format_job(intern)
    assert f"Posted 9d ago · closes {SOON.day} {SOON:%b} · via Infopark" in text
    assert "Apply by email: careers@saints.com\nPosting: https://infopark.in/jobs/a/devops-intern-2" in text


@respx.mock
def test_infopark_without_an_application_email_ignores_the_parks_own():
    infopark([[card("a/x", "Intern", 1)], []], {"a/x": job_page("info@infopark.in")})
    (job,) = Infopark(httpx.Client(), Db(":memory:")).fetch()
    assert job.apply_email is None and "Apply: https://infopark.in/jobs/a/x" in format_job(job)


@respx.mock
def test_broken_job_page_waits_for_the_next_run_and_the_rest_go_on():
    infopark([[card(f"a/{i}", f"Intern {i}", 1) for i in range(3)], []],
             {"a/0": job_page("a@b.com"), "a/1": 500, "a/2": job_page("a@b.com")})
    src = Infopark(httpx.Client(), Db(":memory:"))
    assert [j.title for j in src.fetch()] == ["Intern 0", "Intern 2"] and src.errors == 0


@respx.mock
def test_site_failure_is_reported_and_stops_the_requests():
    routes = infopark([[card(f"a/{i}", f"Intern {i}", 1) for i in range(5)]], {f"a/{i}": 500 for i in range(5)})
    src = Infopark(httpx.Client(), Db(":memory:"))
    assert src.fetch() == [] and src.errors == 1
    assert [r.called for r in routes.values()] == [True, True, True, False, False]
    infopark([["<h1>New design</h1>"]], {})
    src = Infopark(httpx.Client(), Db(":memory:"))
    assert src.fetch() == [] and src.errors == 1  # no job cards at all is a failure, not an empty day


@respx.mock
def test_technopark_feed_and_job_page(cfg):
    def row(i, title, days_ago):
        return {"id": i, "job_title": title, "posted_date": f"{NOW - timedelta(days=days_ago):%Y-%m-%d}",
                "closing_date": SOON.isoformat(), "company": {"company": "REIZEND  (P) Ltd"}}

    pages = [[row(1, "Junior DevOps Engineer || 0-2 Years", 13)], [row(2, "Junior Engineer", 31)]]
    respx.get("https://technopark.in/api/paginated-jobs").mock(
        side_effect=lambda r: httpx.Response(200, json={"data": pages[int(r.url.params["page"]) - 1]}))
    listing = {"job_description": f"<p>{TEXT}</p>", "preferred_skills": "<li>Docker</li>",
               "contact_email": "careers@reizend.ai"}
    data = html.escape(json.dumps({"props": {"jobListing": listing}}))
    respx.get("https://technopark.in/job-details/1").respond(text=f'<div id="app" data-page="{data}"></div>')
    (job,) = Technopark(httpx.Client(), Db(":memory:"), lambda j: listing_reject(j, cfg)).fetch()
    assert reject_reason(job, cfg) is None and job.country == "IN" and job.closes == SOON
    assert "Python and SQL" in job.description and job.description.endswith("Docker")
    assert job.company == "REIZEND (P) Ltd" and job.apply_email == "careers@reizend.ai"


def test_closing_date_decides_instead_of_the_age_limit(cfg):
    def age(days, closes):
        return listing_reject(make_job("x", "1", "Junior Developer", "A", "Kochi", "", "", NOW - timedelta(days=days),
                                       closes=closes), cfg)

    assert age(20, SOON) is None and age(20, None) == "too old" and age(31, SOON) == "too old"
    assert age(1, date.today() - timedelta(days=2)) == "closed"


@pytest.mark.parametrize("label,want", [
    ("0 – 3+years", 0), ("0.6 - 1 years", 0), ("1.5 years", 1), ("10–12+ years", 10), ("2 Plus Years", 2),
    ("upto 3 years", None), ("up to 10 years", None), ("0-6 MONTHS", None), ("5 + years", 5), ("3 To 5 Years", 3),
])
def test_experience_labels(label, want):
    assert min_years_required(f"Experience: {label}.") == want


def test_indian_company_suffix():
    assert company_key("REIZEND (P) Ltd") == company_key("Reizend Pvt. Ltd.") == "reizend"
