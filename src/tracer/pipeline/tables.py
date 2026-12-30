"""표에 적힌 지난 실적을 공시와 견준다.

칸마다 왼쪽 이름에서 항목을, 위의 머리글에서 기간을 읽는다. 전망치, 사업 부문 숫자, 주가처럼
재무제표에 없는 것은 틀렸다고 하지 않고 대조하지 않은 까닭을 적는다. 모델은 쓰지 않는다.
"""

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from decimal import Decimal

from tracer.drafts.grid import Grid, Row
from tracer.facts.accounts import ACCOUNTS, Account
from tracer.facts.calc import Answer, Calculator, NotFound, Period, change, divide
from tracer.facts.more import MORE, TableCalculator, find_table_account

SAME, DIFFERENT, UNSURE = "같음", "다름", "확실하지 않음"
FORECAST, NOT_FILED, NOT_TARGET = "전망", "공시 없음", "대상 아님"
CHECKED = (SAME, DIFFERENT, UNSURE)

_UNITS = (("천억원", 11), ("십억원", 9), ("백만원", 6), ("천만원", 7), ("조원", 12), ("억원", 8), ("만원", 4), ("천원", 3), ("원", 0))
_GROWTH = re.compile(
    r"(?:YoY|QoQ|증[가감]율|증감률|증가률|성장[률율]|성장세|전년\s?(?:동기|비|대비)|전분기\s?(?:비|대비)|y-y|q-q|yoy|qoq)", re.I
)
_QOQ = re.compile(r"QoQ|q-q|전분기|직전\s?분기", re.I)
_RATIOS = {
    "영업이익률": ("operating_income", "revenue"), "opm": ("operating_income", "revenue"),
    "매출총이익률": ("gross_profit", "revenue"), "gpm": ("gross_profit", "revenue"),
    "판관비율": ("sga", "revenue"), "판관비중": ("sga", "revenue"), "매출원가율": ("cost_of_sales", "revenue"),
    "세전이익률": ("pretax_income", "revenue"), "세전계속이익률": ("pretax_income", "revenue"),
    "순이익률": ("net_income", "revenue"), "당기순이익률": ("net_income", "revenue"), "npm": ("net_income", "revenue"),
    "지배주주순이익률": ("owner_income", "revenue"), "지배주주당기순이익률": ("owner_income", "revenue"),
    "부채비율": ("liabilities", "equity"), "유동비율": ("current_assets", "current_liabilities"),
}
_TOTAL = re.compile(r"합계|총계|전체|계|소계|전사|연결|total", re.I)
_OPINION = re.compile(r"추정|전망|예상|컨센|가이던스|목표|신규|기존|이전|변경|변동|변화|차이|괴리|수정|consensus|guidance", re.I)
_PRICE = re.compile(r"주가|시가총액|PER|PBR|PSR|PCR|EV|EPS|BPS|DPS|SPS|CPS|CFPS|ROE|ROA|ROIC|배당|수익률|주당|베타|목표|주식|외국인", re.I)
_PARENT = {"net_income": "owner_income"}


@dataclass(frozen=True)
class Cell:
    row: int
    column: int
    status: str
    text: str
    item: str = ""
    period: str = ""
    note: str = ""
    answer: Answer | None = None
    power: int | None = None  # 금액이면 단위. 십억원은 9


@dataclass
class TableResult:
    grid: Grid
    cells: list[Cell] = field(default_factory=list)
    unit: str = ""
    notes: list[str] = field(default_factory=list)
    skipped: str = ""  # 표 전체를 대조하지 않은 까닭

    def count(self, *statuses: str) -> int:
        return sum(c.status in statuses for c in self.cells)


@dataclass(frozen=True)
class _Column:
    periods: tuple[Period, ...] = ()
    forecast: bool = False
    growth: str = ""  # 전년 동기, 직전 분기
    reason: str = ""  # 대조하지 않는 까닭


@dataclass(frozen=True)
class _Line:
    """줄 하나가 뜻하는 것."""

    kind: str = ""  # 금액, 비율, 증가율
    accounts: tuple[Account, ...] = ()  # 비율이면 나누는 순서
    against: str = ""
    name: str = ""


