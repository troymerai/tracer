"""초안 대조. 숫자는 코드가 견주고, 나머지만 모델에 묻는다."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from tracer.drafts.sentences import Sentence, split_sentences
from tracer.facts.calc import Answer, Calculator, Period, parse_period
from tracer.facts.compare import (
    TURNS,
    Target,
    compare_quantity,
    compare_turn,
    parse_quantity,
    rewrite,
    signed,
)
from tracer.llm.client import LLMClient, LLMError, LLMUnavailable
from tracer.llm.schemas import Claim, ClaimList, Judgement
from tracer.pipeline.verdict import OPINION, UNKNOWN, Findings, decide
from tracer.retrieval.search import Chunk, Searcher, expand_query

CLAIM_PROMPT = "claims_v3"
JUDGE_PROMPT = "judge_v3"
TOP = 5

# 3년치 공시만으로는 확인할 수 없는 말
_BEYOND = re.compile(r"사상\s*최[대고저]|역대|창사\s*이래|창립\s*이래|상장\s*이래")
_PERIOD = re.compile(
    r"20\d{2}\s*년\s*(?:[1-4]\s*분기(?:\s*누적)?|상반기|연간)?|20\d{2}\s*Q[1-4]", re.I
)
_DATE_WORDS = re.compile(r"\d+\s*(?:년|분기|월|일)")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


@dataclass(frozen=True)
class ClaimResult:
    quote: str
    verdict: str
    found: str = ""  # 공시 값
    formula: str = ""
    evidence: tuple[str, ...] = ()  # 구간 ID
    cause: str = ""
    reason: str = ""
    notes: tuple[str, ...] = ()
    value: str = ""  # 초안에 적힌 값
    fixed: str = ""  # 공시 값으로 바꾼 것. 숫자만 바꿔서 맞을 때만 채운다
    answer: Answer | None = None


@dataclass
class SentenceResult:
    sentence: Sentence
    model: str  # 판정에 쓴 모델
    claims: list[ClaimResult] = field(default_factory=list)
    problem: str = ""  # 처리하지 못한 이유
    unchecked_numbers: list[str] = field(default_factory=list)


class Verifier:
    def __init__(self, calc: Calculator, searcher: Searcher, llm: LLMClient):
        self.calc = calc
        self.searcher = searcher
        self.llm = llm

    def run(
        self, text: str, report: Callable[[SentenceResult], None] = lambda result: None
    ) -> list[SentenceResult]:
        sentences = split_sentences(text)
        first_period = _first_period(sentences[:3])
        results = []
        stopped = ""
        for i, sentence in enumerate(sentences):
            result = SentenceResult(sentence, self.llm.backend.model)
            if stopped:
                result.problem = stopped
            else:
                before = [s.text for s in sentences[max(0, i - 2) : i]]
                try:
                    self._sentence(result, sentences[0].text, before, first_period)
                except LLMError as error:
                    result.problem = str(error)
                except LLMUnavailable as error:
                    result.problem = stopped = str(error)
            results.append(result)
            report(result)
        return results

    def _sentence(self, result, title: str, before: list[str], first_period) -> None:
        text = result.sentence.text
        context = [title, *(b for b in before if b != title)] if before else []
        claims = self._claims(text, context)
        for claim in claims:
            result.claims.append(self._check(claim, text, first_period))
        covered = {n for c in claims for n in _NUMBER.findall(c.quote)}
        numbers = _NUMBER.findall(_DATE_WORDS.sub(" ", text))
        result.unchecked_numbers = [n for n in numbers if n not in covered]

    def _claims(self, text: str, context: list[str]) -> list[Claim]:
        user = f"<참고>\n{chr(10).join(context)}\n</참고>\n<문장>\n{text}\n</문장>"
        answer = self.llm.ask(
            CLAIM_PROMPT, user, ClaimList, lambda a: check_claims(a, text, context)
        )
        return answer.claims

    def _check(self, claim: Claim, text: str, first_period) -> ClaimResult:
        if claim.kind == "의견":
            return ClaimResult(claim.quote, OPINION)
        if _BEYOND.search(claim.quote):
            return _unknown(claim, "받아 둔 3년치 공시로는 확인할 수 없는 기간입니다")
        if claim.kind == "재무수치":
            return self._number(claim, first_period)
        return self._fact(claim, text)

    def _number(self, claim: Claim, first_period: Period | None) -> ClaimResult:
        notes = []
        fixed = ""
        period = parse_period(claim.period) if claim.period else first_period
        if period is None:
            return _unknown(claim, "어느 기간의 숫자인지 알 수 없습니다")
        if not claim.period:
            notes.append(f"기간이 없어 {period}로 보았습니다")
        fs_div = "OFS" if claim.basis == "별도" else "CFS"
        if not claim.basis:
            notes.append("연결 기준으로 보았습니다")
        if claim.metric in ("증가율", "손익 전환") and not claim.compared_with:
            notes.append("비교 대상이 없어 전년 같은 기간과 견주었습니다")
        if claim.compared_with == "그 밖":
            return _unknown(claim, "전년 같은 기간이나 직전 분기와의 비교만 확인할 수 있습니다")

        target = Target(
            claim.item, claim.metric, period, fs_div, claim.compared_with or "전년 동기"
        )
        if claim.metric == "손익 전환":
            compared = compare_turn(self.calc, target, claim.value)
        else:
            quantity = parse_quantity(claim.value)
            if quantity is None:
                return _unknown(claim, "원이나 %가 아닌 숫자입니다")
            quantity = signed(quantity, claim.quote, claim.metric == "증가율")
            compared = compare_quantity(self.calc, target, quantity)
            growing = claim.metric == "증가율" and quantity.value > 0
            # "8% 늘었다"인데 실제로는 줄었으면 숫자만 바꿔서는 안 된다.
            if compared.result == "다름" and not (growing and compared.answer.value < 0):
                fixed = rewrite(claim.value, quantity, compared.answer.value)
        answer = compared.answer
        unknown = compared.reason if compared.result == "확인 불가" else ""
        return ClaimResult(
            quote=claim.quote,
            verdict=decide(Findings(unknown_reason=unknown, number=compared.result)),
            found=answer.display if answer else "",
            formula=answer.formula if answer else "",
            evidence=tuple(f.span_id for f in answer.facts if f.span_id) if answer else (),
            cause=compared.cause,
            reason=compared.reason,
            notes=(*notes, *(answer.notes if answer else ())),
            value=claim.value,
            fixed=fixed,
            answer=answer,
        )

    def _fact(self, claim: Claim, text: str) -> ClaimResult:
        # quote에는 "어느 토지의" 같은 말이 빠져 있을 수 있어 문장 전체로 찾는다.
        chunks = self.searcher.search(text, TOP)
        judgement = self._judge(claim, chunks, text)
        if judgement.label == "불충분":
            # 주장만으로, 부르는 말을 바꿔 한 번 더 찾는다. 새로 나온 근거가 있을 때만 다시 묻는다.
            seen = {(c.span_id, c.text) for c in chunks}
            more = self.searcher.search(expand_query(claim.quote), TOP * 2)
            fresh = [c for c in more if (c.span_id, c.text) not in seen][:TOP]
            if fresh:
                chunks = fresh
                judgement = self._judge(claim, chunks, text)
        used = [chunks[int(name[1:]) - 1] for name in judgement.evidence]
        return ClaimResult(
            quote=claim.quote,
            verdict=decide(Findings(judgement=judgement.label)),
            evidence=tuple(dict.fromkeys(c.span_id for c in used)),
            reason=judgement.reason,
        )

    def _judge(self, claim: Claim, chunks: list[Chunk], text: str) -> Judgement:
        if not chunks:
            return Judgement(label="불충분", evidence=[], reason="관련된 공시 구간이 없습니다")
        names = {f"E{i}" for i in range(1, len(chunks) + 1)}
        evidence = "\n\n".join(
            f"[E{i}] {c.report_name}, 접수일 {c.rcept_date}, {c.toc.split(' > ')[-1]}"
            f"{f', 단위 {c.unit}' if c.unit else ''}\n{c.text}"
            for i, c in enumerate(chunks, 1)
        )
        user = (
            f"<문장>\n{text}\n</문장>\n<주장>\n{claim.quote}\n</주장>\n"
            f"<근거>\n{evidence}\n</근거>"
        )

        def check(answer: Judgement) -> str:
            if not set(answer.evidence) <= names:
                return "주지 않은 근거 번호를 씀"
            if answer.label != "불충분" and not answer.evidence:
                return "근거 번호가 없음"
            return ""

        return self.llm.ask(JUDGE_PROMPT, user, Judgement, check)


def check_claims(answer: ClaimList, text: str, context: list[str]) -> str:
    """모델이 문장에 없는 말이나 숫자를 만들지 않았는지 본다."""
    squeezed = _squeeze(text)
    years = set(re.findall(r"20\d{2}", " ".join([text, *context])))
    for claim in answer.claims:
        if not claim.quote.strip() or _squeeze(claim.quote) not in squeezed:
            return f"quote가 문장에 없음: {claim.quote}"
        if claim.kind != "재무수치":
            continue
        if not (claim.item and claim.metric and claim.value):
            return "재무수치에 item, metric, value가 모두 있어야 함"
        if claim.metric == "손익 전환":
            if claim.value not in TURNS:
                return f"손익 전환의 value는 {', '.join(TURNS)} 중 하나여야 함"
        elif _squeeze(claim.value) not in squeezed:
            return f"value가 문장에 없음: {claim.value}"
        if claim.period:
            try:
                period = parse_period(claim.period)
            except ValueError:
                return f"period 형식이 다름: {claim.period}"
            # "전년"처럼 풀어 쓴 해는 한 해 차이까지 받아들인다.
            if not any(abs(period.year - int(y)) <= 1 for y in years):
                return f"period의 해를 문장과 참고에서 찾을 수 없음: {claim.period}"
            if "누적" in claim.quote and not period.cumulative:
                return f"누적이라고 적혀 있으므로 period는 {claim.period}누적이어야 함"
    return ""


def _squeeze(text: str) -> str:
    return re.sub(r"\s", "", text)


def _first_period(sentences: list[Sentence]) -> Period | None:
    for sentence in sentences:
        match = _PERIOD.search(sentence.text)
        if match:
            return parse_period(match.group(0))
    return None


def _unknown(claim: Claim, reason: str) -> ClaimResult:
    return ClaimResult(claim.quote, UNKNOWN, reason=reason)
