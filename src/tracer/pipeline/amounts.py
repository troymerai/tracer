"""글에 적힌 숫자와 금액이 근거에도 있는지 보고, 단위만 틀린 금액을 고친다."""

import re
from decimal import ROUND_HALF_UP, Decimal

from tracer.facts.compare import won
from tracer.pipeline.local import close_gaps, stray_chinese

_DIGITS = re.compile(r"\d[\d,]*(?:\.\d+)?")
SCALES = {
    "조": 12, "천억": 11, "백억": 10, "십억": 9, "억": 8, "천만": 7, "백만": 6, "만": 4, "천": 3, "": 0,
}
_PART = r"\d[\d,]*(?:\.\d+)?\s*(?:조|[천백십]?억|천만|백만|만|천)?"
_NUMBER = re.compile(rf"{_PART}(?:\s*{_PART})*(?P<won>\s*원)?")
_EACH = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(조|[천백십]?억|천만|백만|만|천)?")
TABLE_UNIT = re.compile(r"\s*(천|만|백만|억)?\s*원")
_DATE = re.compile(r"(20\d\d)\s*년(?:\s*(?:(?:\d{1,2}\s*월?\s*[~∼-]\s*)?(\d{1,2})\s*월(?:\s*(\d{1,2})\s*일)?|([1-4])\s*분기))?")
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%(?!\s*[pP포])|퍼센트(?!\s*포인트))")
_HOW_MANY = re.compile(r"(?<![\d.,])\d{1,2}\s*(?:개|곳|가지|종)(?!\s*[월년])")  # "사업부는 2개로 나뉘며"
_ALL = re.compile(r"\s*(?:합\s*계|총\s*계|총\s*매출액?|계)\s*(?:\||$)")
_UNREAD = re.compile(r"(\d[\d,]*)\s*(천|백만)\s*원")
_MONEY = r"\d[\d,]*(?:\.\d+)?\s*(?:(?:조|억|만|백만|천)\s*)?원"
_TWICE = re.compile(rf"(?<![\d,.])({_MONEY})\s*\(\s*(?:약\s*)?({_MONEY})\s*\)")
_LONG_EOK = re.compile(r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?)\s*억\s*원")


def money_in(text: str, unit: str | None) -> set[Decimal]:
    """근거에 나오는 금액(원). 표의 숫자는 표의 단위로 읽는다."""
    found = {total for m in _NUMBER.finditer(text) if m["won"] and (total := read_amount(m.group())[0]) is not None}
    if table := TABLE_UNIT.match(unit or ""):
        found |= {plain(n).scaleb(SCALES[table[1] or ""]) for n in _DIGITS.findall(text)}
    return found


def made_up(answer: str, evidence: str, amounts: set[Decimal]) -> list[str]:
    """답에 적힌 숫자와 한자 가운데 근거에 없는 것. 금액은 단위까지 맞아야 한다."""
    written = {plain(n) for n in _DIGITS.findall(evidence)}
    found = [m.group().strip() for m in _DATE.finditer(answer) if not _dated(m, evidence)]
    answer = _DATE.sub(" ", answer)
    for match in _NUMBER.finditer(answer):
        total, step = read_amount(match.group())
        if total is None:
            found.append(match.group().strip())
            continue
        scaled = step >= 1000 and any(s for _, s in _EACH.findall(match.group()))
        if match["won"] and scaled:
            same = rounded(amounts, total, step)
        elif scaled:  # "330만 명"은 330(만 명)이거나 3,300,000이다
            same = rounded(written, total, step) or all(plain(n) in written for n, _ in _EACH.findall(match.group()))
        else:
            same = all(plain(n) in written for n in _DIGITS.findall(match.group()))
        if not same:
            found.append(match.group().strip())
    return found + stray_chinese(answer, evidence)


def _dated(said: re.Match, evidence: str) -> bool:
    """답에 적은 때가 근거에 있는가. "2026년 9월"은 "2026.09"나 "20260930"으로도 적힌다."""
    year, month, day, quarter = said.groups()
    if quarter:
        if re.search(rf"{year}\s*년도?\s*{quarter}\s*분기", evidence):
            return True
        month = str(int(quarter) * 3)
    if not month:
        return year in evidence
    end = rf"[.\-년\s]*0?{int(day)}(?!\d)" if day else ""
    return bool(re.search(rf"{year}\s*[.\-년]?\s*(?:\d{{1,2}}\s*월?\s*[~∼-]\s*)?0?{int(month)}(?!\d(?!\d)){'[.월-]?' if day else ''}{end}", evidence))


def rounded(values: set[Decimal], total: Decimal, step: Decimal) -> bool:
    return any((v / step).quantize(Decimal(1), ROUND_HALF_UP) * step == total for v in values)


