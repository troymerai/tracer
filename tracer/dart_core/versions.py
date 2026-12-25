"""보고서명 해석, 정정본 묶기, 작성일 기준 보고서 고르기."""

import re
from dataclasses import dataclass

REPORT_KINDS = ("사업보고서", "반기보고서", "분기보고서")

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

    @property
    def report_code(self) -> str | None:
        """재무제표 API의 보고서 코드. 12월 결산 회사만 다룬다."""
        return {
            ("사업보고서", 12): "11011",
            ("반기보고서", 6): "11012",
            ("분기보고서", 3): "11013",
            ("분기보고서", 9): "11014",
        }.get((self.kind, self.month))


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


def group_id(corp_code: str, name: ReportName) -> str | None:
    """회사, 종류, 대상 기간이 같으면 같은 묶음이다.

    주요사항보고서는 이름만으로 어느 보고서를 정정했는지 알 수 없어 비워 둔다.
    """
    if not (name.kind and name.period):
        return None
    return f"{corp_code}|{name.kind}|{name.period}"


def period_group_id(corp_code: str, year: int, month: int) -> str:
    """12월 결산 회사에서 그 달에 끝나는 기간의 정기보고서 묶음."""
    kind = {3: "분기보고서", 6: "반기보고서", 9: "분기보고서", 12: "사업보고서"}[month]
    return f"{corp_code}|{kind}|{year}.{month:02d}"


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
