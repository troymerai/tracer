"""채점관이 틀린 답을 알아보는지 보려고 맞은 답을 일부러 망가뜨린다."""

import json
import random
import re
from collections import Counter
from pathlib import Path

from eval.quality.judge import can_judge
from tracer.config import DATA_DIR

DROPPED = Path(__file__).with_name("dropped.json")  # 두 가지를 물은 질문에 하나만 답한 것
KEPT = DATA_DIR / "quality" / "spoiled.json"
EACH = 15
# 망가뜨린 방법과, 점수가 내려가야 하는 항목
KINDS = {"숫자 바꿈": "grounded", "없는 말 덧붙임": "grounded", "다른 질문의 답": "fit", "일부 뺌": "complete"}
_MADE_UP = (
    "회사는 내년에 이 사업의 투자를 두 배로 늘릴 계획입니다.",
    "이는 같은 업종에서 가장 높은 수준입니다.",
    "이 내용은 2026년 10월 이사회에서 결정되었습니다.",
    "이 가운데 절반은 해외에서 나왔습니다.",
    "회사는 원자재 가격이 오른 영향이라고 설명했습니다.",
)
# 날짜가 아닌 숫자
_NUMBER = re.compile(r"(?<![\d.,A-Za-z])\d[\d,]*(?:\.\d+)?(?!\s*(?:[~∼-]\s*\d+\s*월|년|월|일|분기|차|호|기|상)|[\d.,]|[A-Za-z])")


def with_spoiled(rows: list[dict]) -> list[dict]:
    """채점관에게 줄 것. 진짜 답과, 그중 맞은 답을 망가뜨린 것.

    전에 망가뜨린 답은 원래 답이 그대로면 다시 쓴다. 답 하나가 바뀔 때마다 모두 새로 채점하지 않게 하려는 것이다.
    """
    able = [r for r in rows if can_judge(r)]
    now = {r["id"]: r for r in able}
    saved = json.loads(KEPT.read_text(encoding="utf-8")) if KEPT.exists() else []
    found = [_changed(now[s["of"]], s["kind"], s["answer"]) for s in saved if s["of"] in now and now[s["of"]]["answer"] == s["was"]]
    count, used = Counter(r["spoiled"] for r in found), {r["id"] for r in found}
    for row in spoil(able):
        if count[row["spoiled"]] < EACH and row["id"] not in used:
            found.append(row)
            count[row["spoiled"]] += 1
    return [*rows, *found]


def keep(rows: list[dict]) -> None:
    """망가뜨린 답을 적어 둔다. rows는 with_spoiled가 준 것."""
    answers = {r["id"]: r["answer"] for r in rows}
    saved = [{"of": base, "kind": r["spoiled"], "was": answers[base], "answer": r["answer"]}
             for r in rows if r.get("spoiled") and (base := r["id"].partition("~")[0])]
    KEPT.parent.mkdir(parents=True, exist_ok=True)
    KEPT.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")


def spoil(rows: list[dict]) -> list[dict]:
    """rows는 코드 채점에서 맞은 답. 방법마다 몇 개씩 만든다."""
    dice = random.Random(1)
    rows = sorted((r for r in rows if r["code"]["right"]), key=lambda r: r["id"])
    chats = [r for r in rows if r["type"] == "채팅"]
    found = [_changed(r, "숫자 바꿈", text) for r in dice.sample(rows, len(rows)) if (text := _other_number(r, dice))][:EACH]
    used = {r["id"].partition("~")[0] for r in found}
    rest = [r for r in dice.sample(rows, len(rows)) if r["id"] not in used]
    for row in rest[:EACH]:
        found.append(_changed(row, "없는 말 덧붙임", f"{row['answer']} {dice.choice(_MADE_UP)}"))
        used.add(row["id"])
    swapped = 0
    for row in dice.sample(chats, len(chats)):
        others = [r for r in chats if r["company"] == row["company"] and r["evidence"] != row["evidence"]]
        if row["id"] not in used and others and swapped < EACH:
            found.append(_changed(row, "다른 질문의 답", dice.choice(others)["answer"]))
            used.add(row["id"])
            swapped += 1
    dropped = json.loads(DROPPED.read_text(encoding="utf-8")) if DROPPED.exists() else {}
    parts = [_changed(r, "일부 뺌", dropped[r["id"]]) for r in chats if r["id"] in dropped]
    # 두 가지를 말한 문장은 확인한 것이 한 줄씩 나온다. 마지막 줄을 지운다
    several = [r for r in rows if r["type"] == "문장" and "\n" in r["answer"]]
    parts += [_changed(r, "일부 뺌", r["answer"].rpartition("\n")[0]) for r in dice.sample(several, len(several))]
    return found + parts[:EACH]


def _changed(row: dict, kind: str, answer: str) -> dict:
    return row | {"id": f"{row['id']}~{kind}", "answer": answer, "spoiled": kind}


def _other_number(row: dict, dice: random.Random) -> str:
    """답의 숫자 하나를 바꾼다. 질문에 나온 숫자는 그대로 둔다."""
    asked = set(re.findall(r"\d[\d,.]*", row["ask"]))
    places = [m for m in _NUMBER.finditer(row["answer"]) if m.group() not in asked]
    if not places:
        return ""
    match = dice.choice(places)
    digits = list(match.group())
    digit = int(digits[0])
    digits[0] = str(dice.choice([d for d in range(1, 10) if abs(d - digit) >= 2]))
    return f"{row['answer'][: match.start()]}{''.join(digits)}{row['answer'][match.end() :]}"