class TableChecker:
    def __init__(self, calc: Calculator):
        self.calc = calc
        self.values = TableCalculator(calc)
        self._known: dict[tuple, Answer | str] = {}
        self._parts: dict[int, tuple[int, int]] = {}  # 비율과 증감률을 계산한 두 금액
        self._half = Decimal(0)  # 이 표의 금액이 반올림으로 달라질 수 있는 크기

    def check(self, grid: Grid) -> TableResult:
        result = TableResult(grid)
        columns = read_columns(grid.head)
        if not any(c.periods and not c.reason for c in columns):
            result.skipped = "기간별 실적 표가 아니라 대조하지 않았습니다"
            return result
        lines = read_lines(grid.rows)
        if not any(lines):
            result.skipped = "재무제표에 나오는 항목이 없어 대조하지 않았습니다"
        separate = bool(re.search(r"별도|개별", f"{grid.title} {grid.corner}"))
        scale = unit_power(grid.unit)
        if scale is None:
            scale = self._guess_scale(grid, columns, lines, separate)
            if scale is not None:
                result.notes.append(f"단위가 적혀 있지 않아 {_unit_name(scale)}으로 보았습니다")
        elif wrong := self._wrong_scale(grid, columns, lines, separate, scale):
            result.notes.append(
                f"단위가 {_unit_name(scale)}이라고 적혀 있지만 {_unit_name(wrong)}으로 읽어야 공시와 맞습니다"
            )
            scale = wrong
        result.unit = _unit_name(scale) if scale is not None else ""
        self._half = _half_unit(grid, lines, scale)
        for r, (row, line) in enumerate(zip(grid.rows, lines)):
            for c, (text, column) in enumerate(zip(row.cells, columns)):
                if text:
                    result.cells.append(self._cell(r, c, text, row, line, column, scale, separate))
        self._growth_columns(result, columns, lines, separate)
        _doubt(result)
        return result

    # ---------- 칸 하나 ----------

    def _cell(self, r, c, text, row, line, column, scale, separate) -> Cell:
        def left(status: str, note: str) -> Cell:
            return Cell(r, c, status, text, line.name if line else row.label, _period_name(column), note)

        if column.reason or column.growth:
            return left(NOT_TARGET, column.reason or "어느 기간의 증감률인지 알 수 없습니다")
        if not line:
            return left(FORECAST if column.forecast else NOT_TARGET, _why_not(row))
        if column.forecast:
            return left(FORECAST, "증권사의 전망치입니다")
        if not column.periods:
            return left(NOT_TARGET, "머리글에서 기간을 읽지 못했습니다")
        own = unit_power(row.label) if line.kind == "금액" else None
        own = own if own is not None else unit_power(row.group) if line.kind == "금액" else None
        scale = own if own is not None else scale
        if line.kind == "금액" and scale is None and "%" not in text:
            return left(UNSURE, "단위를 알 수 없어 대조하지 못했습니다")
        value = read_value(text)
        if value is None and not _TURNS.get(text.replace(" ", "")):
            return left(NOT_TARGET, "숫자가 아닙니다")
        missing = ""
        best: Cell | None = None
        for period in column.periods:
            fs_div = "OFS" if separate else self._basis(period)
            for answer in self._answers(line, period, fs_div):
                if isinstance(answer, str):
                    missing = missing or answer
                    continue
                empty = replace(left(DIFFERENT, ""), power=scale if line.kind == "금액" else None)
                cell = _compare(empty, text, value, line, scale, answer, self._range(answer))
                if cell.status == SAME:
                    return cell
                best = best or cell
        if not best and all(self._ahead(p) for p in column.periods):
            return left(FORECAST, "아직 보고서가 나오지 않은 기간입니다")
        return best or left(NOT_FILED, missing or "공시에서 값을 찾지 못했습니다")

    def _range(self, answer: Answer) -> tuple[Decimal, Decimal] | None:
        """표에 적힌 반올림한 금액으로 계산할 때 비율이 나올 수 있는 범위."""
        if id(answer.facts) not in self._parts or not self._half:
            return None
        top, bottom = self._parts[id(answer.facts)]
        less = 100 if answer.name.endswith("증가율") else 0
        if bottom <= self._half:
            return None
        rates = [
            Decimal(top + a) * 100 / Decimal(bottom + b) - less
            for a in (-self._half, self._half) for b in (-self._half, self._half)
        ]
        return min(rates), max(rates)

    def _ahead(self, period: Period) -> bool:
        """작성일까지 나온 마지막 정기보고서보다 뒤의 기간."""
        key = ("마지막",)
        if key not in self._known:
            self._known[key] = self.calc.last_period()
        last = self._known[key]
        return bool(last) and (period.year, period.quarter) > (last.year, last.quarter)

    def _basis(self, period: Period) -> str:
        key = ("기준", period)
        if key not in self._known:
            self._known[key] = self.calc.basis(period)[0]
        return self._known[key]

    def _answers(self, line: _Line, period: Period, fs_div: str):
        """견줄 값들. 순이익은 지배주주 몫일 수도 있고, 지난 값은 이듬해에 고쳐 실렸을 수도 있다."""
        choices = [line.accounts]
        code = line.accounts[0].code
        if code in _PARENT:
            choices.append((MORE[_PARENT[code]], *line.accounts[1:]))
        for accounts in choices:
            for restated in (False, True):
                key = (line.kind, line.against, tuple(a.code for a in accounts), period, fs_div, restated)
                if key not in self._known:
                    try:
                        self._known[key] = self._answer(line, accounts, period, fs_div, restated)
                    except NotFound as error:
                        self._known[key] = str(error)
                found = self._known[key]
                if restated and isinstance(found, Answer):
                    found = replace(found, notes=(*found.notes, "이듬해 보고서에 고쳐 실린 값입니다"))
                if not (restated and isinstance(found, str)):
                    yield found
        if code == "intangibles" and line.kind == "금액":
            try:
                yield self.values.with_goodwill(period, fs_div)
            except NotFound:
                pass

    def _answer(self, line: _Line, accounts, period: Period, fs_div: str, restated: bool) -> Answer:
        get = self.values.restated if restated else self.values.amount
        now = get(accounts[0], period, fs_div)
        if line.kind == "금액":
            return now
        if line.kind == "비율":
            whole = get(accounts[1], period, fs_div)
            return self._keep(divide(line.name, now, whole), now, whole)
        if line.against == "직전 분기":
            if period.cumulative and not accounts[0].is_balance:
                raise NotFound("누적 값은 직전 분기와 견주지 않습니다")
            last = get(accounts[0], period.quarter_before(), fs_div)
            return self._keep(change(now, last, ()), now, last)
        before = Period(period.year - 1, period.quarter, period.cumulative)
        try:
            printed = self.values.restated(accounts[0], before, fs_div)
        except NotFound:
            printed = None
        if restated and printed:
            return self._keep(change(now, printed, ()), now, printed)
        last = self.values.amount(accounts[0], before, fs_div)
        return self._keep(change(now, last, ()), now, last)

    def _keep(self, answer: Answer, top: Answer, bottom: Answer) -> Answer:
        self._parts[id(answer.facts)] = (top.value, bottom.value)
        return answer

    # ---------- 단위 ----------

    def _matches(self, grid, columns, lines, separate, scale) -> tuple[int, int]:
        """(맞는 칸, 견준 칸). 금액만 센다."""
        same = seen = 0
        for row, line in zip(grid.rows, lines):
            if not line or line.kind != "금액" or unit_power(row.label) is not None or unit_power(row.group) is not None:
                continue
            for text, column in zip(row.cells, columns):
                value = read_value(text) if text and "%" not in text else None
                if not value or column.forecast or column.reason or column.growth or not column.periods:
                    continue
                period = column.periods[0]
                fs_div = "OFS" if separate else self._basis(period)
                found = [a for a in self._answers(line, period, fs_div) if isinstance(a, Answer)]
                if found:
                    seen += 1
                    same += any(_near(value, _step(text), a.value, scale) for a in found)
        return same, seen

    def _guess_scale(self, grid, columns, lines, separate) -> int | None:
        best = max(
            (self._matches(grid, columns, lines, separate, power) + (power,) for _, power in _UNITS),
            default=(0, 0, 0),
        )
        same, seen, power = best
        return power if same >= 2 or (same and same == seen) else None

    def _wrong_scale(self, grid, columns, lines, separate, scale) -> int | None:
        same, seen = self._matches(grid, columns, lines, separate, scale)
        if same or seen < 2:
            return None
        for _, power in _UNITS:
            other, _ = self._matches(grid, columns, lines, separate, power)
            if other >= max(2, 0.6 * seen):
                return power
        return None

    # ---------- 기간이 적히지 않은 증감률 열 ----------

    def _growth_columns(self, result: TableResult, columns, lines, separate) -> None:
        """"YoY"라고만 적힌 열은, 어느 기간의 증감률로 볼 때 가장 잘 맞는지로 기간을 정한다."""
        periods = [p for c in columns if c.periods and not c.forecast and not c.reason for p in c.periods[:1]]
        for c, column in enumerate(columns):
            if not column.growth or column.reason:
                continue
            tries = []
            for period in dict.fromkeys(periods):
                cells = []
                for r, (row, line) in enumerate(zip(result.grid.rows, lines)):
                    text = row.cells[c]
                    if not text or not line or line.kind != "금액":
                        continue
                    asked = _Line("증가율", line.accounts, column.growth, line.name)
                    cell = self._cell(r, c, text, row, asked, _Column((period,)), None, separate)
                    if cell.status in (SAME, DIFFERENT):
                        cells.append(cell)
                tries.append((sum(x.status == SAME for x in cells), cells))
            same, cells = max(tries, key=lambda t: t[0], default=(0, []))
            if same >= 2 and same * 2 > len(cells):
                placed = {(x.row, x.column): x for x in cells}
                result.cells = [placed.get((x.row, x.column), x) for x in result.cells]


