"""공시에 대한 질문에 답한다.

매출이나 이익은 모델이 무엇을 묻는지만 정리하고, 숫자와 계산식은 코드가 넣는다. 그 밖의 질문은
공시에서 찾은 구간을 읽고 글로 답한다 (write).
대화는 저장하지 않고, 이어 묻기에 필요한 직전 질문의 항목과 기간만 주고받는다.
"""

import re
from dataclasses import dataclass, replace

from pydantic import BaseModel

from tracer.chat import unsure, years
from tracer.chat.question import (
    PROFIT_ASKED, THREE, about_a_part, corrected, in_years, newest_quarter, plain, read_question, simple, until_month,
)
from tracer.chat.write import as_shown, part_year, write
from tracer.chat.years import with_to, with_topic
from tracer.facts.accounts import find_account
from tracer.facts.calc import RATIOS, Answer, Calculator, NotFound, Period, parse_period
from tracer.facts.compare import Target, look_up, won
from tracer.llm.client import LLMClient
from tracer.llm.schemas import Question
from tracer.pipeline.read import item_name, scan
from tracer.retrieval.search import Chunk, Searcher

QUESTION_PROMPT = "question_v1"
FOUND = 10  # 찾아 두는 구간 수. 앞의 다섯에 답이 없으면 나머지를 읽는다
SHOWN = 3  # 답을 찾지 못했을 때 보여 주는 구간 수


class Subject(BaseModel):
    """직전에 답한 수치 질문. 기간은 2026Q3누적 꼴로 적는다. 여러 때를 물었으면 span에 쉼표로 잇는다."""

    item: str
    metric: str
    period: str
    basis: str
    span: str = ""


@dataclass(frozen=True)
class Reply:
    text: str
    detail: str = ""
    formula: str = ""
    evidence: tuple[str, ...] = ()  # 구간 ID
    subject: Subject | None = None  # 다음 질문에 다시 보낼 것
    passages: bool = False  # 답 대신 관련 구간만 보여 줄 때
    search: str = ""
    tables: tuple[list[list[str]], ...] = ()  # 여러 때의 값. 첫 줄이 머리글이다
    more: tuple[str, ...] = ()  # 이어서 물어볼 만한 것
    unsure: bool = False  # 확실하지 않은 답. 까닭과 직접 확인할 곳을 detail에 적는다


@dataclass(frozen=True)
class Company:
    name: str
    latest: str  # 가장 최근 정기보고서의 기간. 2026.09

_TIME = re.compile(r"\d\s*(?:[년월]|분기)|[년월]|분기|반기|해|최근|이번|지난|연간|동안|때")


