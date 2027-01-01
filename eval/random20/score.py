"""잰 것을 정답과 견주어 표로 쓴다. 기준은 README.md에 미리 적어 두었다.

uv run python -m eval.random20.score            합계와 표
uv run python -m eval.random20.score --misses   틀린 문장도 보인다 (다음에 고칠 때 본다)
"""

import json
import random
import re
import sys
from collections import Counter, defaultdict
from statistics import mean, median

from eval.random20.draw import HERE, SEED
from eval.random20.freeze import GOLD, changed
from eval.random20.run import RUNS, done
from eval.score import WORST_FIRST, WRONG, error_counts
from eval.speed.tally import quantile
from tracer.pipeline.verdict import OPINION, OUT_OF_SCOPE

CLOSE = 3  # 초. 이보다 작은 차이는 비슷한 것으로 본다


def gold() -> dict[str, dict]:
    return {row["id"]: row for row in json.loads(GOLD.read_text(encoding="utf-8"))["labels"]}


def verdict(sentence: dict) -> str:
    """eval.score.sentence_verdict와 같은 규칙."""
    found = [OPINION if c["verdict"] == OUT_OF_SCOPE else c["verdict"] for c in sentence["claims"]]
    return next((v for v in WORST_FIRST if v in found), sentence["problem"] or "판정 없음")


def graded(run: dict, answers: dict, ids: dict[str, list[str]]) -> list[dict]:
    """한 번 돌린 초안의 문장마다 정답과 견준 줄."""
    wanted = ids[run["draft"]]
    if [s["number"] for s in run["sentences"]] != list(range(1, len(wanted) + 1)):
        raise SystemExit(f"{run['draft']}: 문장 수가 맞지 않습니다.")
    return [
        {"id": i, "gold": answers[i]["verdict"], "got": verdict(s), "sentence": s["text"],
         "unsure": any(c["unsure"] for c in s["claims"]), "claims": s["claims"]}
        for i, s in zip(wanted, run["sentences"])
    ]


def right(rows: list[dict]) -> int:
    return sum(r["got"] == r["gold"] for r in rows)


def spread(by_draft: dict[str, tuple[float, int]]) -> tuple[float, float]:
    """회사를 통째로 다시 뽑아 어림한 95% 구간(%). 한 회사의 문장은 서로 닮아서 문장마다 뽑으면 너무 좁게 나온다."""
    rng, names, found = random.Random(SEED), sorted(by_draft), []
    for _ in range(5000):
        picked = [by_draft[rng.choice(names)] for _ in names]
        found.append(100 * sum(p[0] for p in picked) / sum(p[1] for p in picked))
    return quantile(found, 0.025), quantile(found, 0.975)


def told_right(told: str, took: float) -> bool | None:
    if found := re.search(r"(\d+)~(\d+)초", told):
        return int(found[1]) <= round(took / 10) * 10 <= int(found[2])
    if found := re.search(r"보통 (?:(\d+)분)? ?(?:(\d+)초)?쯤", told):
        return abs(took - 60 * int(found[1] or 0) - int(found[2] or 0)) <= 10
    return None


def table(rows: list[list]) -> None:
    for i, row in enumerate(rows):
        print("| " + " | ".join(str(c) for c in row) + " |")
        if i == 0:
            print("|" + " --- |" * len(row))