# ---------- 머리글 ----------

_YEAR = r"(?:FY)?['‘’]?(20\d\d|\d\d)"
_HEADS = (
    (re.compile(rf"([1-4])\s?(?:Q|분기)\s?{_YEAR}(?!\d)"), "분기 해"),
    (re.compile(rf"{_YEAR}\s?[.년]?\s*([1-4])\s?(?:Q|분기)"), "해 분기"),
    (re.compile(rf"([12])\s?H\s?{_YEAR}(?!\d)"), "반기 해"),
    (re.compile(rf"{_YEAR}\s?[.년]?\s*(?:([12])\s?H|(상|하)반기)"), "해 반기"),
    (re.compile(r"(20\d\d|(?<!\d)\d\d)[./](0[369]|12)(?!\d)"), "해 달"),
    (re.compile(rf"(?<![\d.,]){_YEAR}(?:년|\b|(?=[EFPA(]))"), "해"),
)


def read_columns(head: list[str]) -> list[_Column]:
    short = sum(bool(re.fullmatch(r"['‘’]?\d\d[EFPA]?", h.strip())) for h in head) >= 2
    return [_column(text, short) for text in head]


def _column(text: str, short: bool) -> _Column:
    body = re.sub(r"\s+", " ", text).strip()
    if not body:
        return _Column(reason="머리글이 없습니다")
    if re.search(r"\d\d\s?[~∼-]\s?\d\d|MF\b", body):
        return _Column(reason="여러 해를 합치거나 앞으로 12개월을 본 값입니다", forecast=True)
    growth = _GROWTH.search(body)
    if growth:
        rest = _GROWTH.sub("", body)
        if _OPINION.search(rest):
            return _Column(reason="추정치를 견준 값입니다")
        # "4분기 증감률 YoY"처럼 해가 없으면 기간을 따로 찾는다
        return _Column(growth="직전 분기" if _QOQ.search(body) else "전년 동기")
    opinion = _OPINION.search(body)
    forecast = bool(re.search(r"(?<=[\dQH분기년])\s?\(?[EF]\)?(?![A-Za-z])", body)) or bool(
        opinion and re.search(r"추정|전망|예상|컨센|consensus|가이던스|guidance", body, re.I)
    )
    periods = _periods(body, short)
    if opinion and not forecast:
        return _Column(periods, reason="지난 추정치나 차이를 적은 열입니다")
    return _Column(periods, forecast)


