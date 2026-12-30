"""증권사 보고서에서 줄여 쓴 실적을 모델 없이 읽는다.

"매출액 300억원(YoY -5%), 영업이익 20억원(YoY -12%)"이나 "매출액, 영업이익은 각각 2.5조 원,
300억 원"처럼 항목과 값이 정해진 꼴로 늘어선 데만 읽는다. 그 앞에 "모바일 부문"처럼 모르는 말이
있으면 회사 전체의 값이 아닐 수 있어 읽지 않는다.
"""

import re
from collections.abc import Callable
from dataclasses import replace

from tracer.drafts.names import name_places
from tracer.drafts.sentences import shared_kiwi
from tracer.facts.calc import RATIOS, Period
from tracer.facts.compare import parse_quantity
from tracer.pipeline.read import (
    FREE_TAGS,
    LABELS,
    LOSS,
    PERIOD,
    QUARTER_AGO,
    WORDS,
    YEAR_AGO,
    NumberClaim,
    item_name,
    period_of,
)

_ITEM = rf"(?:{'|'.join(map(re.escape, LABELS))})"
_SIGN = r"[+△▲\-−–]?\s?"
_AMOUNT = (
    rf"(?:약\s*)?{_SIGN}\d[\d,]*(?:\.\d+)?\s*(?:조|[천백십]?억|백만)(?:\s*\d[\d,]*(?:\.\d+)?\s*(?:[천백십]?억|백만|만))*\s*원"
    rf"|{_SIGN}\d[\d,]*(?:\.\d+)?\s*%(?!\s*[pP포])"
)
_AMOUNT = f"(?:{_AMOUNT})"
_INSIDE = r"(?:\s*\((?P<inside>[^()]*)\))?"
_ONE = re.compile(rf"(?<![가-힣])(?P<item>{_ITEM})\s?(?:은|는|이|가|도)?\s*(?P<value>{_AMOUNT}){_INSIDE}")
_ITEMS = rf"{_ITEM}(?:\s*(?:,|및|과|와)\s*{_ITEM})+"
_EACH = re.compile(rf"(?<![가-힣])(?P<items>{_ITEMS})\s?(?:은|는|이|가)?\s*각각\s*(?P<values>{_AMOUNT}(?:\s*\([^()]*\))?(?:\s*(?:,|및|과|와)\s*{_AMOUNT}(?:\s*\([^()]*\))?)+)")
_VALUE = re.compile(rf"(?P<value>{_AMOUNT}){_INSIDE}")
# "전년 동 기간 매출액, 영업이익(2조 원, 50억 원) 대비 각각 25%, 100% 증가"
_AGAINST = re.compile(
    rf"전년\s*(?:동\s?기간?|같은\s*기간|동\s*기간)?\s*(?P<items>{_ITEMS})\s*\((?P<olds>{_AMOUNT}(?:\s*,\s*{_AMOUNT})+)\)\s*대비\s*각각\s*"
    rf"(?P<rates>{_SIGN}[\d,.]+\s*%(?:\s*,\s*{_SIGN}[\d,.]+\s*%)+)"
)
_YOY = r"(?:YoY|y-y|yoy|전년\s*(?:동기|동\s?기간|같은\s*기간)?\s*(?:대비|比)|전년비)"
_QOQ = r"(?:QoQ|q-q|qoq|(?:전|직전)\s?분기\s*(?:대비|比)|전분기비)"
_RATE = rf"{_SIGN}\d[\d,]*(?:\.\d+)?\s*%"
_CHANGE = re.compile(
    rf"(?:(?P<yoy>{_YOY})|(?P<qoq>{_QOQ}))\s*(?P<rate>{_RATE})\s*(?P<word>증가|감소|성장|상승|하락|늘|줄)?"
    rf"|(?P<rate2>{_RATE})\s*(?:(?P<yoy2>{_YOY})|(?P<qoq2>{_QOQ}))"
)
_MARGIN = re.compile(rf"(?:OPM|영업이익률|이익률)\s*(?P<rate>{_RATE})")
_BROKEN = re.compile(r"[.,]|부문|사업|제품")
_NPM = re.compile(rf"(?:NPM|순이익률)\s*(?P<rate>{_RATE})")
_TIME = r"(?:(?:20\d\d\s*년(?:도)?\s*)?(?:[1-4]\s*분기(?:\s*누적)?|상반기)|20\d\d\s*년(?:도)?)"
_POINT = rf"{_TIME}\s*{_AMOUNT}(?:\s*\([^()]*\))?"
# "분기별 매출은 1분기 100억 원(+10% YoY), 2분기 120억 원(+20% YoY)"
_SERIES = re.compile(
    rf"(?<![가-힣])(?P<item>{_ITEM})\s?(?:은|는|이|가|을|를)?\s*(?:추이(?:를|는|은)?\s*)?(?:살펴\s?보면|보면)?\s*,?\s*"
    rf"(?P<points>{_POINT}(?:\s*(?:,|에서|및|→)\s*{_POINT})+)"
)
# "전년 동기(-7억 원, 영업이익률 -2.0%) 대비 흑자전환". 앞에서 읽은 항목에 붙는다
_YEAR_AGO = re.compile(
    rf"전년\s?(?:동\s?기간?|같은\s*(?:기간|분기)|동\s*분기)\s*\((?P<old>{_AMOUNT})(?:\s*,\s*(?:영업이익률|순이익률|OPM|NPM)\s*(?P<margin>{_RATE}))?\)\s*(?:대비|보다)"
    rf"(?:\s*(?:약\s*)?(?P<rate>{_RATE})\s*(?P<word>[가-힣]+)|[^.,\d]{{0,12}}?(?P<turn>(?:흑자|적자)\s?전환))?"
)
# "영업이익은 전년 동 기간(50억 원) 대비 두 배로 늘어난 100억 원"
_FROM_YEAR_AGO = re.compile(
    rf"(?<![가-힣])(?P<item>{_ITEM})\s?(?:은|는|이|가|도)?\s*전년\s?(?:동\s?기간?|같은\s*(?:기간|분기)|동\s*분기)\s*\((?P<old>{_AMOUNT})\)"
    rf"\s*(?:대비|보다)\s*(?:(?:약\s*)?(?P<rate>{_RATE})\s*(?P<word>[가-힣]+)\s*|[^.,()\d]{{0,25}}?)(?P<value>{_AMOUNT}){_INSIDE}"
)
# "300억 원으로 YoY 50% 급증", "40억 원으로 흑자전환"
_AFTER = re.compile(
    rf"(?<=원)\s?으로\s*(?:{_YOY}\s*(?:약\s*)?(?P<rate>{_RATE})\s*(?P<word>[가-힣]+)|(?P<turn>(?:흑자|적자)\s?전환))"
)
_HEAD_WORDS = WORDS | {"분기", "추이", "살펴보", "전사", "보", "실적", "매출", "올해", "한편", "연간", "잠정"}


