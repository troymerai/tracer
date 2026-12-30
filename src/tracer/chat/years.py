"""여러 해나 여러 분기를 한꺼번에 묻는 질문을 읽고, 때마다의 값을 모아 답한다.

"최근 3개년 매출 성장률"의 "3개년"을 읽지 못하면 직전 질문의 기간으로 엉뚱한 답을 한다.
다 읽지 못한 질문은 None을 돌려주어 공시에서 찾게 한다.
"""

import re
from dataclasses import dataclass
from decimal import Decimal

from tracer.chat.question import BEFORE, MOVED, OPEN, SAME_TIME, period_said, unknown_words
from tracer.facts.accounts import find_account
from tracer.facts.calc import RATIOS, Answer, Calculator, NotFound, Period, change, parse_period
from tracer.facts.compare import won
from tracer.pipeline.read import STOP, item_name, scan

USUAL_YEARS = 3  # "매출 추이는?"처럼 몇 해인지 말하지 않았을 때
USUAL_QUARTERS = 4
MOST = 12
_COUNTS = {"한": 1, "두": 2, "세": 3, "석": 3, "네": 4, "넉": 4, "다섯": 5, "여섯": 6, "여덟": 8, "몇": 3, "여러": 3, "수": 3}
_N = rf"(?<![\d.,가-힣])(?P<n>\d{{1,2}}|{'|'.join(_COUNTS)})\s*"
_LAST = r"(?:동안|간|치|째|연속(?:으로)?)"
_YEARS = re.compile(
    rf"{_N}(?:개\s*(?:사업\s*|회계\s*)?(?:년도?|연도|연간|해)|(?:사업|회계)\s*연도|년도?|해)"
    rf"(?!\s*(?:전|만에|만의|물|뒤|후|만기|차))(?:\s*{_LAST})?"
)
_QUARTERS = re.compile(rf"{_N}(?:개\s*분기(?:\s*{_LAST})?|분기\s*{_LAST})")
_EACH_YEAR = re.compile(r"(?:사업\s*)?[연년]도\s*별|연도\s*마다|해\s*마다|매\s*년|매\s*해|연간\s*추이")
_EACH_QUARTER = re.compile(r"분기\s*별|분기\s*마다|매\s*분기|분기\s*추이")
_TREND = re.compile(r"추이|추세|흐름|연평균")
_BEST = re.compile(
    r"(?:가장|제일)\s*(?:(?P<up>[컸큰높]|많|좋|잘)|(?P<down>[작낮]|적|나[쁘빴]|안\s*좋))[가-힣]*"
    r"(?:\s*(?:(?:[연년]도|해|때|분기)(?!별)[는은가]?|언제|나온|난|올린|번))*"
)
_WORDS = re.compile(r"각각|지난|변화|변동|계속|꾸준히|과거|직전|이후|부터|성장|실적|기록")
_GROWN = re.compile(rf"증가|성장|상승|감소|하락|증감|{MOVED}|커졌|올랐|떨어졌|전년|연평균")
_RESULTS = re.compile(r"(?:영업\s*|경영\s*)?(?:실적|성적)|얼마나?\s*(?:를\s*)?벌(?:었|어)[가-힣]*")
RESULTS = ("매출액", "영업이익", "당기순이익")  # "3분기 실적은?"에 답하는 항목
_EACH = re.compile(r"각각|각자|따로|모두|둘\s*다")
_COMPARED = re.compile(r"대비|비해|비중|비율|나누|나눈|빼|뺀|더하|더한|합")  # 두 항목으로 계산해야 하는 말
_THROUGH = re.compile(r"\s*(?:말\s*)?(?:부터|에서|[~∼-])\s*")
_SINCE = re.compile(r"\s*(?:말\s*)?(?:부터|이후)")
_THAN = re.compile(r"\s*(?:말\s*)?(?:보다|대비|에\s*비해|과\s*비교해|와\s*비교해)")
_AGO = re.compile(r"(?<!\d)(?:([2-9])\s*년\s*전|(1)\s*년\s*전(?!\s*(?:보다|대비|에\s*비해|과|와|동기|같은)))")
_SHORT_RANGE = re.compile(r"(?<!\d)((?:20)?[12]\d)\s*년?\s*([~∼-])\s*((?:20)?[12]\d)\s*년")
_SHORT_YEAR = re.compile(rf"(최근|지난|과거|직전)?\s*(?<!\d)([12]\d)\s*년(?!\s*(?:전|만|{_LAST}))")


