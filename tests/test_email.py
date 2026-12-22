import email
import re
from email.message import EmailMessage
from pathlib import Path

import httpx
import respx

from job_radar.db import Db
from job_radar.main import run
from job_radar.models import make_job
from job_radar.notify import Notifier
from job_radar.sources.email_alerts import EmailAlerts, parse_message

FIX = Path(__file__).parent / "fixtures"


def fixture(name):
    return email.message_from_bytes((FIX / f"{name}.eml").read_bytes())


def msg(sender="jobs-noreply@linkedin.com", subject="New jobs: Dubai", html="<p>hi</p>", mid="<m1@x>"):
    m = EmailMessage()
    m["From"], m["Subject"], m["Message-ID"], m["Date"] = sender, subject, mid, "Tue, 20 Oct 2026 10:00:00 +0000"
    m.set_content(html, subtype="html")
    return m


def rows(name):
    return [(j.title, j.company, j.country) for j in parse_message(fixture(name), "<x>")]


def test_linkedin_fixture():
    jobs = parse_message(fixture("linkedin"), "<x>")
    assert rows("linkedin") == [
        ("Associate Product Analyst - Intern", "Leadrat Real Estate CRM - Dubai | India", "IN"),
        ("Data Science", "EXL", "IN")]  # nested <a> card: title, "Company · Location", View button
    assert jobs[0].source == "email:linkedin" and jobs[0].url.endswith("/jobs/view/4473092770/")
    assert jobs[0].posted_at.year == 2026


def test_naukri_fixture():
    assert rows("naukri") == [
        ("Data Annotator", "Mosigma It Solution...", "IN"),  # location "Remote" -> India from the URL slug
        ("Customer Support Executive WFH SS", "NoBroker", "IN")]


def test_indeed_fixture_single_job_not_chrome_links():
    assert rows("indeed") == [("Senior AI Developer / Full-Stack Vibe Coder", "XTRA", "AE")]


def test_glassdoor_fixture():
    r = rows("glassdoor")
    assert len(r) == 13 and r[0] == ("Full Stack Cloud Engineer", "Sterling Workforce Enterprises", "IN")
    assert ("Python Backend Engineer", "Techolution", "IN") in r
    assert len({j.id for j in parse_message(fixture("glassdoor"), "<x>")}) == 13  # query-string ids differ


def test_fixtures_contain_no_personal_info():
    for f in FIX.glob("*.eml"):
        assert not re.search(r"akhil|asajan|mathew", f.read_text(encoding="utf-8", errors="ignore"), re.I)


def test_fallback_to_subject_and_first_link():
    html = '<a href="https://click.example.com/x">Open</a>'
    jobs = parse_message(msg(html=html), "<m1@x>")
    assert len(jobs) == 1 and jobs[0].title == "New jobs: Dubai" and jobs[0].url.endswith("/x")
    assert jobs[0].country == "AE"


def test_unknown_sender_ignored_and_garbage_safe():
    assert parse_message(msg(sender="a@evil.com"), "<x>") == []
    assert parse_message(msg(html="<<<not html"), "<x>") == []  # no link at all: nothing, no crash


RAW = (FIX / "linkedin.eml").read_bytes()
MID = "<fixture-linkedin@example.com>"


class FakeImap:
    def __init__(self, raw):
        self.raw, self.calls = raw, []

    def uid(self, cmd, *a):
        self.calls.append((cmd, a))
        if cmd == "search":
            return "OK", [b"1"]
        return "OK", [(b"1", self.raw)]

    def logout(self):
        pass


def test_fetch_uses_peek_and_skips_seen(monkeypatch):
    fake = FakeImap(RAW)
    db = Db(":memory:")
    src = EmailAlerts("u", "p", db)
    monkeypatch.setattr(src, "_connect", lambda: fake)
    assert len(src.fetch()) == 2 and src.processed == [MID]
    assert fake.calls[1][1][1] == "(BODY.PEEK[])"  # read-only, doesn't set \Seen
    q = fake.calls[0][1]  # search only the job-board senders, not the whole inbox
    assert q[1] == "X-GM-RAW" and "from:(linkedin.com OR indeed.com" in q[2] and "newer_than:7d" in q[2]
    db.mark_email(MID)
    src2 = EmailAlerts("u", "p", db)
    monkeypatch.setattr(src2, "_connect", lambda: fake)
    assert src2.fetch() == []


def test_login_failure_counts_error():
    src = EmailAlerts("u", "p", Db(":memory:"))
    src._connect = lambda: (_ for _ in ()).throw(OSError("boom"))
    assert src.fetch() == [] and src.errors == 1


