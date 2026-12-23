from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError


class Profile(BaseModel):
    target_roles: list[str]
    skills: list[str]
    experience_max_years: int = 1
    resume_path: str = "resume.md"


class Region(BaseModel):
    priority: int
    cities: list[str]


class Locations(BaseModel):
    uae: Region
    india: Region


class Filters(BaseModel):
    include_keywords: list[str]
    exclude_keywords: list[str]
    seniority_keywords: list[str] = []  # like exclude_keywords, unless the title also says intern, junior, graduate...
    exclude_companies: list[str] = []  # matched ignoring case, spaces, punctuation and Inc/Ltd/Pvt
    max_job_age_days: int = 7
    email_requires_fresher_title: bool = True


class Scoring(BaseModel):
    model: str = "gemini-3.1-flash-lite"  # Google AI Studio free tier; any generateContent model name works
    fallback_model: str = "gemini-3.5-flash-lite"  # tried when the main model is overloaded
    notify_threshold: int = 65
    title_only_max_score: int = 70  # jobs from alert emails were scored on their title alone
    max_jobs_scored_per_run: int = 60
    daily_limit: int = 500  # free-tier requests/day per model (AI Studio > Rate Limit)
    warn_at: int = 450


class Cover(BaseModel):
    enabled: bool = True
    min_score: int = 80
    max_per_run: int = 3
    research: bool = False  # one Google-Search-grounded call per note; not on the free tier
    budget: int = 400  # notes stop at this many requests/day per model, leaving the rest for scoring


class Telegram(BaseModel):
    webhook: bool = False  # true once the Cloudflare relay is set up: Telegram then refuses getUpdates


class Companies(BaseModel):
    greenhouse: list[str] = []
    lever: list[str] = []
    ashby: list[str] = []
    smartrecruiters: list[str] = []
    workable: list[str] = []


class JobSpySearch(BaseModel):
    term: str
    location: str
    country_indeed: str = "india"  # Indeed/Glassdoor country, e.g. "united arab emirates"


class JobSpy(BaseModel):
    """Off by default: scrapes the boards' own back ends, against their terms, often blocked from cloud IPs."""

    enabled: bool = False
    sites: list[str] = ["linkedin", "indeed", "glassdoor", "naukri", "bayt"]
    searches: list[JobSpySearch] = []
    results_wanted: int = 20
    hours_old: int = 72
    fetch_description: bool = True  # one more page per job on boards whose search results have none


class Portals(BaseModel):
    emirates: bool = False
    ibm: bool = False
    amazon: bool = False
    infopark: bool = False
    technopark: bool = False


class WorkdaySite(BaseModel):
    company: str
    url: str  # the careers page, e.g. https://genpact.wd108.myworkdayjobs.com/External_Careers
    country: str = ""  # keep only offices whose name contains this, e.g. "India"; empty = everywhere
    max_age_days: int = 3
    often_blocked: bool = False  # answers only some runs: a refusal is logged but isn't a source failure


class Site(BaseModel):
    company: str
    url: str  # the careers site's root, e.g. https://careers.qualcomm.com


class EightfoldSite(Site):
    domain: str  # the "domain" the site's search sends, usually the company's web domain


class OracleSite(Site):
    site: str  # the site number in the careers URL, e.g. CX_1001 in .../sites/CX_1001/...


class PageWatch(BaseModel):
    name: str
    url: str
    location: str = "United Arab Emirates"  # country hint for the alert


class JSearchQuery(BaseModel):
    query: str
    country: str


class JSearch(BaseModel):
    queries: list[JSearchQuery] = Field(max_length=3)
    date_posted: str = "3days"
    job_requirements: str = ""  # JSearch filter, e.g. "no_experience,under_3_years_experience"
    blocked_publishers: list[str] = []  # skip apply links whose host or publisher contains one of these
    min_hours_between_runs: int = 11
    monthly_limit: int = 190
    renews_on_day: int = 1  # day of the month the RapidAPI plan renews: the day you subscribed
    warn_at: int = 188


class Config(BaseModel):
    profile: Profile
    locations: Locations
    filters: Filters
    scoring: Scoring = Scoring()
    cover: Cover = Cover()
    telegram: Telegram = Telegram()
    companies: Companies = Companies()
    jobspy: JobSpy = JobSpy()
    jsearch: JSearch
    portals: Portals = Portals()
    workday: list[WorkdaySite] = []
    eightfold: list[EightfoldSite] = []
    oracle: list[OracleSite] = []
    talentbrew: list[Site] = []
    phenom: list[Site] = []
    page_watch: list[PageWatch] = []


def load_config(path: str | Path = "config.yaml") -> Config:
    try:
        return Config.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, ValidationError) as e:
        raise SystemExit(f"Invalid config {path}:\n{e}") from e
