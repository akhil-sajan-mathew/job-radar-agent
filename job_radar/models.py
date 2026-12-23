import hashlib
import html
import re
import unicodedata
from datetime import date, datetime, timezone
from typing import Literal
from urllib.parse import quote_plus

from pydantic import BaseModel, Field

from .guard import clean

Country = Literal["AE", "IN", "OTHER"]

_AE = re.compile(
    r"dubai|abu dhabi|sharjah|ajman|ras al.khaimah|fujairah|umm al.quwain|al ain"
    r"|united arab emirates|\buae\b"
)
_IN = re.compile(
    r"\bindia\b|\bind\b|bengaluru|bangalore|hyderabad|pune|chennai|mumbai|delhi|gurgaon|gurugram"
    r"|noida|kolkata|ahmedabad|kochi|cochin|trivandrum|thiruvananthapuram|coimbatore|jaipur"
    # alert emails often name just the town or the state
    r"|kerala|ernakulam|kottayam|kollam|borivali|thrissur|kozhikode|calicut|karnataka|mysuru|mysore|tamil nadu|madurai"
    r"|tiruchirappalli|telangana|andhra|visakhapatnam|vizag|vijayawada|maharashtra|nagpur|nashik|\bgoa\b|gujarat"
    r"|vadodara|surat\b(?! thani)|rajasthan|haryana|mohali|chandigarh|uttar pradesh|lucknow|madhya pradesh|indore"
    r"|west bengal|odisha|bhubaneswar"
)


def country_from_location(location: str) -> Country:
    loc = unicodedata.normalize("NFKD", location.lower())
    loc = "".join(c for c in loc if not unicodedata.combining(c))  # Glassdoor writes "Hyderābād"
    if _AE.search(loc):
        return "AE"
    if _IN.search(loc):
        return "IN"
    return "OTHER"  # bare "Remote" lands here on purpose


def search_link(company: str, title: str, place: str = "") -> str:
    """Google search for the exact company and title, for when a posting has no link of its own."""
    title = re.sub(r"\s*-\s*R?\d{5,}$", "", title)  # requisition ids like "- R01574115"
    company = re.sub(r"[\s,]*\b(private limited|pvt\.? ltd\.?|ltd\.?|limited|llc|inc\.?|fz-?llc|fzco|fze)$", "",
                     company, flags=re.I)  # sites drop or abbreviate these
    return "https://www.google.com/search?q=" + quote_plus(f'"{company}" "{title}" {place}'.strip())


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", html.unescape(text))  # Greenhouse sends escaped HTML
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def parse_dt(value: str | int | float | None) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):  # Lever: epoch milliseconds
        return datetime.fromtimestamp(value / 1000, timezone.utc)
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class MustHave(BaseModel):
    requirement: str
    met: bool


class Match(BaseModel):
    """The scoring model's verdict on one job."""

    score: int = Field(ge=0, le=100)
    reason: str
    experience_required: str = "not stated"
    fresher_friendly: bool = True
    visa_or_relocation: str = "not stated"
    missing_skills: list[str] = []
    must_haves: list[MustHave] = []  # hard requirements the posting states; empty in scores cached before this


class Job(BaseModel):
    id: str
    source: str
    title: str
    company: str
    location: str
    country: Country
    url: str
    description: str
    posted_at: datetime | None
    fetched_at: datetime
    salary: str | None = None
    remote: bool | None = None
    closes: date | None = None  # last day to apply, on boards that state it
    apply_email: str | None = None  # where to send the resume, on boards without an apply form
    match: Match | None = None  # set by the scorer
    flags: list[str] = []  # posting-guard findings, shown in the alert

    @property
    def title_only(self) -> bool:
        """The model only had the title to go on: alert emails (the description is the subject) and feeds that send
        just an intro (IBM's is ~250 characters, with the experience requirement on the job page)."""
        return self.source.startswith("email:") or len(self.description) < 400


def make_job(
    source: str,
    source_id: str,
    title: str,
    company: str,
    location: str,
    url: str,
    description: str | None,
    posted_at: datetime | None,
    salary: str | None = None,
    remote: bool | None = None,
    closes: date | None = None,
    apply_email: str | None = None,
) -> Job:
    key = f"{source}:{source_id}" if source_id else f"{company}|{title}|{location}".lower()
    text, flags = clean(description)
    return Job(
        id=hashlib.sha1(key.encode()).hexdigest()[:16],
        source=source,
        title=title.strip(),
        company=company.strip(),
        location=location.strip(),
        country=country_from_location(location),
        url=url,
        description=text[:15000],  # the experience asked for can sit past 6,000 characters
        posted_at=posted_at,
        fetched_at=datetime.now(timezone.utc),
        salary=salary,
        remote=remote,
        closes=closes,
        apply_email=apply_email,
        flags=flags,
    )
