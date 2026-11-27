from ..models import make_job, parse_dt
from .base import BoardSource, board_name


class Workable(BoardSource):
    """Workable's public widget feed: every open job of one account, with its description."""

    name = "workable"

    def url(self, token):
        return f"https://apply.workable.com/api/v1/widget/accounts/{token}"

    def params(self):
        return {"details": "true"}

    def parse(self, token, data):
        return [
            make_job(
                self.name, j["shortcode"], j["title"], data.get("name") or board_name(token),
                ", ".join(p for p in (j.get("city"), j.get("country")) if p), j.get("url") or "",
                j.get("description"), parse_dt(j.get("published_on")), remote=j.get("telecommuting"),
            )
            for j in data.get("jobs", [])
        ]