def _periods(body: str, short: bool) -> tuple[Period, ...]:
    total = bool(re.search(r"누적|9M|6M", body))
    for pattern, order in _HEADS:
        found = pattern.search(body)
        if not found:
            continue
        groups = [g for g in found.groups() if g]
        if order == "분기 해":
            quarter, year = int(groups[0]), _year(groups[1])
        elif order == "해 분기":
            year, quarter = _year(groups[0]), int(groups[1])
        elif order == "반기 해":
            year, half = _year(groups[1]), groups[0]
            return (Period(year, 2, True),) if half == "1" else ()
        elif order == "해 반기":
            year, half = _year(groups[0]), groups[1]
            return (Period(year, 2, True),) if half in ("1", "상") else ()
        elif order == "해 달":
            year, quarter = _year(groups[0]), int(groups[1]) // 3
            return (Period(year, quarter, True), Period(year, quarter, False))
        else:
            if len(groups[0]) == 2 and not (short or re.search(r"FY|['‘’]|년", body)):
                return ()
            return (Period(_year(groups[0]), 4, True),)
        return (Period(year, quarter, total),)
    return ()


def _year(text: str) -> int:
    return int(text) + (2000 if len(text) == 2 else 0)


def _period_name(column: _Column) -> str:
    return str(column.periods[0]) if column.periods else ""


