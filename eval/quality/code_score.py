"""정답이 정해진 것은 코드가 채점한다. 판정, 숫자, 기간, 출처, 모를 때의 태도다."""

import re
from decimal import Decimal

from tracer.pipeline.amounts import made_up, money_in

SAME_TEXT = 0.6  # 낱말이 이만큼 겹치면 다른 보고서에 되풀이된 같은 표나 문단으로 본다
_DECLINED = re.compile(r"찾지 못|알기 어렵|나오지 않습니다|알 수 없습니다|아직 공시되지 않았")
_WON = re.compile(r"-?(?:\d[\d,]*(?:\.\d+)?\s*(?:조|억|만)?\s*)+원")
_PART = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(조|억|만)?")
_SCALE = {"조": 10**12, "억": 10**8, "만": 10**4, "": 1}
_PERCENT = re.compile(r"-?\d[\d,]*(?:\.\d+)?(?=%)")


def question(job: dict, row: dict, chunks: dict) -> dict:
    """right는 맞게 답했는지, declined는 모른다고 했는지."""
    declined = bool(row["passages"] or _DECLINED.search(row["answer"]))
    if job["kind"] == "없음":
        return {"right": declined, "declined": declined}
    source = "\n".join(_full(e, chunks) for e in row["evidence"])
    score = {"declined": declined}
    if job["kind"] == "수치":
        score |= {
            "number": _number(job, row["text"]),
            "period": bool(re.search(job["when"], row["text"])),
            "basis": job["basis"] in row["text"],
        }
        score["right"] = all(score[k] for k in ("number", "period", "basis"))
        # 계산에 쓴 값의 표를 보여 주었는지
        needed = {e.split("#")[0] for e in job["evidence"]}
        shown = {e.split("#")[0] for e in row["evidence"]}
        score["found"] = score["content"] = bool(shown) and shown <= needed | _later(shown, needed)
        return score
    said = all(re.search(w, row["text"]) for w in job["want"])
    score["right"] = not declined and said and not (job.get("avoid") and re.search(job["avoid"], row["text"]))
    if declined:
        return score
    score["found"] = _same_place(job["evidence"], row["evidence"], chunks)
    score["loose"] = _loose(row, chunks, job["question"])
    # 답의 내용이 보여 준 출처에 있는지. 정답과 다른 자리라도 답의 숫자가 모두 거기 있으면 맞게 본다
    numbers = re.search(r"\d", row["text"]) and not score["loose"]
    score["content"] = bool(score["found"] or numbers or all(re.search(w, source) for w in job["want"]))
    return score


def sentence(job: dict, row: dict, chunks: dict) -> dict:
    score = {"right": row["got"] == job["gold"], "gold": job["gold"], "got": row["got"]}
    if job["evidence"] and row["evidence"]:
        score["found"] = _same_place(job["evidence"], row["evidence"], chunks)
    return score


def _number(job: dict, text: str) -> bool:
    wanted = job["value"]
    if job["unit"] == "%":
        said = [Decimal(n.replace(",", "")) for n in _PERCENT.findall(text)]
        if wanted is None:
            return not said
        down = "줄었" in text
        return any(abs((-n if down else n) - Decimal(str(wanted))) <= Decimal("0.06") for n in said)
    for match in _WON.finditer(text):
        total, step = _amount(match.group())
        if abs(total - wanted) <= step:
            return True
    return False


def _amount(text: str) -> tuple[Decimal, Decimal]:
    """(원, 적힌 가장 작은 자리). 반올림한 답도 맞게 본다."""
    total, step = Decimal(0), Decimal(1)
    for digits, unit in _PART.findall(text):
        number = Decimal(digits.replace(",", ""))
        total += number * _SCALE[unit]
        step = _SCALE[unit] * Decimal(1).scaleb(number.as_tuple().exponent)
    return (-total if text.startswith("-") else total), step


def _later(shown: set[str], needed: set[str]) -> set[str]:
    """같은 값이 다음 해 보고서에도 비교용으로 실린다. 더 늦게 낸 공시를 보여 준 것은 맞게 본다."""
    return {s for s in shown if s[:8] >= min(needed)[:8]}


def _loose(row: dict, chunks: dict, question: str) -> list[str]:
    """답에 있는데 보여 준 출처에 없는 숫자."""
    texts = [(s["text"], chunks[s["span"]][0].unit) for s in row["sources"]]
    texts += [(_full(e, chunks), chunks[e][0].unit) for e in row["evidence"] if e in chunks]
    amounts = set().union(*(money_in(text, unit) for text, unit in texts)) if texts else set()
    return made_up(row["text"], "\n".join([*(t for t, _ in texts), question]), amounts)


def _full(span_id: str, chunks: dict) -> str:
    return "\n".join(f"{c.lead}\n{c.text}" for c in chunks.get(span_id, ()))


def _same_place(wanted: list[str], shown: list[str], chunks: dict) -> bool:
    """정답을 달 때 본 자리를 보여 주었는지. 분기마다 되풀이되는 같은 표도 맞게 본다."""
    if {_table(e) for e in wanted} & {_table(e) for e in shown}:
        return True
    texts = [set(_words(e, chunks)) for e in shown]
    return any(_alike(set(_words(w, chunks)), t) for w in wanted for t in texts)


def _table(span_id: str) -> str:
    return "#".join(span_id.split("#")[:2])


def _words(span_id: str, chunks: dict) -> list[str]:
    return re.findall(r"[가-힣A-Za-z]{2,}", _full(span_id, chunks))


def _alike(a: set[str], b: set[str]) -> bool:
    return bool(a and b) and len(a & b) / min(len(a), len(b)) >= SAME_TEXT
