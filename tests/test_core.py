from datetime import datetime, timedelta, timezone

import pytest

from job_radar.config import Config, load_config
from job_radar.db import Db
from job_radar.filter import min_years_required, reject_reason
from job_radar.models import country_from_location, make_job, strip_html
from job_radar.notify import format_job, rank


@pytest.mark.parametrize("loc,want", [
    ("Dubai - United Arab Emirates", "AE"), ("UAE", "AE"), ("Abu Dhabi", "AE"),
    ("Bengaluru, Karnataka", "IN"), ("Remote India", "IN"), ("Pune", "IN"),
    ("Remote", "OTHER"), ("London", "OTHER"), ("", "OTHER"),
])
def test_country(loc, want):
    assert country_from_location(loc) == want


@pytest.mark.parametrize("text,want", [
    ("0-2 years of experience", 0), ("1+ years experience", 1), ("minimum 3 years experience", 3),
    ("5-7 years of experience required", 5), ("2+ years experience preferred", None),
    ("founded 10 years ago", None), ("no requirement", None), ("0 to 2 years experience", 0),
    ("ROLE REQUIREMENTS - 3+ years in IT systems engineering", 3), ("a legacy of 150+ years", None),
])
def test_experience(text, want):
    assert min_years_required(text) == want


PAD = "Details. " * 60  # long enough to count as a real description, not title-only


def job(**kw):
    d = dict(source="x", source_id="1", title="Software Engineer", company="Acme", location="Dubai",
             url="http://a", description="Python role. " + "Details. " * 60, posted_at=datetime.now(timezone.utc))
    return make_job(**{**d, **kw})


def test_filter(cfg):
    assert reject_reason(job(), cfg) is None
    assert reject_reason(job(title="Senior Software Engineer"), cfg)
    assert reject_reason(job(location="London"), cfg)
    assert reject_reason(job(posted_at=datetime.now(timezone.utc) - timedelta(days=30)), cfg) == "too old"
    assert reject_reason(job(description="engineer, 4+ years of experience"), cfg)
    assert reject_reason(job(description="engineer, 0-2 years of experience " + PAD), cfg) is None
    assert reject_reason(job(title="Chef", description="cook"), cfg) == "no include keyword"
    assert reject_reason(job(posted_at=None), cfg) is None  # unknown date is kept


def test_job_id_stable_and_html_stripped():
    assert job().id == job().id and job().id != job(source_id="2").id
    assert strip_html("&lt;p&gt;Hi&nbsp;<b>there</b>&lt;/p&gt;") == "Hi there"
    assert len(job(description="a" * 9000).description) == 6000


def test_db_seen_usage_and_dry(tmp_path):
    db = Db(tmp_path / "s.db")
    j = job()
    assert not db.seen(j.id)
    db.save(j, "notified")
    assert db.seen(j.id)
    assert db.add_usage("jsearch", "2026-10") == 1 and db.add_usage("jsearch", "2026-10") == 2
    assert Db(tmp_path / "s.db").usage("jsearch", "2026-10") == 2  # persists
    dry = Db(tmp_path / "d.db", dry=True)
    dry.save(j, "notified")
    dry.set_meta("k", "v")
    assert not dry.seen(j.id) and dry.get_meta("k") is None
    assert dry.add_usage("jsearch", "2026-10") == 1  # quota is always counted


def test_health_streak():
    db = Db(":memory:")
    assert [db.record_health("s", ok) for ok in (False, False, False, True)] == [1, 2, 3, 0]


def test_format_and_rank():
    now = datetime.now(timezone.utc)
    uae = job(posted_at=now - timedelta(hours=2), source="greenhouse")
    ind = job(source_id="2", location="Pune", posted_at=now)
    assert rank([ind, uae])[0] is uae
    text = format_job(uae, now)
    assert "🇦🇪 Software Engineer" in text and "Posted 2h ago · via Greenhouse" in text and "Apply: http://a" in text


def test_config_validation(tmp_path):
    bad = tmp_path / "c.yaml"
    bad.write_text("profile: {}")
    with pytest.raises(SystemExit):
        load_config(bad)
    c = load_config("config.yaml")
    assert isinstance(c, Config)
    data = c.model_dump()
    data["jsearch"]["queries"] *= 2  # 6 queries
    with pytest.raises(ValueError):
        Config.model_validate(data)


