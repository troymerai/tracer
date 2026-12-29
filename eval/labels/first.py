"""평가 100문항 가운데 사람이 먼저 볼 문항을 추린다.

uv run python -m eval.labels.first E073    뒤에 적은 문항은 라벨이 의심스러워 꼭 넣는다

모델이 근거를 못 찾은 것은 라벨을 의심할 이유가 되지 않아 뺀다. 라벨과 맞는 문항도 몇 개 섞어
Claude 라벨이 얼마나 믿을 만한지 함께 잰다. 답을 미리 짐작하지 않게 화면에는 이유를 보여 주지 않는다.
"""

import json
import random
import sys

from eval.labels.freeze import HERE
from tracer.app.labels import SETS
from tracer.pipeline.verdict import AGREES, DIFFERENT, OPINION, OPPOSITE

RESULTS = HERE.parent / "results"
SEED = 20261229
SAMPLE = 8
DOUBT = "채점 뒤 라벨을 의심할 만한 점이 나옴"
UNSURE = "Claude가 확신하지 못함"
CONFLICT = "모델이 라벨과 맞서는 답을 함"
ALL_DIFFER = "채점한 모델이 모두 라벨과 다르게 답함"
CHECK = "라벨이 믿을 만한지 보려고 무작위로 뽑음"
WRONG = {DIFFERENT, OPPOSITE}


def conflicts(got: str, gold: str) -> bool:
    """맞다와 틀리다가 뒤바뀌었거나, 의견인지 아닌지가 갈렸다."""
    if got == gold or {got, gold} == WRONG:
        return False
    return got in {AGREES, OPINION, *WRONG}


def pick(labels: list[dict], results: list[dict[str, str]], doubted: set[str]) -> dict[str, str]:
    """results는 모델마다 {문항: 모델의 판정}. {문항: 먼저 볼 이유}를 준다."""
    found, agreed = {}, []
    for label in labels:
        item, gold = label["id"], label["verdict"]
        answers = [answers[item] for answers in results]
        if item in doubted:
            found[item] = DOUBT
        elif label["confidence"] != "높음":
            found[item] = UNSURE
        elif any(conflicts(got, gold) for got in answers):
            found[item] = CONFLICT
        elif len(answers) > 1 and gold not in answers:
            found[item] = ALL_DIFFER
        elif set(answers) == {gold}:
            agreed.append(item)
    order = [label["id"] for label in labels]
    random.Random(SEED).shuffle(order)
    chosen = [item for item in order if item in agreed][:SAMPLE]
    return dict(sorted({**found, **dict.fromkeys(chosen, CHECK)}.items()))


def main() -> int:
    item_set = SETS["eval100"]
    labels = json.loads(item_set.ai_drafts.read_text(encoding="utf-8"))["labels"]
    paths = sorted(RESULTS.glob("eval100_*.json"))
    results = [
        {row["id"]: row["got"] for row in json.loads(path.read_text(encoding="utf-8"))["items"]}
        for path in paths
    ]
    found = pick(labels, results, set(sys.argv[1:]))
    item_set.first.write_text(json.dumps(found, ensure_ascii=False, indent=1), encoding="utf-8")
    print("채점 기록:", ", ".join(path.name for path in paths))
    for item, reason in found.items():
        print(item, reason)
    print(len(found), "문항")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