@dataclass(frozen=True)
class Asked:
    items: tuple[str, ...]
    periods: tuple[Period, ...]
    growth: bool  # 얼마나 늘었는지 묻는다
    versus: bool = False  # "2023년보다 2025년에"처럼 두 때만 견준다
    basis: str | None = None
    best: str = ""  # "가장 컸던 해는?"이면 up이나 down


@dataclass(frozen=True)
class Row:
    answer: Answer
    change: Answer | None  # 전년과 견준 것. 비율이면 전년의 비율


def spell_years(text: str, this_year: int) -> str:
    """"24년"은 "2024년"으로, "3년 전"은 그해로 적는다."""
    full = lambda y: y if len(y) == 4 else f"20{y}"  # noqa: E731
    text = _SHORT_RANGE.sub(lambda m: f"{full(m[1])}년{m[2]}{full(m[3])}년", text)
    text = _SHORT_YEAR.sub(lambda m: m[0] if m[1] else f" {full(m[2])}년", text)
    return _AGO.sub(lambda m: f"{this_year - int(m[1] or m[2])}년", text)


def several(text: str) -> bool:
    """한 때의 값 하나로는 답할 수 없는 질문인가."""
    found = [t for t in scan(text) if t.kind == "때"]
    times = {t.match.group("year", "quarter", "half", "last") for t in found}
    if any(_THAN.match(text, t.end) for t in found):  # "2023년보다 늘었어?"는 지금과 견주는 말이다
        return True
    if len(found) == 1 and _SINCE.match(text, found[0].end):
        return True
    return len(times) > 1 or any(p.search(text) for p in (_YEARS, _QUARTERS, _EACH_YEAR, _EACH_QUARTER, _TREND, _BEST))


def read_several(
    text: str, before: tuple[str, tuple[Period, ...]] | None, latest: Period
) -> Asked | None:
    """before는 직전에 여러 때를 물은 (항목, 기간들). text는 "작년" 같은 말을 해로 바꾼 질문이다."""
    asked = several(text)
    if not asked and not (before and before[1]):
        return None
    years, quarters = _YEARS.search(text), _QUARTERS.search(text)
    best = _BEST.search(text)
    by_quarter = bool(quarters or _EACH_QUARTER.search(text) or best and "분기" in best.group())
    tokens = scan(text)
    rest, known = text, [(t.start, t.end) for t in tokens]
    for pattern in (_QUARTERS, _YEARS, _EACH_YEAR, _EACH_QUARTER, _TREND, _BEST, _WORDS):
        known += [m.span() for m in pattern.finditer(text)]
        rest = pattern.sub(lambda m: " " * len(m.group()), rest)
    if OPEN.search(rest) or STOP.search(rest):
        return None
    if {t.kind for t in tokens} - {"항목", "때", "전년", "증가율", "늘", "줄", "기준", "누적"}:
        return None
    if unknown_words(text, known):
        return None
    if any(t.kind == "항목" and t.match.group("short") for t in tokens):
        return None
    items = tuple(dict.fromkeys(item_name(t.match.group("item")) for t in tokens if t.kind == "항목"))
    times = [t for t in tokens if t.kind == "때"]
    growth = bool(_GROWN.search(text))
    basis = re.search(r"연결|별도", text)
    if not asked:  # "영업이익은?", "별도 기준으로는?"처럼 직전 질문의 해를 이어 묻는다
        if times or "누적" in text or not (items or basis or growth):
            return None
        return Asked(items or (before[0],), before[1], growth, basis=basis and basis.group())
    if not items:
        if not before:
            return None
        items = (before[0],)

    said = [_said(t.match) for t in times]
    if None in said:
        return None
    since = len(said) == 1 and bool(_SINCE.match(text, times[0].end))
    if since and said[0][1] and not said[0][2] and not years:  # "2분기부터 매출은?"
        by_quarter = True
        said = [(said[0][0] or latest.year - (said[0][1] > latest.quarter), *said[0][1:])]
    n = _count(quarters if by_quarter else years)
    versus = bool(times) and len(times) < 3 and any(_THAN.match(text, t.end) for t in times)
    if versus and len(times) == 1:
        periods = _until_now(said[0], latest)
    elif by_quarter:
        periods = _quarters(said, n, latest, text, times)
    elif len(said) > 1:
        periods = _listed(said, latest, len(said) == 2 and bool(_THROUGH.fullmatch(text[times[0].end : times[1].start])))
    else:
        periods = _last_years(said, n, latest, since)
    if not periods or len(periods) > MOST:
        return None
    if "누적" in text:
        periods = [Period(p.year, p.quarter, True) for p in periods]
    if versus and len({p.cumulative and p.quarter for p in periods}) > 1:
        if not all(p.cumulative for p in periods):
            return None
        shared = min(p.quarter for p in periods)  # 아홉 달 값을 한 해 값과 견주지 않는다
        periods = [Period(p.year, shared, True) for p in periods]
    top = best.lastgroup if best else ""
    if top and re.search(r"손실|적자", text):  # 손실이 가장 컸던 해는 이익이 가장 낮은 해다
        if top == "down" or growth:
            return None
        top = "down"
    return Asked(items, tuple(periods), growth, versus, basis and basis.group(), top)


