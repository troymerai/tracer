"""낱말 검색이 찾은 후보를 작은 순위 모델로 다시 줄 세운다.

이 PC에서 도는 서버(scripts/rerank_server.py)에만 보낸다. 서버가 꺼져 있으면 낱말 검색의 순서를 그대로 쓴다.
"""

import json
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from tracer.config import ConfigError, read_setting

URL = "http://127.0.0.1:8001"
OFF = "순위 모델이 꺼져 있어 근거를 찾는 정확도가 조금 낮습니다"


class Reranker:
    def __init__(self, url: str):
        if urlsplit(url).hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ConfigError("RERANK_URL은 이 PC의 주소(localhost)여야 합니다.")
        self._url = url
        # 요청이 프록시를 거쳐 밖으로 나가지 않게 한다.
        self._open = build_opener(ProxyHandler({})).open

    def ready(self) -> bool:
        try:
            with self._open(self._url, timeout=2) as answer:
                return answer.status == 200
        except (URLError, OSError):
            return False

    def __call__(self, query: str, passages: list[str]) -> list[float] | None:
        body = json.dumps({"query": query, "passages": passages}).encode()
        request = Request(self._url, body, {"Content-Type": "application/json"})
        try:
            with self._open(request, timeout=60) as answer:
                scores = json.load(answer)
        except (URLError, OSError, ValueError):
            return None
        return scores if len(scores) == len(passages) else None


def connect_reranker() -> Reranker | None:
    """서버가 꺼져 있으면 None."""
    reranker = Reranker(read_setting("RERANK_URL", URL))
    return reranker if reranker.ready() else None
