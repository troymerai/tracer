"""표를 대조할 때만 쓰는 계정. 재무제표에는 있지만 문장 대조에는 쓰지 않는 항목들이다.

문장에서 "순이익"을 읽는 방식이 달라지지 않도록 1차 계정 9개와 따로 둔다. 값은 받아 둔 XBRL에서
그때 읽고, 원문 표에서 같은 숫자를 찾았을 때만 쓴다.
"""

import re
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

from lxml import etree

from tracer.dart_core.parser import parse_amount
from tracer.facts.accounts import ACCOUNTS, Account, find_account, normalize_label
from tracer.facts.calc import Answer, Calculator, NotFound, Period
from tracer.facts.loader import _contexts, _instance
from tracer.facts.model import Fact

MORE = {
    a.code: a
    for a in (
        Account(
            "owner_income", "지배주주순이익", False, ("ifrs-full_ProfitLossAttributableToOwnersOfParent",),
            ("지배주주순이익", "지배순이익", "지배주주귀속순이익", "지배주주지분순이익", "지배기업순이익", "지배주주당기순이익",
             "지배기업소유주지분순이익", "지배주주지분당기순이익", "순이익지배", "지배지분순이익", "지배기업주주지분순이익",
             "당기순이익지배주주지분", "지배주주순익", "지배순익"),
        ),
        Account(
            "minority_income", "비지배주주순이익", False,
            ("ifrs-full_ProfitLossAttributableToNoncontrollingInterests",),
            ("비지배주주순이익", "비지배순이익", "비지배주주지분순이익", "비지배지분순이익", "비지배주주귀속순이익"),
        ),
        Account(
            "pretax_income", "세전이익", False, ("ifrs-full_ProfitLossBeforeTax",),
            ("세전이익", "세전계속사업이익", "법인세비용차감전순이익", "법인세차감전순이익", "세전순이익", "법인세차감전계속사업이익",
             "법인세비용차감전순손익", "세전계속사업손익", "세전손익"),
        ),
        Account(
            "tax", "법인세비용", False, ("ifrs-full_IncomeTaxExpenseContinuingOperations",),
            ("법인세비용", "법인세", "계속사업법인세비용"),
        ),
        Account(
            "other_income", "기타포괄이익", False, ("ifrs-full_OtherComprehensiveIncome",),
            ("기타포괄이익", "기타포괄손익"),
        ),
        Account(
            "total_income", "총포괄이익", False, ("ifrs-full_ComprehensiveIncome",), ("총포괄이익", "총포괄손익", "포괄손익")
        ),
        Account("current_assets", "유동자산", True, ("ifrs-full_CurrentAssets",), ("유동자산",)),
        Account(
            "noncurrent_assets", "비유동자산", True, ("ifrs-full_NoncurrentAssets",), ("비유동자산", "고정자산")
        ),
        Account(
            "cash", "현금및현금성자산", True, ("ifrs-full_CashAndCashEquivalents",),
            ("현금및현금성자산", "현금성자산", "현금및현금등가물"),
        ),
        Account("inventories", "재고자산", True, ("ifrs-full_Inventories",), ("재고자산",)),
        Account(
            "property", "유형자산", True, ("ifrs-full_PropertyPlantAndEquipment",), ("유형자산",)
        ),
        Account(
            "intangibles", "무형자산", True,
            ("ifrs-full_IntangibleAssetsAndGoodwill", "ifrs-full_IntangibleAssetsOtherThanGoodwill"), ("무형자산",),
        ),
        Account("goodwill", "영업권", True, ("ifrs-full_Goodwill", "dart_GoodwillGross"), ("영업권",)),
        Account("current_liabilities", "유동부채", True, ("ifrs-full_CurrentLiabilities",), ("유동부채",)),
        Account(
            "noncurrent_liabilities", "비유동부채", True, ("ifrs-full_NoncurrentLiabilities",),
            ("비유동부채", "고정부채"),
        ),
        Account("capital", "자본금", True, ("ifrs-full_IssuedCapital",), ("자본금",)),
        Account(
            "retained", "이익잉여금", True, ("ifrs-full_RetainedEarnings",), ("이익잉여금", "이익잉여금결손금")
        ),
        Account(
            "owner_equity", "지배주주지분", True, ("ifrs-full_EquityAttributableToOwnersOfParent",),
            ("지배주주지분", "지배기업소유주지분", "지배지분", "지배기업소유지분", "자본총계지배", "지배기업의소유주에게귀속되는자본"),
        ),
        Account(
            "minority_equity", "비지배주주지분", True, ("ifrs-full_NoncontrollingInterests",),
            ("비지배주주지분", "비지배지분"),
        ),
        Account(
            "operating_cash", "영업활동현금흐름", False, ("ifrs-full_CashFlowsFromUsedInOperatingActivities",),
            ("영업활동현금흐름", "영업활동으로인한현금흐름", "영업현금흐름", "영업활동으로인한순현금흐름"),
        ),
        Account(
            "investing_cash", "투자활동현금흐름", False, ("ifrs-full_CashFlowsFromUsedInInvestingActivities",),
            ("투자활동현금흐름", "투자활동으로인한현금흐름", "투자현금흐름", "투자활동으로인한순현금흐름"),
        ),
        Account(
            "financing_cash", "재무활동현금흐름", False, ("ifrs-full_CashFlowsFromUsedInFinancingActivities",),
            ("재무활동현금흐름", "재무활동으로인한현금흐름", "재무현금흐름", "재무활동으로인한순현금흐름"),
        ),
    )
}
# 비지배주주가 없는 회사는 지배주주 몫을 따로 적지 않는다. (전체, 비지배주주 몫)
_WHOLE = {"owner_income": ("net_income", "minority_income"), "owner_equity": ("equity", "minority_equity")}
_BY_ID = {xbrl_id: a for a in MORE.values() for xbrl_id in a.xbrl_ids}
_BY_LABEL = {normalize_label(label): a for a in MORE.values() for label in a.labels}
# 표에서만 1차 계정으로 읽는 이름
_ALSO = {"매출총익": "gross_profit", "총매출": "revenue", "당기순익": "net_income", "순익": "net_income"}