def read_together(question: str, text: str, before: Period | None, latest: Period) -> Asked | None:
    """"매출이랑 영업이익은?", "최근 실적 알려줘"처럼 한 때의 여러 항목을 묻는 말. question은 "작년"을 바꾸기 전의 글이다."""
    tokens = scan(text)
    if several(text) or any(t.kind == "항목" and t.match.group("short") for t in tokens):
        return None
    items = tuple(dict.fromkeys(item_name(t.match.group("item")) for t in tokens if t.kind == "항목"))
    results = _RESULTS.search(text)
    times = [t for t in tokens if t.kind == "때"]
    if len(times) > 1 or len(items) < 2 and (items or not results):
        return None
    if {t.kind for t in tokens} - {"항목", "때", "전년", "증가율", "늘", "줄", "기준", "누적"}:
        return None
    same_time = SAME_TIME.search(BEFORE.sub(" ", question))
    rest = _EACH.sub(" ", text)
    if OPEN.search(rest) or STOP.search(rest) or _COMPARED.search(rest) or same_time and times:
        return None
    known = [(t.start, t.end) for t in tokens] + [m.span() for p in (_RESULTS, _EACH) for m in p.finditer(text)]
    if unknown_words(text, known):
        return None
    base = latest if "최근" in text or not before else before
    period = period_said(times[0].match, before, latest, True) if times else base
    if period is None:
        return None
    if same_time:
        period = Period(period.year - 1, period.quarter, period.cumulative)
    if "누적" in text:
        period = Period(period.year, period.quarter, True)
    basis = re.search(r"연결|별도", text)
    growth = bool(BEFORE.search(question) or _GROWN.search(text))
    return Asked(items or RESULTS, (period,), growth, basis=basis and basis.group())


def _count(found: re.Match | None) -> int | None:
    return found and (_COUNTS.get(found["n"]) or int(found["n"]))


def _said(m: re.Match) -> tuple[int | None, int | None, bool] | None:
    """(해, 분기, 누적). 말하지 않은 것은 None이다."""
    if m["month"] or m["half"] == "하" or m["last"] and (m["first"] != "1" or int(m["last"]) % 3):
        return None
    quarter = 2 if m["half"] else m["quarter"] or m["last"] and int(m["last"]) // 3
    return m["year"] and int(m["year"]), quarter and int(quarter), bool(m["half"] or m["last"])