def read_brief(
    text: str, names: tuple[str, ...], fiscal_month: int, last: Period | None = None
) -> tuple[list[NumberClaim], bool]:
    """읽은 주장과, 모델에 물을 말이 남았는지. 읽을 것이 없으면 빈 목록.

    last는 마지막 공시의 때. 해를 적지 않은 "1분기"가 어느 해인지 정할 때 쓴다.
    """
    found: list[tuple[re.Match, Callable]] = []
    series = lambda *a: _series(*a, fiscal_month, last)  # noqa: E731
    for pattern, read in ((_AGAINST, _against), (_EACH, _each), (_SERIES, series), (_FROM_YEAR_AGO, _from_year_ago), (_YEAR_AGO, _year_ago), (_AFTER, _year_ago), (_ONE, _one)):
        found += [
            (m, read) for m in pattern.finditer(text)
            if not any(m.start() < f.end() and f.start() < m.end() for f, _ in found)
        ]
    times = [m for m in re.finditer(PERIOD, text) if m.group().strip()]
    strange = _strange_places(text, names, times)
    claims, spans, at = [], [m.span() for m in times], 0
    period = basis = None
    for match, read in sorted(found, key=lambda x: x[0].start()):
        if any(at <= i < match.start() for i in strange):
            break  # "이 중 반도체 부문 매출액은"부터는 회사 전체의 값이 아니다
        between = text[at : match.start()]
        said = [m for m in times if at <= m.start() < match.start()]
        if len(said) > 1:
            break
        if read is _year_ago:
            if said or not claims or _BROKEN.search(between):
                continue
            claims += _year_ago(match, claims)
            at = match.end()
            spans.append(match.span())
            continue
        if said:
            period = period_of(said[0], fiscal_month)
            if period is None:
                break
        if period and "누적" in between and not period.cumulative:
            period = replace(period, cumulative=True)
        if stated := re.search(r"연결|별도", between):
            basis = stated.group()
        claims += read(match, period, basis)
        at = match.end()
        spans.append(match.span())
    if not claims:
        return [], True

    def is_read(i: int) -> bool:
        return any(start <= i < end for start, end in spans)

    digits = [i for i, char in enumerate(text) if char.isdigit()]
    return claims, not all(map(is_read, [*strange, *digits]))