def find_table_account(label: str) -> Account | None:
    name = re.sub(r"[^가-힣A-Za-z]", "", normalize_label(label))
    code = _ALSO.get(name)
    return ACCOUNTS[code] if code else find_account(label) or _BY_LABEL.get(name)


class TableCalculator:
    """1차 계정은 계산기에서, 나머지는 XBRL에서 찾는다."""

    def __init__(self, calc: Calculator):
        self.calc = calc
        self.data_dir = Path(calc.repo.path).parent

    def amount(self, account: Account, period: Period, fs_div: str) -> Answer:
        if account.code in ACCOUNTS:
            return self.calc.amount(account.code, period, fs_div)
        if not account.is_balance and period.quarter == 4 and not period.cumulative:
            year = self.amount(account, Period(period.year, 4, True), fs_div)
            nine = self.amount(account, Period(period.year, 3, True), fs_div)
            value = year.value - nine.value
            formula = f"연간 {year.value:,} - 3분기 누적 {nine.value:,} = {value:,}원"
            return Answer(account.name, period, fs_div, value, "원", formula, year.facts + nine.facts)
        filing, notes = self.calc.filing(period)
        try:
            return self._read(account, filing.rcept_no, period, period, fs_div, notes)
        except NotFound:
            if account.code not in _WHOLE:
                raise
            whole, minority = _WHOLE[account.code]
            if self._is_filed(MORE[minority], filing.rcept_no, period, fs_div):
                raise
            found = self.calc.amount(whole, period, fs_div)
            note = f"비지배주주 몫이 따로 없어 {found.name}과 같은 값으로 보았습니다"
            return replace(found, notes=(*found.notes, note))

    def with_goodwill(self, period: Period, fs_div: str) -> Answer:
        """영업권을 더한 무형자산. 공시는 둘을 나누어 적고 증권사는 합쳐 적는 일이 있다."""
        other, goodwill = (self.amount(MORE[code], period, fs_div) for code in ("intangibles", "goodwill"))
        value = other.value + goodwill.value
        formula = f"무형자산 {other.value:,} + 영업권 {goodwill.value:,} = {value:,}원"
        return Answer(
            other.name, period, fs_div, value, "원", formula, other.facts + goodwill.facts, notes=("영업권을 더한 값입니다",)
        )

    def restated(self, account: Account, period: Period, fs_div: str) -> Answer:
        """이듬해 보고서에 비교용으로 실린 값. 회사가 지난 값을 고쳐 실었을 때 쓴다."""
        after = Period(period.year + 1, period.quarter, period.cumulative)
        if account.code in ACCOUNTS:
            return self.calc.year_before(account.code, after, fs_div)
        filing, notes = self.calc.filing(after)
        return self._read(account, filing.rcept_no, period, after, fs_div, notes)

    def _read(self, account, rcept_no: str, period: Period, printed: Period, fs_div: str, notes) -> Answer:
        end = self.calc.end_date(period)
        kind = "기준일" if account.is_balance else period.period_type
        path = next(self.data_dir.glob(f"raw/*/{rcept_no}/xbrl.zip"), None)
        values = _values(str(path), self.calc.fiscal_month) if path else {}
        value = values.get((account.code, fs_div, kind, end))
        if value is None:
            raise NotFound(f"{period} {account.name} 값을 보고서에서 찾지 못했습니다")
        span = self._span(rcept_no, account, value, fs_div)
        if not span:
            raise NotFound(f"{period} {account.name} 값을 원문 표에서 확인하지 못했습니다")
        fact = Fact(account.code, account.name, value, None, end, kind, fs_div, rcept_no, span, "xbrl")
        return Answer(account.name, period, fs_div, value, "원", f"{account.name} {value:,}원", (fact,), notes=notes)

    def _is_filed(self, account: Account, rcept_no: str, period: Period, fs_div: str) -> bool:
        try:
            return bool(self._read(account, rcept_no, period, period, fs_div, ()).value)
        except NotFound:
            return False

    def _span(self, rcept_no: str, account: Account, value: int, fs_div: str) -> str | None:
        """재무제표에서 그 숫자가 적힌 칸."""
        for span_id, text, unit, toc in _statement_cells(self.calc.repo, rcept_no):
            if ("연결" in toc) == (fs_div == "CFS") and abs(value) == _amount(text, unit):
                return span_id
        return None