def _full(latest: Period) -> int:
    """한 해 보고서가 나온 마지막 해."""
    return latest.year if latest.quarter == 4 else latest.year - 1


def _annual(year: int, latest: Period) -> Period:
    """아직 끝나지 않은 해는 지금까지의 누적으로 본다."""
    return Period(year, 4, True) if year != latest.year or latest.quarter == 4 else Period(year, latest.quarter, True)


def _last_years(said: list, n: int | None, latest: Period, since: bool) -> list[Period]:
    year, quarter, cumulative = said[0] if said else (None, None, False)
    if since and year:
        first, last = year, latest.year if quarter and quarter <= latest.quarter else _full(latest)
    else:
        last = year or (_full(latest) if not quarter or quarter > latest.quarter else latest.year)
        first = last - (n or USUAL_YEARS) + 1
    return [Period(y, quarter, cumulative) if quarter else _annual(y, latest) for y in range(first, last + 1)]


def _until_now(said: tuple, latest: Period) -> list[Period]:
    """"2023년보다 매출이 늘었어?"의 두 때. 끝난 해끼리, 작년보다라면 올해와 같은 달까지 견준다."""
    year, quarter, cumulative = said
    if quarter:
        now = Period(latest.year, quarter if cumulative else latest.quarter, cumulative)
        then = Period(year or now.year, quarter, cumulative)
    elif year == _full(latest) and latest.quarter < 4:
        now, then = (Period(y, latest.quarter, True) for y in (latest.year, year))
    else:
        now, then = Period(_full(latest), 4, True), Period(year, 4, True)
    return [then, now] if _order(then) < _order(now) else []


def _listed(said: list, latest: Period, through: bool) -> list[Period]:
    """"2023년부터 2025년까지", "2024년과 2025년 3분기"."""
    if any(q for _, q, _ in said) and said[-1][1]:  # 분기를 끝에만 말했으면 모두 그 분기다
        said = [(y, q or said[-1][1], c or said[-1][2]) for y, q, c in said]
    if len({bool(q) for _, q, _ in said}) > 1:
        return []
    filled, year = [], None
    for y, q, c in said:
        year = y or year or (latest.year if q <= latest.quarter else latest.year - 1)
        filled.append(Period(year, q, c) if q else _annual(year, latest))
    if not through:
        return sorted(dict.fromkeys(filled), key=_order)
    first, last = filled
    if first.quarter == last.quarter or not said[0][1]:
        return [Period(y, first.quarter, first.cumulative) if said[0][1] else _annual(y, latest)
                for y in range(first.year, last.year + 1)]
    return [] if first.cumulative or last.cumulative else _run(first, last)


def _quarters(said: list, n: int | None, latest: Period, text: str, times: list) -> list[Period]:
    now = Period(latest.year, latest.quarter, False)
    if len(said) > 1:
        years = [y for y, _, _ in said]
        if any(q for _, q, _ in said):
            return _listed(said, latest, len(said) == 2 and bool(_THROUGH.fullmatch(text[times[0].end : times[1].start])))
        return [p for y in range(min(years), max(years) + 1) for q in range(1, 5) if _order(p := Period(y, q, False)) <= _order(now)]
    if said and said[0][0]:
        year, quarter, _ = said[0]
        if quarter:
            start = Period(year, quarter, False)
            return _run(start, now) if _SINCE.match(text, times[0].end) else []
        return [p for q in range(1, 5) if _order(p := Period(year, q, False)) <= _order(now)]
    if said:
        return []
    periods = [now]
    while len(periods) < min(n or USUAL_QUARTERS, MOST + 1):
        periods.insert(0, periods[0].quarter_before())
    return periods


def _run(first: Period, last: Period) -> list[Period]:
    out = [last]
    while _order(out[0]) > _order(first) and len(out) <= MOST:
        out.insert(0, out[0].quarter_before())
    return out


def _order(p: Period) -> tuple[int, int]:
    return p.year, p.quarter


