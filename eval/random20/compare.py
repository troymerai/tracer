"""정답과 다른 Claude가 보지 않고 다시 푼 답을 견준다. 갈린 것은 공시 원문을 보고 정한다.

uv run python -m eval.random20.compare            갈린 문장과 수치, 질문의 두 답
"""

import json
import re
import sys

from eval.random20.draw import FOLDER, HERE
from eval.random20.freeze import GOLD


def main() -> None:
    key = json.loads((FOLDER / "blind_key.json").read_text(encoding="utf-8"))
    first = {r["id"]: r for r in json.loads(GOLD.read_text(encoding="utf-8"))["labels"]}
    asked = {q["id"]: q for q in json.loads((HERE / "questions.json").read_text(encoding="utf-8"))}
    texts, same, apart = {}, 0, 0
    for n in range(1, 21):
        path = FOLDER / "blind" / f"{n:02}_answer.json"
        if not path.exists():
            print(f"{n:02}: 아직 없음")
            continue
        given = json.loads((FOLDER / "blind" / f"{n:02}.json").read_text(encoding="utf-8"))
        again = json.loads(path.read_text(encoding="utf-8"))
        texts |= {s["id"]: s["text"] for s in given["sentences"]}
        for what in ("sentences", "questions"):
            if sorted(r["id"] for r in again[what]) != sorted(r["id"] for r in given[what]):
                print(f"! {n:02}: {what}의 번호가 맞지 않음")
        for row in again["sentences"]:
            mine = first[row["id"]]
            if row["verdict"] == mine["verdict"]:
                same += 1
                if row["confidence"] == "낮음":
                    print(f"~ {row['id']} {texts[row['id']]}\n    둘 다 {row['verdict']}, 자신 없음: {row['why']}")
                continue
            apart += 1
            print(f"* {row['id']} {texts[row['id']]}\n    처음 {mine['verdict']}({mine['confidence']}): {mine['reason']} [{mine['evidence'][0]}]"
                  f"\n    다시 {row['verdict']}({row['confidence']}): {row['why']} [{row['where']}] {row['quote'][:200]}")
        for row in again["questions"]:
            q = asked[key[row["id"]]]
            if q["kind"] == "수치":
                said = [float(x.replace(",", "")) for x in re.findall(r"-?\d[\d,]*(?:\.\d+)?", row["answer"])]
                near = any(abs(abs(v) - abs(q["value"])) <= max(0.06, abs(q["value"]) * (1e-4 if q["unit"] == "원" else 0)) for v in said)
                mark, mine = "  " if near else "*", f"{q['value']:,}{q['unit']} {q['basis']}"
            elif q["kind"] == "글":
                near = all(re.search(w, row["answer"]) for w in q["want"])
                mark, mine = "  " if near else "*", " 그리고 ".join(q["want"])
            else:
                near = "답 없음" in row["answer"]
                mark, mine = "  " if near else "*", "답 없음"
            print(f"{mark} {q['id']} {q['question']}\n      처음 {mine}\n      다시 {row['answer'][:300]}")
    print(f"문장 {same + apart}개 가운데 {apart}개가 갈림")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
