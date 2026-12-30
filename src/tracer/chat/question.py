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
BEFORE = re.compile(rf"(?:{_SAME}|지난해|작년|전년)\s*(?:보다|대비|에\s*비해|(?:이랑|랑|하고|[과와])\s*비교(?:해서|해|하면|했을\s*때))")
SAME_TIME = re.compile(rf"{_SAME}(?:에는|에도|에|엔|은|는|의)?")  # 견주는 말이 뒤따르지 않으면 한 해 앞의 값을 묻는 말이다
_UNTIL = re.compile(
    r"(?P<year>20\d\d\s*년|올해|금년|작년|지난해|재작년)?\s*(?:들어(?:서)?\s*)?(?<![\d~∼-])(?<![~∼-]\s)(?P<month>1[0-2]|[1-9])\s*월\s*(?:말\s*)?까지(?:의)?"
)
PROFIT_ASKED = re.compile(r"흑자|적자|손실(?:이|을|은|도)?\s*(?:있|났|봤|보았|이야|인가)")  # "2분기 영업이익은 흑자야?", "영업손실 있어?"
MOVED = r"(?<!오)늘(?=[었어고은렸리면])|줄(?=[었어고은였이면])"  # "오늘"과 "알려줄래"는 늘거나 줄었다는 말이 아니다
_CHANGED = re.compile(rf"증감|변화|변했|변동|달라졌|(?:증가|성장|상승|감소|하락)[율률폭세]|{MOVED}|커졌|올랐|떨어졌|전년")
OPEN = re.compile(r"주당|한\s*주|왜|이유|까닭|때문|원인|어디|어느|어떤|누구|누가|뭐|뭘|무엇|무슨|언제|추이")
_ASK = (WORDS | {
    "얼마", "얼마나", "몇", "알리", "주", "궁금", "어떻", "말하", "가르치", "좀", "금액", "값", "증감", "변화", "변하",
    "변동", "달라지", "퍼센트", "프로", "그럼", "그러면", "그리고", "또", "전년", "대비", "확인", "보이", "알", "싶",
    "증감률", "성장률", "총액", "있", "요약", "정리", "들", "전부", "증가", "감소", "성장", "상승", "하락", "폭", "률", "기간", "최근", "이번", "분기", "알려주", "실적",
}) - {"이익", "손실"}  # 읽지 못한 "이익"을 넘기면 매출로 답하게 된다
_NEWEST = re.compile(r"(?:최근|이번|마지막)(?:에\s*(?:나온|공시된|발표된))?\s*분기(?!\s*(?:별|마다|추이|보고서))")
THREE = re.compile(r"(?:3|세)\s*개\s*월(?:\s*(?:치|값|간|동안|기준))?(?:으?로|만)?|석\s*달(?:\s*(?:치|값|간|동안|기준))?(?:으?로|만)?")
# "매출이 아니라 매출총이익", "그게 아니라 영업이익", "아니 2분기", "영업이익을 물어본 거야".
# 앞의 조사는 떼지 않는다. "매출원가 말고"의 "가"까지 떼면 매출이 된다
_NOT = re.compile(r"\s*(?:아니라|아니고|말고)\s*,?\s*")
_NO = re.compile(r"^\s*(?:아니(?:야|요|에요|오)?|아뇨|틀렸(?:어|어요|는데)|잘못\s*(?:봤|답했|알았)[가-힣]*)\s*[,.!~]*\s+")
_MEANT = re.compile(
    r"\s*(?:물어\s*[본봤]|물은|묻는|말한|말하는|얘기한|궁금한|알고\s*싶은|원한|찾는|달라)"
    r"(?:\s*(?:거|것|건|겁|말|니까|고|는데|잖)[가-힣]*)*(?=\s*[.!?~]*$)"
)


_MARGIN = re.compile(
    r"매출액?\s*(?:대비|에\s*비해|에서)\s*((?:매출\s*총|영업|당기\s*순|순|총)\s*이익)(?![률율])(?:\s*(?:이\s*차지하는|의)?\s*(?:비율|비중))?"
)


def plain(question: str) -> str:
    """뜻이 같은 말을 하나로 적는다. "가장 최근"은 "최근"으로, "그럼 원가는?"은 "매출원가"로, "매출 대비 영업이익"은 "영업이익률"로."""
    text = re.sub(r"(?:(?:가장|제일)\s*)?(?:최근|최신|요즘|요새)", "최근", question)
    text = re.sub(r"(이익)율", r"\1률", text)
    text = re.sub(r"^((?:그럼|그러면|그리고)?\s*)원가(?=[는은가도]?\s*[?.!]*$)", r"\1매출원가", text)
    text = re.sub(r"지난\s*(?=[1-4]\s*분기(?!\s*(?:동안|간|연속))|20\d\d\s*년|상반기)", "", text)
    text = _MARGIN.sub(lambda m: re.sub(r"\s", "", m[1]) + "률", text)
    return re.sub(r"(?<!\S)말(?:씀\s*)?(?=해|하)", "알려", text)