# ---------- 값 모으기 ----------


def look_up_rows(calc: Calculator, asked: Asked, item: str, fs_div: str) -> tuple[list[Row], list[str]]:
    """(때마다의 값, 안내). 받아 둔 공시에 없는 때는 빼고 안내에 적는다."""
    rows, missing, notes = [], [], []
    for period in asked.periods:
        try:
            rows.append(_row(calc, item, period, fs_div))
        except NotFound:
            missing.append(period)
    if asked.growth and not asked.versus and rows and item not in RATIOS and _yearly(rows):
        first = rows[0].answer.period
        try:  # 첫 해의 증가율이 어느 값에서 나왔는지 보이게 한 해 앞도 적는다
            rows.insert(0, Row(value_of(calc, item, Period(first.year - 1, first.quarter, first.cumulative), fs_div), None))
        except NotFound:
            pass
    if missing:
        notes.append(f"{', '.join(map(str, missing))} 값은 받아 둔 공시에 없습니다.")
    for row in rows if not asked.versus else ():
        if row.change and any(n.startswith("전년 값이 이번 보고서에는") for n in row.change.notes):
            now, before = row.answer.period, row.change.facts[-1].value
            notes.append(
                f"{with_topic(f'{Period(now.year - 1, now.quarter, now.cumulative)} {item}')} {now} 보고서에 {won(before)}으로 다시 적혀 있어, "
                f"{now} 증가율은 이 값으로 계산했습니다."
            )
    if rows and (calendar := [n for n in rows[-1].answer.notes if "월 결산 회사라" in n]):
        notes.insert(0, calendar[0].replace("회사라 ", f"회사라 {with_topic(str(rows[-1].answer.period))} ", 1) + ".")
    return rows, notes


def _yearly(rows: list[Row]) -> bool:
    ends = {(r.answer.period.quarter, r.answer.period.cumulative) for r in rows}
    years = [r.answer.period.year for r in rows]
    return len(ends) == 1 and len(rows) > 1 and years == list(range(years[0], years[-1] + 1))


def value_of(calc: Calculator, item: str, period: Period, fs_div: str) -> Answer:
    """그해 보고서가 없으면 이듬해 보고서에 견주려고 실은 값을 쓴다."""
    after = Period(period.year + 1, period.quarter, period.cumulative)
    if item in RATIOS:
        try:
            return calc.ratio(item, period, fs_div)
        except NotFound:
            return calc.ratio_year_before(item, after, fs_div)
    code = _code(item)
    try:
        return calc.amount(code, period, fs_div)
    except NotFound:
        return calc.year_before(code, after, fs_div)


def _row(calc: Calculator, item: str, period: Period, fs_div: str) -> Row:
    answer = value_of(calc, item, period, fs_div)
    try:
        before = calc.ratio_year_before(item, period, fs_div) if item in RATIOS else calc.growth(_code(item), period, fs_div)
    except NotFound:
        before = None
    return Row(answer, before)


def _code(item: str) -> str:
    account = find_account(item)
    if not account:
        raise NotFound(f"계정 사전에 없는 항목입니다: {item}")
    return account.code


# ---------- 글로 적기 ----------


def when(answer: Answer) -> str:
    if answer.facts and all(f.period_type == "기준일" for f in answer.facts):
        return f"{answer.period} 말" if answer.period.quarter == 4 else f"{answer.period.year}년 {answer.period.quarter}분기 말"
    return str(answer.period)


def said_value(answer: Answer) -> str:
    if answer.value is None:
        return answer.status
    return f"{answer.value:,.2f}%" if answer.unit == "%" else won(answer.value)


def said_change(row: Row) -> str:
    """"+11.1%", "흑자 전환", "-1.20%p". 견줄 값이 없으면 빈 글."""
    if row.change is None:
        return ""
    if row.answer.unit == "%":
        if row.answer.value is None or row.change.value is None:
            return ""
        return f"{row.answer.value - row.change.value:+,.2f}%p"
    return row.change.status or f"{row.change.value:+,.1f}%"