def ask(
    question: str,
    previous: Subject | None,
    company: Company,
    calc: Calculator,
    searcher: Searcher,
    llm: LLMClient,
) -> Reply:
    latest = calc.period_ending(company.latest)
    day = calc.as_of
    this_year = int(day[:4])
    question = plain(question)
    said = years.spell_years(question, this_year)
    wanted = corrected(said, this_year, company.name)
    again = wanted != said  # "매출 말고 영업이익"처럼 앞의 답을 바로잡는 말
    # 증가율을 묻던 중이면 바로잡은 항목도 증가율로 답한다. 금액을 달라고 했으면 금액이다
    still_growth = bool(again and previous and previous.metric == "증가율" and not re.search(r"금액|값|얼마(?!나)", wanted))
    question = wanted if again else question
    before = (
        f"{previous.period} {previous.basis} {previous.item} {previous.metric}"
        if previous
        else "없음"
    )
    user = (
        f"<회사>{company.name}</회사>\n<오늘>{day[:4]}-{day[4:6]}-{day[6:]}</오늘>\n"
        f"<최근 보고서>{period_code(latest)}</최근 보고서>\n<직전>{before}</직전>\n"
        f"<질문>\n{question}\n</질문>"
    )
    said = until_month(wanted, calc.fiscal_month)
    spelled = newest_quarter(said, latest)
    newest = spelled != said
    text = in_years(spelled, this_year, company.name)
    items = [t for t in scan(text) if t.kind == "항목"]
    asked_years = {int(t.match["year"]) for t in scan(text) if t.kind == "때" and t.match["year"]}
    net = None
    if PROFIT_ASKED.search(spelled) and not items and not previous and not about_a_part(spelled, company.name):
        # "3분기에 적자 났어?"에는 영업이익으로 답하고 당기순이익도 함께 적는다
        net = "당기순이익"
        spelled, text = f"{spelled} 영업이익", f"{text} 영업이익"
    if (when := unsure.too_fine(text)) and items and not about_a_part(unsure.without_time(text), company.name):
        item = item_name(items[0].match.group("item"))
        return Reply(
            f"{when} {with_topic(item)} 알 수 없습니다.", "재무제표에는 분기와 한 해의 값만 있습니다.",
            subject=previous, more=(f"최근 4개 분기 {with_topic(item)}?", f"최근 3년 {with_topic(item)}?"),
        )
    span = (previous.item, years.periods_of(previous.span)) if previous and previous.span else None
    if asked := years.read_several(text, span or previous and (previous.item, ()), latest):
        if still_growth:
            asked = replace(asked, growth=True)
        return _several(calc, company, asked, previous)
    known = (previous.item, parse_period(previous.period)) if previous else None
    if asked := years.read_together(said, text, known and known[1], latest):
        return _several(calc, company, asked, previous)
    parsed = None if years.several(text) else read_question(spelled, known, latest, this_year, company.name)
    named = unsure.asked_items(question)
    if parsed and parsed.item and named and parsed.item not in named:
        parsed = None  # 코드가 항목 이름을 다 읽지 못했다
    guess = ""
    if parsed is None:
        parsed = llm.ask(QUESTION_PROMPT, user, Question, _check)
        if len(named) == 1 and simple(text) and not years.several(text):  # 모델이 달리 정리해도 적힌 항목을 답한다
            parsed = parsed.model_copy(update={"kind": "수치", "item": next(iter(named))})
        if parsed.item is None and len(named) == 1 and parsed.kind in ("수치", "불분명"):
            parsed = parsed.model_copy(update={"kind": "수치", "item": next(iter(named))})
        if parsed.period and not previous and not _TIME.search(question):
            parsed = parsed.model_copy(update={"period": None})  # 때를 묻지 않았는데 모델이 고른 해로 답하지 않는다
        if newest and not parsed.period:
            parsed = parsed.model_copy(update={"period": period_code(replace(latest, cumulative=False))})
        if parsed.item in ("영업이익률", "순이익률") and not re.search(r"율|률|%", question):
            parsed = parsed.model_copy(update={"item": item_name(parsed.item.removesuffix("률"))})
        # 여러 해를 물었는데 코드가 다 읽지 못했으면 한 해의 값으로 답하지 않고 공시에서 찾는다
        if parsed.kind == "수치" and (years.several(text) or about_a_part(question, company.name)):
            parsed = parsed.model_copy(update={"kind": "서술"})
        if parsed.item and not named and not (previous and parsed.item == previous.item):
            guess = f"물으신 것을 {with_to(parsed.item)} 보고 답했습니다."

    if parsed.kind == "투자 의견":
        return Reply(
            "매수나 매도 의견은 드리지 않습니다.", "공시에 적힌 내용만 찾아 드립니다.",
            subject=previous,
        )
    # 자회사나 거래처를 물은 것일 수 있어 공시에서 먼저 찾아본다
    if parsed.kind in ("다른 회사", "불분명") and not parsed.item and not previous:
        reply = _describe(question, parsed.search or "", previous, searcher, llm, company, calc.fiscal_month, asked_years)
        if not reply.passages and reply.evidence:
            return reply
    if parsed.kind == "다른 회사":
        return Reply(
            f"지금은 {company.name} 공시만 보고 있습니다.",
            "다른 회사는 위에서 회사를 바꾼 뒤 물어봐 주세요.",
            subject=previous,
        )
    if parsed.kind == "서술":
        return _describe(question, parsed.search or "", previous, searcher, llm, company, calc.fiscal_month, asked_years)
    item = parsed.item or (previous.item if previous else None)
    if parsed.kind == "불분명" or not item:
        return Reply(
            "무엇을 묻는지 알기 어렵습니다.",
            "\"3분기 영업이익은?\"처럼 항목과 기간을 적어 주세요.",
            subject=previous,
        )

    metric = parsed.metric or (previous.metric if previous and not parsed.item else "금액")
    if still_growth:
        metric = "증가율"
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
    if parsed.basis == "연결" and calc.basis(period)[0] == "OFS":
        return _separate_only(company, previous)
    basis = "별도" if fs_div == "OFS" else "연결"
    subject = Subject(item=item, metric=metric, period=period_code(period), basis=basis)
    extra = [f"질문의 '{word}' 부분은 계산에 넣지 못했습니다. 위의 값으로 직접 따져 보세요." for word in unsure.left_out(THREE.sub(" ", text))[:1]]
    if not (parsed.period or previous):
        extra.append("기간을 말하지 않아 가장 최근 보고서로 답했습니다.")
    elif newest:
        extra.append("가장 최근에 공시된 분기로 답했습니다.")
    if fs_div == "OFS":
        extra += guessed
    if guess:
        extra.insert(0, guess)
    wrong = unsure.misread(question, text, item, period)
    if wrong:
        extra.insert(0, wrong)
    reply = _number(calc, subject, period, extra, latest)
    if wrong:
        reply = replace(reply, unsure=True)
    if PROFIT_ASKED.search(question) and item in ("영업이익", "당기순이익"):
        reply = _with_side(reply)
        if net:
            other = _with_side(_number(calc, subject.model_copy(update={"item": net}), period, [], latest))
            if other.formula:
                reply = replace(reply, detail=f"{other.text} {reply.detail}".strip(), evidence=tuple(dict.fromkeys([*reply.evidence, *other.evidence])))
    return reply