def test_env_file_loader(tmp_path, monkeypatch):
    from job_radar.main import load_env_file
    f = tmp_path / ".env"
    f.write_text('# c\nA_KEY=abc\nB_KEY=\nC_KEY="q v"\nA_SET=file\n')
    monkeypatch.setenv("A_SET", "real")
    for k in ("A_KEY", "B_KEY", "C_KEY"):
        monkeypatch.delenv(k, raising=False)
    load_env_file(str(f))
    import os
    assert (os.environ["A_KEY"], os.environ["C_KEY"], os.environ["A_SET"]) == ("abc", "q v", "real")
    assert "B_KEY" not in os.environ  # empty values stay unset


def test_summary_stays_under_telegram_limit_and_only_marks_listed():
    import httpx
    import respx

    from job_radar.notify import SUMMARY_CHARS, Notifier
    jobs = [job(source_id=str(i), title=f"Engineer {i}", url="http://x/" + "a" * 300) for i in range(60)]
    with respx.mock:
        route = respx.post("https://api.telegram.org/botT/sendMessage").respond(json={"ok": True})
        sent = Notifier("T", "C", httpx.Client()).notify_jobs(jobs)
    texts = [__import__("json").loads(c.request.content)["text"] for c in route.calls]
    assert all(len(t) <= 4096 for t in texts)
    assert len(sent) == 10 + len(texts[-1].split("\n\n")) - 1 < 60  # individually sent + those listed; rest retried
    assert "rest next run" in texts[-1] and SUMMARY_CHARS < 4096


def test_email_jobs_need_fresher_title_and_intern_is_a_word(cfg):
    assert reject_reason(job(source="email:glassdoor", title="Full Stack Developer"), cfg)
    assert reject_reason(job(source="email:glassdoor", title="Full Stack Developer Internship"), cfg) is None
    assert reject_reason(job(source="email:linkedin", title="Graduate Software Engineer"), cfg) is None
    assert reject_reason(job(source="jsearch", title="Full Stack Developer"), cfg) is None  # has a real description
    assert reject_reason(job(title="International Sales Rep", description="sell"), cfg) == "no include keyword"


def test_fuzzy_dedupe_prefers_direct_link_and_skips_already_notified():
    from job_radar.filter import fuzzy_duplicates
    agg = job(source_id="1", source="jsearch", title="Graduate Software Engineer", company="Acme Corp.")
    direct = job(source_id="2", source="greenhouse", title="Graduate Software Engineer ", company="acme corp")
    other_country = job(source_id="3", source="jsearch", title="Graduate Software Engineer",
                        company="Acme Corp", location="Pune")
    different = job(source_id="4", source="jsearch", title="Marketing Manager", company="Acme Corp")
    kept, dups = fuzzy_duplicates([agg, direct, other_country, different], [])
    assert {j.id for j in kept} == {direct.id, other_country.id, different.id} and dups == [agg]
    kept, dups = fuzzy_duplicates([agg], [("Acme Corp", "Graduate Software Engineer", "AE")])
    assert kept == [] and dups == [agg]


def test_gate_drops_what_the_model_says_a_fresher_cannot_meet(cfg):
    from job_radar.filter import gate
    from job_radar.models import Match, MustHave
    ok = Match(score=85, reason="fit")
    assert gate(ok, cfg) is None
    assert gate(ok.model_copy(update={"fresher_friendly": False}), cfg) == "model: not fresher-friendly"
    assert gate(ok.model_copy(update={"experience_required": "3-5 years"}), cfg) == "model: requires 3+ years"
    assert gate(ok.model_copy(update={"experience_required": "0-1 years"}), cfg) is None
    assert gate(ok.model_copy(update={"experience_required": "2+ years preferred"}), cfg) is None
    must = [MustHave(requirement="B.Tech", met=True), MustHave(requirement="AWS certification", met=False)]
    assert gate(ok.model_copy(update={"must_haves": must}), cfg) == "unmet must-have: AWS certification"


def test_title_only_jobs_are_capped_labelled_and_gated(cfg):
    from collections import Counter

    from job_radar.main import score_jobs
    from job_radar.models import Match

    class Fake:
        model, daily_limit, tokens = "m", 500, 0

        def __init__(self, matches):
            self.matches = matches

        def score(self, job):
            return self.matches[job.title]

        def used_today(self, model):
            return 0

    email = job(source="email:glassdoor", title="AWS Engineer (Fresher)",  # description = email subject
                description="Hi, check out jobs applied by your peers")
    full = job(source_id="2", title="Graduate Engineer")
    gated = job(source_id="3", title="Cloud Engineer")
    fake = Fake({email.title: Match(score=90, reason="fit"), full.title: Match(score=90, reason="fit"),
                 gated.title: Match(score=95, reason="fit", fresher_friendly=False)})
    stats = Counter()
    keep, _ = score_jobs([email, full, gated], cfg, Db(":memory:"), fake, stats)
    assert {j.title: j.match.score for j in keep} == {email.title: 70, full.title: 90} and stats["gated"] == 1
    text = format_job(email)
    assert "📧 Title only" in text and "Fresher-friendly" not in text
    assert "google.com/search?q=%22Acme%22+%22AWS+Engineer+%28Fresher%29%22" in text and "linkedin" not in text


