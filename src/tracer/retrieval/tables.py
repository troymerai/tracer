"""표를 줄마다 "행 이름 / 열 이름 = 값"으로 풀어 쓰고, 견주는 계산은 코드가 해 둔다.

머리글이 여러 줄인 표를 그대로 주면 작은 모델은 어느 열의 값인지 자주 헷갈린다.
"당기"가 몇 년인지, 두 숫자 가운데 어느 쪽이 큰지도 자주 틀린다.
"""

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal

from tracer.retrieval.periods import When, last_quarter
from tracer.retrieval.sounds import index, same_sound

BLANK = ("", "－", "–")
MAX_CHARS = 1500
MAX_NOTES = 6
RISE = re.compile(
    r"늘|줄|올랐|오르|올라|내렸|내려|내리|떨어|높아|낮아|커졌|커지|작아|증가|감소|상승|하락|확대|축소"
    r"|개선|악화|비싸|싸졌|많아|적어|그대로|유지|보다|1년 전|전년|계속|이후"
)
RANK = re.compile(
    r"가장|1위|제일\s|최대(?!\s*주주)|최다|주력|대부분|주로|절반|과반|(?<![년월말전때기])보다\s*(?:많|크|높|적|작|낮)"
)
_ORDER = re.compile(r"[2-9]\s*대\s*주주|[2-9]위|(?:두|세|네)\s*번째|다음으로")
_THAN = re.compile(r"보다|(?:두|세|네|다섯|여섯|일곱|여덟|아홉|열|\d|몇)\s*배")
TIMES = re.compile(r"(?:두|세|네|다섯|여섯|일곱|여덟|아홉|열|\d|몇)\s*배")
SHARE = re.compile(r"비중|차지|%|퍼센트|절반|과반|대부분|주로|거의\s*없|미미|극히")
_MORE_HERE = re.compile(r"(국내|내수|해외|수출)(?:에서|에|으?로|[가이은는])?\s*(?:훨씬\s*)?더\s")
_POINT = re.compile(r"(?<=\d),(?=\d{2}\s*%)")  # 소수점을 쉼표로 잘못 적은 "28,43%"
_SINCE = re.compile(r"(20\d{2})\s*년(?:\s*말)?\s*(?:부터|이후|이래)")
_YEAR = re.compile(r"(20\d{2})\s*년")
_AGO = re.compile(r"(?:1|한|일)\s*년\s*전|(?:전년|작년|지난해)\s*(?:동기|같은)")
_HOLDER = re.compile(r"최대\s*주주(?:는|가|인\b|로\b)")
_PLACE = re.compile(r"순위|rank|번호", re.I)  # 작을수록 앞서는 값
_TOTAL = re.compile(r"(?:총|합|소|중)?계|합계금액|전체|총액|총매출액?|(?:사업부)?매출액|.{0,10}(?:합계|총계|소계)")
_SUMMED = re.compile(r"합쳐|합치|합하|합한|더하|더한|모두|합계|총|전체")
_FAMILY = re.compile(r"특수\s*관계|친인척|일가|가족")  # 이들의 지분은 주주 표의 합계 줄에 있다
_ENDS = re.compile(r"(?P<when>기초|기말)의?\s*(?P<what>[가-힣\s]{0,12})")
_NEW_HOLDER = re.compile(r"주주[가로]\s*(?:됐|되었|된|올라)|새로[^.]{0,12}주주")
_GAIN_OR_LOSS = re.compile(r"손실|이익|적자|흑자|밑[졌지]")
_PROFIT = re.compile(r"이익(?:\(손실\))?$")
_PART_NAME = re.compile(r"(?:사업)?(?:부문|사업부|본부)$|사업$")  # "방산사업부문"의 방산
_COUNTED = re.compile(r"\d\s*(?:곳|개|군데|건|명|종|가지|척)")
_ALSO = {"수출": "해외", "해외": "수출", "내수": "국내", "국내": "내수"}  # 같은 뜻으로 쓰는 이름
_REST = re.compile(r"기\s*타.{0,8}|그\s*(?:외|밖).{0,6}")  # 여럿을 묶은 줄이라 1위가 될 수 없다
_YES_NO = {"여": "그렇다", "부": "아니다"}
_SOLD = re.compile(r"매출|팔[았린렸아]|판다|판매|벌|번다|수출|사업을")
_FIRM_FORM = re.compile(r"\(주\)|㈜|주식회사")
_TRADE = re.compile(r"국내|해외|외국|수출|내수")
_WON = re.compile(r"[조억만]\s*[\d,]*\s*원")
_MONTH_SAID = re.compile(r"(20\d\d)\s*년\s*(1[0-2]|[1-9])\s*월")
_LONG_RUN = re.compile(r"부터|이후|이래|계속|해마다|매년|줄곧|[2-9]\s*년\s*(?:연속|동안|전|새)|재작년|최근")
_FULL_YEAR = re.compile(r"한\s*해|연간")
_WRITTEN = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+)\s*(천|백만)?\s*원")
_SCALE = {"": 1, "천": 10**3, "만": 10**4, "백만": 10**6, "억": 10**8}
_TABLE_UNIT = re.compile(r"\s*(천|만|백만|억)?\s*원(?!/)")
_OWN_UNIT = re.compile(r"\(\s*(?:단위\s*:?\s*)?(천|만|백만|억)?\s*원\s*\)")
_NOT_MONEY = re.compile(r"주식\s*수|주수|수량|비율|비중|지분(?!법)|율\b|률\b|율$|률$|%|직원|인원|명\b|건수|일자|기간|횟수")
_NUMBER = re.compile(r"[△▲(\-−]?\s*\d[\d,]*(?:\.\d+)?\s*%?\)?")
_PRICED = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*원?\s*/\s*[A-Za-z㎡㎥㎏㎞가-힣]{1,6}")  # "968,000원/Ton"
_FLOW = re.compile(
    r"매출|실적|금액|비용|매입|능력|수량|손익|이익|영업|급여|시간|일수|생산량|판매량|(?:인건|용역|재료|경|개발|연구)비"
)
_RATE = re.compile(r"비율|비중|가격|단가|율|률|%|평균|1인")
_PERCENT = re.compile(r"비율|비중|율\b|률\b|율$|률$|%")
# "700원 넘게 비싸졌다", "30% 넘게 줄었다"처럼 얼마나 바뀌었는지 말하는 문장
_BY = re.compile(
    r"\d[\d,.]*\s*(?:조|[천백십]?억|천만|백만|만|천)?\s*(?:원|명|개|주|대|톤|곳|건|%\s*p?|퍼센트)\s*(?:포인트\s*)?"
    r"(?:[가-힣]+\s+){0,2}(?:더\s*)?(?:늘|줄|올[랐라]|오르|내[렸려]|떨어|비싸|싸|높|낮|많|적|크|커|작|증가|감소|상승|하락)"
)
_PAY = re.compile(r"급여|보수|연봉|임금")
_HOLDINGS = re.compile(r"소유주식수및지분율")
_OWNER_OF_OWNER = re.compile(r"최대\s*주주\s*\(\s*최대\s*출자자\s*\)")


