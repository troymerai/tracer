"""모르면 모른다고 하고, 확실하지 않으면 직접 확인할 곳을 알려 준다.

읽지 못한 조건을 말없이 버리고 답하는 일을 막는 규칙을 모아 둔다.
"""

import re

from tracer.chat.years import with_to
from tracer.facts.calc import Period
from tracer.llm.client import LLMClient, LLMError
from tracer.llm.schemas import Fits
from tracer.pipeline.read import LABELS, item_name, scan
from tracer.retrieval.search import Chunk

FITS_PROMPT = "fits_v1"
_COUNT = r"(?:\d+|한|두|세|석|네|몇)"
# 재무제표에는 분기와 한 해의 값만 있다. "1~9월"과 "9월 말"은 답할 수 있는 때라 뺀다
_FINER = re.compile(
    rf"(?:최근|지난)\s*{_COUNT}\s*(?:개\s*월|달|주일?|일)(?:간|\s*동안|\s*치)?|월\s*별|매\s*월|매\s*달|달\s*마다|월\s*평균|일\s*별|일\s*평균"
    r"|(?:이번|지난|다음)\s*[달주](?![가-힣]*회)|어제|오늘|하루(?:\s*평균)?|하반기"
    r"|(?<![\d~∼-])(?<![~∼-]\s)(?:20\d\d\s*년\s*)?(?:1[0-2]|[1-9])\s*월(?!\s*(?:말(?!\s*까지)|결산|부터|이후|[~∼-]|\d))(?:\s*말)?(?:\s*까지)?"
)
_NUMBER = re.compile(r"\d[\d,.]*\s*(?:%|퍼센트|프로|[조억만천백]+\s*원?|[가-힣]{1,2}(?=[\s?은는이가의을를]|$))?")
_READ = {"항목", "때", "전년", "전분기", "증가율", "늘", "줄", "기준", "누적", "손익"}
# 질문에 있는데 근거에 없으면 다른 것을 답했을 때가 많은 말
_KEYS = (
    (r"목표|계획|전망|예상", r"목표|계획|전망|예상|예정"),
    (r"하루|일평균", r"하루|일평균|1일|일일"),
)
_PART_YEAR = re.compile(r"20\d\d년\s*1\s*[~∼-]\s*\d월")
_FULL_YEAR = re.compile(r"20\d\d년(?!\s*(?:\d|말|상반기|하반기))")
_MOVED = re.compile(r"증가|감소|늘|줄|상승|하락|커졌|작아")


def too_fine(text: str) -> str:
    """분기보다 잘게 나눈 때를 물었으면 그 말. "5월 매출", "최근 6개월 매출"은 3분기 값으로 답하면 안 된다."""
    found = _FINER.search(text)
    return " ".join(found.group().split()) if found else ""


def without_time(text: str) -> str:
    return _FINER.sub(lambda m: " " * len(m.group()), text)


def left_out(text: str) -> list[str]:
    """재무제표 값을 묻는 질문에서 읽지 못한 숫자. "3분기 매출의 30%"의 "30%"."""
    known = [(t.start, t.end) for t in scan(text) if t.kind in _READ]
    return [
        m.group().strip() for m in _NUMBER.finditer(text)
        if not any(start < m.end() and m.start() < end for start, end in known)
    ]


def asked_items(question: str) -> dict[str, str]:
    """질문에 글자로 적힌 재무 항목과 적힌 말. 질문을 읽는 규칙과 따로, 띄어쓰기를 모두 지우고 긴 이름부터 찾는다."""
    text, found = re.sub(r"\s", "", question), {}
    for label in LABELS:
        if re.search(rf"{label}(?![률율])", text):  # "이번 분기 순이익률"은 분기순이익이 아니다
            found.setdefault(item_name(label), label)
            text = re.sub(rf"{label}(?![률율])", " ", text)
    return found


def misread(question: str, text: str, item: str, period: Period) -> str:
    """답하려는 항목이나 기간이 질문에 적힌 것과 다르면 그 까닭. text는 "작년"을 해로 바꾼 질문이다."""
    named = asked_items(question)
    if named and item not in named:
        return f"질문에는 '{next(iter(named.values()))}'라고 적혀 있는데 {with_to(item)} 답했습니다."
    times = [t.match for t in scan(text) if t.kind == "때"]
    years = {int(m["year"]) for m in times if m["year"]}
    quarters = {int(m["quarter"]) for m in times if m["quarter"]}
    if years and period.year not in years or quarters and period.quarter not in quarters:
        return f"질문에 적힌 때와 다른 {period} 값으로 답했습니다."
    return ""


def doubt(company: str, question: str, answer: str, shown: list[str], llm: LLMClient) -> str:
    """글로 쓴 답이 확실하지 않은 까닭. 없으면 빈 글."""
    evidence = "\n\n".join(f"[E{i}] {text}" for i, text in enumerate(shown, 1))
    for asked, written in _KEYS:
        if (word := re.search(asked, question)) and not re.search(written, evidence):
            return f"근거에 '{word.group()}'에 대한 말이 없습니다."
    if _PART_YEAR.search(answer) and _FULL_YEAR.search(answer) and _MOVED.search(answer):
        return "몇 달 치와 한 해 치를 견준 말이 들어 있습니다."
    ask = f"<회사>{company}</회사>\n<질문>\n{question}\n</질문>\n<답>\n{answer}\n</답>\n<근거>\n{evidence}\n</근거>"
    try:
        fits = llm.ask(FITS_PROMPT, ask, Fits).fits
    except LLMError:
        return "답이 질문에 맞는지 다시 확인하지 못했습니다."
    return {"다름": "물은 것과 다른 내용일 수 있습니다.", "모자람": "물은 것의 일부만 답했을 수 있습니다."}.get(fits, "")


def where(chunk: Chunk) -> str:
    """직접 확인할 공시와 위치."""
    return f"직접 확인할 곳: {chunk.place}"