@respx.mock
def test_pipeline_marks_email_only_after_delivery(cfg, monkeypatch):
    tg = respx.post("https://api.telegram.org/botT/sendMessage").respond(500)
    respx.get("https://api.telegram.org/botT/getUpdates").respond(json={"ok": True, "result": []})
    cfg.filters.max_job_age_days = 100000  # the fixture emails have fixed dates
    db, client = Db(":memory:"), httpx.Client()
    n = Notifier("T", "C", client)
    monkeypatch.setattr(EmailAlerts, "_connect", lambda self: FakeImap(RAW))
    env = {"IMAP_USER": "u", "IMAP_APP_PASSWORD": "p"}
    assert run(cfg, env, db, n, client, only="email")["notified"] == 0
    assert not db.email_seen(MID)  # send failed -> will be re-read
    tg.respond(json={"ok": True})
    assert run(cfg, env, db, n, client, only="email")["notified"] == 1  # "Data Science": no fresher signal
    assert db.email_seen(MID)
    assert run(cfg, env, db, n, client, only="email")["notified"] == 0


def test_glassdoor_same_job_in_different_digests_is_one_job():
    from job_radar.sources.email_alerts import _canonical
    a = "https://www.glassdoor.co.in/partner/jobListing.htm?pos=104&guid=AAA&jobListingId=1010297835559&cs=1"
    b = "https://www.glassdoor.co.in/partner/jobListing.htm?pos=101&guid=BBB&jobListingId=1010297835559&cs=9"
    assert _canonical(a) == _canonical(b)


def test_glassdoor_link_is_stable_and_age_comes_from_the_listing_not_the_email():
    from datetime import timedelta

    from job_radar.sources.email_alerts import _glassdoor
    base = "https://www.glassdoor.co.in/partner/jobListing.htm?pos=1&jobListingId=1010297835559&utm_content="
    link, age = _glassdoor(base + "ja-jobpos1-age6d-1010297835559")
    assert link == "https://www.glassdoor.co.in/job-listing/?jl=1010297835559" and age == timedelta(days=6)
    assert _glassdoor(base + "ja-jobpos1-agejp-1")[1] == timedelta(0)
    assert _glassdoor(base + "ja-jobpos1-age5h-1")[1] == timedelta(hours=5)
    assert _glassdoor(base + "junk")[1] is None
    jobs = parse_message(fixture("glassdoor"), "<x>")
    assert jobs[0].url.endswith("?jl=1010297835559") and "utm" not in jobs[0].url
    assert (jobs[0].fetched_at - jobs[0].posted_at).days >= 6  # age6d on top of the email's own date


def test_naukri_date_and_experience_come_from_the_link():
    from datetime import datetime, timezone

    from job_radar.sources.email_alerts import _naukri
    url = "https://www.naukri.com/jd/job-listings-ai-intern-crisil-bengaluru-2-to-5-years-081226504046?xp=2&src=x"
    assert _naukri(url) == (datetime(2026, 12, 8, 12, tzinfo=timezone.utc), "Experience: 2 to 5 years")
    assert _naukri("https://www.naukri.com/jd/job-listings-x-991399504046") == (None, "")  # not a date
    j = parse_message(fixture("naukri"), "<x>")[0]  # ...-0-to-5-years-151026014079: 15 Oct, not the email's date
    assert j.posted_at == datetime(2026, 10, 15, 12, tzinfo=timezone.utc) and "0 to 5 years" in j.description


@respx.mock
def test_linkedin_jobs_get_the_listings_real_age():
    from datetime import datetime, timezone
    page = respx.get("https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4473092770").respond(
        text='<span class="posted-time-ago__text topcard__flavor--metadata">\n 3 weeks ago\n</span>')
    respx.get("https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4473092771").respond(text="<p>no age</p>")
    db = Db(":memory:")
    src = EmailAlerts("u", "p", db, httpx.Client())
    src.fetch = None  # unused: _linkedin_ages is tested directly
    jobs = parse_message(fixture("linkedin"), "<x>")
    jobs[1] = jobs[1].model_copy(update={"url": "https://www.linkedin.com/comm/jobs/view/4473092771/"})
    aged = src._linkedin_ages(jobs)
    assert 20 <= (datetime.now(timezone.utc) - aged[0].posted_at).days <= 22 and aged[1].posted_at is None
    page.respond(429)  # refused: no date, and no more lookups this run
    aged = EmailAlerts("u", "p", db, httpx.Client())._linkedin_ages(jobs)
    assert [j.posted_at for j in aged] == [None, None] and page.call_count == 2


