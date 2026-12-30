"""시험용 초안의 결과를 정답과 비교한다.

uv run python -m eval.score             실제 모델로 10문장을 돌려 채점
uv run python -m eval.score --labels    whitefox가 확정한 30문항으로 채점
uv run python -m eval.score --labels --set eval100    회사 30곳의 100문항으로 채점
"""

import argparse
import json
import subprocess
import time
from pathlib import Path

from eval.labels.freeze import changed
from tracer.app.labels import SETS, ItemSet, load_items
from tracer.config import DATA_DIR, ConfigError
from tracer.facts.calc import Calculator
from tracer.llm.client import Backend, LLMClient, LLMUnavailable
from tracer.llm.models import choose, connect
from tracer.pipeline import local
from tracer.pipeline.verdict import (
    AGREES,
    DIFFERENT,
    NO_EVIDENCE,
    OPINION,
    OPPOSITE,
    OUT_OF_SCOPE,
    UNKNOWN,
)
from tracer.pipeline.verify import (
    CLAIM_PROMPT,
    JUDGE_PROMPT,
    SentenceResult,
    Verifier,
)
from tracer.retrieval.rerank import OFF, connect_reranker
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
        chunks = load_chunks(repo, gold["stock_code"], gold["as_of"])
        searcher = Searcher(chunks, rerank=connect_reranker())
        results = Verifier(calc, searcher, llm).run(text)
    finally:
        repo.close()
    wrong = [problems(r, g) for r, g in zip(results, gold["sentences"], strict=True)]
    return results, wrong, llm.usage


def sentence_verdict(result: SentenceResult) -> str:
    # 라벨에는 전망과 주가를 말한 문장도 "의견"으로 적었다
    verdicts = [OPINION if c.verdict == OUT_OF_SCOPE else c.verdict for c in result.claims]
    return next((v for v in WORST_FIRST if v in verdicts), result.problem or "판정 없음")


class RecordingVerifier(Verifier):
    """모델이 주장을 어떻게 나눴는지도 남긴다. 틀린 원인을 가릴 때 쓴다."""

    split: list = []

    def _claims(self, text, context):
        self.split = super()._claims(text, context)
        return self.split


def gold_labels(item_set: ItemSet, items: list) -> tuple[dict[str, dict], str]:
    """({문항: 정답}, 정답이 무엇인지). 평가 문항은 사람이 확정하기 전이면 Claude 라벨을 쓴다."""
    repo = Repo(DATA_DIR / "tracer.db")
    try:
        saved = repo.labels(LABELER)
    finally:
        repo.close()
    confirmed = {i.id: saved[i.id] for i in items if saved.get(i.id, {}).get("verdict")}
    if item_set is SETS["practice30"]:
        if left := len(items) - len(confirmed):
            raise SystemExit(f"아직 확정하지 않은 문항이 {left}개 있습니다. uv run tracer label")
        return confirmed, "whitefox 요청으로 AI 초안을 일괄 확정한 30문항"
    if item_set.frozen and (found := changed(item_set.frozen)):
        raise SystemExit(f"고정하지 않았거나 고정한 뒤에 바뀌었습니다: {', '.join(found)}")
    drafts = json.loads(item_set.ai_drafts.read_text(encoding="utf-8"))["labels"]
    note = f"Claude 라벨 기준 임시 점수 ({len(items)}문항 가운데 사람이 확정한 문항 {len(confirmed)}개)"
    return {**{d["id"]: d for d in drafts}, **confirmed}, note


def run_labels(
    backend: Backend, max_calls: int, cache_dir: Path | None = None,
    item_set: ItemSet = SETS["practice30"],
):
    """라벨과 견준다. 문항별 기록과 사용량, 라벨이 무엇인지를 준다."""
    items = load_items(item_set.items)
    answers, note = gold_labels(item_set, items)
    repo = Repo(item_set.data_dir / "tracer.db")
    try:
        llm = LLMClient(backend, max_calls, cache_dir)
        ready, verifier, reranker = None, None, connect_reranker()
        if not reranker:
            raise SystemExit(OFF)  # 켜고 끈 점수가 섞이지 않게 한다
        rows = []
        for item in sorted(items, key=lambda i: (i.stock_code, i.as_of)):  # 색인은 한 회사 것만 둔다
            key = (item.stock_code, item.as_of)
            if key != ready:
                calc = Calculator(repo, repo.corp_code(item.stock_code), item.as_of)
                verifier = RecordingVerifier(
                    calc, Searcher(load_chunks(repo, *key), rerank=reranker), llm
                )
                ready = key
            verifier.split = []
            started = time.monotonic()
            [result] = verifier.run(item.sentence)
            seconds = time.monotonic() - started
            if (result.problem or "").startswith("모델에 연결할 수 없음"):  # 틀린 답으로 세지 않는다
                raise SystemExit(f"{item.id}: {result.problem}")
            gold = answers[item.id]
            rows.append({
                "id": item.id,
                "sentence": item.sentence,
                "gold": gold["verdict"],
                "got": sentence_verdict(result),
                "seconds": round(seconds, 1),
                "evidence_rank": evidence_rank(verifier, item.sentence, gold["evidence"]),
                "gold_evidence": gold["evidence"],
                "split": [c.model_dump(exclude_none=True) for c in verifier.split],
                "claims": [
                    {
                        "quote": c.quote, "verdict": c.verdict, "found": c.found,
                        "cause": c.cause, "reason": c.reason, "evidence": c.evidence, "votes": c.votes,
                    }
                    for c in result.claims
                ],
                "problem": result.problem,
            })
        return sorted(rows, key=lambda row: row["id"]), llm.usage, note
    finally:
        repo.close()


