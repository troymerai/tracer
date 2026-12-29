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
from tracer.pipeline.verify import CLAIM_PROMPT, JUDGE_PROMPT, SentenceResult, Verifier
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


class RecordingVerifier(Verifier):
    """모델이 주장을 어떻게 나눴는지도 남긴다. 틀린 원인을 가릴 때 쓴다."""

    split: list = []

    def _claims(self, text, context):
        self.split = super()._claims(text, context)
        return self.split


def run_labels(backend: Backend, max_calls: int, cache_dir: Path | None = None):
    """확정한 라벨과 견준다. 문항별 기록과 사용량을 준다."""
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
                verifiers[key] = RecordingVerifier(calc, Searcher(load_chunks(repo, *key)), llm)
            verifier = verifiers[key]
            verifier.split = []
            started = time.monotonic()
            [result] = verifier.run(item.sentence)
            seconds = time.monotonic() - started
            gold = answers[item.id]
            rows.append({
                "id": item.id,
                "sentence": item.sentence,
                "gold": gold["verdict"],
                "got": sentence_verdict(result),
                "seconds": round(seconds, 1),
                "evidence_rank": evidence_rank(verifier.searcher, item.sentence, gold["evidence"]),
                "gold_evidence": gold["evidence"],
                "split": [c.model_dump(exclude_none=True) for c in verifier.split],
                "claims": [
                    {
                        "quote": c.quote, "verdict": c.verdict, "found": c.found,
                        "cause": c.cause, "reason": c.reason, "evidence": c.evidence,
                    }
                    for c in result.claims
                ],
                "problem": result.problem,
            })
        return rows, llm.usage
    finally:
        repo.close()


def evidence_rank(searcher: Searcher, sentence: str, gold: list[str]) -> int | None:
    """정답 근거가 검색 결과 몇 번째에 처음 나오는지. 20번째 안에 없으면 None."""
    wanted = {"#".join(span.split("#")[:2]) for span in gold}
    found = [c.span_id for c in searcher.search(sentence, 20)]
    return next((i for i, span in enumerate(found, 1) if span in wanted), None)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="")
    parser.add_argument("--max-calls", type=int, default=0, help="기본 40, --labels는 100")
    parser.add_argument("--labels", action="store_true", help="확정한 30문항으로 채점")
    parser.add_argument("--fresh", action="store_true", help="저장된 답을 쓰지 않는다. 속도를 잴 때 쓴다")
    parser.add_argument("--save", type=Path, help="문항별 결과를 남길 json 파일")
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
        for row in rows:
            same = row["got"] == row["gold"]
            print(row["id"], "맞음" if same else f"판정 {row['got']}, 정답 {row['gold']}: {row['sentence']}")
        right, total = sum(row["got"] == row["gold"] for row in rows), len(rows)
    else:
        results, wrong, usage = run(backend, args.max_calls or 40, cache_dir)
        for result, differences in zip(results, wrong, strict=True):
            print(result.sentence.number, "맞음" if not differences else "; ".join(differences))
        right, total = sum(not w for w in wrong), len(wrong)
    seconds = time.monotonic() - started
    cost = usage.cost(backend.model)
    print(
        f"{right}/{total} 맞음, 호출 {usage.calls}번 (다시 쓴 답 {usage.reused}개), "
        f"토큰 {usage.input_tokens:,}/{usage.output_tokens:,}, {seconds:.0f}초"
        + (f", 약 ${cost:.4f}" if cost is not None else "")
    )
    if args.save:
        if not args.labels:
            raise SystemExit("--save는 --labels와 함께 씁니다")
        summary = {
            "model": backend.model, "prompts": [CLAIM_PROMPT, JUDGE_PROMPT],
            "labels": "whitefox 요청으로 AI 초안을 일괄 확정한 30문항",
            "right": right, "total": total, "calls": usage.calls, "reused": usage.reused,
            "tokens": [usage.input_tokens, usage.output_tokens], "cost": cost,
            "seconds": round(seconds), "items": rows,
        }
        args.save.parent.mkdir(exist_ok=True)
        with args.save.open("x", encoding="utf-8", newline="\n") as file:  # 있던 점수는 덮어쓰지 않는다
            json.dump(summary, file, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
