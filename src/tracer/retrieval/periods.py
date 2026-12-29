"""표 머리글의 "당기", "제56기"가 언제인지 보고서 기간으로 풀어 준다."""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from tracer.dart_core.versions import fiscal_end, fiscal_quarter

_TERM = re.compile(r"제?(\d{1,3})(?:\((?:당|전|전전)\))?기(?!간|준|타|계)")
_WORD = re.compile(r"(?<![가-힣])(전전|전|당)([분반])?기([말초])?(?:\(말\))?(?![가-힣])")
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_MONTH = re.compile(r"(?:년|\.|-|/)0?(1[0-2]|[1-9])(?:월|\.|-|/|\)|$)")
_QUARTER = re.compile(r"([1-4])(?:분기|/4)|Q([1-4])")
_KEEP = re.compile(r"주주에 관한|주식의 총수|회사의 개요|계열회사")


@dataclass(frozen=True)
class When:
    label: str  # 2026년 1~9월. 머리글에 이미 적혀 있으면 빈 글
    order: int  # 앞뒤를 가릴 때 쓴다 (해 * 12 + 끝나는 달)
    length: int  # 몇 달 동안인지. 어느 날의 값이면 0


@dataclass(frozen=True)
class ReportPeriod:
    """보고서 하나의 기간과, 그 보고서에서 당기를 가리키는 기수."""

    year: int  # 사업연도
    quarter: int
    fiscal_month: int
    term: int | None

    @classmethod
    def of(cls, period: str | None, fiscal_month: int, headers: Iterable[str]):
        if not period:
            return None
        year, quarter = fiscal_quarter(*map(int, period.split(".")), fiscal_month)
        seen = Counter(int(n) for h in headers for n in _TERM.findall(_squeeze(h)))
        often = max(seen.values(), default=0)
        term = max((n for n, count in seen.items() if count * 5 >= often), default=None)
        return cls(year, quarter, fiscal_month, term)

    def when(self, header: str, toc: str = "", whole: bool = False) -> When | None:
        """머리글 한 칸이 말하는 때. 연도가 적혀 있으면 그것을 읽는다.

        whole이면 표에 분기별 열이 따로 없다. "2025년"과 나란한 "2026년 3분기"는 아홉 달 값이다.
        """
        text = _squeeze(header)
        if years := _YEAR.findall(text):
            found = _written(text, int(years[-1]))
            if whole and "사업의 내용" in toc and self.fiscal_month == 12:
                if found.length in (6, 9) and _QUARTER.search(text) and len(years) == 1:
                    return When(f"{years[-1]}년 1~{found.length}월", found.order, found.length)
            return found
        if match := _TERM.search(text):
            if self.term is None or not 0 <= self.term - int(match.group(1)) <= 5:
                return None
            back = self.term - int(match.group(1))
            rest = text[match.end() :]
            quarter = _QUARTER.search(rest)
            part = int(quarter.group(1) or quarter.group(2)) if quarter else 0
            part = part or (2 if "반기" in rest else self.quarter if "분기" in rest else 0)
            return self._make(back, part, "말" in rest)
        if match := _WORD.search(text):
            back = {"당": 0, "전": 1, "전전": 2}[match.group(1)]
            if match.group(3) == "초":
                return self._make(back + 1, 4, True)
            return self._make(back, self.quarter if match.group(2) else 0, match.group(3) == "말")
        if text in ("기초", "기말") and _KEEP.search(toc):
            return self._make(1, 4, True) if text == "기초" else self._make(0, self.quarter, True)
        return None

    def _make(self, back: int, quarter: int, at_end: bool) -> When:
        quarter = quarter or (4 if back else self.quarter)
        year, month = fiscal_end(self.year - back, quarter, self.fiscal_month)
        order = year * 12 + month
        if at_end:
            return When(f"{year}년 {month}월 말", order, 0)
        # 분기보고서의 "제56기 3분기"는 대개 석 달이 아니라 아홉 달이다.
        label = f"{self.year - back}년"
        if self.fiscal_month != 12:
            label += f" 사업연도 {quarter * 3}개월({year}년 {month}월까지)"
        elif quarter < 4:
            label += f" 1~{month}월"
        return When(label, order, quarter * 3)


def last_quarter(when: When) -> When:
    """"제56기 3분기 | 3개월"처럼 석 달만 말하는 열. 아홉 달 값과 섞이면 안 된다."""
    year, month = (when.order - 1) // 12, (when.order - 1) % 12 + 1
    if when.length <= 3 or month < 3:
        return when
    return When(f"{year}년 {month - 2}~{month}월", when.order, 3)


def no_quarters(headers: Iterable[str]) -> bool:
    """같은 해의 분기를 나란히 놓은 표가 아닌지."""
    seen: dict[str, set[str]] = {}
    for text in map(_squeeze, headers):
        if (year := _YEAR.search(text)) and (quarter := _QUARTER.search(text)):
            seen.setdefault(year.group(1), set()).add(quarter.group())
        elif _QUARTER.search(text) and not _TERM.search(text):
            return False
    return all(len(quarters) == 1 for quarters in seen.values())


def _written(text: str, year: int) -> When:
    if quarter := _QUARTER.search(text):
        month = int(quarter.group(1) or quarter.group(2)) * 3
    elif "반기" in text:
        month = 6
    elif months := _MONTH.findall(text):
        month = int(months[-1])
    else:
        month = 12
    at_end = bool(re.search(r"말|일|현재|\d[.\-/]\d+[.\-/]\d", text))
    return When("", year * 12 + month, 0 if at_end else month)


def _squeeze(text: str) -> str:
    return re.sub(r"\s", "", text)