@dataclass(frozen=True)
class Cell:
    head: tuple[str, ...]  # 열 이름을 위에서부터
    value: str
    when: When | None = None
    what: tuple[str, ...] = ()  # 열 이름에서 때를 뺀 것

    @property
    def period(self) -> str:
        """화면에 쓸 때의 이름."""
        return self.when.label or " ".join(h for h in self.head if h not in self.what)

    @property
    def number(self) -> Decimal | None:
        text = self.value.strip()
        if priced := _PRICED.fullmatch(text):
            return Decimal(priced[1].replace(",", ""))
        if not _NUMBER.fullmatch(text):
            return None
        size = Decimal(re.sub(r"[^\d.]", "", text))
        return -size if text[0] in "△▲(-−" else size


@dataclass(frozen=True)
class Row:
    name: tuple[str, ...]
    cells: tuple[Cell, ...]
    line: int  # 표 원문의 몇 번째 줄인지
    when: When | None = None

    @property
    def total(self) -> bool:
        return any(_TOTAL.fullmatch(re.sub(r"\s", "", n)) for n in self.name)


def join_name(header: str) -> str:
    """"평 균근속연수"처럼 글자 사이를 띄운 머리글은 모두 붙인다."""
    parts = header.split()
    return "".join(parts) if any(len(p) == 1 and "가" <= p <= "힣" for p in parts) else " ".join(parts)


def read_rows(
    text: str, cells: list[list[tuple[str, str, str]]], when: Callable[[str], When | None]
) -> tuple[Row, ...]:
    """(값, 행 이름, 열 이름)으로 저장해 둔 칸을 원문의 줄과 맞춘다. 열 이름이 없는 표면 빈 목록."""
    if not any(col for row in cells for _, _, col in row):
        return ()
    lines = text.split("\n")
    rows, at, done, group = [], 0, 0, ""
    grouped: list[int] = []  # 묶음 이름이 붙은 줄
    for row in cells:
        values = " | ".join(value for value, _, _ in row)
        at = next((i for i in range(at, len(lines)) if lines[i].endswith(values)), at)
        name = tuple(map(join_name, filter(None, row[0][1].split(" > "))))
        if rows:
            for i in range(done, at):
                if _alone(lines[i]):
                    group = join_name(lines[i])
                    rows.append(Row((group,), (), i))
        elif at > 1 and _alone(lines[at - 1]):
            group = join_name(lines[at - 1])
        done = at + 1
        if group and group not in name:
            name = (group, *name)
            grouped.append(len(rows))
        read = []
        for value, _, col in row:
            head = tuple(map(join_name, filter(None, col.split(" > "))))
            times = [when(h) for h in head]
            if any("3개월" in h for h in head):
                times = [t and last_quarter(t) for t in times]
            read.append(
                Cell(
                    head, _POINT.sub(".", value.strip()), next(filter(None, reversed(times)), None),
                    tuple(h for h, t in zip(head, times, strict=True) if t is None),
                )
            )
        row = Row(name, tuple(read), at, next(filter(None, map(when, reversed(name))), None))
        rows.append(_filled(row, rows[-1]) if rows else row)
        at = min(at + 1, len(lines) - 1)
    rows += [Row((join_name(lines[i]),), (), i) for i in range(done, len(lines)) if _alone(lines[i])]
    # 맨 끝의 합계는 마지막 묶음이 아니라 표 전체의 합계다.
    totals = [i for i in grouped if rows[i].total]
    if len(totals) == 1 and len({rows[i].name[0] for i in grouped}) > 1:
        rows[totals[0]] = replace(rows[totals[0]], name=rows[totals[0]].name[1:])
    return tuple(rows)


