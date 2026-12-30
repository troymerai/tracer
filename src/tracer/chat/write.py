"""매출이나 이익이 아닌 질문에 공시를 찾아 글로 답한다.

모델은 찾은 구간에서 줄을 옮기고 짧게 답한다. 답에 적은 숫자나 금액이 근거에 없으면 고쳐 쓰게 하고,
그래도 없으면 답 대신 공시에 적힌 줄을 그대로 보여 준다.
"""

import re

from tracer.llm.client import LLMClient, LLMError
from tracer.llm.schemas import Written
from tracer.pipeline.amounts import made_up, mend, money_in, neat
from tracer.pipeline.verify import show_chunk
from tracer.retrieval.search import Chunk

ANSWER_PROMPT = "answer_v1"
READ = 5  # 한 번에 읽는 구간 수. 답이 없으면 다음 구간을 한 번 더 읽는다
_NONE = re.compile(r"없|않|아니|못|해당\s*사항|(?:=|\|)\s*-\s*(?:[;|]|$)", re.M)  # 표의 "-"도 없다는 뜻이다
_ADDED_UP = re.compile(r"주요 제품|매출 및 수주|생산설비|직원 등의 현황")
_TOTAL = re.compile(r"\s*\[\s*(?:합\s*계|총\s*계|총?\s*매출액?|계|영업수익|수익\(매출액\))\s*\]")
_SENTENCES = re.compile(r"(?<=다\.)\s+")
_CELL = re.compile(r"([^=;\n]*)=\s*([^;\n]+)")  # "제9기(2025년) = 7,318(7,318억 원)"
_YEAR = re.compile(r"(20\d\d)\s*년")
_BIG_NUMBER = re.compile(r"(?<![\d.,])(?:\d{1,3}(?:,\d{3})+|\d{3,})(?:\.\d+)?|(?<![\d.,])\d+\.\d+")
_LINE = 300  # 공시에 적힌 줄을 그대로 보여 줄 때의 길이


def write(
    question: str, search: str, chunks: list[Chunk], llm: LLMClient, fiscal_month: int = 12, part: bool = False,
    asked_years: set[int] = frozenset(),
) -> tuple[str, list[Chunk]]:
    """(답, 근거로 쓴 구간). 답을 찾지 못했거나 믿을 수 없으면 빈 글을 준다.

    part는 "냉동 제품 매출"처럼 회사의 한 부분을 묻는 질문이다. 합계 줄로 답하지 못하게 한다.
    """
    for start in range(0, len(chunks), READ):
        text, used = _write(question, search, chunks[start : start + READ], llm, fiscal_month, part, asked_years)
        if text:
            return text, used
    return "", []


def _write(
    question: str, search: str, chunks: list[Chunk], llm: LLMClient, fiscal_month: int, part: bool, asked_years: set[int]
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
        if years := other_years(answer.answer, asked_years, shown):
            return (
                f"질문은 {_years(asked_years)} 값을 묻는데 answer의 숫자는 {_years(years)} 칸에 적힌 값임. "
                "때가 맞는 칸의 값을 쓴다. 그 칸이 없으면 found를 없음으로 둔다"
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
    text = trusted(answer.answer)[0]
    used = all_sources(text, question, units, [int(e[1:]) - 1 for e in dict.fromkeys(answer.evidence)])
    return neat(text), [chunks[i] for i in used]


def other_years(answer: str, asked: set[int], shown: list[str]) -> set[int]:
    """답의 숫자가 모두 묻지 않은 해의 칸에서 나왔으면 그 해들. 답에 그 해를 밝혔으면 넘긴다."""
    seen: set[int] = set()
    for number in _BIG_NUMBER.findall(_YEAR.sub(" ", answer)) if asked else ():
        for text in shown:
            for head, value in _CELL.findall(text):
                if number in _BIG_NUMBER.findall(value):
                    seen |= {int(y) for y in _YEAR.findall(head)}
    return set() if seen & asked or any(str(y) in answer for y in seen) else seen


def _years(years: set[int]) -> str:
    return ", ".join(f"{y}년" for y in sorted(years))


def all_sources(answer: str, question: str, shown: list[tuple[str, str | None]], used: list[int]) -> list[int]:
    """답의 숫자가 모델이 고른 근거에 없고 함께 읽은 다른 구간에 있으면 그 구간도 근거로 넣는다."""
    def missing(places: list[int]) -> int:
        texts = [shown[i] for i in places]
        amounts = set().union(*(money_in(*t) for t in texts))
        return len(made_up(answer, "\n".join([question, *(t for t, _ in texts)]), amounts))

    left = missing(used)
    for i in range(len(shown)):
        if left and i not in used and (now := missing([*used, i])) < left:
            used, left = [*used, i], now
    return used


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
