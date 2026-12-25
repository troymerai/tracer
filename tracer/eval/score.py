"""시험용 초안의 결과를 정답과 비교한다.

python -m tracer.eval.score           실제 모델로 10문장을 돌려 채점
"""

import argparse
import json
from pathlib import Path

from tracer.config import DATA_DIR, ConfigError
from tracer.facts.calc import Calculator
from tracer.llm.client import Backend, LLMClient, LLMUnavailable
from tracer.llm.models import choose, connect
from tracer.pipeline.verify import SentenceResult, Verifier
from tracer.retrieval.search import Searcher, load_chunks
from tracer.store.repo import Repo

PILOT = Path(__file__).with_name("pilot")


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


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="")
    parser.add_argument("--max-calls", type=int, default=40)
    args = parser.parse_args()
    try:
        backend = connect(choose(args.model))
    except (ConfigError, LLMUnavailable) as error:
        raise SystemExit(str(error)) from None
    print(f"모델: {backend.model}")
    results, wrong, usage = run(backend, args.max_calls, DATA_DIR / "llm_cache")
    for result, differences in zip(results, wrong, strict=True):
        print(result.sentence.number, "맞음" if not differences else "; ".join(differences))
    cost = usage.cost(backend.model)
    print(
        f"{sum(not w for w in wrong)}/{len(wrong)} 맞음, 호출 {usage.calls}번, "
        f"토큰 {usage.input_tokens:,}/{usage.output_tokens:,}"
        + (f", 약 ${cost:.4f}" if cost is not None else "")
    )


if __name__ == "__main__":
    main()