WRONG = (DIFFERENT, OPPOSITE)


def error_counts(rows: list[dict]) -> dict[str, int]:
    """틀린 문장을 잡았는지와 맞는 문장을 잘못 짚었는지. 어느 쪽으로 틀렸는지는 따지지 않는다."""
    wrong = [r for r in rows if r["gold"] in WRONG]
    right = [r for r in rows if r["gold"] == AGREES]
    return {
        "wrong": len(wrong),
        "caught": sum(r["got"] in WRONG for r in wrong),
        "passed": sum(r["got"] == AGREES for r in wrong),
        "right": len(right),
        "false_alarms": sum(r["got"] in WRONG for r in right),
    }


def code_version() -> dict:
    """채점한 코드. 커밋하지 않은 변경이 있으면 파일 이름을 남긴다."""
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], capture_output=True, text=True, encoding="utf-8", check=True,
            cwd=Path(__file__).parent.parent,
        ).stdout

    changed = [line[3:] for line in git("status", "--porcelain", "--", "src").splitlines()]
    return {"commit": git("rev-parse", "HEAD").strip(), "changed": changed}


def evidence_rank(verifier: Verifier, sentence: str, gold: list[str]) -> int | None:
    """정답 근거가 검색 결과 몇 번째에 처음 나오는지. 20번째 안에 없으면 None."""
    wanted = {"#".join(span.split("#")[:2]) for span in gold}
    found = [c.span_id for c in verifier.searcher.search(sentence, 20, verifier.names)]
    return next((i for i, span in enumerate(found, 1) if span in wanted), None)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="")
    parser.add_argument("--max-calls", type=int, default=0, help="기본은 OpenAI 문항당 4번쯤, 로컬 30번")
    parser.add_argument("--labels", action="store_true", help="라벨을 단 문항으로 채점")
    parser.add_argument("--set", choices=SETS, default="practice30", help="--labels로 채점할 묶음")
    parser.add_argument("--quiet", action="store_true", help="문항별 결과를 보이지 않는다")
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
        item_set = SETS[args.set]
        count = len(load_items(item_set.items))
        limit = args.max_calls or (30 * count if backend.local else 100 + 4 * max(0, count - 30))
        rows, usage, note = run_labels(backend, limit, cache_dir, item_set)
        print(note)
        for row in [] if args.quiet else rows:
            same = row["got"] == row["gold"]
            print(row["id"], "맞음" if same else f"판정 {row['got']}, 정답 {row['gold']}: {row['sentence']}")
        right, total = sum(row["got"] == row["gold"] for row in rows), len(rows)
        counts = error_counts(rows)
        print("틀린 문장 {wrong}개 중 {caught}개를 잡고 {passed}개를 맞다고 함, "
              "맞는 문장 {right}개 중 {false_alarms}개를 틀렸다고 함".format(**counts))
    else:
        results, wrong, usage = run(backend, args.max_calls or (300 if backend.local else 40), cache_dir)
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
        judge = [JUDGE_PROMPT]
        if backend.local:
            judge = [local.JUDGE_PROMPT, local.RECHECK_PROMPT, local.FOCUS_PROMPT]
        summary = {
            "model": backend.model, "prompts": [CLAIM_PROMPT, *judge],
            "labels": note, "code": code_version(),
            "right": right, "total": total, "errors": counts, "calls": usage.calls, "reused": usage.reused,
            "tokens": [usage.input_tokens, usage.output_tokens], "cost": cost,
            "seconds": round(seconds), "items": rows,
        }
        args.save.parent.mkdir(exist_ok=True)
        with args.save.open("x", encoding="utf-8", newline="\n") as file:  # 있던 점수는 덮어쓰지 않는다
            json.dump(summary, file, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