def _filled(row: Row, above: Row) -> Row:
    """윗줄과 합쳐진 칸("매출유형 = 제품")을 채운다. 비어 있으면 "수출 = 36,142"가 무엇의 수출인지 알 수 없다."""
    more = len(above.cells) - len(row.cells)
    if more < 1 or not row.cells or row.name != above.name or row.total:
        return row
    lead, rest = above.cells[:more], above.cells[more:]
    if [c.head for c in rest] != [c.head for c in row.cells]:
        return row
    if any(c.number is not None or c.value in (*BLANK, "-") for c in lead):
        return row
    return replace(row, cells=(*lead, *row.cells))


def _alone(line: str) -> bool:
    """"변동금리 차입금"처럼 값 없이 한 칸만 적힌 줄. 아래 줄들을 묶는 이름일 때가 많다."""
    return "|" not in line and 2 <= len(line.strip()) <= 40 and bool(re.search(r"[가-힣A-Za-z]{2}", line))


def describe(
    rows: tuple[Row, ...], near: tuple[Row, ...], sentence: str, unit: str | None = None,
    limit: int = MAX_CHARS, signs: bool = True,
) -> str:
    """signs는 손익의 부호가 이익과 손실을 뜻하는 표인지. 현금흐름표에서는 손실을 도로 더해 부호가 반대다.

    표가 길면 near(검색에 걸린 줄)와 문장에 나온 말이 든 줄, 합계 줄을 먼저 남긴다."""
    if not _WON.search(sentence):
        unit = None
    if (since := _SINCE.search(sentence)):
        rows, near = _after(rows, int(since.group(1))), _after(near, int(since.group(1)))
    if _AGO.search(sentence):
        rows, near = _same_length(rows), _same_length(near)
    heads = [c.head for r in rows for c in r.cells if c.head]
    # 모든 열에 똑같이 붙는 앞머리는 열을 가리는 데 도움이 되지 않는다.
    shared = 0
    while heads and all(len(h) > shared + 1 and h[shared] == heads[0][shared] for h in heads):
        shared += 1
    title = "표 제목: " + " > ".join(heads[0][:shared]) if shared else ""
    sentence = _with_english(sentence, rows)
    said, signs = _pairs(sentence), signs and bool(_GAIN_OR_LOSS.search(sentence))

    def written(rows: tuple[Row, ...]) -> list[tuple[str, Row]]:
        lines = ((_line(r, shared, unit, said, signs), r) for r in rows)
        return [(line, r) for line, r in lines if line]

    def too_long(lines: list[tuple[str, Row]]) -> bool:
        return sum(len(line) + 1 for line, _ in lines) > limit

    lines = written(rows)
    if too_long(lines):
        lines = written(tuple(_shorter(rows, sentence)))
    if too_long(lines):
        month = _MONTH_SAID.search(sentence)
        dated = re.compile(rf"{month[1]}\s*[.\-/년]\s*0?{int(month[2])}(?!\d)") if month else None
        close = {r.line for r in near}
        summed = bool(_SUMMED.search(sentence) or _FAMILY.search(sentence))
        holder = bool(re.search(r"최대\s*주주", sentence))

        def rank(item: tuple[str, Row]) -> float:
            name = _pairs(" ".join(item[1].name))
            # "특수관계인까지 합쳐"에는 합계 줄이, 최대주주에는 본인 줄이 꼭 있어야 한다
            must = summed and item[1].total or holder and any(n == "본인" for n in item[1].name)
            when = 5 * bool(dated and dated.search(" ".join(item[1].name)))  # "2026년 9월"과 2026.09.17
            whole = item[1].total * (2 if len(item[1].name) == 1 else 1)  # 표 전체의 합계는 늘 쓸모가 있다
            return len(name & said) / (len(name) + 3) * 10 + (item[1].line in close) + whole + 10 * must + when

        kept, size = set(), 0
        for line, row in sorted(lines, key=rank, reverse=True):
            if size + len(line) <= limit:
                kept.add(id(row))
                size += len(line) + 1
        lines = [(line, r) for line, r in lines if id(r) in kept]
    body = [title] if title else []
    body += [line for line, _ in lines]
    text = "\n".join([*body, *_notes(rows, [r for _, r in lines], sentence, shared, signs)])
    if _FULL_YEAR.search(sentence):  # "2025년"을 아홉 달 값으로 잘못 읽고 견줄 수 없다고 하는 일이 있다
        text = re.sub(r"(20\d\d년)(?=[()])", r"\1 한 해", text)
    return text


def _with_english(sentence: str, rows: tuple[Row, ...]) -> str:
    """"밸브"라고 한 문장에 표의 "VALVE"를 덧붙여 같은 말로 알아보게 한다."""
    names = {w for r in rows for n in r.name for w in re.findall(r"[A-Za-z]{4,}", n)}
    if not names:
        return sentence
    english = index({n.lower() for n in names})
    words = re.findall(r"[가-힣]{2,}", sentence)
    # 한 표 안의 이름끼리만 견주므로 닿소리만 맞으면 된다 ("밸브"와 "VALVE")
    heard = {e for w in words for part in (w, w[:-1]) for e in same_sound(part, english, 0)}
    return " ".join([sentence, *sorted(n for n in names if n.lower() in heard)])