def sentence(asked: Asked, item: str, basis: str, rows: list[Row]) -> str:
    topic = f"{basis} {item}"
    if asked.versus and len(rows) == 2 and item not in RATIOS:
        old, new = rows
        moved = change(new.answer, old.answer, ())
        said = f"{moved.status}입니다" if moved.status else f"{abs(moved.value):,.1f}% {'늘었습니다' if moved.value >= 0 else '줄었습니다'}"
        return f"{when(new.answer)} {with_topic(topic)} {when(old.answer)}보다 {said}."
    if asked.best and (rated := [r for r in rows if _size(asked, item, r) is not None]):
        top = (max if asked.best == "up" else min)(rated, key=lambda r: _size(asked, item, r))
        by_growth = asked.growth and item not in RATIOS
        what = f"{topic} 증가율" if by_growth else topic
        said = said_change(top).removeprefix("+") if by_growth else said_value(top.answer)
        return f"{with_topic(what)} {when(top.answer)}에 가장 {'높았' if asked.best == 'up' else '낮았'}습니다. {said}입니다."
    if asked.growth and item not in RATIOS and any(r.change for r in rows):
        parts = [f"{when(r.answer)} {said_change(r).removeprefix('+')}" for r in rows if r.change]
        return f"{topic}의 전년 대비 증가율은 {', '.join(parts)}입니다."
    shown = rows if len(rows) <= 6 else [rows[0], rows[-1]]
    return f"{with_topic(topic)} {', '.join(f'{when(r.answer)} {said_value(r.answer)}' for r in shown)}입니다."


def _size(asked: Asked, item: str, row: Row) -> Decimal | int | None:
    if asked.growth and item not in RATIOS:
        return row.change and row.change.value
    return row.answer.value


def with_topic(word: str) -> str:
    """받침에 맞춰 은/는을 붙인다."""
    code = ord(word[-1]) - 0xAC00
    return word + ("은" if 0 <= code < 11172 and code % 28 else "는")


def with_to(word: str) -> str:
    """받침에 맞춰 로/으로를 붙인다."""
    code = ord(word[-1]) - 0xAC00
    return word + ("으로" if 0 <= code < 11172 and code % 28 not in (0, 8) else "로")


def overall(asked: Asked, rows: list[Row], item: str) -> tuple[str, str]:
    """(처음부터 끝까지 얼마나 바뀌었는지, 계산식)"""
    if asked.versus and len(rows) == 2 and item not in RATIOS:
        return "", change(rows[1].answer, rows[0].answer, ()).formula
    if item in RATIOS or len(rows) < 3 or not _yearly(rows):
        return "", ""
    first, last = rows[0].answer, rows[-1].answer
    if any(r.answer.value <= 0 for r in rows):
        return "", ""
    grown = Decimal(last.value - first.value) * 100 / Decimal(first.value)
    years = last.period.year - first.period.year
    each = (float(last.value) / float(first.value)) ** (1 / years) * 100 - 100
    moved = f"{abs(grown):,.1f}% {'늘었고' if grown >= 0 else '줄었고'}"
    return (
        f"{when(first)}부터 {when(last)}까지 {moved}, 연평균 증가율은 {each:,.1f}%입니다.",
        f"연평균: ({last.value:,} / {first.value:,}) ^ (1/{years}) - 1",
    )


def table(asked: Asked, item: str, rows: list[Row]) -> list[list[str]]:
    if asked.versus:
        return [["", item], *([when(r.answer), said_value(r.answer)] for r in rows)]
    return [["", item, "전년 대비"], *([when(r.answer), said_value(r.answer), said_change(r) or "-"] for r in rows)]


def codes(periods: tuple[Period, ...]) -> str:
    """다음 질문에 다시 보낼 기간들."""
    return ",".join(f"{p.year}Q{p.quarter}{'누적' if p.cumulative else ''}" for p in periods)


def periods_of(text: str) -> tuple[Period, ...]:
    return tuple(parse_period(p) for p in text.split(",") if p)
