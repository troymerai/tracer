"""작성일 기준으로 수치를 찾고 비율을 계산한다.

금액은 정수, 비율은 Decimal로 다룬다. 기간이나 연결 기준이 다른 값끼리는
계산하지 않는다.
"""

import re
from calendar import monthrange
from dataclasses import dataclass, replace
from decimal import Decimal

from tracer.dart_core.versions import (
    Filing,
    fiscal_end,
    fiscal_quarter,
    period_group_id,
    select_filing,
)
from tracer.facts.accounts import ACCOUNTS
from tracer.facts.model import Fact
from tracer.store.repo import Repo


class BasisMismatch(ValueError):
    """기간이나 연결 기준이 다른 값을 함께 계산하려 했다."""


class NotFound(LookupError):
    pass


RATIOS = {
    "매출원가율": ("cost_of_sales", "revenue"),
    "매출총이익률": ("gross_profit", "revenue"),
    "영업이익률": ("operating_income", "revenue"),
    "순이익률": ("net_income", "revenue"),
    "부채비율": ("liabilities", "equity"),
}


@dataclass(frozen=True)
class Period:
    """사업연도의 분기. 달력의 날짜는 결산월을 아는 Calculator가 정한다."""

    year: int
    quarter: int
    cumulative: bool

    @property
    def period_type(self) -> str:
        return "누적" if self.cumulative else "3개월"

    def quarter_before(self) -> "Period":
        if self.quarter == 1:
            return Period(self.year - 1, 4, False)
        return Period(self.year, self.quarter - 1, False)

    def __str__(self) -> str:
        if self.quarter == 4 and self.cumulative:
            return f"{self.year}년"
        return f"{self.year}년 {self.quarter}분기{' 누적' if self.cumulative else ''}"


def parse_period(text: str) -> Period:
    """'2026Q3', '2026년 3분기 누적', '2026년 상반기', '2025년'을 읽는다."""
    compact = re.sub(r"\s", "", text).upper()
    match = re.match(r"^(20\d{2})(?:년도?|\.)?(.*)$", compact)
    if not match:
        raise ValueError(f"기간을 읽을 수 없습니다: {text}")
    year, rest = int(match.group(1)), match.group(2)
    cumulative = rest.endswith("누적")
    rest = rest.removesuffix("누적")
    if rest in ("", "연간"):
        return Period(year, 4, True)
    if rest in ("상반기", "반기"):
        return Period(year, 2, True)
    quarter = re.match(r"^(?:Q([1-4])|([1-4])Q|([1-4])분기)$", rest)
    if not quarter:
        raise ValueError(f"기간을 읽을 수 없습니다: {text}")
    return Period(year, int(next(g for g in quarter.groups() if g)), cumulative)


@dataclass(frozen=True)
class Answer:
    name: str
    period: Period
    fs_div: str
    value: int | Decimal | None  # 계산하지 않을 때 None
    unit: str  # 원, %
    formula: str
    facts: tuple[Fact, ...]
    status: str = ""  # 흑자 전환처럼 숫자 대신 쓰는 말
    notes: tuple[str, ...] = ()

    @property
    def display(self) -> str:
        parts = []
        if self.value is not None:
            parts.append(f"{self.value:,.2f}%" if self.unit == "%" else f"{self.value:,}원")
        if self.status:
            parts.append(self.status)
        return ", ".join(parts)

    @property
    def evidence(self) -> tuple[str, ...]:
        """이 값이 적힌 원문의 칸."""
        return tuple(f.span_id for f in self.facts if f.span_id)


def _unit(value: int) -> int:
    """백만 원이나 천 원으로 적은 값이면 그 단위. 원까지 적던 회사가 단위를 바꾼 것은 고쳐 실은 것이 아니다."""
    return next((unit for unit in (1_000_000, 1_000) if value and value % unit == 0), 1)


