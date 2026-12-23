import html
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from functools import partial

from ..filter import OPEN_DAYS
from ..models import parse_dt, strip_html
from .base import Details, get, get_json

log = logging.getLogger(__name__)
MAX_DETAILS = 20  # job pages fetched per park per run
MAX_PAGES = 40  # both lists end long before this; it only stops a site that repeats a page forever


def address(text: str | None) -> str | None:
    m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text or "")
    return m and m.group(0)


class Park:
    """Job board of a Kerala IT park. Small companies post there and take applications by email, so their jobs
    rarely reach the big job sites. Lists are newest first and give a closing date; one more request per new
    posting fetches the description and the email address."""

    name = ""

    def __init__(self, client, db, unwanted=lambda job: None):
        self.client, self.db, self.unwanted, self.errors = client, db, unwanted, 0

    def listing(self, page: int) -> list[dict]:
        """make_job's arguments for each posting on the page."""
        raise NotImplementedError

    def details(self, job: dict) -> dict:
        raise NotImplementedError

    def fetch(self):
        jobs, details = [], Details(self.db, MAX_DETAILS, self.unwanted, hold=True)
        oldest = datetime.now(timezone.utc) - timedelta(days=OPEN_DAYS)
        try:
            for page in range(1, MAX_PAGES + 1):
                listed = self.listing(page)
                if page == 1 and not listed:
                    raise ValueError("no jobs on the first page, has the layout changed?")
                recent = [j for j in listed if j["posted_at"] >= oldest]
                if not recent:
                    break
                for j in recent:
                    job = details.fill(partial(self.details, j), source=self.name, **j)
                    if job:
                        jobs.append(job)
        except Exception as e:
            self.errors += 1
            log.warning("%s failed: %s", self.name, e)
        return jobs


class Infopark(Park):
    """infopark.in (Kochi, Thrissur, Cherthala). HTML only; robots.txt allows it."""

    name = "infopark"
    CARD = re.compile(r'class="comp-name[^>]*>(.*?)</p>.*?class="job-comp-name[^>]*>(.*?)</p>'
                      r'.*?location\.svg.*?<span[^>]*>(.*?)</span>(.*?)Created Date:\s*([\w-]+)'
                      r'.*?End Date:\s*([\w-]+).*?<a href="([^"]+)" class="job-apply">', re.S)

    def listing(self, page):
        text = get(self.client, "https://infopark.in/companies-job", params={"page": page}).text
        jobs = []
        for card in text.split('class="company-area job-area"')[1:]:
            m = self.CARD.search(card)
            if not m:
                log.warning("infopark: could not read a job on page %d", page)
                continue
            title, company, place, labels, posted, closes, url = m.groups()
            exp = re.search(r"icons/job\.svg.*?<span>(.*?)</span>", labels, re.S)
            exp = re.sub(r"(\d\s*\+?)$", r"\1 years", strip_html(exp.group(1))) if exp else ""  # some just say "3-5"
            jobs.append({"source_id": url, "title": strip_html(title), "company": strip_html(company),
                         "location": f"{strip_html(place)}, Kerala, India", "url": url,
                         "description": f"Experience: {exp}." if exp else "",
                         "posted_at": datetime.strptime(posted, "%d-%b-%Y").replace(tzinfo=timezone.utc),
                         "closes": datetime.strptime(closes, "%d-%b-%Y").date()})
        return jobs

    def details(self, job):
        page = get(self.client, job["url"]).text
        body = page.partition('<div class="job-description">')[2].partition('<div class="job-description d-none">')[0]
        if not body:
            raise ValueError("no description on the job page")
        email = address(page.partition('<div class="line">')[2].partition("mailto:")[2])
        return {"description": f"{job['description']} {body}",
                "apply_email": None if email == "info@infopark.in" else email}  # the park's own, in the footer


class Technopark(Park):
    """technopark.in (Trivandrum), through the feed its job page calls. Undocumented; robots.txt allows it."""

    name = "technopark"
    SITE = "https://technopark.in"

    def listing(self, page):
        data = get_json(self.client, f"{self.SITE}/api/paginated-jobs", params={"page": page, "search": "", "type": ""})
        return [{"source_id": str(j["id"]), "title": j["job_title"], "company": strip_html(j["company"]["company"]),
                 "location": "Technopark, Trivandrum, India", "url": f"{self.SITE}/job-details/{j['id']}",
                 "posted_at": parse_dt(j["posted_date"]),
                 "closes": j["closing_date"] and date.fromisoformat(j["closing_date"])} for j in data["data"]]

    def details(self, job):
        page = get(self.client, job["url"]).text
        data = json.loads(html.unescape(re.search(r'data-page="(.*?)"', page, re.S).group(1)))
        j = data["props"]["jobListing"]
        return {"description": f"{j['job_description']} {j['preferred_skills'] or ''}",
                "apply_email": address(j["contact_email"])}
