"""매출이나 이익을 묻는 질문을 모델 없이 읽는다.

작은 모델은 "부채비율은?"의 항목을 비워 두거나 "순이익"을 순이익률로 적는 일이 잦다.
아는 말로만 된 질문은 코드가 읽고, 모르는 말이 하나라도 있으면 모델에 맡긴다.
"""

import re

from tracer.drafts.sentences import shared_kiwi
from tracer.facts.calc import RATIOS, Period
from tracer.llm.schemas import Question
from tracer.pipeline.read import FREE_TAGS, STOP, WORDS, item_name, scan

_YEARS = (("재작년", -2), ("지난해", -1), ("작년", -1), ("올해", 0), ("금년", 0))
_BEFORE = re.compile(r"(?:지난해|작년)\s*(?:보다|대비|에\s*비해|(?:같은\s*(?:기간|분기|때)|동기|이맘때))")
_CHANGED = re.compile(r"증감|변화|변했|변동|달라졌|(?:증가|성장|상승|감소|하락)[율률폭세]|늘|줄|커졌|올랐|떨어졌|전년")
_OPEN = re.compile(r"주당|한\s*주|왜|이유|까닭|때문|원인|어디|어느|어떤|누구|누가|뭐|뭘|무엇|무슨|언제|추이")
_ASK = WORDS | {
    "얼마", "얼마나", "몇", "알리", "주", "궁금", "어떻", "말하", "가르치", "좀", "금액", "값", "증감", "변화", "변하",
    "변동", "달라지", "퍼센트", "프로", "그럼", "그러면", "그리고", "또", "전년", "대비", "확인", "보이", "알", "싶",
    "증감률", "성장률", "증가", "감소", "폭", "률", "기간", "최근", "이번", "분기", "알려주", "실적",
}


def read_question(
    question: str, before: tuple[str, Period] | None, latest: Period, this_year: int, name: str
) -> Question | None:
    """before는 직전에 답한 (항목, 기간). 다 읽지 못하면 None을 준다."""
    text = question.replace(name, " " * len(name))
    if _OPEN.search(text) or STOP.search(text):
        return None
    changed = bool(_CHANGED.search(text) or _BEFORE.search(text))
    text = _BEFORE.sub(" ", text)
    for word, ago in _YEARS:
        text = text.replace(word, f"{this_year + ago}년 ")
    tokens = scan(text)
    kinds = [t.kind for t in tokens]
    if set(kinds) - {"항목", "때", "전년", "증가율", "늘", "줄", "기준", "누적"}:
        return None
    items = [t for t in tokens if t.kind == "항목"]
    times = [t for t in tokens if t.kind == "때"]
    if len(items) > 1 or len(times) > 1 or not items and not (before and (changed or times or "기준" in kinds)):
        return None
    if _unknown(text, tokens):
        return None

    item = None
    if items:
        if items[0].match.group("short"):
            return None  # "영업적자야?"는 금액을 묻는 말이 아니다
        item = item_name(items[0].match.group("item"))
    subject = item or before[0]
    metric = "비율" if subject in RATIOS else "증가율" if changed else "금액" if item else None
    period = None
    if times or "누적" in kinds:
        period = _period(times[0].match if times else None, text, before and before[1], latest)
        if period is None:
            return None
        if "누적" in kinds or times and re.match(r"\s*까지", text[times[0].end :]):
            period = Period(period.year, period.quarter, True)
    basis = re.search(r"연결|별도", text)
    return Question(
        kind="수치", item=item, metric=metric, period=_code(period) if period else None,
        basis=basis.group() if basis else None, search=None,
    )


def about_a_part(question: str, name: str) -> bool:
    """"해외 매출", "신선육 매출"처럼 회사 전체가 아닌 것을 묻는가. 재무제표의 값으로 답하면 틀린다."""
    text = question.replace(name, " " * len(name))
    return any(m.tag in ("NNG", "NNP", "SL", "XR") for m in _unknown(text, scan(text)))


def _unknown(text: str, tokens: list) -> list:
    """항목이나 때가 아니고, 묻는 말도 아닌 낱말."""
    known = [(t.start, t.end) for t in tokens]
    return [
        m for m in shared_kiwi().tokenize(text)
        if not any(start < m.start + m.len and m.start < end for start, end in known)
        and m.form not in _ASK and not m.tag.startswith(FREE_TAGS)
    ]


def _period(said: re.Match | None, text: str, before: Period | None, latest: Period) -> Period | None:
    """말하지 않은 해나 분기는 직전 질문에서, 그것도 없으면 최근 보고서에서 가져온다."""
    known = before or latest
    if said is None:
        return known
    year = int(said["year"]) if said["year"] else None
    if said["month"] or said["half"] == "하":
        return None
    if said["quarter"] or said["half"] or said["last"]:
        if said["last"] and (said["first"] != "1" or int(said["last"]) % 3):
            return None
        quarter = 2 if said["half"] else int(said["quarter"] or int(said["last"]) // 3)
        if year is None:
            year = known.year if before or quarter <= latest.quarter else latest.year - 1
        return Period(year, quarter, not said["quarter"])
    if year is None:
        return None
    if before:
        return Period(year, before.quarter, before.cumulative)
    if year == latest.year:
        return Period(year, latest.quarter, True)
    return Period(year, 4, True)


def _code(period: Period) -> str:
    return f"{period.year}Q{period.quarter}{'누적' if period.cumulative else ''}"
