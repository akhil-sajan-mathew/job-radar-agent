import re
from datetime import datetime, timedelta, timezone

from .config import Config
from .models import Job, Match

# "3+ years", "5-7 years", "minimum 4 yrs", "0 to 2 years", "0 – 3+years", "0.6 - 1 years": capture the lower bound.
# "up to 3 years" has none
_YEARS = re.compile(r"(?<!\d)(?<!\d\.)(?<!up to )(?<!upto )(\d{1,2})(?:\.\d+)?"
                    r"\s*(?:\+|plus|(?:-|–|to)\s*\d{1,2}(?:\.\d+)?\s*\+?)?\s*(?:years?|yrs?)\b", re.I)
_PREFERRED = re.compile(r"\s*(?:of\s+\w+\s+)?(?:experience\s+)?(?:is\s+)?(?:preferred|a plus|desirable)", re.I)


# Alert emails only have a title, so the experience check is blind: demand a fresher signal instead
_FRESHER = re.compile(
    r"\b(?:graduates?|intern(?:s|ships?)?|trainees?|freshers?|junior|jr|entry[- ]?level|associate|campus"
    r"|apprentice(?:s|ships?)?|new grad|early (?:career|talent)|university"
    r"|(?:sde|engineer|developer|analyst|specialist)\W{0,3}(?:i|1))\b", re.I)
# These also excuse a seniority word in the title: "AI Architecture Intern", "AI Engineer - Junior to Principal Level"
_ENTRY = re.compile(r"\b(?:graduates?|intern(?:s|ships?)?|trainees?|freshers?|junior|jr|entry[- ]?level)\b", re.I)
REPOST_DAYS = 7
OPEN_DAYS = 30  # a posting that states its closing date may be this old: it is still open
PARKS = {"infopark", "technopark"}  # boards for every trade, so the title itself must name a wanted role
# Training institutes posing as employers: the candidate pays them
_FEE = re.compile(r"\b(registration|training|course|enrol?ment|joining|security|program(?:me)?)\s+(fee|fees|charges?)\b"
                  r"|\bfee of\s*(rs\.?|inr|₹)", re.I)
# Paid-course / certificate "internships" (often via recruitment fronts): each pattern is one signal, two reject
_MILL = [re.compile(p, re.I) for p in (
    r"forms\.gle/|docs\.google\.com/forms",
    r"performance[- ]based[^.]{0,30}stipend|stipend[^.]{0,30}performance[- ]based|stipend:?\s*up\s*to",
    r"completion certificate[\s\S]{0,300}letter of recommendation"
    r"|letter of recommendation[\s\S]{0,300}completion certificate",
    r"working professionals[^.]{0,80}career switchers",
)]
_SUFFIX = re.compile(r"\(p\)|\b(inc|llc|ltd|limited|pvt|private|corp|fzco|fze|fz-llc|llp)\b")
# Words that pad a repost's title without changing the job ("(Fresher)", "Remote Work", "Navi Mumbai (India)")
_NOISE = re.compile(r"\b(remote|work|from|home|wfh|fresher|freshers|opening|for|hiring|urgent|immediate|joiners?|jobs"
                    r"|india|uae|dubai|bangalore|bengaluru|mumbai|navi|pune|hyderabad|chennai|kochi)\b")


def company_key(name: str) -> str:
    """'WEINTERN PVT LTD', 'We-intern' -> 'weintern'; '3Wheels.Ai', '3Wheels AI' -> '3wheelsai'."""
    return re.sub(r"[^a-z0-9]", "", _SUFFIX.sub("", name.lower()))


def _title_key(title: str) -> str:
    t = re.sub(r"[^a-z0-9 ]", " ", title.lower().replace("start up", "startup"))
    return re.sub(r"\s+", " ", _NOISE.sub(" ", t)).strip()


def same_title(a: str, b: str) -> bool:
    """Same words in any order, or the longer title is the shorter one (3+ words) with a tail added.
    Tuned on live alerts: catches 'X' vs 'X (Fresher)', keeps 'Intern AI' and 'Intern Data Science' apart."""
    from rapidfuzz import fuzz
    short, long = sorted((_title_key(a), _title_key(b)), key=len)
    return fuzz.token_sort_ratio(short, long) >= 90 or (len(short.split()) >= 3 and long.startswith(short + " "))


def gate(m: Match, cfg: Config) -> str | None:
    """Hard stops on the model's verdict, whatever the score: why the job is dropped, or None."""
    if not m.fresher_friendly:
        return "model: not fresher-friendly"
    exp = m.experience_required.lower()
    years = _YEARS.search(exp)
    if years and "prefer" not in exp and int(years.group(1)) > cfg.profile.experience_max_years:
        return f"model: requires {years.group(1)}+ years"
    unmet = [h.requirement for h in m.must_haves if not h.met]
    if len(unmet) == 1 and m.score >= cfg.cover.min_score:
        return None  # one gap in a strong match (a certificate, "1 year") is yours to judge: the alert names it
    return f"unmet must-have: {', '.join(unmet)}" if unmet else None