def _strange_places(text: str, names: tuple[str, ...], times: list[re.Match]) -> list[int]:
    """모르는 말이 적힌 자리."""
    known = [m.span() for m in times] + name_places(text, names)
    return [
        m.start for m in shared_kiwi().tokenize(text)
        if m.form not in _HEAD_WORDS and not m.tag.startswith(FREE_TAGS)
        and not any(start < m.start + m.len and m.start < end for start, end in known)
    ]


def _one(match: re.Match, period, basis) -> list[NumberClaim]:
    return _values(match.group("item"), match, match.group(), period, basis)


def _values(label: str, match: re.Match, quote: str, period, basis) -> list[NumberClaim]:
    """값 하나와 괄호 안의 증감률, 이익률."""
    item = item_name(label)
    value = match.group("value").strip()
    quantity = parse_quantity(value)
    if quantity is None or (quantity.unit == "%") != (item in RATIOS):
        return []
    common = {"quote": quote.strip(), "period": period, "basis": basis}
    loss = bool(LOSS.search(label))
    claims = [NumberClaim(
        item=item, kind="비율" if item in RATIOS else "금액", value=value, quantity=quantity, loss=loss, **common,
    )]
    inside = match.group("inside") or ""
    for change in _CHANGE.finditer(inside):
        rate = (change.group("rate") or change.group("rate2")).strip()
        year = change.group("yoy") or change.group("yoy2")
        if item in RATIOS or loss or not year and period and period.cumulative:
            continue
        claims.append(NumberClaim(
            item=item, kind="증가율", value=rate, quantity=parse_quantity(rate),
            against=YEAR_AGO if year else QUARTER_AGO,
            up=change.group("word") not in ("감소", "하락", "줄"), **common,
        ))
    if item == "영업이익" and (margin := _MARGIN.search(inside)):
        rate = margin.group("rate").strip()
        claims.append(NumberClaim(item="영업이익률", kind="비율", value=rate, quantity=parse_quantity(rate), **common))
    if item == "당기순이익" and (margin := _NPM.search(inside)):
        rate = margin.group("rate").strip()
        claims.append(NumberClaim(item="순이익률", kind="비율", value=rate, quantity=parse_quantity(rate), **common))
    return claims