class Calculator:
    def __init__(self, repo: Repo, corp_code: str, as_of: str):
        self.repo = repo
        self.corp_code = corp_code
        self.as_of = as_of  # YYYYMMDD
        self.fiscal_month = repo.fiscal_month(corp_code) if repo else 12

    def end_date(self, period: Period) -> str:
        year, month = fiscal_end(period.year, period.quarter, self.fiscal_month)
        return f"{year}-{month:02d}-{monthrange(year, month)[1]}"

    def period_ending(self, text: str) -> Period:
        """보고서명에 적힌 달(2026.09)에 끝나는 기간. 사업보고서면 한 해 전체다."""
        year, quarter = fiscal_quarter(*map(int, text.split(".")), self.fiscal_month)
        return Period(year, quarter, quarter == 4)

    def last_period(self) -> Period | None:
        """작성일까지 나온 마지막 정기보고서의 기간. 이보다 뒤의 숫자는 전망이다."""
        repo = self.repo
        code = next((c for c in repo.stock_codes() if repo.corp_code(c) == self.corp_code), "") if repo else ""
        last = repo.latest_period(code, self.as_of) if code else None
        return self.period_ending(last) if last else None

    def basis(self, period: Period, stated: str | None = None) -> tuple[str, tuple[str, ...]]:
        """연결(CFS)로 볼지 별도(OFS)로 볼지와, 적혀 있지 않아 짐작했을 때의 안내."""
        if stated:
            return ("OFS" if stated == "별도" else "CFS"), ()
        try:
            filing, _ = self.filing(period)
        except NotFound:
            filing = None
        if filing and self._separate_only(filing):
            return "OFS", ("연결재무제표를 내지 않는 회사라 별도 기준으로 보았습니다",)
        return "CFS", ("연결 기준으로 보았습니다",)

    def _separate_only(self, filing: Filing) -> bool:
        number = filing.rcept_no
        return self.repo.has_statement(number, "OFS") and not self.repo.has_statement(number, "CFS")

    def _calendar_note(self, period: Period, at_end: bool) -> tuple[str, ...]:
        if self.fiscal_month == 12:
            return ()
        year, month = fiscal_end(period.year, period.quarter, self.fiscal_month)
        first = year * 12 + month - (3 * period.quarter if period.cumulative else 3)
        when = f"{year}년 {month}월"
        if at_end:
            return (f"{self.fiscal_month}월 결산 회사라 {when} 말의 값으로 보았습니다",)
        start = f"{first // 12}년 {first % 12 + 1}월"
        return (f"{self.fiscal_month}월 결산 회사라 {start}부터 {when}까지로 보았습니다",)

    def filing(self, period: Period) -> tuple[Filing, tuple[str, ...]]:
        """그 기간을 다룬 보고서 중 작성일 기준 최신본과, 이후 정정 안내."""
        end = fiscal_end(period.year, period.quarter, self.fiscal_month)
        group = period_group_id(self.corp_code, period.quarter, *end)
        selection = select_filing(self.repo.group_filings(group), self.as_of)
        if not selection.filing:
            until = "" if self.fiscal_month == 12 else f"({end[0]}년 {end[1]}월까지)"
            raise NotFound(f"{period}{until} 보고서가 작성일까지 없습니다.")
        notes = tuple(
            f"작성일 뒤 {f.rcept_date}에 정정본이 나왔습니다 ({f.rcept_no})"
            for f in selection.later
        )
        return selection.filing, notes

    def amount(self, code: str, period: Period, fs_div: str = "CFS") -> Answer:
        answer = self._amount(code, period, fs_div)
        calendar = self._calendar_note(period, ACCOUNTS[code].is_balance)
        return replace(answer, notes=calendar + answer.notes)

    def _amount(self, code: str, period: Period, fs_div: str) -> Answer:
        account = ACCOUNTS[code]
        if not account.is_balance and period.quarter == 4 and not period.cumulative:
            return self._fourth_quarter(code, period, fs_div)
        filing, notes = self.filing(period)
        period_type = "기준일" if account.is_balance else period.period_type
        fact = self.repo.fact(filing.rcept_no, code, fs_div, period_type, self.end_date(period))
        if not fact and fs_div == "CFS" and self._separate_only(filing):
            raise NotFound("이 보고서에는 연결재무제표가 없습니다.")
        if not fact:
            raise NotFound(f"{filing.rcept_no}에 {period} {account.name} 값이 없습니다.")
        if not fact.span_id:
            # 주석에 다른 뜻으로 달린 값이 섞일 수 있어 재무제표 표에서 확인된 값만 쓴다.
            raise NotFound(f"{period} {account.name} 값을 {filing.rcept_no}의 표에서 확인하지 못했습니다.")
        formula = f"{account.name} {fact.value:,}원"
        return Answer(account.name, period, fs_div, fact.value, "원", formula, (fact,), notes=notes)

    def _fourth_quarter(self, code: str, period: Period, fs_div: str) -> Answer:
        """4분기 보고서는 따로 없으므로 연간에서 3분기 누적을 뺀다."""
        year = self._amount(code, Period(period.year, 4, True), fs_div)
        nine = self._amount(code, Period(period.year, 3, True), fs_div)
        value = year.value - nine.value
        name = ACCOUNTS[code].name
        formula = f"연간 {year.value:,} - 3분기 누적 {nine.value:,} = {value:,}원"
        return Answer(
            name, period, fs_div, value, "원", formula,
            year.facts + nine.facts, notes=_merge(year.notes, nine.notes),
        )

    def ratio(self, name: str, period: Period, fs_div: str = "CFS") -> Answer:
        top_code, bottom_code = RATIOS[name]
        top = self.amount(top_code, period, fs_div)
        bottom = self.amount(bottom_code, period, fs_div)
        return divide(name, top, bottom)

    def year_before(self, code: str, period: Period, fs_div: str = "CFS") -> Answer:
        """이번 보고서에 비교용으로 실린 전년 값. 없으면 전년 보고서에서 찾는다."""
        before_period = Period(period.year - 1, period.quarter, period.cumulative)
        now = self.amount(code, period, fs_div)
        printed = self._printed_before(code, now, before_period)
        return printed or self.amount(code, before_period, fs_div)

    def ratio_year_before(self, name: str, period: Period, fs_div: str = "CFS") -> Answer:
        """작년 값을 고쳐 실었으면 두 값 모두 고친 것으로 나눈다."""
        top_code, bottom_code = RATIOS[name]
        return divide(
            name, self.year_before(top_code, period, fs_div), self.year_before(bottom_code, period, fs_div)
        )

    def _printed_before(self, code: str, now: Answer, before_period: Period) -> Answer | None:
        if len(now.facts) != 1:
            return None
        fact = now.facts[0]
        printed = self.repo.fact(
            fact.rcept_no, code, now.fs_div, fact.period_type, self.end_date(before_period)
        )
        if not printed or not printed.span_id:
            return None
        formula = f"{now.name} {printed.value:,}원"
        return Answer(
            now.name, before_period, now.fs_div, printed.value, "원", formula, (printed,)
        )

    def growth(self, code: str, period: Period, fs_div: str = "CFS") -> Answer:
        """전년 같은 기간과 비교한다. 전년 값은 이번 보고서에 실린 비교 수치를 먼저 쓴다."""
        now = self.amount(code, period, fs_div)
        before_period = Period(period.year - 1, period.quarter, period.cumulative)
        notes = now.notes
        before = self._printed_before(code, now, before_period)
        try:
            original = self.amount(code, before_period, fs_div)
        except NotFound:
            original = None
        if before is None:
            if original is None:
                raise NotFound(f"{before_period} {now.name} 값이 없습니다.")
            before = original
        elif original and abs(original.value - before.value) >= _unit(before.value):
            notes += (
                f"전년 값이 이번 보고서에는 {before.value:,}원, "
                f"전년 보고서에는 {original.value:,}원으로 다릅니다",
            )
        return growth(now, before, notes)

    def quarter_growth(self, code: str, period: Period, fs_div: str = "CFS") -> Answer:
        """직전 분기와 비교한다. 손익은 3개월 값끼리만 견준다."""
        # 1분기 누적은 1분기 3개월과 같은 값이다.
        if period.cumulative and period.quarter != 1 and not ACCOUNTS[code].is_balance:
            raise NotFound("누적 값은 직전 분기와 비교하지 않습니다")
        period = Period(period.year, period.quarter, False)
        now = self.amount(code, period, fs_div)
        before = self._amount(code, period.quarter_before(), fs_div)
        return change(now, before, _merge(now.notes, before.notes))


