"""답의 품질을 한 번에 다시 채점한다.

    uv run python -m eval.quality            답 만들기, 코드 채점, Gemma 채점, 점수표
    uv run python -m eval.quality --gpt      GPT 채점도 함께. OpenAI 요금이 든다
    uv run python -m eval.quality --report   저장해 둔 답과 점수로 점수표만 다시 쓴다

로컬 Qwen이 켜져 있어야 한다. 답을 다 만들면 Qwen을 끄고 Gemma를 켜서 채점한 뒤 Qwen을 다시 켠다.
"""

import argparse
import json
import sys

from eval.quality import human, judge, report, reports, servers, spoil
from eval.quality.answers import answer_all
from tracer.config import DATA_DIR, ConfigError
from tracer.llm.client import PRICES, LLMClient, LLMError, LLMUnavailable
from tracer.llm.models import choose, connect
from tracer.retrieval.rerank import connect_reranker

FOLDER = DATA_DIR / "quality"
CACHE = DATA_DIR / "llm_cache"
MAX_DOLLARS = 1.0
TRIAL = 8  # 비용을 어림하려고 먼저 채점해 보는 수
MAX_CALLS = 20_000


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.quality", description="답의 품질을 다시 채점한다")
    parser.add_argument("--gpt", action="store_true", help=f"GPT 채점도 한다 (한 번에 {MAX_DOLLARS:.0f}달러까지)")
    parser.add_argument("--no-gemma", action="store_true", help="Gemma 채점을 건너뛴다")
    parser.add_argument("--no-answers", action="store_true", help="저장해 둔 답을 다시 채점한다")
    parser.add_argument("--report", action="store_true", help="저장해 둔 것으로 점수표만 다시 쓴다")
    args = parser.parse_args()
    try:
        if not args.report:
            run(args)
    except (ConfigError, LLMUnavailable) as error:
        print(error, file=sys.stderr)
        return 1
    path = report.write({name: load(name) for name in ("answers", "reports", "gpt", "gemma")})
    print(f"점수표: {path}")
    return 0


def run(args) -> None:
    if not args.no_answers:
        llm = LLMClient(connect(choose("qwen3.5-9b")), MAX_CALLS, CACHE)
        rerank = connect_reranker()
        print("답을 만듭니다. 처음에는 한 시간쯤 걸리고, 바뀐 것이 없으면 몇 분이면 끝납니다.")
        save("answers", answer_all(llm, rerank))
        print("받아 둔 증권사 보고서와, 틀린 숫자를 심어 만든 보고서를 대조합니다.")
        reports.check_reports(llm, rerank)
        save("reports", {"made": reports.score_made(llm, rerank), "changed": reports.score_changed_cells(),
                         "said_wrong": reports.score_labelled()})
    items = spoil.with_spoiled(load("answers") or [])
    spoil.keep(items)
    human.make_items(items)
    items += human.changed_since(items)
    if args.gpt:
        try:
            ask_gpt(items)
        except (ConfigError, LLMUnavailable) as error:  # Gemma 채점은 키가 없어도 할 수 있다
            print(f"GPT 채점을 하지 못했습니다. {error}", file=sys.stderr)
    if not args.no_gemma:
        print("Qwen을 끄고 Gemma로 채점합니다. 그동안 Tracer 화면의 로컬 모델은 쓸 수 없습니다.")
        servers.swap("serve_gemma.sh")
        try:
            save("gemma", judge.grade_all(LLMClient(servers.gemma(), MAX_CALLS, CACHE), items))
        finally:
            servers.swap("serve_qwen.sh")
            print("Qwen을 다시 켰습니다.")


def ask_gpt(items: list[dict]) -> None:
    """몇 개만 먼저 채점해 전체 비용을 어림하고, 한도를 넘을 것 같으면 그만둔다."""
    llm = LLMClient(connect(choose("gpt-6-luna")), MAX_CALLS, CACHE)
    able = [i for i in items if judge.can_judge(i)]
    calls = len(able) + min(judge.REPEATED_ITEMS, len(able)) * (judge.REPEATS + 1)
    for item in able[:: max(1, len(able) // TRIAL)][:TRIAL]:
        try:
            judge.grade(llm, item)
        except LLMError:
            pass  # 답 하나를 못 쓰는 것은 모두 채점할 때 센다
    if llm.usage.calls:
        each = llm.usage.cost(llm.backend.model) / llm.usage.calls
        print(f"GPT 채점은 {calls}번쯤 묻고 약 ${each * calls:.2f}가 듭니다.")
        if each * calls > MAX_DOLLARS:
            raise LLMUnavailable(f"{MAX_DOLLARS:.0f}달러를 넘을 것 같아 GPT 채점을 하지 않았습니다.")
        # 답이 길어져도 한도를 넘지 않게 부르는 수를 묶는다
        llm.max_calls = llm.usage.calls + int(MAX_DOLLARS / each)
    save("gpt", judge.grade_all(llm, items))
    print(f"GPT에 {llm.usage.calls}번 물어 ${llm.usage.cost(llm.backend.model):.3f}를 썼습니다.")


def save(name: str, data) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def load(name: str):
    path = FOLDER / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


if __name__ == "__main__":
    assert "gpt-6-luna" in PRICES
    sys.exit(main())
