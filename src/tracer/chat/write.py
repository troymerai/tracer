"""매출이나 이익이 아닌 질문에 공시를 찾아 글로 답한다.

모델은 찾은 구간에서 줄을 옮기고 짧게 답한다. 답에 적은 숫자나 금액이 근거에 없으면 고쳐 쓰게 하고,
그래도 없으면 답 대신 공시에 적힌 줄을 그대로 보여 준다.
"""

import re
from decimal import ROUND_HALF_UP, Decimal

from tracer.facts.compare import won
from tracer.llm.client import LLMClient, LLMError
from tracer.llm.schemas import Written
from tracer.pipeline.local import stray_chinese
from tracer.pipeline.verify import show_chunk
from tracer.retrieval.search import Chunk

ANSWER_PROMPT = "answer_v1"
READ = 5  # 한 번에 읽는 구간 수. 답이 없으면 다음 구간을 한 번 더 읽는다
_DIGITS = re.compile(r"\d[\d,]*(?:\.\d+)?")
_SCALES = {
    "조": 12, "천억": 11, "백억": 10, "십억": 9, "억": 8, "천만": 7, "백만": 6, "만": 4, "천": 3, "": 0,
}
_PART = r"\d[\d,]*(?:\.\d+)?\s*(?:조|[천백십]?억|천만|백만|만|천)?"
_NUMBER = re.compile(rf"{_PART}(?:\s*{_PART})*(?P<won>\s*원)?")
_EACH = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(조|[천백십]?억|천만|백만|만|천)?")
_TABLE_UNIT = re.compile(r"\s*(천|만|백만|억)?\s*원")
_UNREAD = re.compile(r"(\d[\d,]*)\s*(천|백만)\s*원")
_DATE = re.compile(r"(20\d\d)\s*년(?:\s*(?:(?:\d{1,2}\s*월?\s*[~∼-]\s*)?(\d{1,2})\s*월(?:\s*(\d{1,2})\s*일)?|([1-4])\s*분기))?")
_NONE = re.compile(r"없|않|아니|못|해당\s*사항|(?:=|\|)\s*-\s*(?:[;|]|$)", re.M)  # 표의 "-"도 없다는 뜻이다
_ADDED_UP = re.compile(r"주요 제품|매출 및 수주|생산설비|직원 등의 현황")
_TOTAL = re.compile(r"\s*\[\s*(?:합\s*계|총\s*계|총?\s*매출액?|계|영업수익|수익\(매출액\))\s*\]")
_SENTENCES = re.compile(r"(?<=다\.)\s+")
_LINE = 300  # 공시에 적힌 줄을 그대로 보여 줄 때의 길이
# 모델이 "2026 년 3 월", "( 주)"처럼 띄어 쓰는 버릇
_GAP = re.compile(
    r"(?<=\d) (?=(?:년|월|일|분기|반기|개월|명|건|개|주|원|조|억|천|만|백만|배|톤|장|대|곳|위|심|상(?!장)|차|호|기|회|세|시간|%))"
)

# "84% 를", "(주) 입니다", "3S 의"
_LOOSE = re.compile(
    r"(?<=[\d%)A-Za-z]) (?=(?:입니다|이며|이고|으로|에서|에게|부터|까지|[은는이가을를의에로와과도])(?:[\s.,]|$))"
)
_LONG_EOK = re.compile(r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?)\s*억\s*원")


def write(
    question: str, search: str, chunks: list[Chunk], llm: LLMClient, fiscal_month: int = 12, part: bool = False
) -> tuple[str, list[Chunk]]:
    """(답, 근거로 쓴 구간). 답을 찾지 못했거나 믿을 수 없으면 빈 글을 준다.

    part는 "냉동 제품 매출"처럼 회사의 한 부분을 묻는 질문이다. 합계 줄로 답하지 못하게 한다.
    """
    for start in range(0, len(chunks), READ):
        text, used = _write(question, search, chunks[start : start + READ], llm, fiscal_month, part)
        if text:
            return text, used
    return "", []