def divide(name: str, top: Answer, bottom: Answer) -> Answer:
    if (top.period, top.fs_div) != (bottom.period, bottom.fs_div):
        raise BasisMismatch(f"{name}: 기간이나 연결 기준이 다릅니다.")
    facts = top.facts + bottom.facts
    notes = _merge(top.notes, bottom.notes)
    formula = f"{top.name} {top.value:,} / {bottom.name} {bottom.value:,}"
    if bottom.value <= 0:
        status = f"{bottom.name}이 0 이하라 계산하지 않음"
        return Answer(name, top.period, top.fs_div, None, "%", formula, facts, status, notes)
    value = Decimal(top.value) * 100 / Decimal(bottom.value)
    return Answer(name, top.period, top.fs_div, value, "%", formula, facts, notes=notes)


def growth(now: Answer, before: Answer, notes: tuple[str, ...] = ()) -> Answer:
    same_length = (now.period.quarter, now.period.cumulative) == (
        before.period.quarter,
        before.period.cumulative,
    )
    if not same_length or now.fs_div != before.fs_div:
        raise BasisMismatch("증가율: 기간 길이나 연결 기준이 다릅니다.")
    return change(now, before, notes)


def change(now: Answer, before: Answer, notes: tuple[str, ...]) -> Answer:
    name = f"{now.name} 증가율"
    facts = now.facts + before.facts
    formula = f"({now.value:,} - {before.value:,}) / {before.value:,}"
    status, value = "", None
    if before.value == 0:
        status = "비교할 값이 0이라 계산하지 않음"
    elif before.value < 0:
        status = "흑자 전환" if now.value > 0 else "적자 지속"
    else:
        value = Decimal(now.value - before.value) * 100 / Decimal(before.value)
        status = "적자 전환" if now.value < 0 else ""
    return Answer(name, now.period, now.fs_div, value, "%", formula, facts, status, notes)


def _merge(*groups: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(note for group in groups for note in group))