def main() -> None:
    if found := changed():
        raise SystemExit(f"고정하지 않았거나 고정한 뒤에 바뀌었습니다: {', '.join(found)}")
    answers = gold()
    drafts = {d["id"]: d for d in json.loads((HERE / "drafts.json").read_text(encoding="utf-8"))}
    ids = {name: d["sentences"] for name, d in drafts.items()}
    total = sum(map(len, ids.values()))
    runs: dict[tuple[str, int], list[dict]] = defaultdict(list)
    for run in done(RUNS / "qwen.jsonl"):
        runs[run["version"], run["time"]].append(run)
    for run in done(RUNS / "gateway.jsonl"):
        runs["GPT", 1].append(run)

    scored = {key: [r for run in found for r in graded(run, answers, ids)] for key, found in runs.items()}
    print(f"## 정확도 ({total}문장)\n")
    lines = [["방식", "몇 번째", "맞힘", "틀린 문장을 맞다고 함", "맞는 문장을 틀렸다고 함"]]
    for (version, time_), rows in sorted(scored.items()):
        e = error_counts(rows)
        lines.append([version, time_, f"{right(rows)}/{len(rows)} ({right(rows) / len(rows):.1%})",
                      f"{e['passed']}/{e['wrong']}", f"{e['false_alarms']}/{e['right']}"])
    table(lines)
    means: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for (version, _), rows in scored.items():
        times = sum(v == version for v, _ in scored)
        for r in rows:
            means[version][r["id"]] += (r["got"] == r["gold"]) / times
    print()
    for version, by in means.items():
        low, high = spread({d: (sum(by[i] for i in found), len(found)) for d, found in ids.items() if found[0] in by})
        print(f"- {version}: 평균 {sum(by.values()):.1f}개 ({sum(by.values()) / len(by):.1%}), 95% 구간 {low:.1f}~{high:.1f}%")
    if {"전", "후"} <= set(means):
        gaps = {i: means["후"][i] - means["전"][i] for i in means["후"]}
        low, high = spread({d: (sum(gaps.get(i, 0) for i in found), len(found)) for d, found in ids.items()})
        print(f"- 후 - 전: {sum(gaps.values()):+.1f}문장, 95% 구간 {low:+.1f}~{high:+.1f}%p, "
              f"나아진 문장 {sum(g > 0.5 for g in gaps.values())}개, 나빠진 문장 {sum(g < -0.5 for g in gaps.values())}개")
    print("\n### 정답의 종류마다 (평균 맞힌 수)\n")
    kinds = Counter(answers[i]["verdict"] for found in ids.values() for i in found)
    table([["정답", "문장", *means]] + [
        [kind, n, *(f"{sum(s for i, s in by.items() if answers[i]['verdict'] == kind):.1f}" for by in means.values())]
        for kind, n in kinds.most_common()])

    print("\n## 속도 (초안이 모두 끝날 때까지, 세 번의 가운데 값)\n")
    took: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for (version, _), found in runs.items():
        for run in found:
            took[run["draft"]][version].append(run["done"])
    lines, change = [["초안", "문장", "전", "후", "차이", "GPT"]], Counter()
    for name in sorted(took, key=lambda d: (len(ids[d]), d)):
        old, new = (median(took[name][v]) if took[name][v] else None for v in ("전", "후"))
        gap = new - old if old and new else None
        if gap is not None:
            change[len(ids[name]), "빨라짐" if gap < -CLOSE else "느려짐" if gap > CLOSE else "비슷함"] += 1
        gpt = f"{took[name]['GPT'][0]:.1f}" if took[name]["GPT"] else ""
        lines.append([name, len(ids[name]), *(f"{x:.1f}" if x else "" for x in (old, new)),
                      f"{gap:+.1f}" if gap is not None else "", gpt])
    table(lines)
    print("\n" + ", ".join(f"{size}문장 {how} {n}편" for (size, how), n in sorted(change.items())))
    lines = [["방식", "길이", "잰 수", "가운데 값", "느린 쪽 10%", "평균", "첫 결과까지", "예상 시간이 맞음"]]
    for version in ("전", "후", "GPT"):
        for size in (5, 10, 20, None):
            some = [r for (v, _), found in runs.items() if v == version for r in found
                    if size is None or len(ids[r["draft"]]) == size]
            if some:
                times = [r["done"] for r in some]
                told = [told_right(r["told"], r["done"]) for r in some if r.get("told")]
                lines.append([version, size or "모두", len(some), f"{median(times):.1f}", f"{quantile(times, 0.9):.1f}",
                              f"{mean(times):.1f}", f"{median(r['first'] for r in some):.1f}",
                              f"{sum(map(bool, told))}/{len(told)}" if told else ""])
    table(lines)

    print("\n## 질문\n")
    lines = [["모델", "숫자", "숫자 (값만 보면)", "서술형", "답이 없는 질문", "한 질문 가운데 값"]]
    for path in sorted(RUNS.glob("questions-*.json")):
        result = json.loads(path.read_text(encoding="utf-8"))
        by = defaultdict(list)
        for row in result["rows"]:
            by[row["kind"]].append(row["code"]["right"])
            if row["kind"] == "수치":  # 정답을 만들 때 "1~9월"이라는 말을 기간에서 빠뜨려, 값만 본 것도 나란히 적는다
                by["값만"].append(row["code"]["number"])
        lines.append([path.stem.partition("-")[2], *(f"{sum(by[k])}/{len(by[k])}" for k in ("수치", "값만", "글", "없음")),
                      f"{median(r['seconds'] for r in result['rows']):.1f}초"])
        if "--misses" in sys.argv:
            for row in result["rows"]:
                if not row["code"]["right"]:
                    print("-", path.stem, row["id"], row["ask"], "=>", row["answer"][:300].replace("\n", " "))
    table(lines)

    if "--misses" in sys.argv:
        print("\n## 틀린 문장\n")
        for key, rows in sorted(scored.items()):
            for r in rows:
                if r["got"] != r["gold"]:
                    hard = " (틀린 문장을 맞다고 함)" if r["gold"] in WRONG and r["got"] == "공시와 일치" else ""
                    print("-", *key, r["id"], f"정답 {r['gold']}, 답 {r['got']}{hard}: {r['sentence']}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