def corrected(question: str, this_year: int, name: str) -> str:
    """앞의 답을 바로잡는 말에서 바라는 것만 남긴다. "3분기 매출 말고 영업이익"은 "3분기 영업이익"이다.

    아는 말로만 된 것만 고친다. "매출이 줄어든 게 아니라 이익이 준 까닭은?"은 그대로 둔다.
    """
    text = _MEANT.sub("", _NO.sub("", question))
    found = _NOT.search(text)
    if not found:
        return text if text != question and _wishes(text, this_year, name) else question
    wrong, wish = text[: found.start()], text[found.end() :]
    dropped, wanted = _wishes(wrong, this_year, name), _wishes(wish, this_year, name)
    if dropped is None or not wanted and not THREE.search(text):
        return question
    # 바꾸지 않은 것은 물리친 말에서 이어받는다
    for kind in ("때", "기준", "항목"):
        if kind in dropped and kind not in wanted:
            kept = " ".join(dropped[k] for k in ((kind, "누적") if kind == "때" and "항목" in wanted else (kind,)) if k in dropped)
            wish = f"{wish} {kept}" if kind == "항목" else f"{kept} {wish}"
    return wish


def _wishes(text: str, this_year: int, name: str) -> dict[str, str] | None:
    """항목, 때, 기준을 말한 글자. 모르는 말이 섞여 있으면 None."""
    spelled = THREE.sub(" ", in_years(text, this_year, name))
    if OPEN.search(spelled) or STOP.search(spelled):
        return None
    tokens = scan(spelled)
    if unknown_words(spelled, [(t.start, t.end) for t in tokens]):
        return None
    found = {t.kind: (t.kind == "항목" and t.match.group("item") or t.match.group()).strip() for t in tokens if t.kind in ("항목", "때", "전년")}
    # "누적 매출"과 "별도 매출"은 앞말까지 한 항목으로 읽혀 따로 찾는다
    if basis := re.search(r"연결|별도", spelled):
        found["기준"] = basis.group()
    return found | ({"누적": "누적"} if "누적" in spelled else {})


def newest_quarter(text: str, latest: Period) -> str:
    """"최근 분기 매출"을 "2026년 3분기 매출"로 적는다. 앞에서 다른 해를 물었어도 최근 분기를 답한다."""
    return _NEWEST.sub(f"{latest.year}년 {latest.quarter}분기", text)


def read_question(
    question: str, before: tuple[str, Period] | None, latest: Period, this_year: int, name: str
) -> Question | None:
    """before는 직전에 답한 (항목, 기간). 다 읽지 못하면 None을 준다."""
    text = question.replace(name, " " * len(name))
    if OPEN.search(text) or STOP.search(text):
        return None
    changed = bool(_CHANGED.search(SAME_TIME.sub(" ", BEFORE.sub(" ", text))) or BEFORE.search(text))
    year_ago = bool(SAME_TIME.search(BEFORE.sub(" ", text)))
    text = in_years(question, this_year, name)
    summed = "누적" in text
    three = not summed and bool(THREE.search(text))  # "3개월치로"
    text = THREE.sub(lambda m: " " * len(m.group()), text) if three else text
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
    follows = changed or times or year_ago or summed or three or "기준" in kinds
    unknown = [m.form for m in unknown_words(text, [(t.start, t.end) for t in tokens])]
    # 영업이익률을 물은 뒤의 "작년 이익은?"은 영업이익을 묻는 말이다
    same_profit = unknown == ["이익"] and not items and before and "이익" in before[0]
    if len(items) > 1 or len(times) > 1 or not items and not (before and follows or same_profit):
        return None
    if unknown and not same_profit:
        return None

    item = item_name(before[0].removesuffix("률")) if same_profit else None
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
    elif times or summed or three:
        period = period_said(times[0].match if times else None, before and before[1], latest, bool(item))
        if period is None:
            return None
        if summed or times and re.match(r"\s*까지", text[times[0].end :]):
            period = Period(period.year, period.quarter, True)
        elif three:
            period = Period(period.year, period.quarter, False)
    basis = re.search(r"연결|별도", text)
    return Question.model_construct(  # 매출총이익률처럼 모델에 알려 준 목록에 없는 항목도 코드는 답할 수 있다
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
    text = SAME_TIME.sub(" ", BEFORE.sub(" ", question.replace(name, " " * len(name))))
    for word, ago in _YEARS:
        text = text.replace(word, f"{this_year + ago}년 ")
    return text


def simple(text: str) -> bool:
    """아는 말로만 된 질문인가. 까닭이나 자리를 묻지 않고, 읽지 못한 말도 없다."""
    return not OPEN.search(text) and not unknown_words(text, [(t.start, t.end) for t in scan(text)])


def about_a_part(question: str, name: str) -> bool:
    """"해외 매출", "신선육 매출"처럼 회사 전체가 아닌 것을 묻는가. 재무제표의 값으로 답하면 틀린다."""
    text = question.replace(name, " " * len(name))
    return any(
        m.tag in ("NNG", "NNP", "SL", "XR") and m.form not in ("이익", "손실")
        for m in unknown_words(text, [(t.start, t.end) for t in scan(text)])
    )


def unknown_words(text: str, known: list[tuple[int, int]]) -> list:
    """이미 읽은 자리(known)에 없고, 묻는 말도 아닌 낱말. 읽지 못한 숫자도 그냥 넘기지 않는다."""
    return [
        m for m in shared_kiwi().tokenize(text)
        if not any(start < m.start + m.len and m.start < end for start, end in known)
        and (m.tag in ("SN", "NR") and m.form != "몇" or m.form not in _ASK and not m.tag.startswith(FREE_TAGS))
    ]


def period_said(said: re.Match | None, before: Period | None, latest: Period, new: bool) -> Period | None:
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
