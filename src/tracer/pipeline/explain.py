"""까닭에 적힌 숫자와 때를 공시의 칸에서 다시 가져온다.

모델은 57,730,752천원을 "57억 원"으로 옮기거나 두 때의 값을 바꾸어 적는 일이 있다. 숫자마다 그 값이 적힌 칸을 찾아
코드가 금액과 때를 적는다. 찾지 못하거나 앞뒤가 맞지 않으면 모델의 말을 버리고 공시의 줄로 까닭을 새로 쓴다.
판정은 바꾸지 않는다.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import combinations

from tracer.facts.compare import won
from tracer.pipeline.amounts import SCALES, TABLE_UNIT, money_in, once, plain, read_amount, rounded
from tracer.pipeline.local import in_digits
from tracer.retrieval.periods import When
from tracer.retrieval.search import Chunk
from tracer.retrieval.tables import Cell, Row, cell_scale

_SCALE = r"(?:조|[천백십]?억|천만|백만|만|천)"
_DIGITS = re.compile(r"\d[\d,]*(?:\.\d+)?")
_FIGURE = re.compile(
    rf"(?<![\d.,A-Za-z])(?P<sign>[△▲(\-−]\s*)?(?P<number>\d[\d,]*(?:\.\d+)?(?:\s*{_SCALE}(?![가-힣]*율))?"
    rf"(?:\s*\d[\d,]*(?:\.\d+)?\s*{_SCALE})*)\)?\s*(?P<unit>원|%\s*(?:p|포인트)?|퍼센트(?:\s*포인트)?|배|명|주(?![가-힣]*요)|건|개|곳|대|톤|회|년|월|일|분기|기|차)?"
)
_MINUS_THEN_UNIT = re.compile(rf"\(\s*(\d[\d,]*(?:\.\d+)?)\s*\)(?=\s*(?:{_SCALE})?\s*원)")  # "(160,925)천원"
_WHEN = re.compile(
    r"(?P<year>20\d\d)(?:\s*년도?\s*(?:"
    r"(?P<quarter>[1-4])\s*분기(?P<so_far>\s*(?:말|누적))?|(?P<half>상반기|반기)(?:\s*(?:말|누적))?|(?P<end>말)"
    r"|(?:\d{1,2}\s*월?\s*[~∼-]\s*)?(?P<month>1[0-2]|0?[1-9])\s*월(?:\s*(?:말|\d{1,2}\s*일))?)?"
    r"|\.\s*(?P<dotted>1[0-2]|0?[1-9])(?!\d)(?:\.\s*\d{1,2}(?!\d))?)"
)
# 줄 이름에 든 때. "1990년 10월 15일"처럼 날까지 적힌 것은 값의 때가 아니라 그 일을 한 날이다
_TERM = re.compile(r"(?:제\d+기|20\d\d년?|당|전).{0,12}(?:기|말|년|월|누적|\))|20\d\d년?")
_DAY = re.compile(r"\d\s*일|\d[.\-/]\d+[.\-/]\d|\d[가-힣]{2}\d")
_UP = re.compile(r"늘|증가|올[랐라]|오르|상승|높아|커[졌지]|확대")
_DOWN = re.compile(r"줄|감소|내[렸려]|떨어|하락|낮아|작아|축소")
_NOT = re.compile(r"않|못|아니")
_DISAGREES = re.compile(r"다[르릅름]|일치하지\s*않|맞지\s*않|틀[리립린]|어긋|반대")
_AGREES = re.compile(r"일치(?:합|한|하[며여므는고]|함)|(?:주장|내용)[과와]\s*같")
_UNIT = re.compile(r"단위[^)]*?((?:천|백만|억)?\s*원)(?!/)")
_RATE_NAME = re.compile(r"이자율|금리")
_COUNTERS = ((re.compile(r"주식\s*(?:의\s*)?수|주수"), "주"), (re.compile(r"직원\s*수|인원"), "명"))
_SHARE = re.compile(r"비율|비중|(?:율|률)(?![가-힣])|%")
_ASIDE = re.compile(r"\[|\(계산\)|소제목|표 제목")
_MOVES = re.compile(r"늘|줄|증가|감소|올[랐라]|오르|내[렸려]|떨어|높아|낮아|커[졌지]|작아|바뀌|그대로|유지|부터|해마다|매년|넘어[섰서]")
_BEFORE = re.compile(r"직전|전년|지난해|작년|전기|1년 전|이전")  # 해를 적지 않고 말한 때
_PART_OF = re.compile(r"비중|차지|%|퍼센트|절반|과반|대부분|주로|분의")
_JOINED = re.compile(r"[\s,.)]|$|에|의|부터|까지|보다|(?:은|는|이|가|을|를|와|과|도|만|으?로)(?=[\s,.])")
_AFTER_GI = {"는": "은", "가": "이", "를": "을", "와": "과"}  # "3분기는"을 "1~9월은"으로 고칠 때
_MONTH = re.compile(r"(?:19|20)\d\d\.(?:0?[1-9]|1[0-2])")  # "2022.02"는 금액이 아니라 달이다
_WITH_UNIT = re.compile(r"([\d,.]+)\s*(천|백만|억)?\s*원")
_WITH_SHARE = re.compile(r"([\d,.]+)\s*\(\s*([\d.]+\s*%)\s*\)")
_SHARE_NAME = re.compile(r"\s*[(,/]?\s*(?:비율|비중)\s*(?:\(%\))?\s*\)?")
_SAME_MONEY = re.compile(r"(\d[\d조억만,. ]*원)\s*\((?:약\s*)?\1\)")
_SAME_SPAN = re.compile(r"\s*(?:(?:의\s*)?(?:같은\s*기간|동기)|\(\s*\d{1,2}\s*월?\s*[~∼-]\s*\d{1,2}\s*월\s*\))")
_PARTICLE = re.compile(r"(은|는|이|가|을|를|과|와|으로|로)(?=[\s,.])")
_AFTER_WON = {"은": "은", "는": "은", "이": "이", "가": "이", "을": "을", "를": "을", "과": "과", "와": "과", "으로": "으로", "로": "으로"}
_BAR = re.compile(r"\s*(?:보다|[을를]?\s*(?:넘|초과|웃|밑)|에\s*(?:미치|못)|이상|이하|미만|가\s*아)")
MOST = 4  # 새로 쓸 때 적는 칸의 수
MOST_LETTERS = 160  # 옮겨 적는 글의 길이


@dataclass(frozen=True)
class Filed:
    """공시의 칸 하나."""

    row: Row
    cell: Cell
    scale: int | None  # 금액이면 원으로 바꾸는 수
    filed_on: str  # 공시를 낸 날
    place: tuple[int, int]  # 표에서 몇 번째 줄의 몇 번째 칸인지

    @property
    def when(self) -> When | None:
        found = self._when()
        # "2026년 당분기"를 2026년 한 해로 읽는 일이 있다. 공시를 낸 날보다 뒤의 값은 있을 수 없다
        late = found and found.order > int(self.filed_on[:4]) * 12 + int(self.filed_on[4:6])
        return None if late else found

    def _when(self) -> When | None:
        if self.cell.when or not self.row.when:
            return self.cell.when
        names = [re.sub(r"\s", "", n) for n in self.row.name]
        return self.row.when if any(_TERM.match(n) and not _DAY.search(n) for n in names) else None

    @property
    def won(self) -> Decimal | None:
        return None if self.scale is None else self.cell.number * self.scale

    @property
    def about(self) -> str:
        """그 칸이 무엇의 값인지 가장 가까이에서 말하는 이름."""
        return self.cell.what[-1] if self.cell.what else self.row.name[-1] if self.row.name else ""

    @property
    def percent(self) -> bool:
        return "%" in self.cell.value or self.won is None and abs(self.cell.number) <= 1000 and bool(_SHARE.search(self.about))


@dataclass(frozen=True)
class Figure:
    """까닭에 적힌 숫자 하나."""

    start: int
    end: int
    text: str
    unit: str
    value: Decimal
    step: Decimal
    cells: tuple[Filed, ...]  # 그 값이 적힌 칸
    told: bool = False  # 표가 아닌 글에도 적힌 숫자


def explain(reason: str, lines: list[str], quote: str, label: str, used: list[Chunk], shown: str) -> str:
    """고친 까닭. used는 근거로 든 공시, shown은 모델에 보여 준 글이다."""
    reason = _MINUS_THEN_UNIT.sub(r"-\1", reason)
    filed = [f for c in used for f in _cells(c)]
    fixed = _fix(reason, lines, quote, used, filed, shown)
    if fixed is not None and not _contradicts(fixed, label):
        return fixed
    return _rewrite(lines, quote, reason, filed) or (fixed if fixed is not None else reason)


def _cells(chunk: Chunk) -> list[Filed]:
    found = []
    for row in chunk.table:
        for i, whole in enumerate(row.cells):
            for cell in _apart(whole):
                scale = _scale(row, cell, chunk) if cell.number is not None else None
                if own := _WITH_UNIT.fullmatch(cell.value.strip()):
                    # "182,372백만원"처럼 칸에 단위까지 적었다
                    cell, scale = replace(cell, value=own[1]), 10 ** SCALES[own[2] or ""]
                if cell.number is not None and not _MONTH.fullmatch(cell.value.strip()):
                    found.append(Filed(row, cell, scale, chunk.rcept_date, (row.line, i)))
    return found


def _apart(cell: Cell) -> list[Cell]:
    """"754 (67.7%)"처럼 한 칸에 적힌 금액과 비율을 나눈다."""
    both = _WITH_SHARE.fullmatch(cell.value.strip())
    if not both:
        return [cell]
    head, what = (tuple(_SHARE_NAME.sub("", n) for n in names) for names in (cell.head, cell.what))
    return [replace(cell, value=both[1], head=head, what=what), replace(cell, value=both[2])]


def _scale(row: Row, cell: Cell, chunk: Chunk) -> int | None:
    unit = chunk.unit or (found[1] if (found := _UNIT.search(chunk.lead)) else "")
    scale = cell_scale(row, cell, unit)
    if scale is None and "%" not in cell.value and abs(cell.number) > 1000 and _RATE_NAME.search(" ".join(row.name)):
        # "고정이자율: 금융부채 12,031,468"은 이름에 이자율이 들어 있을 뿐 금액이다
        table = TABLE_UNIT.match(unit)
        return 10 ** SCALES[table[1] or ""] if table else None
    return scale


def _contradicts(reason: str, label: str) -> bool:
    if label == "지지":
        return bool(_DISAGREES.search(reason))
    return bool(_AGREES.search(reason)) and not _DISAGREES.search(reason)


def _fix(reason, lines, quote, used, filed, shown) -> str | None:
    """숫자와 때를 칸에서 가져와 고친 까닭. 고칠 수 없으면 None."""
    amounts = set().union(*(money_in(c.text, c.unit) for c in used), money_in(quote, None))
    # "취득예정금액(원) | 1,000,000,000"처럼 표의 단위가 따로 없으면 원으로 적은 것이다
    amounts |= {n for c in used if not c.unit for t in _DIGITS.findall(c.text) if (n := plain(t)) >= 10**6}
    written = {plain(n) for n in _DIGITS.findall(f"{shown}\n{quote}")}
    told = {plain(n) for c in used if not c.table for n in _DIGITS.findall(c.text)}
    near = _copied(lines, filed)
    worked = _worked_out(near, f"{quote} {reason}")
    figures: list[Figure] = []
    for match in _FIGURE.finditer(reason):
        figure = _figure(match, reason, quote, filed, near, amounts, written, told)
        if figure is None:
            value, step = read_amount(match["number"])
            unit = (match["unit"] or "").strip()
            sums, shares, times = worked
            found = shares if unit[:1] in ("%", "퍼") else times if unit == "배" else sums
            digits = plain(_DIGITS.match(match["number"]).group())  # "42,576천PCS"의 42,576
            added = value is not None and _adds_up(value, [f.value for f in figures if f.unit == unit])
            if value is None or not (rounded(found, value, step) or not unit and digits in sums or added):
                return None
        elif figure:
            figures.append(figure)
    if _reversed(reason, figures):
        return None
    out, at = [], 0
    said = list(_WHEN.finditer(reason))
    edits: list[tuple[int, int, str]] = []
    for figure in figures:
        if figure.text != reason[figure.start : figure.end]:
            particle = _PARTICLE.match(reason, figure.end) if not figure.unit else None
            end = particle.end() if particle else figure.end
            edits.append((figure.start, end, figure.text + (_AFTER_WON[particle[1]] if particle else "")))
    whens = _whens(reason, figures, said)
    if whens is None:
        return None
    whens += _quarters(reason, said, near, {start for start, _, _ in whens})
    for start, end, text in sorted({*edits, *whens}):
        if start < at:
            continue
        out += [reason[at:start], text]
        at = end
    return once(_SAME_MONEY.sub(r"\1", "".join([*out, reason[at:]])))


def _figure(match, reason, quote, filed, near, amounts, written, told):
    """False면 볼 것 없는 숫자, None이면 공시에서 찾지 못한 숫자."""
    unit = re.sub(r"\s", "", match["unit"] or "")
    if unit in ("년", "월", "일", "분기", "기", "차"):
        return False
    if any(m.start() <= match.start("number") < m.end() for m in _WHEN.finditer(reason)):
        return False
    value, step = read_amount(match["number"])
    if value is None:
        return None
    if not value:
        return False  # 표의 "-"를 0으로 옮긴다
    start, end = match.start("number"), match.end("unit") if match["unit"] else match.end("number")

    def made(cells, text=None):
        if text and match["sign"] and all(f.cell.number < 0 for f in cells):  # "(3,473,738) 원"은 괄호까지 바꾼다
            closed = end + 1 if not match["unit"] and reason[end : end + 1] == ")" else end
            return Figure(match.start("sign"), closed, f"-{text}", unit, value, step, tuple(cells), digits in told)
        return Figure(start, end, text or reason[start:end], unit, value, step, tuple(cells), digits in told)

    digits = plain(_DIGITS.match(match["number"]).group())
    # "10%보다 적다"의 10%는 주장에서 온 말이다. 10.28%인 칸을 찾아 때를 붙이지 않는다
    claimed = bool(_BAR.match(reason, end)) and _squeeze(f"{match['number']}{unit}") in _squeeze(quote)
    if unit == "원":
        money = [f for f in filed if f.won is not None]
        same = [f for f in money if rounded({abs(f.won)}, value, step)]
        if same and (not claimed or any(abs(f.won) == value for f in same)):
            return made(_closest(same, near))
        bare = not re.search(_SCALE, match["number"])
        large = [f for f in money if f.scale > 1 and abs(f.cell.number) == value]
        if bare and value >= 1000 and len({f.won for f in large}) == 1:
            return made(_closest(large, near), text=_money(abs(large[0].won)))  # 백만 원으로 적은 표의 30,610을 "30,610원"이라고 옮겼다
        if rounded(amounts, value, step) or bare and value in written:
            return made(())
        if unsure := [f for f in filed if f.won is None and not f.percent and abs(f.cell.number) == digits]:
            return made(_closest(unsure, near))  # 단위가 적혀 있지 않은 표라 모델이 읽은 단위를 따른다
        meant = {}
        for pool in (near, money):
            for f in pool:
                if f.won is not None and _same_digits(value, f.cell.number):
                    meant.setdefault(abs(f.won), []).append(f)
            if meant:
                break
        if len(meant) == 1:
            [(right, cells)] = meant.items()
            return made(cells, text=_money(right))
        return None
    if unit.startswith(("%", "퍼센트")):
        same = [f for f in filed if f.percent and rounded({abs(f.cell.number)}, value, step)]
        by = "p" in unit or "포인트" in unit
        if same and not by and (not claimed or any(abs(f.cell.number) == value for f in same)):
            return made(_closest(same, near))
        return made(()) if rounded(written, value, step) else None
    if value <= 12 and unit in ("", "개", "곳", "건"):  # "1위", "두 곳"의 숫자는 어느 표에나 있다
        return made(())
    same = _closest([f for f in filed if not f.percent and abs(f.cell.number) == value], near)
    if not unit and digits == value:  # "5,680은"처럼 단위 없이 옮긴 금액
        meant = {}
        for f in [f for f in same if f in near] or (near if value >= 100 else ()):
            if f.won is not None and _same_digits(value, f.cell.number):
                meant.setdefault(abs(f.won), []).append(f)
        if len(meant) == 1:
            [(right, cells)] = meant.items()
            return made(cells, text=_money(right))
    if same:
        return made(same)
    if value in written or digits in written or rounded(written, value, step):
        return made(())
    return None


def _worked_out(near: list[Filed], text: str) -> tuple[set[Decimal], set[Decimal], set[Decimal]]:
    """옮긴 칸에서 계산해 나오는 (금액이나 수, 비율, 배수). "1년 미만 만기가 86%"나 "합쳐 78명"은 표에 적혀 있지 않다."""
    sums, shares, times = set(), _fractions(text), set()
    columns: dict[tuple, list[Filed]] = {}
    for f in near:
        columns.setdefault((f.cell.head, f.percent), []).append(f)
    for (_, percent), cells in columns.items():
        for count in (2, 3, 4) if len(cells) <= 8 else (2,):
            for some in combinations(cells, count):
                total = sum(f.cell.number if f.won is None else f.won for f in some)
                (shares if percent else sums).add(total)
    for a in near:
        for b in near:
            beside = a.row is b.row or a.cell.head == b.cell.head
            if beside and a.percent == b.percent and 0 < b.cell.number:
                ratio = a.cell.number / b.cell.number
                times.add(ratio)
                if not a.percent:
                    shares |= {ratio * 100, abs(ratio - 1) * 100}  # 차지하는 몫과 늘거나 준 비율
    return sums, shares, times


def _fractions(text: str) -> set[Decimal]:
    """"3분의 2(약 66.67%)"의 66.67과 "절반(50%)"의 50."""
    found = {
        Decimal(some) / Decimal(whole) * 100
        for whole, some in re.findall(r"(\d+)\s*(?:분의|[명개곳건]?\s*(?:중|가운데))\s*(\d+)", in_digits(text)) if int(whole)
    }
    return found | ({Decimal(50)} if re.search(r"절반|과반", text) else set())


def _adds_up(value: Decimal, before: list[Decimal]) -> bool:
    """"21건과 2건으로 합쳐 23건"의 23."""
    return any(sum(some) == value for n in (2, 3, 4) for some in combinations(before, n))


def _closest(cells: list[Filed], near: list[Filed]) -> list[Filed]:
    """모델이 옮긴 줄에 있는 칸을 먼저 본다."""
    return [c for c in cells if any(c is n for n in near)] or cells


def _same_digits(said: Decimal, filed: Decimal) -> bool:
    """"57"과 57,730,752처럼 앞자리가 같은지. 단위만 틀린 금액을 찾을 때 쓴다."""
    a = str(said).replace(".", "").lstrip("0").rstrip("0")
    b = str(abs(filed)).replace(".", "").lstrip("0").rstrip("0")
    if not a or not b or len(a) > len(b):
        return False
    if len(a) < 2:
        return a == b
    head = Decimal(b[: len(a)] + "." + (b[len(a) :] or "0"))
    return int(a) in (int(head), int(head.quantize(Decimal(1), "ROUND_HALF_UP")))


def _copied(lines: Iterable[str], filed: list[Filed]) -> list[Filed]:
    """모델이 옮긴 줄에 있는 칸. "(계산)" 줄이나 고쳐 적은 줄에서는 줄 이름과 숫자가 함께 나오는 칸을 찾는다."""
    found: list[Filed] = []
    for line in map(_squeeze, lines):
        numbers = set(_DIGITS.findall(line))
        for f in filed:
            digits = _DIGITS.search(f.cell.value).group()
            if digits in numbers and f not in found and all(_squeeze(n).rstrip(":") in line for n in f.row.name):
                found.append(f)
    return found


def _squeeze(text: str) -> str:
    return re.sub(r"\s", "", text)


def _reversed(reason: str, figures: list[Figure]) -> bool:
    """"57억 원에서 56억 원으로 늘었다"처럼 앞뒤의 때나 방향이 값과 맞지 않는지."""
    for a, b in zip(figures, figures[1:]):
        between = reason[a.end : b.start]
        if a.unit != b.unit or not re.match(r"\s*(?:\([^)]*\))?\s*에서", between) or len(between) > 40:
            continue
        times = {(x.when.order, y.when.order) for x in a.cells for y in b.cells if x.when and y.when}
        if times and all(x > y for x, y in times):
            return True
        first, last = _size(a), _size(b)
        after = reason[b.end : b.end + 25]
        if _NOT.search(after):
            continue
        up, down = _UP.search(after), _DOWN.search(after)
        if up and not down and last < first or down and not up and last > first:
            return True
    return False


def _size(figure: Figure) -> Decimal:
    sizes = {f.won if figure.unit == "원" else f.cell.number for f in figure.cells} - {None}
    return sizes.pop() if len(sizes) == 1 else figure.value


def _quarters(reason, said, near, done):
    """숫자를 적지 않은 까닭의 때. 옮긴 칸에 한 해 값만 있는데 "2025년 3분기"라고 적으면 "2025년"으로 고친다."""
    edits = []
    for m in said:
        there = {f.when for f in near if f.when and (f.when.order - 1) // 12 == int(m["year"])}
        if m["quarter"] and not _SAME_SPAN.match(reason, m.end()) and m.start() not in done and len(there) == 1 and not any(_fits(m, w) for w in there):
            edits.append(_said_as(reason, m, *there))
    return edits


def _whens(reason, figures, said):
    """때를 고칠 자리들. 값의 때가 까닭에 적힌 때와 다르면 None."""
    edits, added = [], set()
    for figure in figures:
        times = {(f.when.order, f.when.length): f.when for f in figure.cells if f.when}
        if not times or not all(f.when for f in figure.cells):
            continue  # 같은 값이 때를 모르는 칸에도 있으면 어느 것인지 모른다
        if any(_fits(m, w) for m in said for w in times.values()):
            continue
        if len(times) > 1:
            continue
        [when] = times.values()
        if not said:
            if when not in added:  # 때가 하나면 한 번만 적는다
                edits.append((figure.end, figure.end, f"({label_of(when)})"))
                added.add(when)
            continue
        loose = [m for m in said if _loosely(m, when)]
        if not loose:
            if not _BEFORE.search(reason) and not all("일" in m.group() or m["dotted"] for m in said):
                return None
            # "4월 1일 최대주주가 바뀌었고 185만 주를 가졌다"의 날은 값의 때가 아니다. 5월 20일의 계약이면 1~9월은 적지 않는다
            within = any(0 <= when.order - int(m["year"]) * 12 - _month_of(m) < when.length for m in said)
            if not figure.told and not within and not _BEFORE.search(reason):
                edits.append((figure.end, figure.end, f"({label_of(when)})"))
            continue
        m = ([m for m in loose if m.start() < figure.start] or loose)[-1]
        if _SAME_SPAN.match(reason, m.end()):  # "2022년 같은 기간", "2026년 3분기 (1~9월)"
            continue
        edits.append(_said_as(reason, m, when))
    return edits


def _said_as(reason: str, m: re.Match, when: When) -> tuple[int, int, str]:
    """때를 적은 말을 바꾸고 뒤의 조사를 맞춘다. "3분기는"은 "1~9월은"이 된다."""
    label, end = label_of(when), m.end()
    if not _JOINED.match(reason, end):
        return m.start(), end, label + " "
    particle = _PARTICLE.match(reason, end)
    if particle and particle[1] in _AFTER_GI:
        return m.start(), particle.end(), label + _AFTER_GI[particle[1]]
    if particle and particle[1] in ("로", "으로"):
        return m.start(), particle.end(), label + ("으로" if label.endswith("년") else "로")
    return m.start(), end, label


def _month_of(m: re.Match) -> int:
    """때를 적은 말이 끝나는 달. 해만 적었으면 0."""
    if m["quarter"]:
        return int(m["quarter"]) * 3
    return int(m["month"] or m["dotted"] or 0) or (6 if m["half"] else 12 if m["end"] else 0)


def _loosely(m: re.Match, when: When) -> bool:
    """"2026년"이라고만 적었는데 1~9월의 값이거나, "3분기"라고 적었는데 아홉 달 값이다."""
    year, month = (when.order - 1) // 12, (when.order - 1) % 12 + 1
    return int(m["year"]) == year and _month_of(m) in (0, month)


def _fits(m: re.Match, when: When) -> bool:
    year, month = (when.order - 1) // 12, (when.order - 1) % 12 + 1
    if int(m["year"]) != year:
        return False
    if m["quarter"] and not m["so_far"] and when.length > 3:
        return False
    return (_month_of(m) or 12) == month


def label_of(when: When) -> str:
    """"2026년 1~9월"이나 "2026년 9월 말"."""
    year, month = (when.order - 1) // 12, (when.order - 1) % 12 + 1
    if when.label and "사업연도" not in when.label:
        return when.label
    if not when.length:
        return f"{year}년 말" if month == 12 else f"{year}년 {month}월 말"
    if when.length == 12 and month == 12:
        return f"{year}년"
    first = month - when.length + 1
    if first < 1:
        return f"{year - 1}년 {first + 12}월~{year}년 {month}월"
    return f"{year}년 {month}월" if first == month else f"{year}년 {first}~{month}월"


def _rewrite(lines: list[str], quote: str, reason: str, filed: list[Filed]) -> str:
    """공시의 줄로 쓴 까닭. 표의 줄이 아니면 옮긴 글을 그대로 보여 준다."""
    near = _copied(lines, filed)
    if near:
        return _from_cells(near, quote, reason)
    words = _pairs(quote)
    texts = [x.strip() for x in lines if len(x.strip()) > 9 and not _ASIDE.match(x.strip())]
    told = [read_amount(m["number"]) for m in _FIGURE.finditer(reason) if m["unit"] not in ("년", "월", "일", "분기", "기")]

    def fit(text: str) -> float:
        filed = {plain(d).scaleb(power) for d in _DIGITS.findall(text) for power in (0, 3, 6)}
        meant = any(value and rounded(filed, value, step) for value, step in told)
        return len(_pairs(text) & words) / (len(_pairs(text)) + 10) + 0.3 * meant

    text = max(texts, key=fit, default="")
    if text:
        text = text if len(text) <= MOST_LETTERS else text[:MOST_LETTERS].rsplit(" ", 1)[0] + " …"
        return f"공시에는 이렇게 적혀 있습니다. “{text}”"
    return ""


def _from_cells(near: list[Filed], quote: str, reason: str) -> str:
    wanted, said = _pairs(quote), list(_WHEN.finditer(quote))
    told = {plain(n) for n in _DIGITS.findall(reason)}

    share = bool(_PART_OF.search(quote))

    def named(f: Filed) -> float:
        names = _pairs(" ".join([*f.row.name, *f.cell.what]))
        return len(names & wanted) / (len(names) + 3)

    def fit(f: Filed) -> tuple:
        meant = any(_same_digits(n, f.cell.number) for n in told if n > 9)
        timely = bool(f.when) and any(_loosely(m, f.when) for m in said)
        return (named(f) + 0.3 * meant, timely, f.when.order if f.when else 0)

    best = max(near, key=fit)
    close = [
        f for f in near
        if (f.percent, f.won is None) == (best.percent, best.won is None)
        and (named(f) >= named(best) / 2 or share and f.row.total)
    ]
    # 줄을 견주는 표도 있고(제품마다 한 줄), 칸을 견주는 표도 있다(벌크선과 LNG선이 한 줄에)
    same = max(
        ([f for f in close if f.cell.what == best.cell.what], [f for f in close if f.row.name == best.row.name]),
        key=lambda some: sum(sorted({(f.row.name, f.cell.what): fit(f)[0] for f in some}.values())[-2:]),
    )
    if not (_MOVES.search(quote) or _BEFORE.search(quote) or len(said) > 1):  # 바뀐 것을 말하지 않으면 한 때의 값만 적는다
        same = [f for f in same if f.when == best.when] or same
    same = sorted(same, key=fit, reverse=True)[:MOST]
    same.sort(key=lambda f: f.place)  # 공시에 나온 차례대로
    groups: dict[tuple, list[Filed]] = {}
    for f in same:
        groups.setdefault((*f.row.name, *f.cell.what), []).append(f)
    parts: dict[str, tuple] = {}  # 같은 값을 다른 이름으로 되풀이하지 않는다
    for names, cells in groups.items():
        cells.sort(key=lambda f: f.when.order if f.when else 0)
        if any(f.when for f in cells):
            cells = list({f.when.order: f for f in cells if f.when}.values())
        values = dict.fromkeys(shown_value(f) + (f"({label_of(f.when)})" if f.when else "") for f in cells)
        name, shown = " ".join(dict.fromkeys(n.strip(" :") for n in names)), ", ".join(values)
        parts[shown] = max(parts.get(shown, (0, "")), (named(cells[0]), name))
    return "공시에는 이렇게 적혀 있습니다. " + "; ".join(f"{name}: {shown}" for shown, (_, name) in parts.items())


def _money(amount: Decimal) -> str:
    """100억 원보다 작으면 "5.05억 원", "2,688만 원"처럼 앞의 세 자리까지는 보이게 적는다."""
    size = abs(amount)
    if size >= 10**10 or size < 10**4:
        return won(int(amount))
    if size >= 10**8:
        return f"{(amount / 10**8).quantize(Decimal('0.01')).normalize():,f}억 원"
    return f"{(amount / 10**4).quantize(Decimal(1)):,f}만 원"


def shown_value(f: Filed) -> str:
    if f.won is not None:
        return _money(f.won)
    if f.percent and "%" not in f.cell.value:
        return f"{f.cell.value}%"
    counter = next((unit for name, unit in _COUNTERS if name.search(" ".join([*f.row.name, *f.cell.what]))), "")
    return f.cell.value + ("" if re.search(r"[^\d.,]$", f.cell.value) else counter)


def _pairs(text: str) -> set[str]:
    text = re.sub(r"[^가-힣A-Za-z0-9]", "", text).lower()
    return {text[i : i + 2] for i in range(len(text) - 1)}
