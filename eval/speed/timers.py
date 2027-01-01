"""서버 안에서 단계마다 걸린 시간을 적는다.

제품 코드는 그대로 두고 함수의 앞뒤에서 시각만 잰다. 예전 커밋의 코드에도 같은 자를 댈 수 있게 하려는 것이다.
초안의 문장은 적지 않는다.
"""

import functools
import importlib
import threading
import time

# (모듈, 클래스, 함수, 단계 이름). 그 버전에 없는 것은 건너뛴다
PLACES = [
    ("tracer.app.server", "", "load_chunks", "공시 읽기"),
    ("tracer.retrieval.search", "Searcher", "__init__", "찾을 준비"),
    ("tracer.retrieval.search", "Searcher", "search", "근거 찾기"),
    ("tracer.retrieval.rerank", "Reranker", "__call__", "순위 모델"),
    ("tracer.pipeline.verify", "Verifier", "_sentence", "문장"),
    ("tracer.pipeline.verify", "LocalJudge", "run", "판정"),
    ("tracer.llm.client", "LLMClient", "_call", None),  # 이름은 무엇을 묻는지로 정한다
]
ASKS = {
    "ClaimList": "주장 나누기", "LocalClaims": "주장 나누기", "Finding": "근거 읽기", "Second": "다시 보기", "Same": "같은 줄 보기",
    "Opinion": "의견인지 묻기", "Question": "질문 정리", "Written": "답 쓰기", "Fits": "답이 맞는지 보기",
}


class Timers:
    def __init__(self):
        self._rows: list[tuple[str, float, float]] = []
        self._lock = threading.Lock()

    def take(self) -> list[tuple[str, float, float]]:
        """지금까지 적은 (단계, 시작, 끝)을 주고 비운다."""
        with self._lock:
            rows, self._rows = self._rows, []
        return rows

    def wrap(self, function, stage):
        @functools.wraps(function)
        def timed(*args, **kwargs):
            started = time.time()
            try:
                return function(*args, **kwargs)
            finally:
                name = stage(args, kwargs) if callable(stage) else stage
                with self._lock:
                    self._rows.append((name, started, time.time()))

        return timed

    def install(self) -> list[str]:
        """단계마다 자를 단다. 달지 못한 곳을 알려 준다."""
        missing = []
        for module, owner, name, stage in PLACES:
            place = importlib.import_module(module)
            place = getattr(place, owner, None) if owner else place
            if place is None or not hasattr(place, name):
                missing.append(stage or name)
                continue
            setattr(place, name, self.wrap(getattr(place, name), stage or _asked))
        return missing


def _asked(args: tuple, kwargs: dict) -> str:
    """LLMClient._call(system, user, name, schema, sample, think)"""
    name = kwargs.get("name") or args[3]
    think = kwargs.get("think", args[6] if len(args) > 6 else False)
    return f"모델: {'길게 생각하기' if think else ASKS.get(name, name)}"