# ---------- 줄 이름 ----------


def read_lines(rows: list[Row]) -> list[_Line | None]:
    out: list[_Line | None] = []
    before: tuple[int, _Line | None] = (0, None)  # 증감률 줄이 가리킬 앞의 줄
    growing = ""  # "YoY 증감률" 아래에 늘어선 줄이면, 견주는 때
    for row in rows:
        if row.level < 0:
            out.append(None)
            before = (0, None)
            growing = ("직전 분기" if _QOQ.search(row.label) else "전년 동기") if _is_growth(row.label) else ""
            continue
        line = _line(row, before[1])
        if growing and line and line.kind == "금액":
            line = _Line("증가율", line.accounts, growing, line.name)
        if not (line and line.kind == "증가율") and not _is_growth(row.label):
            before = (row.level, line)
        out.append(line)
    return out


def _clean(label: str) -> str:
    text = re.sub(r"[(\[][^)\]]*(?:원|%|배|x|십억|억|KRW)[^)\]]*[)\]]", "", label)
    return re.sub(r"^[\s\-–·•*+└ㄴ▶]+", "", text).strip()


def _is_growth(label: str) -> bool:
    return bool(_GROWTH.search(label))


def _line(row: Row, before: _Line | None) -> _Line | None:
    label = _clean(row.label)
    compact = re.sub(r"[\s()%]", "", label)
    group = find_table_account(_clean(row.group)) if row.group else None
    if _is_growth(label):
        against = "직전 분기" if _QOQ.search(label) else "전년 동기"
        name = re.sub(r"[\s()%/:-]", "", _GROWTH.sub("", label))
        if name:
            account = find_table_account(name)
            return _Line("증가율", (account,), against, account.name) if account else None
        if before and before.kind == "금액":
            return _Line("증가율", before.accounts, against, before.name)
        return None
    if row.group and _TOTAL.fullmatch(compact):
        if group:
            return _Line("금액", (group,), "", group.name)
        ratio = _ratio(re.sub(r"[\s()%]", "", _clean(row.group)))
        return ratio
    if ratio := _ratio(compact):
        return None if row.group and not _same_thing(row.group, compact) else ratio
    account = find_table_account(label)
    if not account:
        return None
    if group and group.code != account.code and not group.is_balance:
        return None  # "매출액" 묶음 안의 "수익" 같은 것
    return _Line("금액", (account,), "", account.name)


def _same_thing(group: str, name: str) -> bool:
    return re.sub(r"[\s()%]", "", group) in name


def _ratio(name: str) -> _Line | None:
    codes = _RATIOS.get(name.lower())
    if not codes:
        return None
    accounts = tuple(ACCOUNTS.get(code) or MORE[code] for code in codes)
    title = {"opm": "영업이익률", "gpm": "매출총이익률", "npm": "순이익률"}.get(name.lower(), name)
    return _Line("비율", accounts, "", title)


def _why_not(row: Row) -> str:
    text = f"{row.group} {row.label}"
    if _PRICE.search(text):
        return "주가나 주당 지표라 재무제표와 대조하지 않습니다"
    return "재무제표의 주요 항목이 아니라 대조하지 않습니다"


# ---------- 값 견주기 ----------

_TURNS = {
    "흑전": "흑자 전환", "흑자전환": "흑자 전환", "적전": "적자 전환", "적자전환": "적자 전환",
    "적지": "적자 지속", "적자지속": "적자 지속", "적확": "적자 지속", "적축": "적자 지속",
    "적자확대": "적자 지속", "적자축소": "적자 지속",
}


def read_value(text: str) -> Decimal | None:
    body = text.replace(" ", "")
    found = re.fullmatch(r"([(\[])?([-−–△▼])?\(?[₩]?(\d[\d,]*(?:\.\d+)?)%?p?(?:원|십억원|억원|조원)?\)?", body)
    if not found:
        return None
    value = Decimal(found[3].replace(",", ""))
    return -value if found[1] or found[2] or body.startswith("(") else value


def _step(text: str) -> Decimal:
    digits = re.search(r"\d[\d,]*(?:\.(\d+))?", text)
    return Decimal(1).scaleb(-len(digits.group(1) or "")) if digits else Decimal(1)


