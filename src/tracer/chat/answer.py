"""공시에 대한 질문에 답한다.

모델은 질문이 무엇을 묻는지만 정리한다. 답에 들어가는 숫자와 계산식은 코드가 넣는다.
대화는 저장하지 않고, 이어 묻기에 필요한 직전 질문의 항목과 기간만 주고받는다.
"""

from dataclasses import dataclass

from pydantic import BaseModel

from tracer.facts.calc import RATIOS, Answer, Calculator, NotFound, Period, parse_period
from tracer.facts.compare import Target, look_up
from tracer.llm.client import LLMClient
from tracer.llm.schemas import Question
from tracer.retrieval.search import Searcher

QUESTION_PROMPT = "question_v1"
SHOWN = 3


class Subject(BaseModel):
    """직전에 답한 수치 질문. 기간은 2026Q3누적 꼴로 적는다."""

    item: str
    metric: str
    period: str
    basis: str


@dataclass(frozen=True)
class Reply:
    text: str
    detail: str = ""
    formula: str = ""
    evidence: tuple[str, ...] = ()  # 구간 ID
    subject: Subject | None = None  # 다음 질문에 다시 보낼 것
    passages: bool = False  # 답 대신 관련 구간만 보여 줄 때
    search: str = ""


@dataclass(frozen=True)
class Company:
    name: str
    latest: str  # 가장 최근 정기보고서의 기간. 2026.09


def ask(
    question: str,
    previous: Subject | None,
    company: Company,
    calc: Calculator,
    searcher: Searcher,
    llm: LLMClient,
) -> Reply:
    latest = _latest_period(company.latest)
    before = (
        f"{previous.period} {previous.basis} {previous.item} {previous.metric}"
        if previous
        else "없음"
    )
    day = calc.as_of
    user = (
        f"<회사>{company.name}</회사>\n<오늘>{day[:4]}-{day[4:6]}-{day[6:]}</오늘>\n"
        f"<최근 보고서>{period_code(latest)}</최근 보고서>\n<직전>{before}</직전>\n"
        f"<질문>\n{question}\n</질문>"
    )
    parsed = llm.ask(QUESTION_PROMPT, user, Question, _check)

    if parsed.kind == "투자 의견":
        return Reply(
            "매수나 매도 의견은 드리지 않습니다.", "공시에 적힌 내용만 찾아 드립니다.",
            subject=previous,
        )
    if parsed.kind == "다른 회사":
        return Reply(
            f"지금은 {company.name} 공시만 보고 있습니다.",
            "다른 회사는 위에서 회사를 바꾼 뒤 물어봐 주세요.",
            subject=previous,
        )
    if parsed.kind == "서술":
        return _passages(question, parsed.search or "", previous, searcher)
    item = parsed.item or (previous.item if previous else None)
    if parsed.kind == "불분명" or not item:
        return Reply(
            "무엇을 묻는지 알기 어렵습니다.",
            "\"3분기 영업이익은?\"처럼 항목과 기간을 적어 주세요.",
            subject=previous,
        )

    metric = parsed.metric or (previous.metric if previous and not parsed.item else "금액")
    if item in RATIOS:
        metric = "비율"
    elif metric == "비율":
        metric = "금액"
    basis = parsed.basis or (previous.basis if previous else "연결")
    if parsed.period:
        period = parse_period(parsed.period)
    else:
        period = parse_period(previous.period) if previous else latest
    subject = Subject(item=item, metric=metric, period=period_code(period), basis=basis)
    return _number(calc, subject, period, assumed=not (parsed.period or previous))


def _check(answer: Question) -> str:
    if answer.period:
        try:
            parse_period(answer.period)
        except ValueError:
            return f"period 형식이 다름: {answer.period}"
    return ""


def _number(calc: Calculator, subject: Subject, period: Period, assumed: bool) -> Reply:
    target = Target(
        subject.item, subject.metric, period, "OFS" if subject.basis == "별도" else "CFS"
    )
    try:
        answer = look_up(calc, target)
    except NotFound as error:
        return Reply("받아 둔 공시에서 그 값을 찾지 못했습니다.", str(error), subject=subject)
    notes = list(answer.notes)
    if assumed:
        notes.insert(0, "기간을 말하지 않아 가장 최근 보고서로 답했습니다.")
    return Reply(
        _sentence(answer, subject),
        " ".join(n if n.endswith(".") else f"{n}." for n in notes),
        answer.formula,
        tuple(f.span_id for f in answer.facts if f.span_id),
        subject,
    )


def _sentence(answer: Answer, subject: Subject) -> str:
    # 자산, 부채, 자본은 기간이 아니라 그 분기 말의 값이다.
    at_end = all(f.period_type == "기준일" for f in answer.facts)
    period = answer.period
    when = f"{period.year}년 {period.quarter}분기 말" if at_end else str(period)
    head = f"{when} {subject.basis} {with_topic(subject.item)}"
    if subject.metric == "증가율":
        head += " 전년 같은 기간보다"
        if answer.value is None:
            return f"{when} {subject.basis} {with_topic(subject.item)} 전년과 비교해 {answer.status}입니다."
        change = f"{abs(answer.value):,.1f}%"
        turned = f" ({answer.status})" if answer.status else ""
        return f"{head} {change} {'늘었습니다' if answer.value >= 0 else '줄었습니다'}{turned}."
    if answer.value is None:
        return f"{with_topic(subject.item)} 계산하지 않았습니다. {answer.status}."
    if answer.unit == "%":
        return f"{head} {answer.value:,.2f}%입니다."
    return f"{head} {won(answer.value)}입니다."


def _passages(question: str, search: str, previous: Subject | None, searcher: Searcher) -> Reply:
    chunks = searcher.search(f"{question} {search}", SHOWN)
    if not chunks:
        return Reply("공시에서 관련된 내용을 찾지 못했습니다.", subject=previous)
    return Reply(
        "관련 있어 보이는 공시 구간입니다.",
        "아직 글로 된 답은 쓰지 않습니다. 원문에서 확인해 주세요.",
        evidence=tuple(c.span_id for c in chunks),
        subject=previous,
        passages=True,
        search=search,
    )


def _latest_period(text: str) -> Period:
    year, month = map(int, text.split("."))
    quarter = month // 3
    return Period(year, quarter, quarter == 4)


def period_code(period: Period) -> str:
    if period.quarter == 4 and period.cumulative:
        return str(period.year)
    return f"{period.year}Q{period.quarter}{'누적' if period.cumulative else ''}"


def won(value: int) -> str:
    """읽기 쉬운 금액. 정확한 값은 계산식에 원 단위로 나온다."""
    sign, size = "-" if value < 0 else "", abs(value)
    if size < 10**8:
        return f"{sign}{size:,}원"
    if size < 10**10:
        return f"{sign}{size / 10**8:,.1f}억 원"
    eok = (size + 5 * 10**7) // 10**8
    jo, rest = divmod(eok, 10**4)
    if not jo:
        return f"{sign}{eok:,}억 원"
    return f"{sign}{jo:,}조{f' {rest:,}억' if rest else ''} 원"


def with_topic(word: str) -> str:
    """받침에 맞춰 은/는을 붙인다."""
    code = ord(word[-1]) - 0xAC00
    has_final = 0 <= code < 11172 and code % 28 != 0
    return word + ("은" if has_final else "는")
