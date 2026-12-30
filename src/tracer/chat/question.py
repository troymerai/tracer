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
_SAME = r"(?:지난해|작년|전년)\s*(?:의\s*)?(?:같은\s*(?:기간|분기|때)|동기|이맘때)"
_BEFORE = re.compile(rf"(?:{_SAME}|지난해|작년|전년)\s*(?:보다|대비|에\s*비해|[과와]\s*비교해)")
_SAME_TIME = re.compile(rf"{_SAME}(?:에는|에도|에|엔|은|는|의)?")  # 견주는 말이 뒤따르지 않으면 한 해 앞의 값을 묻는 말이다
_UNTIL = re.compile(
    r"(?P<year>20\d\d\s*년|올해|금년|작년|지난해|재작년)?\s*(?:들어(?:서)?\s*)?(?<![\d~∼-])(?<![~∼-]\s)(?P<month>1[0-2]|[1-9])\s*월\s*(?:말\s*)?까지(?:의)?"
)
PROFIT_ASKED = re.compile(r"흑자|적자")  # "2분기 영업이익은 흑자야?"
_CHANGED = re.compile(r"증감|변화|변했|변동|달라졌|(?:증가|성장|상승|감소|하락)[율률폭세]|늘|줄|커졌|올랐|떨어졌|전년")
OPEN = re.compile(r"주당|한\s*주|왜|이유|까닭|때문|원인|어디|어느|어떤|누구|누가|뭐|뭘|무엇|무슨|언제|추이")
_ASK = WORDS | {
    "얼마", "얼마나", "몇", "알리", "주", "궁금", "어떻", "말하", "가르치", "좀", "금액", "값", "증감", "변화", "변하",
    "변동", "달라지", "퍼센트", "프로", "그럼", "그러면", "그리고", "또", "전년", "대비", "확인", "보이", "알", "싶",
    "증감률", "성장률", "들", "전부", "증가", "감소", "성장", "상승", "하락", "폭", "률", "기간", "최근", "이번", "분기", "알려주", "실적",
}


def read_question(
    question: str, before: tuple[str, Period] | None, latest: Period, this_year: int, name: str
) -> Question | None:
    """before는 직전에 답한 (항목, 기간). 다 읽지 못하면 None을 준다."""
    text = question.replace(name, " " * len(name))
    if OPEN.search(text) or STOP.search(text):
        return None
    changed = bool(_CHANGED.search(_SAME_TIME.sub(" ", _BEFORE.sub(" ", text))) or _BEFORE.search(text))
    year_ago = bool(_SAME_TIME.search(_BEFORE.sub(" ", text)))
    text = in_years(question, this_year, name)
    summed = "누적" in text
    tokens = scan(text)
    kinds = [t.kind for t in tokens]
    if set(kinds) - {"항목", "때", "전년", "증가율", "늘", "줄", "기준", "누적", "손익"}:
        return None
    # "흑자로 돌아섰어?"는 한 해 전과 견주는 말이다
    changed = changed or any(
        t.kind == "손익" and any(t.match.group("turn", "turn2", "keep", "keep2")) for t in tokens
    )
    items = [t for t in tokens if t.kind == "항목"]
    times = [t for t in tokens if t.kind == "때"]
    follows = changed or times or year_ago or summed or "기준" in kinds
    if len(items) > 1 or len(times) > 1 or not items and not (before and follows):
        return None
    if unknown_words(text, [(t.start, t.end) for t in tokens]):
        return None

    item = None
    if items:
        short = items[0].match.group("short")  # "2분기에 영업적자야?"
        item = item_name({"영업": "영업이익"}.get(short, "당기순이익") if short else items[0].match.group("item"))
    subject = item or before[0]
    metric = "비율" if subject in RATIOS else "증가율" if changed else "금액" if item else None
    period = None
    if year_ago:
        if times:
            return None
        base = before[1] if before else latest
        period = Period(base.year - 1, base.quarter, base.cumulative or summed)
    elif times or summed:
        period = _period(times[0].match if times else None, before and before[1], latest, bool(item))
        if period is None:
            return None
        if summed or times and re.match(r"\s*까지", text[times[0].end :]):
            period = Period(period.year, period.quarter, True)
    basis = re.search(r"연결|별도", text)
    return Question(
        kind="수치", item=item, metric=metric, period=_code(period) if period else None,
        basis=basis.group() if basis else None, search=None,
    )


def until_month(text: str, fiscal_month: int) -> str:
    """"9월까지 매출"을 "3분기 누적 매출"로 적는다. 분기가 끝나는 달이 아니면 그대로 둔다."""
    def quarter(match: re.Match) -> str:
        count = (int(match["month"]) - fiscal_month) % 12 or 12
        if count % 3:
            return match.group()
        return f"{match['year'] or ('올해' if count == 12 else '')} {'' if count == 12 else f'{count // 3}분기 누적'} "

    return _UNTIL.sub(quarter, text)


def in_years(question: str, this_year: int, name: str) -> str:
    """회사 이름을 지우고 "작년"을 "2025년"으로 적는다."""
    text = _SAME_TIME.sub(" ", _BEFORE.sub(" ", question.replace(name, " " * len(name))))
    for word, ago in _YEARS:
        text = text.replace(word, f"{this_year + ago}년 ")
    return text


def about_a_part(question: str, name: str) -> bool:
    """"해외 매출", "신선육 매출"처럼 회사 전체가 아닌 것을 묻는가. 재무제표의 값으로 답하면 틀린다."""
    text = question.replace(name, " " * len(name))
    return any(m.tag in ("NNG", "NNP", "SL", "XR") for m in unknown_words(text, [(t.start, t.end) for t in scan(text)]))


def unknown_words(text: str, known: list[tuple[int, int]]) -> list:
    """이미 읽은 자리(known)에 없고, 묻는 말도 아닌 낱말. 읽지 못한 숫자도 그냥 넘기지 않는다."""
    return [
        m for m in shared_kiwi().tokenize(text)
        if not any(start < m.start + m.len and m.start < end for start, end in known)
        and (m.tag in ("SN", "NR") or m.form not in _ASK and not m.tag.startswith(FREE_TAGS))
    ]


def _period(said: re.Match | None, before: Period | None, latest: Period, new: bool) -> Period | None:
    """말하지 않은 해나 분기는 직전 질문에서, 그것도 없으면 최근 보고서에서 가져온다.

    new는 항목까지 새로 물은 것이다. "작년 매출은?"은 앞에서 3분기를 물었어도 한 해의 매출을 묻는 말이다.
    """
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
    if before and not new:
        return Period(year, before.quarter, before.cumulative)
    if year == latest.year:
        return Period(year, latest.quarter, True)
    return Period(year, 4, True)


def _code(period: Period) -> str:
    return f"{period.year}Q{period.quarter}{'누적' if period.cumulative else ''}"