def read_amount(text: str) -> tuple[Decimal | None, Decimal]:
    """(값, 가장 작은 자리). "4억 6천 2만"처럼 단위가 뒤섞여 있으면 값이 None이다."""
    total, last, step = Decimal(0), None, Decimal(1)
    for digits, scale in _EACH.findall(text):
        power = SCALES[scale]
        if last is not None and power >= last:
            return (None, step) if scale or last else (Decimal(0), Decimal(1))
        last, number = power, digits.replace(",", "")
        total += Decimal(number).scaleb(power)
        step = Decimal(1).scaleb(power - len(number.partition(".")[2]))
    return total, step


def plain(number: str) -> Decimal:
    return Decimal(number.replace(",", ""))


def is_filed(quote: str, sources: list[tuple[str, str | None]]) -> bool:
    """주장에 적힌 숫자가 모두 근거에 있는가. 표에서 합계로 나눈 비중도 있는 것으로 본다. 숫자가 없으면 아니다.

    sources는 근거의 글과 표의 단위.
    """
    shares = {share for text, _ in sources for share in shares_in(text)}

    def shown(match: re.Match) -> bool:
        number = Decimal(match[1])
        return rounded(shares, number, Decimal(1).scaleb(number.as_tuple().exponent))

    quote = _HOW_MANY.sub(" ", quote)
    left = _PERCENT.sub(lambda m: " " if shown(m) else m.group(), quote)
    if not _DIGITS.search(_DATE.sub(" ", quote)):
        return False
    return not made_up(left, "\n".join(t for t, _ in sources), set().union(*(money_in(*s) for s in sources)))


def shares_in(table: str) -> set[Decimal]:
    """표의 각 숫자를 같은 열의 합계로 나눈 값(%)."""
    rows = [[cell.strip() for cell in line.split("|")] for line in table.split("\n") if "|" in line]
    totals = [row for row in rows if _ALL.match(row[0])]
    if not totals:
        return set()
    found = set()
    whole = totals[-1][::-1]  # 앞 칸이 합쳐진 줄이 있어 뒤에서부터 맞춘다
    for row in rows:
        for cell, total in zip(row[::-1], whole):
            if _DIGITS.fullmatch(cell) and _DIGITS.fullmatch(total) and plain(total):
                found.add(plain(cell) / plain(total) * 100)
    return found


def mend(answer: str, shown: list[tuple[str, str | None]], amounts: set[Decimal]) -> str:
    """단위만 틀린 금액을 고친다. 백만원 표의 780,171을 "780,171억 원"으로 옮기는 일이 잦다.

    shown은 근거의 글과 표의 단위. 그 숫자가 한 가지 금액으로만 읽힐 때 고친다.
    """
    def fix(match: re.Match) -> str:
        digits = match[1]
        if rounded(amounts, *read_amount(match[0])):
            return match[0]
        meant = set()
        for text, unit in shown:
            table = TABLE_UNIT.match(unit or "")
            for place in re.finditer(rf"(?<![\d,.]){re.escape(digits)}(?![\d,]|\.\d)(?:\(([\d,.]+)(억|만) 원\))?", text):
                if place[1]:
                    meant.add(won(int(plain(place[1]).scaleb(SCALES[place[2]]))))
                elif table and table[1]:
                    meant.add(won(int(plain(digits).scaleb(SCALES[table[1]]))))
                else:
                    return match[0]
        return meant.pop() if len(meant) == 1 else match[0]

    answer = re.sub(r"(?<![\d,.])(\d{1,3}(?:,\d{3})+)\s*(?:조|[천백십]?억|천만|백만|만|천)\s*원", fix, answer)
    return once(answer)


def once(text: str) -> str:
    return _TWICE.sub(_once, text)


def _once(match: re.Match) -> str:
    """"202.39억 원 (2,023,890,000원)"처럼 두 번 적은 금액. 서로 다르면 원까지 적은 쪽을 쓴다."""
    (first, step), (second, exact) = read_amount(match[1]), read_amount(match[2])
    if first is None or second is None:
        return match[0]
    if rounded({second}, first, step) or rounded({first}, second, exact):
        return match[1]
    if step == 1:
        return won(int(first))
    return won(int(second)) if exact == 1 else match[0]


def neat(text: str) -> str:
    """띄어쓰기를 고치고, 읽기 힘든 금액을 푼다. "35,474,748천원"은 "355억 원"이다."""
    text = close_gaps(text)
    text = _LONG_EOK.sub(
        lambda m: won(int(plain(m[1]).scaleb(8))) if plain(m[1]) >= 10**4 else m[0], text
    )
    return _UNREAD.sub(lambda m: won(int(m[1].replace(",", "")) * 10 ** SCALES[m[2]]), text)