def _write(
    question: str, search: str, chunks: list[Chunk], llm: LLMClient, fiscal_month: int, part: bool
) -> tuple[str, list[Chunk]]:
    # "억 원"을 붙이면 표의 금액 옆에 억 원으로 푼 값이 함께 나온다.
    shown = [as_shown(c, question, search, fiscal_month) for c in chunks]
    units = [(text, c.unit) for text, c in zip(shown, chunks, strict=True)]
    names = {f"E{i}" for i in range(1, len(chunks) + 1)}
    amounts = set().union(*(money_in(text, unit) for text, unit in units))
    lines: list[str] = []
    written = "\n".join([*shown, question])

    def trusted(answer: str) -> tuple[str, list[str]]:
        """(믿을 수 있는 문장들, 첫 문장의 틀린 숫자). 뒤에 덧붙인 문장의 숫자가 틀리면 그 문장만 뺀다."""
        first, *rest = _SENTENCES.split(mend(answer.strip(), units, amounts))
        if made := made_up(first, written, amounts):
            return "", made
        return " ".join([first, *(s for s in rest if not made_up(s, written, amounts))]), []

    def check(answer: Written) -> str:
        numbers = [line for line in answer.lines if re.search(r"\d", line)]
        if part and answer.found == "있음" and numbers and all(_TOTAL.match(line) for line in numbers):
            return "질문은 회사 전체가 아니라 한 부분의 값을 묻는데 합계 줄만 옮김. 물은 것이 적힌 줄을 옮긴다. 없으면 found를 없음으로 둔다"
        lines.extend(answer.lines)
        if answer.found == "없음":
            return ""
        if not answer.answer.strip():
            return "found가 있음인데 answer가 비어 있음"
        if not answer.evidence or not set(answer.evidence) <= names:
            return "근거 번호가 없거나 주지 않은 번호를 씀"
        if _NONE.search(answer.answer) and not _NONE.search("\n".join(answer.lines)):
            return "근거에 없다고 적힌 줄이 없는데 없다고 답함. 물은 일이 근거에 나오지 않으면 found를 없음으로 둔다"
        if made := trusted(answer.answer)[1]:
            return (
                f"answer의 숫자나 금액이 근거와 다름: {', '.join(made)}. "
                "근거에 적힌 글자를 그대로 옮긴다. 괄호 안에 억 원으로 푼 값이 있으면 그 값을 쓴다"
            )
        return ""

    evidence = "\n\n".join(f"[E{i}] {text}" for i, text in enumerate(shown, 1))
    ask = f"<질문>\n{question}\n</질문>\n<근거>\n{evidence}\n</근거>"
    try:
        answer = llm.ask(ANSWER_PROMPT, ask, Written, check)
    except LLMError:
        for line in sorted(lines, key=len, reverse=True):
            for text, chunk in zip(shown, chunks, strict=True):
                if filed := as_filed(line, text):
                    return f'공시에는 이렇게 적혀 있습니다. "{filed[:_LINE]}"', [chunk]
        return "", []
    if answer.found == "없음":
        return "", []
    return neat(trusted(answer.answer)[0]), [chunks[int(e[1:]) - 1] for e in dict.fromkeys(answer.evidence)]


def as_shown(chunk: Chunk, question: str, search: str, fiscal_month: int) -> str:
    """모델에게 보여 주는 구간의 글."""
    return _with_span(show_chunk(chunk, f"{question} {search} 억 원"), chunk, fiscal_month)


def _with_span(text: str, chunk: Chunk, fiscal_month: int) -> str:
    """때가 적혀 있지 않은 분기보고서의 매출 표에 언제 값인지 붙인다. 석 달 값으로 읽는 일이 있다."""
    span = part_year(chunk.report_name, fiscal_month)
    if not (span and chunk.table and _ADDED_UP.search(chunk.toc)) or re.search(r"20\d\d년 \d", text):
        return text
    return f"{text}\n이 표의 매출, 생산, 급여는 {span}에 더한 값이다."


def part_year(report_name: str, fiscal_month: int) -> str:
    """분기보고서와 반기보고서의 매출, 생산, 급여는 석 달이 아니라 사업연도 첫 달부터 더한 값이다."""
    found = re.search(r"(?:분기|반기)보고서 \((\d{4})\.(\d\d)\)", report_name)
    if not found:
        return ""
    year, month, first = int(found[1]), int(found[2]), fiscal_month % 12 + 1
    return f"{year}년 {first}~{month}월" if first <= month else f"{year - 1}년 {first}월~{year}년 {month}월"


def as_filed(line: str, text: str) -> str:
    """모델이 옮긴 줄을 근거에서 찾아 적힌 그대로 준다. 띄어쓰기는 다를 수 있다."""
    letters = re.sub(r"\s", "", line)
    found = re.search(r"\s*".join(map(re.escape, letters)), text) if letters else None
    return " ".join(found.group().split()) if found else ""


