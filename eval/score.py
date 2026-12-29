"""시험용 초안의 결과를 정답과 비교한다.

uv run python -m eval.score             실제 모델로 10문장을 돌려 채점
uv run python -m eval.score --labels    whitefox가 확정한 30문항으로 채점
"""

import argparse
import json
import time
from pathlib import Path

from tracer.app.labels import load_items
from tracer.config import DATA_DIR, ConfigError
from tracer.facts.calc import Calculator
from tracer.llm.client import Backend, LLMClient, LLMUnavailable
from tracer.llm.models import choose, connect
from tracer.pipeline.verdict import (
    AGREES,
    DIFFERENT,
    NO_EVIDENCE,
    OPINION,
    OPPOSITE,
    UNKNOWN,
)
from tracer.pipeline.verify import SentenceResult, Verifier
from tracer.retrieval.search import Searcher, load_chunks
from tracer.store.repo import Repo

PILOT = Path(__file__).with_name("pilot")
LABELER = "whitefox"
# 한 문장이 여러 주장으로 나뉘면 가장 앞의 것을 그 문장의 판정으로 본다.
WORST_FIRST = (DIFFERENT, OPPOSITE, NO_EVIDENCE, UNKNOWN, AGREES, OPINION)


def problems(result: SentenceResult, gold: dict) -> list[str]:
    """정답과 다른 점. 모두 맞으면 빈 목록."""
    if result.problem:
        return [result.problem]
    found = []
    verdicts = [c.verdict for c in result.claims]
    if verdicts != gold["verdicts"]:
        found.append(f"판정 {verdicts}, 정답 {gold['verdicts']}")
    if "cause" in gold and gold["cause"] not in [c.cause for c in result.claims]:
        found.append(f"원인 {[c.cause for c in result.claims]}, 정답 {gold['cause']}")
    evidence = [e for c in result.claims for e in c.evidence]
    for rcept_no in gold.get("evidence", []):
        if not any(e.startswith(rcept_no) for e in evidence):
            found.append(f"근거에 {rcept_no}이 없음")
    return found


def run(backend: Backend, max_calls: int = 40, cache_dir: Path | None = None):
    gold = json.loads((PILOT / "expected10.json").read_text(encoding="utf-8"))
    text = (PILOT / "draft10.txt").read_text(encoding="utf-8")
    repo = Repo(DATA_DIR / "tracer.db")
    try:
        llm = LLMClient(backend, max_calls, cache_dir)
        calc = Calculator(repo, repo.corp_code(gold["stock_code"]), gold["as_of"])
        searcher = Searcher(load_chunks(repo, gold["stock_code"], gold["as_of"]))
        results = Verifier(calc, searcher, llm).run(text)
    finally:
        repo.close()
    wrong = [problems(r, g) for r, g in zip(results, gold["sentences"], strict=True)]
    return results, wrong, llm.usage


def sentence_verdict(result: SentenceResult) -> str:
    verdicts = [c.verdict for c in result.claims]
    return next((v for v in WORST_FIRST if v in verdicts), result.problem or "판정 없음")


def run_labels(backend: Backend, max_calls: int, cache_dir: Path | None = None):
    """확정한 라벨과 견준다. (문항, 정답, 모델 판정) 목록과 사용량을 준다."""
    repo = Repo(DATA_DIR / "tracer.db")
    try:
        answers = repo.labels(LABELER)
        items = load_items()
        left = sum(not answers.get(i.id, {}).get("verdict") for i in items)
        if left:
            raise SystemExit(f"아직 확정하지 않은 문항이 {left}개 있습니다. uv run tracer label")
        llm = LLMClient(backend, max_calls, cache_dir)
        verifiers = {}
        rows = []
        for item in items:
            key = (item.stock_code, item.as_of)
            if key not in verifiers:
                calc = Calculator(repo, repo.corp_code(item.stock_code), item.as_of)
                verifiers[key] = Verifier(calc, Searcher(load_chunks(repo, *key)), llm)
            [result] = verifiers[key].run(item.sentence)
            rows.append((item, answers[item.id]["verdict"], sentence_verdict(result)))
        return rows, llm.usage
    finally:
        repo.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="")
    parser.add_argument("--max-calls", type=int, default=0, help="기본 40, --labels는 100")
    parser.add_argument("--labels", action="store_true", help="확정한 30문항으로 채점")
    parser.add_argument("--fresh", action="store_true", help="저장된 답을 쓰지 않는다. 속도를 잴 때 쓴다")
    args = parser.parse_args()
    cache_dir = None if args.fresh else DATA_DIR / "llm_cache"
    try:
        backend = connect(choose(args.model))
    except (ConfigError, LLMUnavailable) as error:
        raise SystemExit(str(error)) from None
    print(f"모델: {backend.model}")
    started = time.monotonic()
    if args.labels:
        rows, usage = run_labels(backend, args.max_calls or 100, cache_dir)
        for item, gold, got in rows:
            print(item.id, "맞음" if got == gold else f"판정 {got}, 정답 {gold}: {item.sentence}")
        right, total = sum(got == gold for _, gold, got in rows), len(rows)
    else:
        results, wrong, usage = run(backend, args.max_calls or 40, cache_dir)
        for result, differences in zip(results, wrong, strict=True):
            print(result.sentence.number, "맞음" if not differences else "; ".join(differences))
        right, total = sum(not w for w in wrong), len(wrong)
    cost = usage.cost(backend.model)
    print(
        f"{right}/{total} 맞음, 호출 {usage.calls}번 (다시 쓴 답 {usage.reused}개), "
        f"토큰 {usage.input_tokens:,}/{usage.output_tokens:,}, {time.monotonic() - started:.0f}초"
        + (f", 약 ${cost:.4f}" if cost is not None else "")
    )


if __name__ == "__main__":
    main()
