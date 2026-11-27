from ..models import make_job, parse_dt, strip_html
from .base import BoardSource, board_name


def _text(j: dict) -> str:
    """Lever keeps requirements in `lists` and the closing part in `additional`; descriptionPlain is often just the
    opener (Brillio's is the title alone)."""
    parts = [j.get("descriptionPlain") or strip_html(j.get("description"))]
    parts += [f"{x.get('text', '')}: {strip_html(x.get('content'))}" for x in j.get("lists") or []]
    parts.append(j.get("additionalPlain") or "")
    return " ".join(p for p in parts if p)


class Lever(BoardSource):
    name = "lever"

    def url(self, token):
        return f"https://api.lever.co/v0/postings/{token}"

    def params(self):
        return {"mode": "json"}

    def parse(self, token, data):
        return [
            make_job(
                self.name, j["id"], j["text"], board_name(token),
                (j.get("categories") or {}).get("location") or "", j["hostedUrl"],
                _text(j), parse_dt(j.get("createdAt")),
            )
            for j in data
        ]