def mend(answer: str, shown: list[tuple[str, str | None]], amounts: set[Decimal]) -> str:
    """단위만 틀린 금액을 고친다. 백만원 표의 780,171을 "780,171억 원"으로 옮기는 일이 잦다.

    shown은 근거의 글과 표의 단위. 그 숫자가 한 가지 금액으로만 읽힐 때 고친다.
    """
    def fix(match: re.Match) -> str:
        digits = match[1]
        if _rounded(amounts, *_total(match[0])):
            return match[0]
        meant = set()
        for text, unit in shown:
            table = _TABLE_UNIT.match(unit or "")
            for place in re.finditer(rf"(?<![\d,.]){re.escape(digits)}(?![\d,]|\.\d)(?:\(([\d,.]+)(억|만) 원\))?", text):
                if place[1]:
                    meant.add(won(int(_plain(place[1]).scaleb(_SCALES[place[2]]))))
                elif table and table[1]:
                    meant.add(won(int(_plain(digits).scaleb(_SCALES[table[1]]))))
                else:
                    return match[0]
        return meant.pop() if len(meant) == 1 else match[0]

    return re.sub(r"(?<![\d,.])(\d{1,3}(?:,\d{3})+)\s*(?:조|[천백십]?억|천만|백만|만|천)\s*원", fix, answer)


def neat(text: str) -> str:
    """띄어쓰기를 고치고, 읽기 힘든 금액을 푼다. "35,474,748천원"은 "355억 원"이다."""
    text = _GAP.sub("", text.strip()).replace("( ", "(").replace(" )", ")")
    text = _LOOSE.sub("", text)
    text = _LONG_EOK.sub(
        lambda m: won(int(_plain(m[1]).scaleb(8))) if _plain(m[1]) >= 10**4 else m[0], text
    )
    return _UNREAD.sub(lambda m: won(int(m[1].replace(",", "")) * 10 ** _SCALES[m[2]]), text)


def money_in(text: str, unit: str | None) -> set[Decimal]:
    """근거에 나오는 금액(원). 표의 숫자는 표의 단위로 읽는다."""
    found = {total for m in _NUMBER.finditer(text) if m["won"] and (total := _total(m.group())[0]) is not None}
    if table := _TABLE_UNIT.match(unit or ""):
        found |= {_plain(n).scaleb(_SCALES[table[1] or ""]) for n in _DIGITS.findall(text)}
    return found


def made_up(answer: str, evidence: str, amounts: set[Decimal]) -> list[str]:
    """답에 적힌 숫자와 한자 가운데 근거에 없는 것. 금액은 단위까지 맞아야 한다."""
    written = {_plain(n) for n in _DIGITS.findall(evidence)}
    found = [m.group().strip() for m in _DATE.finditer(answer) if not _dated(m, evidence)]
    answer = _DATE.sub(" ", answer)
    for match in _NUMBER.finditer(answer):
        total, step = _total(match.group())
        if total is None:
            found.append(match.group().strip())
            continue
        scaled = step >= 1000 and any(s for _, s in _EACH.findall(match.group()))
        if match["won"] and scaled:
            same = _rounded(amounts, total, step)
        elif scaled:  # "330만 명"은 330(만 명)이거나 3,300,000이다
            same = _rounded(written, total, step) or all(_plain(n) in written for n, _ in _EACH.findall(match.group()))
        else:
            same = all(_plain(n) in written for n in _DIGITS.findall(match.group()))
        if not same:
            found.append(match.group().strip())
    return found + stray_chinese(answer, evidence)


def _dated(said: re.Match, evidence: str) -> bool:
    """답에 적은 때가 근거에 있는가. "2026년 9월"은 "2026.09"나 "20260930"으로도 적힌다."""
    year, month, day, quarter = said.groups()
    if quarter:
        month = str(int(quarter) * 3)
    if not month:
        return year in evidence
    end = rf"[.\-년\s]*0?{int(day)}(?!\d)" if day else ""
    return bool(re.search(rf"{year}\s*[.\-년]?\s*(?:\d{{1,2}}\s*월?\s*[~∼-]\s*)?0?{int(month)}(?!\d(?!\d)){'[.월-]?' if day else ''}{end}", evidence))


def _rounded(values: set[Decimal], total: Decimal, step: Decimal) -> bool:
    return any((v / step).quantize(Decimal(1), ROUND_HALF_UP) * step == total for v in values)


def _total(text: str) -> tuple[Decimal | None, Decimal]:
    """(값, 가장 작은 자리). "4억 6천 2만"처럼 단위가 뒤섞여 있으면 값이 None이다."""
    total, last, step = Decimal(0), None, Decimal(1)
    for digits, scale in _EACH.findall(text):
        power = _SCALES[scale]
        if last is not None and power >= last:
            return (None, step) if scale or last else (Decimal(0), Decimal(1))
        last, number = power, digits.replace(",", "")
        total += Decimal(number).scaleb(power)
        step = Decimal(1).scaleb(power - len(number.partition(".")[2]))
    return total, step


def _plain(number: str) -> Decimal:
    return Decimal(number.replace(",", ""))