def min_years_required(text: str) -> int | None:
    """Smallest experience lower bound mentioned near the word 'experience', else None."""
    mins = []
    for m in _YEARS.finditer(text):
        window = text[max(0, m.start() - 60): m.end() + 60].lower()
        plus = "+" in m.group(0) and int(m.group(1)) <= 15  # "3+ years in IT systems": a requirement however worded
        if not plus and "experience" not in window and "exp" not in window:
            continue  # "founded 10 years ago" etc.
        if _PREFERRED.match(text[m.end(): m.end() + 40]):
            continue
        mins.append(int(m.group(1)))
    return min(mins) if mins else None


def _has_keyword(text: str, cfg: Config) -> bool:
    wanted = cfg.filters.include_keywords + cfg.profile.target_roles
    return any(re.search(r"\b" + re.escape(k.lower()) + r"s?\b", text) for k in wanted)  # whole words


def _words(title: str) -> str:
    return title.lower().replace("_", " ")  # "Software Engineer_Full_Stack": \b sees no word end at an underscore


def listing_reject(job: Job, cfg: Config, now: datetime | None = None) -> str | None:
    """The checks a search result already answers (title, company, age, any experience it states), so that sources
    with a description budget don't spend it on jobs that are dropped anyway."""
    title = _words(job.title)
    if any(k.lower() in title for k in cfg.filters.exclude_keywords) or (
            any(k.lower() in title for k in cfg.filters.seniority_keywords) and not _ENTRY.search(title)):
        return "exclude keyword in title"
    if company_key(job.company) in {company_key(c) for c in cfg.filters.exclude_companies}:
        return "excluded company"
    now = now or datetime.now(timezone.utc)
    if job.closes and job.closes < now.date():
        return "closed"
    max_age = OPEN_DAYS if job.closes else cfg.filters.max_job_age_days
    if job.posted_at and now - job.posted_at > timedelta(days=max_age):
        return "too old"
    years = min_years_required(job.description)
    if years is not None and years > cfg.profile.experience_max_years:
        return f"requires {years}+ years"
    if job.source in PARKS and not _has_keyword(title, cfg):
        return "no include keyword in title"
    return None


def reject_reason(job: Job, cfg: Config, now: datetime | None = None) -> str | None:
    """Lenient pre-filter: returns why a job is dropped, or None to keep it."""
    if reason := listing_reject(job, cfg, now):
        return reason
    title = _words(job.title)
    if _FEE.search(job.description):
        return "asks the candidate for a fee"
    if sum(bool(p.search(f"{job.url} {job.description}")) for p in _MILL) >= 2:
        return "looks like a paid course or certificate internship"
    if job.country == "OTHER":
        return "country not AE/IN"
    if not _has_keyword(f"{title} {job.description.lower()}", cfg):
        return "no include keyword"
    # No description to check the experience in. An email's text is its subject, which can quote another job;
    # a feed's own label ("Entry Level", IBM) or a range that starts at 0 (Naukri) counts.
    signal = title if job.source.startswith("email:") else f"{title} {job.description}"
    if (cfg.filters.email_requires_fresher_title and job.title_only and job.source != "pagewatch"
            and min_years_required(job.description) != 0 and not _FRESHER.search(signal)):
        return "title-only job without fresher signal in title"
    return None


# company-owned links, or the employer's own posting on its park's board
DIRECT = {"greenhouse", "lever", "ashby", "smartrecruiters", "workable", "emirates", "ibm", "workday",
          "amazon", "eightfold", "oracle", "talentbrew", "phenom"} | PARKS


def fuzzy_duplicates(jobs: list[Job], known: list[tuple[str, str, str]],
                     recent: list[tuple[str, str, str]] | None = None) -> tuple[list[Job], list[Job]]:
    """Split jobs into (kept, duplicates): same country, same company (see company_key) and same_title
    against a known (company, title, country) or an earlier kept job. Among duplicates within the batch the
    most direct link (company site / ATS over aggregator over email) wins. A posting on the employer's own
    site is checked against `recent` alerts only: employers reuse titles for new openings ("Interns"), while
    aggregators list the same opening again for weeks."""
    recent = known if recent is None else recent

    def rank_of(j: Job) -> int:
        return 0 if j.source in DIRECT else 2 if j.source.startswith("email:") else 1

    def same(a: tuple[str, str, str], b: tuple[str, str, str]) -> bool:
        return a[2] == b[2] and company_key(a[0]) == company_key(b[0]) and same_title(a[1], b[1])

    kept: list[Job] = []
    dups: list[Job] = []
    for j in sorted(jobs, key=rank_of):
        key = (j.company, j.title, j.country)
        alerted = recent if j.source in DIRECT else known
        if any(same(key, k) for k in alerted) or any(same(key, (k.company, k.title, k.country)) for k in kept):
            dups.append(j)
        else:
            kept.append(j)
    return kept, dups