def test_excluded_companies_and_fee_postings(cfg):
    assert reject_reason(job(company="WEINTERN PVT LTD", title="AI/ML Intern"), cfg) == "excluded company"
    assert reject_reason(job(description="Software engineer trainee. Registration fee of Rs. 5000"), cfg)
    assert reject_reason(job(description="Paid internship for engineers, no fees " + PAD), cfg) is None


def test_paid_course_internships_need_two_signals(cfg):
    mill = ("ML Intern. Stipend: Performance-Based, up to 30,000/month. Internship completion certificate. "
            "Letter of Recommendation based on performance.")  # TalentConnect, seen on LinkedIn
    assert reject_reason(job(title="ML Intern", description=mill), cfg) == \
        "looks like a paid course or certificate internship"
    assert reject_reason(job(title="AI Intern", url="https://forms.gle/abc", description="Stipend up to 10,000"), cfg)
    siemens = "AI intern, Python. Internship Support and Benefits: an internship completion certificate."
    assert reject_reason(job(title="AI Intern", description=siemens), cfg) is None


def test_other_listings_link_only_for_aggregator_links():
    assert "Other listings" not in format_job(job(source="lever", company="Brillio", title="Engineer"))
    text = format_job(job(source="jsearch", company="Brillio", title="Engineer, Cloud Engineering - R01574115"))
    assert "q=%22Brillio%22+%22Engineer%2C+Cloud+Engineering%22\n" in text


@pytest.mark.parametrize("a, b", [  # repeats seen in live alerts
    (("3Wheels.Ai", "AI/LLM Associate Engineer"), ("3Wheels AI", "Associate AI/LLM Engineer")),
    (("TGH Software Solutions", "Associate Software Developer"),
     ("TGH Software Solutions", "Associate Software Developer (Fresher)")),
    (("Greytrix", "Fresher - Opening For Software Engineer"),
     ("Greytrix", "Fresher Opening For Software Engineer Navi Mumbai (India)")),
    (("techolution", "Associate MERN Engineer- Remote Work"), ("Techolution", "Associate MERN Engineer")),
    (("Infor Inc.", "Software Engineer, Associate"), ("Infor", "Software Engineer, Associate")),
])
def test_dedupe_catches_reposts(a, b):
    from job_radar.filter import fuzzy_duplicates
    kept, dups = fuzzy_duplicates([job(company=b[0], title=b[1])], [(a[0], a[1], "AE")])
    assert dups and not kept


@pytest.mark.parametrize("a, b", [  # different roles at one company that must both be sent
    ("Intern Bachelors AI", "Intern Bachelors Software Eng"),
    ("Intern Masters Data Science", "Intern Masters AI"),
    ("AI UI Developer Intern", "AI Full-Stack Developer Intern"),
    ("2027 Campus Hire_Engineer_SW", "2027 Campus Hire_Associate Engineer_SW"),
    ("Software Engineer", "Software Engineer Intern"),
])
def test_dedupe_keeps_different_roles(a, b):
    from job_radar.filter import fuzzy_duplicates
    kept, dups = fuzzy_duplicates([job(title=b)], [("Acme", a, "AE")])
    assert kept and not dups


def test_short_feed_descriptions_count_as_title_only():
    # IBM's feed leaves out the requirements, e.g. "Years of Experience: 5 - 8"
    ibm = job(source="ibm", title="Data Engineer-Data Platforms-AWS", description="Entry Level. A career at IBM")
    assert ibm.title_only and not job().title_only


def test_alert_without_a_link_says_so():
    j = job(source="jsearch", url="https://www.google.com/search?q=%22Maseera%22")
    text = format_job(j)
    assert "No direct link found, search for it: https://www.google.com/search?q=%22Maseera%22" in text
    assert "Apply:" not in text and "Other listings" not in text


def test_jobs_without_a_description_need_a_fresher_title(cfg):
    # Workday sends titles alone when it refuses the description: "Data Engineer 4A" can't be checked for years
    assert reject_reason(job(source="workday", title="Data Engineer 4A", description=""), cfg)
    assert reject_reason(job(source="workday", title="Associate Data Engineer", description=""), cfg) is None
    assert reject_reason(job(source="pagewatch", title="Careers page changed", description="engineer"), cfg) is None