def _shorter(rows: tuple[Row, ...], sentence: str) -> list[Row]:
    """표가 길어 줄을 버려야 하면, 문장이 말하지 않은 재작년 열과 모두 비어 있는 열부터 뺀다."""
    years = {(c.when.order - 1) // 12 for r in rows for c in r.cells if c.when}
    said = {int(y) for y in _YEAR.findall(sentence)}
    old = min(years) if len(years) > 2 and not _LONG_RUN.search(sentence) and min(years) not in said else None
    full = {c.head for r in rows for c in r.cells if c.value not in (*BLANK, "-")}
    return [
        replace(r, cells=tuple(
            c for c in r.cells if c.head in full and not (old and c.when and (c.when.order - 1) // 12 == old)
        )) for r in rows
    ]


def _after(rows: tuple[Row, ...], year: int) -> tuple[Row, ...]:
    """"2024년부터 올랐다"를 볼 때 2023년 값이 있으면 그때부터 따지는 일이 잦아 뺀다."""
    def old(when: When | None) -> bool:
        return when is not None and (when.order - 1) // 12 < year

    kept = (replace(r, cells=tuple(c for c in r.cells if not old(c.when))) for r in rows if not old(r.when))
    return tuple(r for r in kept if r.cells)


def _same_length(rows: tuple[Row, ...]) -> tuple[Row, ...]:
    """아홉 달 매출을 지난 한 해 매출과 견주는 일이 잦다. 1년 전 같은 기간의 값이 없는 줄에서는 한 해 값을 뺀다."""
    kept = []
    for row in rows:
        times = [c.when for c in row.cells if c.when and c.when.length]
        last = max(times, key=lambda w: w.order, default=None)
        flow = _FLOW.search(" ".join([*row.name, *(h for c in row.cells for h in c.head)]))
        if last and last.length < 12 and flow and not any(w.length == last.length and w.order < last.order for w in times):
            row = replace(row, cells=tuple(
                c for c in row.cells
                if not c.when or c.when.length in (0, last.length) or _RATE.search(" ".join([*row.name, *c.head]))
            ))
        kept.append(row)
    return tuple(kept)


def _line(row: Row, shared: int, unit: str | None, said: set[str], signs: bool = False) -> str:
    cells = [
        f"{_head(c, shared)} = {c.value}{_yes_no(c)}{_in_eok(row, c, unit)}{_gain_or_loss(row, c) if signs else ''}"
        for c in row.cells if c.value not in BLANK
    ]
    # 값이 모두 "-"인 줄은 문장이 말한 것일 때만 "없다"는 근거가 된다.
    nothing = all(c.value in (*BLANK, "-") for c in row.cells)
    if not row.cells and len(_pairs(" ".join(row.name)) & said) >= 3:
        return f"[{' > '.join(row.name)}]"
    if not cells or (nothing and len(_pairs(" ".join(row.name)) & said) < 2):
        return ""
    name = " > ".join(row.name) or "-"
    if row.total and _HOLDINGS.search(re.sub(r"\s", "", " ".join(h for c in row.cells for h in c.head))):
        name += "(최대주주와 특수관계인을 모두 더한 값)"
    if row.when and row.when.label:
        name += f"({row.when.label})"
    return f"[{name}] " + "; ".join(cells)


def _yes_no(cell: Cell) -> str:
    """"특수관계 여부 = 여"를 아니라고 읽는 일이 잦다."""
    word = _YES_NO.get(cell.value.strip()) if any("여부" in h for h in cell.head) else None
    return f"({word})" if word else ""


def _gain_or_loss(row: Row, cell: Cell) -> str:
    """"지분법손익 = (29,447)"이 손실인지 이익인지, "매출총이익 = (160)"이 적자인지는 부호로만 적혀 있다."""
    names = [re.sub(r"\s", "", n) for n in (*row.name[-1:], *cell.head[-1:])]
    if not cell.number or not any(n.endswith("손익") or cell.number < 0 and _PROFIT.search(n) for n in names):
        return ""
    return "(이익)" if cell.number > 0 else "(손실)"


def _in_eok(row: Row, cell: Cell, unit: str | None) -> str:
    """작은 모델은 31,000,000천원을 31억 원으로 읽기도 한다. 억 원으로 풀어 붙인다."""
    if unit is None:
        return ""
    scale, number = cell_scale(row, cell, unit), cell.number
    if scale is None or number is None or abs(number * scale) < 10**7:
        return ""
    return f"({_won(number * scale)})"


def cell_scale(row: Row, cell: Cell, unit: str) -> int | None:
    """칸의 값에 곱하면 원이 되는 수. 금액이 아니면 None."""
    names = " ".join([*row.name, *cell.head])
    own = _OWN_UNIT.search(names)
    scale = _SCALE.get(own.group(1) or "") if own else None
    pay = _PAY.search(cell.head[-1]) if cell.head else None  # "직원 1인평균급여액"은 직원 수가 아니라 금액이다
    if not own and (pay or not _NOT_MONEY.search(names)) and (table := _TABLE_UNIT.match(unit)):
        scale = _SCALE.get(table.group(1) or "")
    return None if "%" in cell.value or "/" in cell.value else scale


def _won(amount: Decimal) -> str:
    if abs(amount) < 10**8:
        return f"{(amount / 10**4).quantize(Decimal(1)):,f}만 원"
    return f"{(amount / 10**8).quantize(Decimal('0.01')).normalize():,f}억 원"


def in_eok(text: str, sentence: str) -> str:
    """문단에 적힌 "500,000천원" 뒤에 "(5억 원)"을 붙인다. 문장이 금액을 말할 때만 한다."""
    if not _WON.search(sentence):
        return text

    def add(match: re.Match) -> str:
        won = Decimal(match.group(1).replace(",", "")) * _SCALE[match.group(2) or ""]
        if won < 10**7:
            return match.group()
        return f"{match.group()}({_won(won)})"

    return _WRITTEN.sub(add, text)


def _head(cell: Cell, shared: int) -> str:
    # 최대주주인 법인의 주주를 이 회사의 최대주주로 읽는 일이 있다
    name = _OWNER_OF_OWNER.sub("이 법인의 최대출자자", " ".join(cell.head[shared:])) or "값"
    return name + (f"({cell.when.label})" if cell.when and cell.when.label else "")


def _pairs(text: str) -> set[str]:
    text = re.sub(r"[^가-힣A-Za-z0-9]", "", text).lower()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _notes(rows: tuple[Row, ...], shown: list[Row], sentence: str, shared: int, signs: bool = False) -> list[str]:
    """문장이 묻는 비교를 미리 계산해 둔다."""
    notes, said = [], _pairs(sentence)
    if _COUNTED.search(sentence):
        notes += _count_rows(rows)
    if RANK.search(sentence) or _ORDER.search(sentence):
        notes += _ranking(rows, shared)[:MAX_NOTES]
    elif _HOLDER.search(sentence):
        notes += [n for n in _ranking(rows, shared) if "지분율" in n][-2:]
    notes += _nothing_there(rows, sentence)
    if signs:
        notes += _results(rows, shared, sentence)[:3]
    if _NEW_HOLDER.search(sentence):
        notes += _new_holders(rows, shared, sentence)
    pair = []
    if _THAN.search(sentence):
        pair = (_two_rows(rows, shared, sentence) or _two_parts(rows, shared, sentence))[:3]
    elif here := _MORE_HERE.search(sentence):  # "국내에서 더 많이 팔린다"는 해외와 견준 말이다
        pair = _two_rows(rows, shared, f"{sentence} {'해외' if here[1] in ('국내', '내수') else '국내'}")[:3]
    notes += pair
    if SHARE.search(sentence) and not any("%" in c.value or _RATE.search(" ".join(c.head)) for r in rows for c in r.cells):
        notes += _shares(rows, shared, sentence)[:3]
    if TIMES.search(sentence) and not pair:
        notes += _times(shown, shared, said)[:MAX_NOTES]
    if RISE.search(sentence):
        found = _changes(shown, shared, sentence) + _since_start(shown, shared)
        found.sort(key=lambda n: -len(_pairs(n[0]) & said))
        notes += [text for _, text in found[:MAX_NOTES]]
    return [f"(계산) {n}" for n in notes]


def _nothing_there(rows: tuple[Row, ...], sentence: str) -> list[str]:
    """수출이나 홈쇼핑처럼 이름만 있고 값이 모두 비어 있는 줄이면 그렇게 적는다. "모두 국내에서 판다"의 근거다."""
    text, notes = re.sub(r"\s", "", sentence), []
    names = {re.sub(r"\s", "", r.name[-1]) for r in rows if r.name and r.cells and not r.total}
    said = [n for n in names if len(n) > 2 and n in text and _SOLD.search(sentence)]
    for name in [*(("수출", "내수") if _TRADE.search(sentence) else ()), *sorted(said)]:
        cells = [c for r in rows if any(re.sub(r"\s", "", n) == name for n in r.name) for c in r.cells]
        if len(cells) > 1 and all(c.value in (*BLANK, "-") or c.number == 0 for c in cells):
            notes.append(f"{name} 줄의 값은 모두 '-'이다. {name}{_ending(name, '이', '가')} 없다")
    return notes


def _results(rows: tuple[Row, ...], shared: int, sentence: str) -> list[str]:
    """"설치 용역은 매출총이익이 적자다"의 설치 줄처럼, 문장이 이름을 부른 줄의 이익이나 손실을 말로 적는다."""
    text, notes = re.sub(r"\s", "", sentence), []
    for row in rows:
        for cell in row.cells if len(row.name) > 0 and not row.total else ():
            sign = _gain_or_loss(row, cell)
            names = [re.sub(r"\s", "", n) for n in (*row.name, *cell.head[-1:])]
            item = next((n for n in reversed(names) if n.endswith("손익") or _PROFIT.search(n)), "")
            called = item and re.sub(r"\(손실\)$|손익$", "", item) in text
            part = any(w in text for n in names if n != item for w in re.findall(r"[가-힣A-Za-z]{2,}", n) if w not in _ALSO)
            if called and part and cell.number:
                sign = sign or "(이익)"
                notes.append(f"{' > '.join(row.name)} {_head(cell, shared)}: {cell.value}{sign}이므로 {'흑자' if cell.number > 0 else '적자'}다")
    return notes


def _ending(word: str, closed: str, opened: str) -> str:
    return closed if "가" <= word[-1] <= "힣" and (ord(word[-1]) - 0xAC00) % 28 else opened


def _new_holders(rows: tuple[Row, ...], shared: int, sentence: str) -> list[str]:
    """기초에는 주식이 없다가 기말에 생긴 주주. "2026년에 주주가 됐다"의 근거다."""
    text, notes = re.sub(r"\s", "", sentence), []
    for row in rows:
        name = _FIRM_FORM.sub("", re.sub(r"\s", "", row.name[0])) if row.name else ""
        cells = [c for c in row.cells if c.number is not None and c.when and "율" not in c.head[-1]]
        if len(name) < 2 or name not in text or row.total or len(cells) != 2:
            continue
        first, last = sorted(cells, key=lambda c: c.when.order)
        if first.when.order < last.when.order and not first.number and last.number > 0:
            notes.append(f"{name}: {first.period}에는 0이었다가 {last.period}에 {last.number:,}이 됐다. 그사이에 새로 생겼다")
    return notes[:2]


def _count_rows(rows: tuple[Row, ...]) -> list[str]:
    """이름을 늘어놓은 표의 줄 수. "생산법인 13곳"은 표에 숫자로 적혀 있지 않다."""
    listed = [r for r in rows if r.cells and not r.total]
    words = [r for r in listed if not any(c.number is not None for c in r.cells)]
    if len(listed) < 3 or len(words) < len(listed) * 0.8:
        return []
    groups = Counter(r.name[-1] for r in listed if r.name)
    parts = [f"{name} {n}줄" for name, n in groups.items()] if 1 < len(groups) <= 4 else []
    return [f"이 표의 줄 수: {', '.join([*parts, f'모두 {len(listed)}줄'])}"]


def _changes(rows: list[Row], shared: int, sentence: str) -> list[tuple[str, str]]:
    """가장 최근 값을 앞선 때의 값과 견준 말. (행과 열의 이름, 계산)"""
    series: dict[tuple, list[tuple[When, str, Decimal]]] = {}
    for row in rows:
        for cell in row.cells:
            number = cell.number
            if number is None:
                continue
            if cell.when:
                key = (row.name, cell.what)
                series.setdefault(key, []).append((cell.when, cell.period, number))
            elif row.when:
                key = ((), cell.head[shared:])
                label = row.when.label or row.name[0]
                series.setdefault(key, []).append((row.when, label, number))
    years = {int(y) for y in _YEAR.findall(sentence)}
    since, by = _SINCE.search(sentence), _BY.search(sentence)
    found = []
    for (name, head), values in series.items():
        ordered = sorted(values, key=lambda v: (v[0].order, v[0].length))
        if len({v[0].order for v in ordered}) != len(ordered) or len(ordered) < 2:
            continue
        what = " ".join(filter(None, (*name, *head)))
        last = ordered[-1]
        parts, uneven = [], ""
        before = ordered[:-1]
        if len(years) > 1:  # 문장이 두 해를 말하면 그 사이의 해는 헷갈리게만 한다
            before = [v for v in before if (v[0].order - 1) // 12 in years] or before
        elif since:  # "2024년부터"면 그 앞의 해는 따지지 않는다
            before = [v for v in before if (v[0].order - 1) // 12 >= int(since.group(1))] or before
        for when, label, number in reversed(before):
            # 아홉 달 매출을 한 해 매출과 견주면 늘 줄어든 것처럼 보인다.
            if when.length != last[0].length and _FLOW.search(what) and not _RATE.search(what):
                uneven = uneven or label
                continue
            bigger = last[2] > number
            sign = "같다" if number == last[2] else "보다 크다" if bigger else "보다 작다"
            if _PLACE.search(what) and number != last[2]:  # 12위에서 9위로 "올랐다"
                sign = "보다 순위가 낮아졌다" if bigger else "보다 순위가 높아졌다"
            if by and number != last[2] and "순위" not in sign:
                sign = f"보다 {_gap(last[2], number, what)} {'크다' if bigger else '작다'}"
            parts.append(f"{label}({number:,}){'과 ' if sign == '같다' else ''}{sign}")
        if parts:
            found.append((what, f"{what}: {last[1]}({last[2]:,})은 {', '.join(parts)}"))
        elif uneven and _AGO.search(sentence):
            found.append((what, f"{what}: {last[1]}과 {uneven}은 기간의 길이가 달라 1년 전과 견줄 수 없다"))
    return found


def _gap(last: Decimal, before: Decimal, what: str) -> str:
    """얼마나 달라졌는지. 모델이 스스로 뺀 값은 틀리는 일이 잦아 믿지 않는다."""
    if _PERCENT.search(what):
        return f"{abs(last - before):,}%p"
    share = f"({abs(last - before) / before * 100:.1f}%)" if before > 0 else ""
    return f"{abs(last - before):,}{share}"


def _since_start(rows: list[Row], shared: int) -> list[tuple[str, str]]:
    """"기초장부가액"과 "기말장부가액"을 견준 말. 열이 나란하거나, 기초 줄과 기말 줄이 따로 있다."""
    pairs: dict[tuple[str, str], dict[str, Decimal]] = {}
    for row in rows:
        ends = [m for n in row.name if (m := _ENDS.fullmatch(n))]
        for cell in row.cells:
            if cell.number is None or not cell.head:
                continue
            if end := _ENDS.fullmatch(cell.head[-1]):
                what = " ".join([*row.name, end["what"]]).strip()
            elif len(ends) == 1:
                end = ends[0]
                rest = [n for n in row.name if not _ENDS.fullmatch(n)]
                what = " ".join([*rest, end["what"], _head(cell, shared)]).strip()
            else:
                continue
            pairs.setdefault((what, end["what"]), {}).setdefault(end["when"], cell.number)
    found = []
    for (what, _), ends in pairs.items():
        if len(ends) == 2:
            first, last = ends["기초"], ends["기말"]
            sign = "과 같다" if first == last else "보다 크다" if last > first else "보다 작다"
            found.append((what, f"{what}: 기말({last:,})은 기초({first:,}){sign}"))
    return found


def _ranking(rows: tuple[Row, ...], shared: int) -> list[str]:
    """열마다 값이 가장 큰 행. 합계는 빼고, 묶음이 있으면 묶음끼리도 견준다."""
    columns: dict[str, dict[tuple[str, ...], tuple[Decimal, bool]]] = {}
    for row in rows:
        for cell in row.cells:
            if cell.number is not None and row.name and cell.head and not _PLACE.search(cell.head[-1]):
                columns.setdefault(_head(cell, shared), {}).setdefault(row.name, (cell.number, row.total))
    most = max(map(len, columns.values()), default=0)
    notes = []
    for head, values in columns.items():
        leaves = {n: v for n, (v, total) in values.items() if not total and not _REST.fullmatch(n[-1])}
        if len(leaves) < 2 or (_RATE.search(head) and len(leaves) * 2 < most):
            continue  # 비중 칸이 여러 줄에 걸쳐 합쳐져 있으면 어느 줄의 비중인지 모른다
        notes.append(_top(head, {" > ".join(n): v for n, v in leaves.items()}))
        groups: dict[str, list[tuple[Decimal, bool, int]]] = {}
        for name, (v, total) in values.items():
            if not (total and len(name) == 1):
                groups.setdefault(name[0], []).append((v, total, len(name)))
        if len(groups) > 1 and any(len(g) > 1 for g in groups.values()):
            sums = {}
            for name, group in groups.items():
                if _REST.fullmatch(name):
                    continue
                totals = [(size, v) for v, total, size in group if total]
                sums[name] = min(totals)[1] if totals else sum(v for v, _, _ in group)
            notes.append(_top(f"{head} (묶음별)", sums))
    return notes


def _two_rows(rows: tuple[Row, ...], shared: int, sentence: str) -> list[str]:
    """"냉연을 열연보다 두 배 넘게"처럼 문장에 이름이 나온 두 줄을 열마다 견준다."""
    text = re.sub(r"\s", "", sentence)
    found: dict[str, dict[tuple[str, ...], Row]] = {}  # 문장에 나온 이름마다, 묶음과 줄
    for row in rows:
        name = re.sub(r"\s|\(.*?\)|(?:총계|합계|총액)$", "", row.name[-1]) if row.name else ""
        if len(name) > 1 and (name in text or _ALSO.get(name, name) in text) and any(c.number for c in row.cells):
            group = found.setdefault(name, {})
            if row.name[:-1] in group:
                return []  # 같은 이름의 줄이 여럿이면 어느 것을 말하는지 모른다
            group[row.name[:-1]] = row
    named, where = {n: next(iter(g.values())) for n, g in found.items()}, ""
    if any(len(g) > 1 for g in found.values()):
        # "제품은 내수가 수출보다 많다"면 제품 묶음을, 묶음을 말하지 않으면 합계 묶음을 본다
        groups = {g for group in found.values() for g in group if g}
        inside = [g for g in groups if any(len(w) > 1 and re.sub(r"\s", "", w) in text for w in g)]
        whole = [g for g in groups if _TOTAL.fullmatch(re.sub(r"\s", "", g[0]))]
        chosen = inside or whole
        if len(chosen) != 1:
            return []
        named, where = {n: g[chosen[0]] for n, g in found.items() if chosen[0] in g}, " > ".join(chosen[0]) + ", "
    named = {n: r for n, r in named.items() if not any(n != other and n in other for other in named)}
    if len(named) != 2:
        return []

    def place(name: str) -> int:
        return max(text.find(name), text.find(_ALSO.get(name, name)))

    (first, a), (second, b) = sorted(named.items(), key=lambda item: place(item[0]))
    others = {(c.head, c.when): c for c in b.cells}
    notes = []
    for cell in a.cells:
        other = others.get((cell.head, cell.when))
        if other is None or not cell.number or not other.number or min(cell.number, other.number) <= 0:
            continue
        side = "같다" if cell.number == other.number else "크다" if cell.number > other.number else "작다"
        notes.append(
            f"{where}{_head(cell, shared)}: {first}({cell.number:,})은 {second}({other.number:,})보다 {side} "
            f"({second}의 {cell.number / other.number:.2f}배)"
        )
    return notes


def _two_parts(rows: tuple[Row, ...], shared: int, sentence: str) -> list[str]:
    """부문마다 회사별 줄과 "계" 줄이 있는 표에서 "통신이 방산보다"를 견줄 때는 부문의 "계"를 쓴다."""
    parts: dict[str, list[Row]] = {}
    for row in rows:
        if len(row.name) > 1 and _TOTAL.fullmatch(re.sub(r"\s", "", row.name[-1])):
            parts.setdefault(row.name[0], []).append(row)
    totals = tuple(
        replace(group[0], name=(_PART_NAME.sub("", re.sub(r"\s", "", name)) or name,))
        for name, group in parts.items() if len(group) == 1
    )
    # "동물보다 인체에서 더"는 인체를 앞에 두고 적어야 작은 모델이 거꾸로 읽지 않는다
    turned = re.sub(r"((?:\S+\s)?\S+보다)\s+(.*)", r"\2 \1", sentence)
    return _two_rows(totals, shared, turned) if len(totals) > 1 else []


def _times(rows: list[Row], shared: int, said: set[str]) -> list[str]:
    """몇 배인지. 같은 줄의 앞선 때와, 문장에 나온 두 줄끼리 견준다."""
    notes = []
    for row in sorted(rows, key=lambda r: -len(_pairs(" ".join(r.name)) & said)):
        for what in dict.fromkeys(c.what for c in row.cells):
            cells = sorted(
                (c for c in row.cells if c.what == what and c.when and c.number and c.number > 0),
                key=lambda c: c.when.order,
            )
            if len(cells) < 2:
                continue
            last = cells[-1]
            parts = [f"{c.period}({c.number:,})의 {last.number / c.number:.2f}배" for c in reversed(cells[:-1])]
            name = " ".join([*row.name, *what[shared:]])
            notes.append(f"{name}: {last.period}({last.number:,})은 {', '.join(parts)}")
    leaves = [r for r in rows if not r.total]
    if len(leaves) == 2:
        first, second = leaves
        for a, b in zip(first.cells, second.cells, strict=False):
            if a.head == b.head and a.number and b.number and min(a.number, b.number) > 0:
                notes.append(
                    f"{_head(a, shared)}: {first.name[-1]}({a.number:,})은 {second.name[-1]}({b.number:,})의 "
                    f"{a.number / b.number:.2f}배"
                )
    return notes


def _shares(rows: tuple[Row, ...], shared: int, sentence: str) -> list[str]:
    """합계에서 차지하는 비중. 표에 비중이 적혀 있지 않을 때만 쓴다."""
    if _TRADE.search(sentence) and (inside := _home_and_abroad(rows, shared, sentence)):
        return inside
    # 표 전체의 합계. "합계 > 내수"와 나란히 "합계 > 합계"로 적기도 한다
    whole = next((r for r in reversed(rows) if r.name and all(_TOTAL.fullmatch(re.sub(r"\s", "", n)) for n in r.name)), None)
    if not whole:
        return []
    totals = {_head(c, shared): c.number for c in whole.cells}
    words = _pairs(sentence)
    # 이름이 똑같이 맞으면 "제품 > 내수"보다 "합계 > 내수"를 먼저 보여 준다
    close = sorted(rows, key=lambda r: (
        -len(_pairs(" ".join(r.name)) & words), not (r.name and _TOTAL.fullmatch(re.sub(r"\s", "", r.name[0])))
    ))
    notes = []
    for head, total in totals.items():
        if not total or total < 0:
            continue
        parts = [
            f"{' > '.join(r.name)} {c.number / total * 100:.1f}%"
            for r in close if r is not whole
            for c in r.cells if _head(c, shared) == head and c.number is not None
        ]
        if parts:
            notes.append(f"{head}에서 차지하는 비중: " + ", ".join(parts[:4]))
    return notes


def _home_and_abroad(rows: tuple[Row, ...], shared: int, sentence: str) -> list[str]:
    """"비료는 대부분 국내에서 팔린다"는 회사 전체가 아니라 비료 매출 안에서 내수가 차지하는 몫을 말한다."""
    text = re.sub(r"\s", "", sentence)
    groups: dict[tuple[str, ...], dict[str, Row]] = {}
    for row in rows:
        way, group = re.sub(r"\s", "", row.name[-1]) if row.name else "", row.name[:-1]
        if way in _ALSO and group and len(name := re.sub(r"\s", "", group[-1])) > 1 and name in text:
            groups.setdefault(group, {}).setdefault(way, row)  # 같은 이름의 달러 줄이 뒤따르기도 한다
    if len(groups) != 1:
        return []
    [(group, ways)] = groups.items()
    if len(ways) != 2:
        return []
    notes, (first, second) = [], ways
    others = {c.head: c.number for c in ways[second].cells}
    for cell in ways[first].cells:
        one, other = cell.number, others.get(cell.head)
        if one is None or other is None or min(one, other) < 0 or not one + other:
            continue
        share = one / (one + other) * 100
        notes.append(f"{_head(cell, shared)} {' > '.join(group)} 안에서: {first} {share:.1f}%, {second} {100 - share:.1f}%")
    return notes


def _top(head: str, values: dict[str, Decimal]) -> str:
    ranked = sorted(values.items(), key=lambda v: v[1], reverse=True)[:3]
    return f"{head} 순위: " + ", ".join(f"{i}위 {n}({v:,})" for i, (n, v) in enumerate(ranked, 1))