def unit_power(text: str) -> int | None:
    compact = re.sub(r"\s", "", text)
    compact = re.sub(r"십억(?!원)", "십억원", re.sub(r"백만(?!원)", "백만원", compact))
    if not re.search(r"원", compact) or re.search(r"원/달러|USD|\$", compact):
        return None
    for name, power in _UNITS:
        if name in compact:
            if name == "원" and not re.search(r"(?:^|[(,:\[])원", compact):
                return None
            return power
    return None


def _unit_name(power: int) -> str:
    return next(name for name, p in _UNITS if p == power)


def in_table(cell: Cell) -> str:
    """공시 값을 표에 적힌 단위와 자릿수로."""
    answer = cell.answer
    if not answer or answer.value is None:
        return answer.status if answer else ""
    if cell.power is None:
        return answer.display
    step = _step(cell.text)
    return f"{(Decimal(answer.value) / Decimal(10) ** cell.power).quantize(step):,}"


def _near(value: Decimal, step: Decimal, actual, power: int) -> bool:
    """마지막 자리 하나까지는 반올림이나 버림의 차이로 본다."""
    size = Decimal(10) ** power
    return actual is not None and abs(Decimal(actual) - value * size) <= step * size


def _half_unit(grid: Grid, lines, scale: int | None) -> Decimal:
    steps = Counter(
        _step(text) for row, line in zip(grid.rows, lines) if line and line.kind == "금액"
        for text in row.cells if text and "%" not in text and read_value(text) is not None
    )
    return steps.most_common(1)[0][0] * Decimal(10) ** scale / 2 if steps and scale is not None else Decimal(0)


def _compare(cell: Cell, text: str, value, line: _Line, scale, answer: Answer, rounded=None) -> Cell:
    cell = replace(cell, answer=answer, note=" ".join(answer.notes[-1:]) if answer.notes else "")
    turn = _TURNS.get(text.replace(" ", ""))
    if turn:
        return replace(cell, status=SAME if answer.status == turn else DIFFERENT)
    if answer.value is None:
        return replace(cell, status=NOT_TARGET, note=answer.status or "계산하지 않는 값입니다")
    power = scale if line.kind == "금액" else 0
    if _near(value, _step(text), answer.value, power):
        note = "지배주주 몫과 같습니다" if answer.facts and answer.facts[0].account == "owner_income" and "지배" not in line.name else ""
        return replace(cell, status=SAME, note=note)
    if line.accounts[0].code in ("tax", "sga", "cost_of_sales") and _near(abs(value), _step(text), abs(answer.value), power):
        return replace(cell, status=SAME, note="")
    if rounded and rounded[0] - _step(text) <= value <= rounded[1] + _step(text):
        return replace(cell, status=SAME, note="반올림한 금액으로 계산하면 맞습니다")
    return replace(cell, status=DIFFERENT, note=_gap(value, line, power, answer))


def _gap(value: Decimal, line: _Line, power: int, answer: Answer) -> str:
    if line.kind != "금액" or not answer.value:
        return ""
    ours, actual = value * Decimal(10) ** power, Decimal(answer.value)
    if ours == -actual or abs(ours + actual) <= Decimal(10) ** power:
        return "부호가 반대입니다"
    if abs(ours - actual) * 100 < abs(actual):
        return "차이가 1%보다 작습니다. 잠정실적이나 추정치를 그대로 둔 것일 수 있습니다"
    for zeros in (1, 2, 3):
        for factor in (Decimal(10) ** zeros, Decimal(10) ** -zeros):
            if abs(ours * factor - actual) * 1000 < abs(actual):
                return "자릿수가 다릅니다"
    return ""


def _doubt(result: TableResult) -> None:
    """한 줄이 통째로 다르면 이름만 같은 다른 항목일 수 있다. 틀렸다고 하지 않는다."""
    rows: dict[int, Counter] = {}
    for cell in result.cells:
        rows.setdefault(cell.row, Counter())[cell.status] += 1
    matched = {r for r, count in rows.items() if count[SAME]}
    changed = []
    for cell in result.cells:
        count = rows[cell.row]
        if cell.status == DIFFERENT and not count[SAME]:
            small = "1%보다" in cell.note
            if count[DIFFERENT] >= 2 and not small:
                cell = replace(cell, status=UNSURE, note="이 줄의 숫자가 모두 공시와 달라, 이름만 같은 다른 항목일 수 있습니다")
            elif not (matched - {cell.row}):
                cell = replace(cell, status=UNSURE, note="이 표에서 공시와 맞는 다른 숫자가 없어, 다른 항목일 수 있습니다")
        changed.append(cell)
    result.cells = changed