def _series(match: re.Match, period, basis, fiscal_month: int, last: Period | None) -> list[NumberClaim]:
    """때마다 값을 늘어놓은 것."""
    claims, before = [], None
    for point in re.finditer(rf"(?P<time>{_TIME})\s*(?P<value>{_AMOUNT}){_INSIDE}", match.group("points")):
        stated = re.match(r"20", point.group("time"))
        when = period_of(re.match(PERIOD, point.group("time")), fiscal_month, main=before or last)
        if when is None:
            return []
        if before and not stated:  # 해는 처음에만 적고 차례로 늘어놓는다. "3분기, 4분기, 1분기"면 해가 바뀐다
            when = replace(when, year=before.year + (when.quarter <= before.quarter))
        if "누적" in point.group("time"):
            when = replace(when, cumulative=True)
        before = when
        claims += _values(match.group("item"), point, point.group(), when, basis)
    return claims


def _year_ago(match: re.Match, before: list[NumberClaim]) -> list[NumberClaim]:
    """바로 앞에 말한 항목의 한 해 전 값과 증감."""
    now = next((c for c in reversed(before) if c.kind == "금액"), None)
    if now is None or now.period is None:
        return []
    old = replace(now.period, year=now.period.year - 1)
    common = {"quote": match.group().strip(), "basis": now.basis}
    said, claims = match.groupdict(), []
    if value := (said.get("old") or "").strip():
        claims = [NumberClaim(item=now.item, kind="금액", value=value, quantity=parse_quantity(value), period=old, loss=now.loss, **common)]
        if claims[0].quantity is None or claims[0].quantity.unit == "%":
            return []
    rate_name = {"영업이익": "영업이익률", "당기순이익": "순이익률"}.get(now.item)
    if (margin := said.get("margin")) and rate_name:
        claims.append(NumberClaim(item=rate_name, kind="비율", value=margin.strip(), quantity=parse_quantity(margin), period=old, **common))
    word = said.get("word") or ""
    if (rate := said.get("rate")) and (moved := re.match(r"(?:급|폭|순)?(?P<up>증|늘|성장|상승|확대)|(?:급|폭)?(?:감|줄|하락|축소)", word)):
        claims.append(NumberClaim(
            item=now.item, kind="증가율", value=rate.strip(), quantity=parse_quantity(rate), period=now.period,
            against=YEAR_AGO, up=bool(moved["up"]), loss=now.loss, **common,
        ))
    if turn := said.get("turn"):
        claims.append(NumberClaim(
            item=now.item, kind="손익", value=re.sub(r"\s?전환", " 전환", turn), period=now.period, against=YEAR_AGO, **common,
        ))
    return claims


def _from_year_ago(match: re.Match, period, basis) -> list[NumberClaim]:
    """지난해 값을 먼저 적고 올해 값을 적은 것."""
    now = _values(match.group("item"), match, match.group(), period, basis)
    return now + _year_ago(match, now)


def _labels(text: str) -> list[str]:
    return re.findall(_ITEM, text)


def _each(match: re.Match, period, basis) -> list[NumberClaim]:
    labels, values = _labels(match.group("items")), list(_VALUE.finditer(match.group("values")))
    if len(labels) != len(values):
        return []
    return [c for label, value in zip(labels, values) for c in _values(label, value, match.group(), period, basis)]


def _against(match: re.Match, period, basis) -> list[NumberClaim]:
    labels = _labels(match.group("items"))
    olds = re.findall(_AMOUNT, match.group("olds"))
    rates = re.findall(_RATE, match.group("rates"))
    if period is None or not len(labels) == len(olds) == len(rates):
        return []
    down = re.match(r"\s*(?:감소|하락|줄)", match.string[match.end():])
    before = replace(period, year=period.year - 1)
    claims = []
    for label, old, rate in zip(labels, olds, rates):
        common = {"quote": match.group().strip(), "item": item_name(label), "basis": basis, "loss": bool(LOSS.search(label))}
        claims.append(NumberClaim(kind="금액", value=old.strip(), quantity=parse_quantity(old), period=before, **common))
        claims.append(NumberClaim(
            kind="증가율", value=rate.strip(), quantity=parse_quantity(rate), period=period, against=YEAR_AGO,
            up=not down, **common,
        ))
    return claims
