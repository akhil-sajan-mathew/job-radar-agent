import logging
import re
import time

import httpx

from ..models import Job, make_job

log = logging.getLogger(__name__)
PACE = 0.5  # seconds between requests
USER_AGENT = "job-radar/0.1 (personal job alert tool)"


def new_client() -> httpx.Client:
    return httpx.Client(timeout=15, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


def get(client: httpx.Client, url: str, retry: bool = True, method: str = "GET", **kwargs) -> httpx.Response:
    """GET (or `method`) with one retry on network errors, 429 and 5xx."""
    for attempt in (1, 2):
        time.sleep(PACE)
        try:
            r = client.request(method, url, **kwargs)
            if r.status_code == 429 or r.status_code >= 500:
                raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
            r.raise_for_status()
            return r
        except httpx.HTTPError:
            if attempt == 2 or not retry:
                raise
            time.sleep(2)
    raise AssertionError("unreachable")


def get_json(client: httpx.Client, url: str, retry: bool = True, method: str = "GET", **kwargs) -> dict | list:
    return get(client, url, retry, method, **kwargs).json()


class Details:
    """Second request for the full description of postings whose search results have none. Only for
    postings not seen before and not `unwanted` (filter.listing_reject), at most `cap` a run (the rest are left
    out and come back next run); after the first failure the rest go out title-only, like alert-email jobs,
    rather than being held back. With `hold` it is the other way round: a posting whose page fails waits for the
    next run, and the third failure is raised."""

    def __init__(self, db, cap: int, unwanted=lambda job: None, hold: bool = False):
        self.db, self.left, self.refused, self.unwanted = db, cap, False, unwanted
        self.hold, self.failed = hold, 0

    def fill(self, fetch, **job) -> Job | None:
        """`job` is make_job's arguments, the description being what the search result says, if anything;
        `fetch()` returns the fields to add or replace, at least `description`."""
        bare = make_job(**{"description": ""} | job)
        if self.refused or self.db.seen(bare.id) or self.unwanted(bare):
            return bare  # the pipeline drops a seen or unwanted posting, so its description is never needed
        if self.left <= 0:
            return None
        try:
            extra = fetch()
            self.left -= 1
        except Exception as e:
            if self.hold:
                self.failed += 1
                if self.failed == 3:  # not a broken page but the site
                    raise
                log.warning("%s left for the next run: %s", bare.url, e)
                return None
            log.warning("%s descriptions refused, sending title-only: %s", job.get("source"), e)
            self.refused = True
            return bare
        return make_job(**(job | extra))


def board_name(token: str) -> str:
    """Token as a company name for boards whose API has none: 'brillio-2' -> 'Brillio'."""
    return re.sub(r"-\d+$", "", token).replace("-", " ").title()


class BoardSource:
    """Company ATS boards: one URL per token; a failing board is logged and skipped."""

    name = ""

    def __init__(self, tokens: list[str], client: httpx.Client):
        self.tokens, self.client, self.errors = tokens, client, 0

    def url(self, token: str) -> str:
        raise NotImplementedError

    def params(self) -> dict:
        return {}

    def parse(self, token: str, data) -> list[Job]:
        raise NotImplementedError

    def fetch(self) -> list[Job]:
        jobs: list[Job] = []
        for token in self.tokens:
            try:
                jobs += self.parse(token, get_json(self.client, self.url(token), params=self.params()))
            except Exception as e:  # isolate per board: bad token or changed format
                self.errors += 1
                log.warning("%s/%s failed: %s", self.name, token, e)
        return jobs
