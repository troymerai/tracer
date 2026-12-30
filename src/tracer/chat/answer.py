"""공시에 대한 질문에 답한다.

매출이나 이익은 모델이 무엇을 묻는지만 정리하고, 숫자와 계산식은 코드가 넣는다. 그 밖의 질문은
공시에서 찾은 구간을 읽고 글로 답한다 (write).
대화는 저장하지 않고, 이어 묻기에 필요한 직전 질문의 항목과 기간만 주고받는다.
"""

import re
from dataclasses import dataclass

from pydantic import BaseModel

from tracer.chat.question import about_a_part, read_question
from tracer.chat.write import part_year, write
from tracer.facts.calc import RATIOS, Answer, Calculator, NotFound, Period, parse_period
from tracer.facts.compare import Target, look_up, won
from tracer.llm.client import LLMClient
from tracer.llm.schemas import Question
from tracer.pipeline.read import item_name
from tracer.retrieval.search import Chunk, Searcher

QUESTION_PROMPT = "question_v1"
FOUND = 10  # 찾아 두는 구간 수. 앞의 다섯에 답이 없으면 나머지를 읽는다
SHOWN = 3  # 답을 찾지 못했을 때 보여 주는 구간 수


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
    latest = calc.period_ending(company.latest)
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
    known = (previous.item, parse_period(previous.period)) if previous else None
    parsed = read_question(question, known, latest, int(day[:4]), company.name)
    if parsed is None:
        parsed = llm.ask(QUESTION_PROMPT, user, Question, _check)
        if parsed.item in ("영업이익률", "순이익률") and not re.search(r"율|률|%", question):
            parsed = parsed.model_copy(update={"item": item_name(parsed.item.removesuffix("률"))})
        if parsed.kind == "수치" and about_a_part(question, company.name):
            parsed = parsed.model_copy(update={"kind": "서술"})

    if parsed.kind == "투자 의견":
        return Reply(
            "매수나 매도 의견은 드리지 않습니다.", "공시에 적힌 내용만 찾아 드립니다.",
            subject=previous,
        )
    # 자회사나 거래처를 물은 것일 수 있어 공시에서 먼저 찾아본다
    if parsed.kind in ("다른 회사", "불분명") and not parsed.item and not previous:
        reply = _describe(question, parsed.search or "", previous, searcher, llm, company, calc.fiscal_month)
        if not reply.passages and reply.evidence:
            return reply
    if parsed.kind == "다른 회사":
        return Reply(
            f"지금은 {company.name} 공시만 보고 있습니다.",
            "다른 회사는 위에서 회사를 바꾼 뒤 물어봐 주세요.",
            subject=previous,
        )
    if parsed.kind == "서술":
        return _describe(question, parsed.search or "", previous, searcher, llm, company, calc.fiscal_month)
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
    if parsed.period:
        period = parse_period(parsed.period)
    else:
        period = parse_period(previous.period) if previous else latest
    stated = parsed.basis or (previous.basis if previous else None)
    fs_div, guessed = calc.basis(period, stated)
    basis = "별도" if fs_div == "OFS" else "연결"
    subject = Subject(item=item, metric=metric, period=period_code(period), basis=basis)
    extra = []
    if not (parsed.period or previous):
        extra.append("기간을 말하지 않아 가장 최근 보고서로 답했습니다.")
    if fs_div == "OFS":
        extra += guessed
    return _number(calc, subject, period, extra)


def _check(answer: Question) -> str:
    if answer.kind == "서술" and not (answer.search or "").strip():
        return "서술인데 search가 비어 있음. 공시에서 찾을 낱말을 두 개에서 여섯 개 적는다"
    if answer.period:
        try:
            parse_period(answer.period)
        except ValueError:
            return f"period 형식이 다름: {answer.period}"
    return ""


def _number(calc: Calculator, subject: Subject, period: Period, extra: list[str]) -> Reply:
    target = Target(
        subject.item, subject.metric, period, "OFS" if subject.basis == "별도" else "CFS"
    )
    try:
        answer = look_up(calc, target)
    except NotFound as error:
        return Reply("받아 둔 공시에서 그 값을 찾지 못했습니다.", str(error), subject=subject)
    notes = [*extra, *answer.notes]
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


def _describe(
    question: str, search: str, previous: Subject | None, searcher: Searcher, llm: LLMClient,
    company: Company, fiscal_month: int,
) -> Reply:
    chunks = searcher.search(f"{question} {search}", FOUND, (company.name,))
    chunks = _recent(question, chunks, company.latest)
    if not _TIME.search(question):
        chunks = searcher.newest(chunks)
    if not chunks:
        return Reply("공시에서 관련된 내용을 찾지 못했습니다.", subject=previous)
    text, used = write(question, search, chunks, llm, fiscal_month)
    if text:
        unseen = searcher.unseen(question.replace(company.name, " "))
        notes = [f"받아 둔 공시에는 '{word}'라는 말이 나오지 않습니다." for word in unseen]
        if re.search(r"급여|보수|연봉", f"{question} {text}") and (span := part_year(used[0].report_name, fiscal_month)):
            notes.append(f"한 해 치가 아니라 {span}의 급여입니다.")
        return Reply(
            text,
            " ".join(notes),
            evidence=tuple(dict.fromkeys(c.span_id for c in used)), subject=previous,
            search=f"{search} {text}",
        )
    return Reply(
        "공시에서 답을 찾지 못했습니다.",
        "아래는 관련 있어 보이는 구간입니다. 원문에서 확인해 주세요.",
        evidence=tuple(dict.fromkeys(c.span_id for c in chunks[:SHOWN])),
        subject=previous,
        passages=True,
        search=search,
    )


_TIME = re.compile(r"20\d\d|작년|지난해|전년|재작년|지난번|연간|한 해|\d+년 전")


def _recent(question: str, chunks: list[Chunk], latest: str) -> list[Chunk]:
    """옛날을 묻지 않았으면 한 해 넘게 지난 보고서는 뺀다. 보고서마다 같은 말이 되풀이되어 옛 값을 답할 수 있다."""
    year = int(latest[:4])
    if any(int(y) < year - 2 for y in re.findall(r"20\d\d", question)):
        return chunks
    return [c for c in chunks if c.rcept_no[:6] > f"{year - 1}{latest[5:7]}"] or chunks


def period_code(period: Period) -> str:
    if period.quarter == 4 and period.cumulative:
        return str(period.year)
    return f"{period.year}Q{period.quarter}{'누적' if period.cumulative else ''}"


def with_topic(word: str) -> str:
    """받침에 맞춰 은/는을 붙인다."""
    code = ord(word[-1]) - 0xAC00
    has_final = 0 <= code < 11172 and code % 28 != 0
    return word + ("은" if has_final else "는")
