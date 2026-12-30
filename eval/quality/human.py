"""사람이 먼저 채점할 답을 고르고, 채점이 끝나면 AI 채점관과 얼마나 같은지 잰다."""

import json
import random
from collections import Counter

from eval.quality.judge import CRITERIA, can_judge, mark, scores
from tracer.app.grade import ITEMS, SAVED, load

CHATS, SENTENCES, SPOILED = 26, 12, 12


def make_items(rows: list[dict]) -> None:
    """한 번 고르면 바꾸지 않는다. 채점하는 도중에 문항이 바뀌면 안 된다."""
    if ITEMS.exists():
        return
    dice = random.Random(50)
    able = [r for r in rows if can_judge(r)]
    plain = [r for r in able if not r.get("spoiled")]
    spoiled = [r for r in able if r.get("spoiled")]
    chats = [r for r in plain if r["type"] == "채팅"]
    # 코드가 틀렸다고 본 답을 먼저 넣는다. 맞은 답만 있으면 일치율이 저절로 높게 나온다
    wrong = [r for r in chats if not r["code"]["right"] or not r["code"].get("content", True)][: CHATS // 3]
    others = [r for r in chats if r not in wrong]
    picked = wrong + dice.sample(others, min(CHATS - len(wrong), len(others)))
    sentences = [r for r in plain if r["type"] == "문장"]
    odd = [r for r in sentences if not r["code"]["right"]][: SENTENCES // 3]
    others = [r for r in sentences if r not in odd]
    picked += odd + dice.sample(others, min(SENTENCES - len(odd), len(others)))
    kinds = sorted({r["spoiled"] for r in spoiled})
    for i in range(SPOILED if kinds else 0):
        left = [r for r in spoiled if r["spoiled"] == kinds[i % len(kinds)] and not _taken(r, picked)]
        if left:
            picked.append(dice.choice(left))
    dice.shuffle(picked)
    items = [{k: r[k] for k in ("id", "type", "company", "ask", "answer", "sources")} for r in picked]
    ITEMS.parent.mkdir(parents=True, exist_ok=True)
    ITEMS.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")


def changed_since(rows: list[dict]) -> list[dict]:
    """사람이 채점할 답 가운데 그 뒤로 Tracer의 답이 달라진 것. 사람이 본 그대로 AI에게도 채점시킨다."""
    now = {mark(r) for r in rows if can_judge(r)}
    return [r | {"by_people": True} for r in load(ITEMS, []) if mark(r) not in now]


def _taken(row: dict, picked: list[dict]) -> bool:
    return row["id"].partition("~")[0] in {p["id"].partition("~")[0] for p in picked}


def compare(graded: list[dict]) -> dict:
    """항목마다 사람과 똑같은 점수를 준 수, 전체 수, 카파. 같은 답을 채점한 것끼리만 견준다."""
    told = {g["of"]: scores(g) for g in graded}
    theirs = {i["id"]: told.get(mark(i)) for i in load(ITEMS, [])}
    mine = load(SAVED, {})
    found = {}
    for key, name in CRITERIA.items():
        pairs = [(mine[i][key], theirs[i][key]) for i in mine if theirs.get(i)]
        if pairs:
            low = [t for m, t in pairs if m < 2]
            found[name] = {
                "same": sum(a == b for a, b in pairs), "total": len(pairs), "kappa": kappa(pairs),
                "low": len(low), "low_too": sum(t < 2 for t in low),
            }
    return found


def kappa(pairs: list[tuple[int, int]]) -> float | None:
    """우연히 맞은 몫을 뺀 일치율. 2점과 0점처럼 멀리 갈리면 더 크게 깎는다."""
    total = len(pairs)
    left, right = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    seen = sum((a - b) ** 2 for a, b in pairs) / total
    chance = sum(left[a] * right[b] * (a - b) ** 2 for a in left for b in right) / total**2
    return None if not chance else 1 - seen / chance