def _with_side(reply: Reply) -> Reply:
    """이익 금액 뒤에 흑자인지 적자인지 적는다."""
    if re.search(r"(?:늘었|줄었)습니다\.$", reply.text):  # 바뀌었으면 "(적자 전환)"이 붙어 있다
        return replace(reply, text=f"{reply.text} 한 해 전에도 흑자였습니다.")
    side = "적자" if " -" in reply.text else "흑자"
    return replace(reply, text=re.sub(r"원입니다\.$", f"원으로 {side}입니다.", reply.text))


def _check(answer: Question) -> str:
    if answer.kind == "서술" and not (answer.search or "").strip():
        return "서술인데 search가 비어 있음. 공시에서 찾을 낱말을 두 개에서 여섯 개 적는다"
    if answer.period:
        try:
            parse_period(answer.period)
        except ValueError:
            return f"period 형식이 다름: {answer.period}"
    return ""


def _number(calc: Calculator, subject: Subject, period: Period, extra: list[str], latest: Period) -> Reply:
    target = Target(
        subject.item, subject.metric, period, "OFS" if subject.basis == "별도" else "CFS"
    )
    try:
        try:
            answer = look_up(calc, target)
        except NotFound:
            if subject.metric == "증가율" or not (answer := _printed_later(calc, subject.item, period, target.fs_div)):
                raise
    except NotFound as error:
        return _unknown_value(calc, subject, period, latest, str(error))
    notes = [*extra, *answer.notes]
    return Reply(
        _sentence(answer, subject),
        " ".join(n if n.endswith(".") else f"{n}." for n in notes),
        answer.formula,
        tuple(f.span_id for f in answer.facts if f.span_id),
        subject,
        more=_more(calc, subject, period),
    )


def _printed_later(calc: Calculator, item: str, period: Period, fs_div: str) -> Answer | None:
    try:
        return years.value_of(calc, item, period, fs_div)
    except NotFound:
        return None


