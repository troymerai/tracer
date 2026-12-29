"""시험용 10문장을 되풀이해 돌리며 처리 시간, 비용, GPU 메모리를 잰다.

uv run python -m eval.measure --model gpt-6-luna

저장된 답을 쓰지 않으므로 OpenAI 모델은 한 번에 약 $0.003이 든다.
"""

import argparse
import json
import statistics
import subprocess
import time
from collections import defaultdict
from pathlib import Path

from tracer.config import DATA_DIR, ConfigError
from tracer.drafts.sentences import split_sentences
from tracer.facts.calc import Calculator
from tracer.llm.client import LLMClient, LLMUnavailable
from tracer.llm.models import choose, connect
from tracer.pipeline.verify import Verifier
from tracer.retrieval.rerank import connect_reranker
from tracer.retrieval.search import Searcher, load_chunks
from tracer.store.repo import Repo

PILOT = Path(__file__).with_name("pilot")
SPLITTING, JUDGING = "주장 나누기 (모델)", "근거 판정 (모델)"


class Clock:
    def __init__(self):
        self.seconds = defaultdict(float)

    def wrap(self, function, name):
        """name은 이름이거나, 인자를 보고 이름을 정하는 함수."""

        def timed(*args, **kwargs):
            started = time.perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                label = name(*args) if callable(name) else name
                self.seconds[label] += time.perf_counter() - started

        return timed


def gpu_memory() -> str:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=10, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip()


def measure(backend) -> dict:
    gold = json.loads((PILOT / "expected10.json").read_text(encoding="utf-8"))
    text = (PILOT / "draft10.txt").read_text(encoding="utf-8")
    clock = Clock()
    repo = Repo(DATA_DIR / "tracer.db")
    try:
        chunks = clock.wrap(load_chunks, "공시 읽기")(repo, gold["stock_code"], gold["as_of"])
        searcher = clock.wrap(Searcher, "검색 준비")(chunks)
        clock.wrap(split_sentences, "문장 나누기")(text)
        searcher.search = clock.wrap(searcher.search, "검색")
        searcher.rerank = connect_reranker()
        llm = LLMClient(backend, 300 if backend.local else 40)
        calc = Calculator(repo, repo.corp_code(gold["stock_code"]), gold["as_of"])
        verifier = Verifier(calc, searcher, llm)
        verifier._claims = clock.wrap(verifier._claims, SPLITTING)
        verifier._judge = clock.wrap(verifier._judge, JUDGING)
        ends = [time.perf_counter()]
        verifier.run(text, lambda _: ends.append(time.perf_counter()))
    finally:
        repo.close()
    each = [b - a for a, b in zip(ends, ends[1:], strict=False)]
    total = ends[-1] - ends[0]
    inside = sum(clock.seconds[n] for n in (SPLITTING, JUDGING, "검색"))
    return {
        "chunks": len(chunks),
        "seconds": {**clock.seconds, "수치 비교와 나머지": total - inside, "대조 합계": total},
        "slowest_sentence": max(each),
        "calls": llm.usage.calls,
        "tokens": [llm.usage.input_tokens, llm.usage.output_tokens],
        "cost": llm.usage.cost(backend.model),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", help="gpt-6-luna, qwen3.5-9b 등. 없으면 .env의 LLM_MODEL")
    parser.add_argument("--times", type=int, default=3)
    parser.add_argument("--save", type=Path)
    args = parser.parse_args()
    try:
        backend = connect(choose(args.model))
    except (ConfigError, LLMUnavailable) as error:
        raise SystemExit(str(error)) from None

    split_sentences("형태소 분석기를 미리 불러온다.")
    runs = [measure(backend) for _ in range(args.times)]
    middle = {
        name: round(statistics.median(r["seconds"].get(name, 0) for r in runs), 2)
        for name in runs[0]["seconds"]
    }
    summary = {
        "model": backend.model, "sentences": 10, "times": args.times,
        "chunks": runs[0]["chunks"], "median_seconds": middle,
        "slowest_sentence": round(max(r["slowest_sentence"] for r in runs), 1),
        "calls": [r["calls"] for r in runs], "tokens": [r["tokens"] for r in runs],
        "cost": [r["cost"] for r in runs], "gpu_memory_used_total": gpu_memory(),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if args.save:
        with args.save.open("x", encoding="utf-8", newline="\n") as file:
            json.dump(summary, file, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