def card(url, *chunks):
    return f'<a href="{url}">' + "".join(f"<div><span>{c}</span></div>" for c in chunks) + "</a>"


def test_bayt_cards():
    url = "https://www.bayt.com/en/uae/jobs/web-developer-{}/?utm_source=x&userToken=SECRET"
    html = (card(url.format(5551), "Web Developer", "Acme LLC", "Dubai", "•", "UAE", "Yesterday", "•", "Easy Apply")
            + card(url.format(5552), "Graduate Engineer", "Beta", "Riyadh", "•", "Saudi Arabia", "30+ days ago", "•")
            + card("https://www.bayt.com/en/uae/jobs/", "See all jobs"))
    sender = "=?utf-8?B?QmF5dC5jb20=?= <a@email.bayt.com>"
    dubai, riyadh = parse_message(msg(sender, "Jobs in UAE", html), "<x>")
    assert (dubai.title, dubai.company, dubai.location) == ("Web Developer", "Acme LLC", "Dubai, UAE")
    assert dubai.url == "https://www.bayt.com/en/uae/jobs/web-developer-5551/"  # no login token
    assert dubai.posted_at.day == 19 and riyadh.posted_at.month == 9  # the email is from 20 Oct
    assert riyadh.country == "OTHER"  # the card names the country, so the subject's "UAE" doesn't count
    (fallback,) = parse_message(msg(sender, "Hi", "<a href='https://www.bayt.com/x?jwt=S'>a</a>"), "<x>")
    assert fallback.company == "Bayt.com" and fallback.url == "https://www.bayt.com/x"


def test_naukrigulf_cards_behind_a_login_redirect():
    from urllib.parse import quote
    path = "/junior-developer-jobs-in-dubai-uae-in-acme-0-to-1-years-n-cd-10050399-jid-181026500408"
    login = "https://www.naukrigulf.com/nglogin/user/mailerLogin?conmailer=SECRET&rUrl=" + quote(
        f"https://www.naukrigulf.com{path}?utm_medium=email", safe="")
    url = "https://ccs-tracking.naukrigulf.com?data=SECRET&redirect=" + quote(login, safe="")
    more = "https://ccs-tracking.naukrigulf.com?redirect=" + quote("https://www.naukrigulf.com/jobseeker/recojobs")
    html = (card(url, "Junior Developer", "Acme", "0 - 1 Years", "Dubai - United Arab Emirates", "Easy Apply", "2d")
            + card(more, "View all jobs"))
    (j,) = parse_message(msg("Naukrigulf <a@naukrigulf.com>", "Your daily job matches", html), "<x>")
    assert (j.title, j.company, j.country) == ("Junior Developer", "Acme", "AE")
    assert j.url == f"https://www.naukrigulf.com{path}"
    assert j.posted_at.day == 18 and "0 to 1 years" in j.description


def test_unrecognised_places_on_india_only_boards_are_india():
    glassdoor = "https://www.glassdoor.{}/partner/jobListing.htm?jobListingId=77"
    html = card(glassdoor.format("co.in"), "Acme", "AI Intern", "Remote")
    assert parse_message(msg("Glassdoor <a@glassdoor.com>", "New jobs", html), "<x>")[0].country == "IN"
    html = card(glassdoor.format("com"), "Acme", "AI Intern", "Remote")
    assert parse_message(msg("Glassdoor <a@glassdoor.com>", "New jobs", html), "<x>")[0].country == "OTHER"


def test_linkedin_links_carry_no_login_token():
    link = "https://www.linkedin.com/comm/jobs/view/44/?midToken=A&otpToken=SECRET"
    html = card(link, "AI Intern", "Acme · Pune") + card(link.replace("44", "45"), "Jobs similar to", "Dev at Acme")
    (j,) = parse_message(msg(html=html), "<x>")
    assert j.url == "https://www.linkedin.com/jobs/view/44/"  # opens without a sign-in
    old = make_job("email:linkedin", "www.linkedin.com/comm/jobs/view/44", "", "", "Pune", "", "", None)
    assert j.id == old.id  # or every job already seen would come back


def test_a_broken_header_does_not_lose_the_email():
    for bad in ("=?utf-8?B?!!!notbase64?=", "=?x-unknown?Q?abc?=", "=?utf-8?Q?=FF=FE?="):
        raw = f"From: {bad} <jobs@naukri.com>\nSubject: {bad}\nContent-Type: text/html\n\n<a href='https://naukri.com/x'>x</a>"
        assert len(parse_message(email.message_from_string(raw), "<x>")) == 1
