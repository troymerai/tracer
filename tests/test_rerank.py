"""찾은 후보를 순위 모델로 다시 줄 세우는 부분"""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tests.test_verify import chunk
from tracer.config import ConfigError
from tracer.retrieval import rerank
from tracer.retrieval.rerank import Reranker, connect_reranker
from tracer.retrieval.search import Searcher

PLACES = [
    chunk("s0", "안산 공장은 생산 시설을 갖추고 금형을 만듭니다"),
    chunk("s1", "평택 물류센터에서 제품을 보관하고 출고합니다"),
    chunk("s2", "본사는 서울에 있고 영업 조직을 둡니다"),
    chunk("s3", "배당 정책은 이사회에서 정합니다"),
    chunk("s4", "연구소는 신소재를 개발하고 특허를 관리합니다"),
    chunk("s5", "포항 공장에서는 후판을 냅니다"),
    chunk("s6", "최대주주의 지분율은 변동이 없습니다"),
]


@pytest.fixture
def server(monkeypatch):
    """글에 "평택"이 있으면 높은 점수를 준다."""
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def _send(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._send({})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append(body)
            self._send([float("평택" in p) for p in body["passages"]])

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_port}"
    monkeypatch.setattr(rerank, "read_setting", lambda name, default="": url)
    yield asked
    httpd.shutdown()
    httpd.server_close()


def test_ranking_model_moves_the_right_place_up(server):
    query = "생산 시설을 갖춘 공장"
    before = [c.span_id for c in Searcher(PLACES).search(query)]
    after = [c.span_id for c in Searcher(PLACES, rerank=connect_reranker()).search(query)]
    assert before == ["s0", "s5", "s1"]
    assert after == ["s0", "s1", "s5"]
    assert server[0]["query"] == query and len(server[0]["passages"]) == len(before)


def test_word_search_is_used_when_the_server_is_off(monkeypatch):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{free.getsockname()[1]}"
    monkeypatch.setattr(rerank, "read_setting", lambda name, default="": url)
    assert connect_reranker() is None
    query = "생산 시설을 갖춘 공장"  # 대조하는 중에 꺼져도 멈추지 않는다
    assert Searcher(PLACES, rerank=Reranker(url)).search(query) == Searcher(PLACES).search(query)


def test_ranking_server_must_be_this_pc():
    with pytest.raises(ConfigError, match="localhost"):
        Reranker("https://example.com")