def _unknown_value(calc: Calculator, subject: Subject, period: Period, latest: Period, why: str) -> Reply:
    """그 값이 없을 때. 어느 때부터 답할 수 있는지 함께 적는다."""
    if (period.year, period.quarter) > (latest.year, latest.quarter):
        return Reply(f"{period} 값은 아직 공시되지 않았습니다.", f"가장 최근 보고서는 {latest.year}년 {latest.quarter}분기입니다.",
                     subject=subject, more=("최근 3년은?",))
    fs_div = "OFS" if subject.basis == "별도" else "CFS"
    known = [y for y in range(latest.year - 5, latest.year) if _printed_later(calc, subject.item, Period(y, 4, True), fs_div)]
    if known and period.year < known[0]:
        why = f"받아 둔 공시에는 {known[0]}년 값부터 있습니다. 그 전은 DART에서 {period.year}년 사업보고서를 직접 확인해 주세요."
    return Reply("받아 둔 공시에서 그 값을 찾지 못했습니다.", why, subject=subject, more=("최근 3년은?",) if known else ())


def _more(calc: Calculator, subject: Subject, period: Period) -> tuple[str, ...]:
    """이미 답한 것이나 공시에 없는 기준은 권하지 않는다."""
    account = find_account(subject.item)
    at_end = subject.item == "부채비율" or bool(account and account.is_balance)
    asks = []
    if not (at_end or period.cumulative or period.quarter in (1, 4)):
        asks.append("누적으로는?")
    if period.quarter != 4 or not period.cumulative:
        asks.append("작년 같은 기간에는?")
    return (*asks, "최근 3년은?", *_other_basis(calc, subject.basis, period))


def _other_basis(calc: Calculator, basis: str, period: Period) -> tuple[str, ...]:
    other = "연결" if basis == "별도" else "별도"
    try:
        filing, _ = calc.filing(period)
    except NotFound:
        return ()
    has = calc.repo.has_statement(filing.rcept_no, "OFS" if other == "별도" else "CFS")
    return (f"{other} 기준으로는?",) if has else ()


def _separate_only(company: Company, previous: Subject | None) -> Reply:
    return Reply(
        f"{with_topic(company.name)} 연결재무제표를 내지 않습니다.", "별도 기준으로만 답할 수 있습니다.", subject=previous
    )


def _several(calc: Calculator, company: Company, asked: years.Asked, previous: Subject | None) -> Reply:
    last = asked.periods[-1]
    if asked.basis == "연결" and calc.basis(last)[0] == "OFS":
        return _separate_only(company, previous)
    fs_div, guessed = calc.basis(last, asked.basis or (previous.basis if previous else None))
    basis = "별도" if fs_div == "OFS" else "연결"
    subject = Subject(
        item=asked.items[0], metric="비율" if asked.items[0] in RATIOS else "증가율" if asked.growth else "금액",
        period=period_code(last), basis=basis, span=years.codes(asked.periods) if len(asked.periods) > 1 else "",
    )
    if len(asked.periods) == len(asked.items) == 1:
        return _number(calc, subject, last, list(guessed) if fs_div == "OFS" else [], calc.period_ending(company.latest))
    if len(asked.periods) == 1:
        return _together(calc, asked, fs_div, subject, guessed if fs_div == "OFS" else (), calc.period_ending(company.latest))
    said, details, formulas, tables, evidence = [], [], [], [], []
    for item in asked.items:
        rows, notes = years.look_up_rows(calc, asked, item, fs_div)
        details += notes
        if not rows:
            continue
        said.append(years.sentence(asked, item, basis, rows))
        moved, formula = years.overall(asked, rows, item)
        details.insert(len(said) - 1, moved if len(asked.items) == 1 else moved and f"{item}: {moved}")
        formulas.append(formula)
        tables.append(years.table(asked, item, rows))
        evidence += [f.span_id for r in rows for a in (r.answer, r.change) if a for f in a.facts if f.span_id]
    if fs_div == "OFS":
        details += [f"{g}." for g in guessed]
    detail = " ".join(dict.fromkeys(d for d in details if d))
    if not said:
        return Reply("받아 둔 공시에서 그 값을 찾지 못했습니다.", detail, subject=subject)
    other = next((i for i in (*years.RESULTS, "영업이익률") if i not in asked.items), "부채비율")
    return Reply(
        " ".join(said), detail, " ".join(f for f in formulas if f), tuple(dict.fromkeys(evidence)), subject,
        tables=tuple(tables),
        more=(f"{with_topic(other)}?", *_other_basis(calc, basis, last)),
    )


