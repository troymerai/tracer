"""보고서명 해석, 정정본 묶기, 작성일 기준 보고서 고르기."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

REPORT_KINDS = ("사업보고서", "반기보고서", "분기보고서")
QUARTER_KINDS = {1: "분기보고서", 2: "반기보고서", 3: "분기보고서", 4: "사업보고서"}
# 재무제표 API의 보고서 코드
REPORT_CODES = {1: "11013", 2: "11012", 3: "11014", 4: "11011"}

_PREFIX = re.compile(r"^\s*\[([^\]]+)\]\s*")
_PERIOD = re.compile(r"\((\d{4})\.(\d{2})\)")
_FIRST_DATE = re.compile(r"최초\s*제출일\D*(\d{4})\D+(\d{1,2})\D+(\d{1,2})")


@dataclass(frozen=True)
class ReportName:
    base: str  # 머리말을 뗀 이름
    prefixes: tuple[str, ...]  # 기재정정, 첨부정정 등
    kind: str | None  # 정기보고서일 때만
    year: int | None
    month: int | None

    @property
    def is_correction(self) -> bool:
        return any("정정" in p for p in self.prefixes)

    @property
    def period(self) -> str | None:
        return f"{self.year}.{self.month:02d}" if self.year else None

    def quarter(self, fiscal_month: int) -> int | None:
        """사업연도의 몇 분기에 끝나는 보고서인지. 결산월과 어긋나면 None."""
        if not self.month:
            return None
        quarter = {3: 1, 6: 2, 9: 3, 0: 4}.get((self.month - fiscal_month) % 12)
        return quarter if QUARTER_KINDS.get(quarter) == self.kind else None


def parse_report_name(name: str) -> ReportName:
    prefixes = []
    rest = name.strip()
    while match := _PREFIX.match(rest):
        prefixes.append(match.group(1).strip())
        rest = rest[match.end() :]
    kind = next((k for k in REPORT_KINDS if rest.startswith(k)), None)
    period = _PERIOD.search(rest) if kind else None
    return ReportName(
        base=rest.strip(),
        prefixes=tuple(prefixes),
        kind=kind,
        year=int(period.group(1)) if period else None,
        month=int(period.group(2)) if period else None,
    )


def fiscal_month_of(names: Iterable[ReportName], registered: int) -> int | None:
    """정기보고서가 모두 들어맞는 결산월. 그런 달이 없으면 None.

    회사 정보에 등록된 결산월은 실제 보고서와 다를 때가 있어, 사업보고서가 없을 때만 쓴다.
    """
    periodic = [n for n in names if n.kind and n.year]
    newest = max((n.year for n in periodic), default=0)
    # 몇 해 전 보고서를 정정한 것은 지금 결산월과 상관없다.
    periodic = [n for n in periodic if n.year >= newest - 3]
    months = {n.month for n in periodic if n.kind == "사업보고서"} or {registered}
    month = months.pop()
    if months or any(n.quarter(month) is None for n in periodic):
        return None
    return month


def group_id(corp_code: str, name: ReportName) -> str | None:
    """회사, 종류, 대상 기간이 같으면 같은 묶음이다.

    주요사항보고서는 이름만으로 어느 보고서를 정정했는지 알 수 없어 비워 둔다.
    """
    if not (name.kind and name.period):
        return None
    return f"{corp_code}|{name.kind}|{name.period}"


def period_group_id(corp_code: str, quarter: int, year: int, month: int) -> str:
    """사업연도의 그 분기에 끝나는 정기보고서 묶음. year와 month는 달력의 끝나는 달이다."""
    return f"{corp_code}|{QUARTER_KINDS[quarter]}|{year}.{month:02d}"


def fiscal_end(fiscal_year: int, quarter: int, fiscal_month: int) -> tuple[int, int]:
    """사업연도의 분기가 끝나는 달력의 해와 달.

    사업연도 이름은 더 많은 달이 든 해를 따른다. 11월 결산이면 2026년은 2026년 11월에,
    3월 결산이면 2027년 3월에 끝난다. 6월 결산은 시작한 해를 쓴다.
    """
    year = fiscal_year if fiscal_month > 6 else fiscal_year + 1
    months = year * 12 + fiscal_month - 1 - 3 * (4 - quarter)
    return months // 12, months % 12 + 1


def fiscal_quarter(year: int, month: int, fiscal_month: int) -> tuple[int, int]:
    """fiscal_end의 반대. 달력의 끝나는 달에서 (사업연도, 분기)를 구한다."""
    for fiscal_year in (year - 1, year, year + 1):
        for quarter in QUARTER_KINDS:
            if fiscal_end(fiscal_year, quarter, fiscal_month) == (year, month):
                return fiscal_year, quarter
    raise ValueError(f"{fiscal_month}월 결산 회사의 분기가 끝나는 달이 아닙니다: {year}.{month:02d}")


def material_group_id(
    corp_code: str, report_name: str, rcept_date: str, correction_text: str
) -> str | None:
    """주요사항보고서는 정정신고에 적힌 최초제출일로 묶는다."""
    name = parse_report_name(report_name)
    first = rcept_date
    if name.is_correction:
        match = _FIRST_DATE.search(correction_text)
        if not match:
            return None
        first = "{}{:0>2}{:0>2}".format(*match.groups())
    return f"{corp_code}|{name.base}|{first}"


@dataclass(frozen=True)
class Filing:
    rcept_no: str
    report_name: str
    rcept_date: str  # YYYYMMDD
    withdrawn: bool = False
    has_body: bool = True  # 첨부만 바꾼 정정에는 본문이 없을 수 있다


@dataclass(frozen=True)
class Selection:
    filing: Filing | None
    later: tuple[Filing, ...]  # 작성일 뒤에 나온 정정본. 판정은 바꾸지 않고 안내만 한다


def select_filing(filings: list[Filing], as_of: str) -> Selection:
    """한 묶음에서 작성일(YYYYMMDD)까지 접수된 마지막 보고서를 고른다."""
    usable = sorted(
        (f for f in filings if f.has_body and not f.withdrawn), key=lambda f: f.rcept_no
    )
    known = [f for f in usable if f.rcept_date <= as_of]
    later = tuple(f for f in usable if f.rcept_date > as_of)
    return Selection(known[-1] if known else None, later if known else ())