def _amount(text: str, unit: str) -> int | None:
    amount = parse_amount(text, unit)
    return None if amount is None else abs(amount)


@lru_cache(maxsize=64)
def _statement_cells(repo, rcept_no: str) -> tuple:
    return tuple(
        repo.db.execute(
            "SELECT span_id, text, unit, toc_path FROM span WHERE span_id > ? AND span_id < ?"
            " AND kind = '셀' AND toc_path LIKE '%재무제표%' AND toc_path NOT LIKE '%주석%' ORDER BY rowid",
            (f"{rcept_no}#", f"{rcept_no}$"),
        )
    )


@lru_cache(maxsize=64)
def _values(path: str, fiscal_month: int) -> dict[tuple[str, str, str, str], int]:
    root = _instance(Path(path).read_bytes())
    contexts = _contexts(root)
    found: dict[tuple[str, str, str, str], int] = {}
    for node in root:
        if not isinstance(node.tag, str) or not (node.text or "").strip():
            continue
        account = _BY_ID.get(f"{node.prefix}_{etree.QName(node).localname}")
        context = contexts.get(node.get("contextRef"))
        if not account or not context:
            continue
        try:
            value = int(Decimal(node.text.strip()))
        except InvalidOperation:
            continue
        for kind in context.period_types(fiscal_month):
            found.setdefault((account.code, context.fs_div, kind, context.end), value)
    return found