def _together(
    calc: Calculator, asked: years.Asked, fs_div: str, subject: Subject, guessed: tuple[str, ...], latest: Period
) -> Reply:
    """한 때의 여러 항목. "2026년 3분기 연결 매출액은 4,563억 원, 영업이익은 652억 원입니다."""
    [period] = asked.periods
    said, details, table, evidence, when, restated = [], [], [], [], "", []
    for item in asked.items:
        rows, notes = years.look_up_rows(calc, replace(asked, growth=False), item, fs_div)
        restated += [item for n in notes if "다시 적혀 있어" in n]
        details += [n.replace(" 값은 받아", f" {with_topic(item)} 받아", 1) for n in notes if "다시 적혀 있어" not in n]
        for row in rows[:1]:
            value, change = years.said_value(row.answer), years.said_change(row)
            head = "" if years.when(row.answer) == when else f"{years.when(row.answer)} {subject.basis} "
            when = years.when(row.answer)
            said.append(f"{head}{with_topic(item)} {value}{f'(전년 대비 {change})' if asked.growth and change else ''}")
            table.append([item, value, change or "-"])
            evidence += [f.span_id for a in (row.answer, row.change) if a for f in a.facts if f.span_id]
    if not said:
        return _unknown_value(calc, subject, period, latest, "")
    if period == latest:
        details.insert(0, "가장 최근 보고서의 값입니다.")
    if restated:
        details.append(f"{', '.join(restated)}의 전년 값은 이번 보고서에 고쳐 실린 것으로 견줬습니다.")
    return Reply(
        f"{', '.join(said)}입니다.", " ".join(dict.fromkeys([*details, *(f"{g}." for g in guessed)])), "",
        tuple(dict.fromkeys(evidence)), subject, tables=([["", str(period), "전년 대비"], *table],),
        more=("최근 3년 매출과 영업이익은?", *_other_basis(calc, subject.basis, period)),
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
    company: Company, fiscal_month: int, asked_years: set[int],
) -> Reply:
    chunks = searcher.search(f"{question} {search}", FOUND, (company.name,))
    chunks = _recent(question, chunks, company.latest)
    if not _TIME.search(question):
        chunks = searcher.newest(chunks)
    if not chunks:
        return Reply("공시에서 관련된 내용을 찾지 못했습니다.", subject=previous)
    part = about_a_part(question, company.name) and any(t.kind == "항목" for t in scan(question))
    text, used = write(question, search, chunks, llm, fiscal_month, part, asked_years)
    if text:
        shown = [as_shown(c, question, search, fiscal_month) for c in used]
        doubt = unsure.doubt(company.name, question, text, shown, llm)
        unseen = searcher.unseen(question.replace(company.name, " "))
        notes = [f"받아 둔 공시에는 '{word}'라는 말이 나오지 않습니다." for word in unseen]
        if re.search(r"급여|보수|연봉", f"{question} {text}") and (span := part_year(used[0].report_name, fiscal_month)):
            notes.append(f"한 해 치가 아니라 {span}의 급여입니다.")
        if doubt or unseen:
            notes = [*filter(None, [doubt]), *notes, unsure.where(used[0])]
        return Reply(
            text,
            " ".join(notes),
            evidence=tuple(dict.fromkeys(c.span_id for c in used)), subject=previous,
            search=f"{search} {text}",
            unsure=bool(doubt or unseen),
        )
    return Reply(
        "공시에서 답을 찾지 못했습니다.",
        f"아래는 관련 있어 보이는 구간입니다. {unsure.where(chunks[0])}",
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
