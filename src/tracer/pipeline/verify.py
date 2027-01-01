"""초안 대조. 숫자는 코드가 견주고, 나머지만 모델에 묻는다."""

import re
from collections.abc import Callable, Collection
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from difflib import SequenceMatcher
from threading import Lock

from tracer.drafts.names import called, other_name, subject_firm, written_as
from tracer.drafts.sentences import Sentence, is_heading, split_sentences
from tracer.facts.accounts import find_account
from tracer.facts.calc import RATIOS, Answer, Calculator, Period, parse_period
from tracer.facts.compare import (
    TURNS,
    Comparison,
    Quantity,
    Target,
    compare_band,
    compare_items,
    compare_pair,
    compare_quantity,
    compare_share,
    compare_size,
    compare_turn,
    parse_quantity,
    rewrite,
    signed,
)
from tracer.llm.client import LLMClient, LLMError, LLMUnavailable
from tracer.llm.schemas import Claim, ClaimList, Judged, Judgement, LocalClaims
from tracer.pipeline.amounts import is_filed, mend, money_in, neat
from tracer.pipeline.brief import read_brief
from tracer.pipeline.explain import explain
from tracer.pipeline.linking import Linked, link
from tracer.pipeline.local import LocalJudge, in_digits, is_opinion, stray_chinese
from tracer.pipeline.read import NumberClaim, find_periods, read_numbers, split_clauses
from tracer.pipeline.scope import out_of_scope
from tracer.pipeline.whose import in_brackets, part_name
from tracer.pipeline.verdict import NO_EVIDENCE, OPINION, OPPOSITE, OUT_OF_SCOPE, UNKNOWN, Findings, decide
from tracer.retrieval.search import Chunk, Searcher, expand_query
from tracer.retrieval.tables import describe, in_eok

CLAIM_PROMPT = "claims_v3"
JUDGE_PROMPT = "judge_v3"
TOGETHER = 4  # 함께 대조하는 문장 수
TOGETHER_LOCAL = 20  # 로컬 모델은 함께 물을수록 빠르다. 넘치는 것은 모델 서버가 줄을 세운다
TOP = 5  # 모델에 주는 근거 수. 7개로 늘리면 헷갈려서 더 틀린다

# 3년치 공시만으로는 확인할 수 없는 말
# "의사들 사이에서 쓰기 편하기로 이름나 있다"
_REPUTE = re.compile(
    r"이름나|이름난|소문[이나난]|입소문|정평|평판"
    r"|(?:고객|소비자|사용자|이용자|의사|업계|시장|전문가)[^,.]{0,20}(?:평가|호평)[를을]?\s[^,.]{0,12}받"
    r"|(?:평가|호평)[를을]\s[^,.]{0,4}(?:고객|소비자|사용자|이용자|의사|업계|시장|전문가)[^,.]{0,8}받"
)
# "직원들은 일에 만족한다"처럼 사람들의 마음을 말하는 문장. 회사를 칭찬하는 말은 의견이라 여기에 넣지 않는다
_FEELING = re.compile(
    r"(?:직원|사람|주민|고객|손님|환자|의사|이용자|사용자|소비자|가입자|관객|학생|회원)(?:들)?[은는이가]\s[^,.]{0,30}"
    r"(?:만족|행복해|좋아|싫어|자랑스러워|불만이|불만스러워)[^\s,.]{0,3}(?:\s*(?:있|많|크|높))?[^\s,.]{0,2}다\s*\.?\s*$"
)
# "드론 회사를 인수했다". 사거나 짓거나 새로 시작한 일
_DID = re.compile(
    r"(?:샀|사들였|사들이기로\s*했|인수했|인수하기로\s*했|지었|짓기로\s*했|세웠|세우기로\s*했|열었|진출했|진출하기로\s*했|들여왔|수출했|출시했|내놓았|내놨)다\s*\.?\s*$"
)
_LOVED = re.compile(r"(?<![가-힣])(?:믿고\s*[쓰쓸찾맡]|믿을\s*만|사랑받|인기를\s*끌)")
_PRAISE = re.compile(
    r"(?<![가-힣])(?:믿음직|신뢰|인기|꼭\s*필요|만족|뛰어나|뛰어난|훌륭|탁월|독보적|최고의|매력|유망|편리|친절|아름다|멋[지진]|재미)"
)
_BEYOND = re.compile(r"사상\s*최[대고저]|역대|창사\s*이래|창립\s*이래|상장\s*이래")
# 견주거나 아니라고 하는 말이 있으면 숫자가 같아도 반대일 수 있다
_AGAINST = re.compile(r"보다|넘|못|않|없|적다|적게|많|크다|작|감소|증가|아니|종료|거절|개발")
_DATES = re.compile(r"\d{4}\s*\.\s*\d{1,2}|\d+\s*(?:년|분기|월|일|차|회|기|주기|심|상|구역|공장)(?![가-힣]*율)|[A-Za-z]+\d+")
_KIND = re.compile(r"부문|사업부?|본부|제품|상품|소재|지역|시장")
_US = re.compile(r"당사|동사|(?<![가-힣])회사")
_YEAR = re.compile(r"((?:19|20)\d{2})\s*년")
# 앞 문장이 없으면 무엇을 가리키는지 알 수 없는 말
_POINTING = re.compile(r"^(?:\S+\s+)?(?:그|이|해당)\s+(?!회사|기간|밖|외|중|후|때|가운데|결과)[가-힣]+")
KEPT_YEARS = 3  # 받아 두는 공시의 햇수
_QUARTER_CODE = re.compile(r"20\d{2}\s*Q[1-4]", re.I)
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
    votes: tuple[str, ...] = ()  # 로컬 모델이 여러 번 낸 답
    places: tuple[str, ...] = ()  # 직접 확인할 만한 구간 ID
    unsure: bool = False  # 여러 번 낸 답이 갈려, 사람이 원문을 봐야 한다


@dataclass
class SentenceResult:
    sentence: Sentence
    model: str  # 판정에 쓴 모델
    claims: list[ClaimResult] = field(default_factory=list)
    problem: str = ""  # 처리하지 못한 이유
    unchecked_numbers: list[str] = field(default_factory=list)


class Verifier:
    def __init__(self, calc: Calculator, searcher: Searcher, llm: LLMClient, firms: Collection[str] = ()):
        """firms는 다른 상장회사의 이름들. 다른 회사 이야기를 가려낼 때 쓴다."""
        self.calc = calc
        self.searcher = searcher
        self.llm = llm
        self.last_period = calc.last_period()
        self.firms = frozenset(firms)
        self.sample = 0  # 1부터는 번호마다 조금씩 다른 답을 받는다
        self._searches: dict[str, Future] = {}
        self._lock = Lock()
        name = calc.repo.company_name(calc.corp_code) if calc.repo else ""
        self.names = tuple({n for n in (name, re.sub(r"\(주\)|㈜|주식회사", "", name).strip()) if n})

    def run(
        self, text: str, report: Callable[[SentenceResult], None] = lambda result: None,
        marks: Collection[str] = (),
    ) -> list[SentenceResult]:
        sentences = split_sentences(text, marks)
        linked = link(
            [s.text for s in sentences], self.calc.fiscal_month, int(self.calc.as_of[:4]), self.last_period
        )
        first_period = self._first_period(linked[:3])
        outside = self._outside(linked)
        others = self._others(text, sentences) if self.firms and self.names else [""] * len(sentences)
        stopped = ""

        def check(i: int) -> SentenceResult:
            nonlocal stopped
            result = SentenceResult(sentences[i], self.llm.backend.model, problem=stopped)
            if stopped:
                return result
            before = [x.text for x in linked[max(0, i - 2) : i]]
            try:
                self._sentence(result, linked[i], outside[i], others[i], sentences[0].text, before, first_period)
            except LLMError as error:
                result.problem = str(error)
            except LLMUnavailable as error:
                result.problem = stopped = str(error)
            return result

        def slow(i: int) -> bool:
            return not (is_heading(linked[i].original) or outside[i] or others[i]) and self._read(linked[i].text)[1]

        many = TOGETHER_LOCAL if self.llm.backend.local else TOGETHER
        with ThreadPoolExecutor(many) as pool, ThreadPoolExecutor(many) as self._ahead:
            # 코드만으로 끝나는 문장을 먼저 한다. 모델을 기다리는 문장 뒤에 세우면 그만큼 늦게 보인다
            waiting = {i: pool.submit(check, i) for i in sorted(range(len(sentences)), key=slow)}
            try:
                for future in as_completed(waiting.values()):  # 먼저 끝난 문장부터 알린다
                    report(future.result())
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)
                self._ahead.shutdown(wait=False, cancel_futures=True)
                raise
        return [waiting[i].result() for i in range(len(sentences))]

    def _sentence(
        self, result, linked: Linked, outside: str, other: str, title: str, before: list[str], first_period
    ) -> None:
        text = linked.text
        if is_heading(linked.original):
            return
        if outside:
            result.claims = [ClaimResult(linked.original.strip(), OUT_OF_SCOPE, reason=outside)]
            return
        if other:
            why = f"{other}에 대한 내용이라 {self.names[0]}의 공시로 확인할 수 없습니다"
            result.claims = [ClaimResult(linked.original.strip(), OUT_OF_SCOPE, reason=why)]
            return
        first_period = self._own_period(text) or linked.period or first_period
        context = [title, *(b for b in before if b != title)] if before else []
        read, left = self._read(text)
        checked = [self._read_number(c, first_period) for c in read]
        if left:
            self._search(text)  # 주장을 나누는 동안 근거도 함께 찾는다
            claims = [c for c in self._claims(text, context) if not any(_same_part(c.quote, r.quote) for r in read)]
            if claims:
                # 한 문장의 주장들도 함께 본다. 차례로 보면 마지막 문장 하나가 오래 끈다
                with ThreadPoolExecutor(len(claims)) as pool:
                    checked += pool.map(lambda c: self._check(c, text, first_period, not context), claims)
        if linked.cuts:
            quotes = [linked.back(c.quote) for c in checked]
            checked = [replace(c, quote=q, notes=(*linked.notes_for(q), *c.notes)) for c, q in zip(checked, quotes)]
        result.claims = checked
        covered = {n for c in checked for n in _NUMBER.findall(c.quote)}
        numbers = _NUMBER.findall(_DATE_WORDS.sub(" ", linked.original))
        result.unchecked_numbers = [n for n in numbers if n not in covered]

    def _outside(self, sentences: list[Linked]) -> list[str]:
        """문장마다, 공시와 견줄 수 없는 까닭. 앞 문장이 전망이나 주가면 그것을 이어받는 문장도 그렇다."""
        found, before = [], ""
        for linked in sentences:
            said = [f.period for f in find_periods(linked.text, self.calc.fiscal_month) if f.period]
            why = out_of_scope(linked.text, said, self.last_period, before)
            found.append(why)
            if why or not is_heading(linked.original):
                before = why
        return found

    def _others(self, text: str, sentences: list[Sentence]) -> list[str]:
        """문장마다, 다른 회사만 말하고 있으면 그 회사. 이 회사 공시에 나오는 회사(자회사, 거래처)는 빼고 본다.

        같은 문단에서는 앞 문장의 임자가 이어진다.
        """
        filed = "\n".join(c.text for c in self.searcher.chunks)
        found, now, line = [], "", -1
        for sentence in sentences:
            here = text.count("\n", 0, sentence.start)
            if here != line:
                now, line = "", here
            if _US.search(sentence.text) or called(sentence.text, self.names):
                now = ""
            elif firm := subject_firm(sentence.text, self.names, self.firms):
                now = "" if firm in filed else firm
            found.append(now)
        return found

    def _own_period(self, text: str) -> Period | None:
        """문장이 한 때만 말하면 그때. "2025년 들어서며 매출 1.41조 원을 기록했다"는 그해의 값으로 본다."""
        found = find_periods(text, self.calc.fiscal_month)
        if len(found) != 1:
            return None
        if found[0].period or found[0].year >= int(self.calc.as_of[:4]) or not re.search(r"년\s*들어", text):
            return found[0].period
        return Period(found[0].year, 4, True)

    def _first_period(self, sentences: list[Linked]) -> Period | None:
        """앞에서 때를 말하지 않은 문장은 초안 첫머리에 적힌 때를 따른다."""
        for sentence in sentences:
            if said := [f.period for f in find_periods(sentence.text, self.calc.fiscal_month) if f.period]:
                return said[0]
            if match := _QUARTER_CODE.search(sentence.text):
                return parse_period(match.group())
        return None

    def _read(self, text: str) -> tuple[list[NumberClaim], bool]:
        """코드로 읽은 주장과, 모델에 물을 말이 남았는지."""
        month = self.calc.fiscal_month
        names = self._names(text)
        whole = read_numbers(text, names, month)
        if whole:
            return whole, False
        brief, left = read_brief(text, names, month, self.last_period)
        if brief:
            return brief, left
        found: list[NumberClaim] = []
        left = False
        for start, end in split_clauses(text):
            # 앞에서 못 읽은 말이 뒤 마디의 매출이 무엇인지 정할 수 있어, 앞에서부터 읽힌 데까지만 쓴다.
            claims = None if left else read_numbers(text[start:end], names, month)
            if claims is None:
                left = True
                continue
            if found:
                claims = [
                    replace(
                        c, period=c.period or found[-1].period, basis=c.basis or found[-1].basis
                    )
                    for c in claims
                ]
            found += claims
        return found, left

    def _search(self, text: str) -> Future:
        """문장으로 근거를 찾는다. 한 문장에서 주장이 여럿 나와도 한 번만 찾는다."""
        with self._lock:
            if text not in self._searches:
                self._searches[text] = self._ahead.submit(self.searcher.search, text, TOP, self._names(text))
            return self._searches[text]

    def _names(self, text: str) -> tuple[str, ...]:
        """공시에 적힌 회사 이름과, 이 문장에서 회사를 부르는 말."""
        return tuple(dict.fromkeys((*self.names, *called(text, self.names))))

    def _claims(self, text: str, context: list[str]) -> list[Claim]:
        user = f"<참고>\n{chr(10).join(context)}\n</참고>\n<문장>\n{text}\n</문장>"
        names = self._names(text)
        try:
            answer = self.llm.ask(
                CLAIM_PROMPT, user, LocalClaims if self.llm.backend.local else ClaimList,
                lambda a: check_claims(tidy(a, text, names), text, context),
            )
        except LLMError:
            if not self.llm.backend.local:
                raise
            return [_whole(text)]  # 나누지 못하면 문장 전체를 주장 하나로 본다
        claims = distinct(tidy(answer, text, names).claims)
        # "19.55%를 가진 자회사가 순이익을 냈다"를 나누면서 순이익이 19.55%라고 하기도 한다
        crossed = any(c.kind == "재무수치" and re.search(r"\d", c.value or "")
                      and _squeeze(c.value) not in _squeeze(c.quote) for c in claims)
        if self.llm.backend.local and crossed:
            claims = [claims[0].model_copy(update={"kind": "사실"})]
        if self.llm.backend.local and len(claims) == 1 and claims[0].kind == "사실":
            # 작은 모델은 "하역"처럼 한 낱말만 옮기기도 한다. 주장이 하나면 문장 전체를 본다.
            claims = [claims[0].model_copy(update={"quote": text.strip()})]
        if not claims and self.llm.backend.local and re.search(r"다\s*\.?$", text.strip()):
            # 작은 모델은 평가하는 말을 두고 빈 답을 주기도 한다. 의견이라고 해 두면 _check에서 다시 묻는다.
            claims = [_whole(text).model_copy(update={"kind": "의견"})]
        return claims

    def _check(self, claim: Claim, text: str, first_period, alone: bool) -> ClaimResult:
        if self.llm.backend.local and _REPUTE.search(claim.quote):
            return _unknown(claim, "다른 사람들의 평판은 공시에 나오지 않습니다")
        if self.llm.backend.local and _FEELING.search(claim.quote):
            return _unknown(claim, "사람들이 어떻게 느끼는지는 공시에 나오지 않습니다")
        if self.llm.backend.local and _LOVED.search(claim.quote):
            return ClaimResult(claim.quote, OPINION)
        if claim.kind == "의견":
            if not self.llm.backend.local or is_opinion(self.llm, text, self.sample):
                return ClaimResult(claim.quote, OPINION)
            claim = claim.model_copy(update={"kind": "사실"})
        elif self.llm.backend.local and _PRAISE.search(claim.quote) and is_opinion(self.llm, text, self.sample):
            return ClaimResult(claim.quote, OPINION)
        if _BEYOND.search(claim.quote):
            return _unknown(claim, "받아 둔 3년치 공시로는 확인할 수 없는 기간입니다")
        if claim.kind == "재무수치":
            unread = claim.metric != "손익 전환" and parse_quantity(claim.value or "") is None
            if not (self.llm.backend.local and unread and not _MOVED.search(claim.quote)):
                return self._number(claim, first_period)
            claim = claim.model_copy(update={"quote": text.strip()})  # "5분의 1"은 근거를 보고 가린다
        if alone and _POINTING.search(text):
            return _unknown(claim, "앞 문장이 없어 무엇을 가리키는지 알 수 없습니다")
        return self._fact(claim, text)

    def _read_number(self, claim: NumberClaim, first_period: Period | None) -> ClaimResult:
        """코드가 읽은 주장을 공시 값과 견준다."""
        notes = []
        account = find_account(claim.item)
        lasting = bool(account and account.is_balance) or claim.item == "부채비율"
        # "부채가 자본보다 많다"처럼 때를 말하지 않은 잔액은 마지막 공시의 값을 말하는 것으로 본다
        period = claim.period or first_period or (self.last_period if lasting else None)
        if period is None:
            return _unknown(claim, "어느 기간의 숫자인지 알 수 없습니다")
        if not claim.period:
            notes.append(f"기간이 없어 {period}로 보았습니다")
        fs_div, assumed = self.calc.basis(period, claim.basis)
        notes += assumed
        quantity = claim.quantity
        near = claim.against in ("전년 동기", "직전 분기")
        if claim.kind in ("금액", "비율") or (claim.kind == "증가율" and near and not claim.loss):
            down = claim.loss if claim.kind == "금액" else claim.kind == "증가율" and not claim.up
            if down:
                quantity = replace(quantity, value=-abs(quantity.value))
            target = Target(
                claim.item, claim.kind, period, fs_div, claim.against if near else "전년 동기"
            )
            compared = compare_quantity(self.calc, target, quantity)
        elif claim.kind == "배수":
            target = Target(claim.item, "증가율", period, fs_div, claim.against)
            compared = compare_size(self.calc, target, quantity, claim.up)
        elif claim.kind == "범위":
            if claim.loss:
                quantity = replace(quantity, value=-abs(quantity.value))
            target = Target(claim.item, "비율" if claim.item in RATIOS else "금액", period, fs_div)
            compared = compare_band(self.calc, target, quantity)
        elif claim.kind == "두 항목":
            compared = compare_items(self.calc, claim.item, claim.other, period, fs_div, quantity, claim.up)
        elif claim.kind in ("몇 배쯤", "손실 배수"):
            compared = compare_share(
                self.calc, claim.item, period, fs_div, claim.against, quantity, claim.loss,
                claim.up if claim.kind == "손실 배수" else None,
            )
        elif claim.kind == "크기" or claim.value in ("흑자", "적자"):
            line = quantity or Quantity(Decimal(0), "원", Decimal(1))
            over = claim.up if quantity else claim.value == "흑자"
            if claim.loss and quantity:  # 영업손실이 100억 원을 넘었다
                line, over = replace(line, value=-line.value), not over
            metric = "비율" if claim.item in RATIOS else "금액"
            target = Target(claim.item, metric, period, fs_div)
            compared = compare_size(self.calc, target, line, over)
        else:
            compared = compare_pair(
                self.calc, claim.item, claim.kind, period, fs_div, claim.against, quantity,
                claim.up, claim.loss, claim.value,
            )
        return _number_result(claim, claim.value, quantity, compared, notes)

    def _number(self, claim: Claim, first_period: Period | None) -> ClaimResult:
        notes = []
        quantity = None
        period = parse_period(claim.period) if claim.period else first_period
        if period is None:
            return _unknown(claim, "어느 기간의 숫자인지 알 수 없습니다")
        if not claim.period:
            notes.append(f"기간이 없어 {period}로 보았습니다")
        fs_div, assumed = self.calc.basis(period, claim.basis)
        notes += assumed
        if claim.metric in ("증가율", "손익 전환") and not claim.compared_with:
            notes.append("비교 대상이 없어 전년 같은 기간과 견주었습니다")
        if claim.compared_with == "그 밖":
            return _unknown(claim, "전년 같은 기간이나 직전 분기와의 비교만 확인할 수 있습니다")

        target = Target(
            claim.item, claim.metric, period, fs_div, claim.compared_with or "전년 동기"
        )
        if claim.metric == "손익 전환":
            compared = compare_turn(self.calc, target, claim.value)
        elif claim.metric == "증가율" and not re.search(r"\d", claim.value or "") and (
            moved := _MOVED.search(claim.quote)
        ):  # 모델이 "조금 줄었다"를 값으로 적기도 한다
            compared = compare_pair(
                self.calc, claim.item, "증감", period, fs_div, target.against, None,
                moved.lastgroup == "up", bool(re.search(r"손실|적자", claim.quote)), "",
            )
        else:
            quantity = parse_quantity(claim.value)
            if quantity is None:
                return _unknown(claim, "원이나 %가 아닌 숫자입니다")
            quantity = signed(quantity, claim.quote, claim.metric == "증가율")
            compared = compare_quantity(self.calc, target, quantity)
        return _number_result(claim, claim.value, quantity, compared, notes)

    def _fact(self, claim: Claim, text: str) -> ClaimResult:
        # quote에는 "어느 토지의" 같은 말이 빠져 있을 수 있어 문장 전체로 찾는다.
        names = self._names(text)
        chunks = self._search(text).result()
        looked = chunks
        if self._too_old(claim.quote, chunks):
            return _unknown(claim, f"받아 둔 {KEPT_YEARS}년치 공시보다 오래된 때를 말합니다")
        judgement, votes = self._judge(claim, chunks, text)
        if judgement.label == "불충분":
            # 주장만으로, 부르는 말을 바꿔 한 번 더 찾는다. 새로 나온 근거가 있을 때만 다시 묻는다.
            seen = {(c.span_id, c.text) for c in chunks}
            more = self.searcher.search(expand_query(claim.quote), TOP * 2, names)
            fresh = [c for c in more if (c.span_id, c.text) not in seen][:TOP]
            if fresh:
                judgement, votes = self._judge(claim, fresh, text)
                chunks, looked = fresh, chunks + fresh
        if judgement.label == "불충분" and (years := _YEAR.findall(claim.quote)):
            if max(map(int, years)) < int(self.calc.as_of[:4]) - KEPT_YEARS:
                return _unknown(claim, f"받아 둔 {KEPT_YEARS}년치 공시보다 오래된 때를 말합니다")
        if judgement.label == "모순" and (missing := self._never_filed(claim.quote, names)):
            # 다른 회사를 인수한 일을 대고 "드론 회사를 인수했다"가 틀렸다고 하는 일이 있다
            looked = looked or chunks
            why = f"공시에는 {missing}에 대한 내용이 나오지 않습니다"
            judgement = Judgement(label="불충분", evidence=[], reason=why)
        used = [chunks[int(name[1:]) - 1] for name in judgement.evidence]
        places = {c.place: c.span_id for c in reversed(used or looked[:3])}
        verdict = decide(Findings(judgement=judgement.label))
        return ClaimResult(
            quote=claim.quote,
            verdict=verdict,
            evidence=tuple(dict.fromkeys(c.span_id for c in used)),
            reason=_readable(judgement, claim.quote, text, chunks),
            votes=votes,
            places=tuple(places.values())[::-1][:2],
            unsure=self._unsure(verdict, votes, text, names) or verdict == OPPOSITE and (
                _weak(claim.quote, judgement.reason, text, self.names)
                or is_filed(claim.quote, [(c.text, c.unit) for c in used])
            ),
        )

    def _never_filed(self, quote: str, names: tuple[str, ...]) -> str:
        """무엇을 샀거나 지었다는데 그 무엇이 공시 어디에도 없으면 그 말."""
        if not self.llm.backend.local or not _DID.search(quote):
            return ""
        for name in names:
            quote = quote.replace(name, " ")
        return next(iter(self.searcher.absent(quote)), "")

    def _unsure(self, verdict: str, votes: tuple, text: str, names: tuple[str, ...]) -> bool:
        """사람이 원문을 봐야 하는 판정인지."""
        # 연습 문장에서 답이 갈린 "반대"와 "근거 없음"은 34개 중 7개가 틀렸고, 세 번 모두 같으면 151개 중 12개가 틀렸다
        if verdict in (OPPOSITE, NO_EVIDENCE) and len(set(votes)) > 1:
            return True
        # "메모리 가격이 올랐다"는 산업 이야기에 이 회사가 사들인 값을 대고 반대라고 하는 일이 있다.
        # 연습 문장에서 맞게 본 "반대" 132개 가운데 회사를 부르지 않은 문장은 3개뿐이었다.
        about_us = any(name in text for name in names) or _US.search(text)
        return verdict == OPPOSITE and bool(self.names) and not about_us

    def _too_old(self, quote: str, chunks: list[Chunk]) -> bool:
        """받아 둔 공시보다 오래된 해만 말하고, 찾은 근거에도 그 해가 나오지 않는다."""
        years = _YEAR.findall(quote)
        oldest = int(self.calc.as_of[:4]) - KEPT_YEARS
        if not years or max(map(int, years)) >= oldest:
            return False
        return not any(year in c.text for year in years for c in chunks)

    def _judge(self, claim: Claim, chunks: list[Chunk], text: str) -> tuple[Judgement, tuple]:
        if not chunks:
            return Judgement(label="불충분", evidence=[], reason="관련된 공시 구간이 없습니다"), ()
        names = {f"E{i}" for i in range(1, len(chunks) + 1)}
        quote = claim.quote
        if self.llm.backend.local:
            text, quote = in_digits(text), in_digits(quote)
        evidence = "\n\n".join(f"[E{i}] {show_chunk(c, text)}" for i, c in enumerate(chunks, 1))
        if self.llm.backend.local:
            evidence = written_as(text, evidence)
        user = (
            f"<문장>\n{text}\n</문장>\n<주장>\n{quote}\n</주장>\n"
            f"<근거>\n{evidence}\n</근거>"
        )

        if self.llm.backend.local:
            judge = LocalJudge(
                self.llm, quote, user, evidence, chunks, self._names(text), self.sample
            )
            return judge.run(), judge.votes

        def check(answer: Judgement) -> str:
            if not set(answer.evidence) <= names:
                return "주지 않은 근거 번호를 씀"
            if answer.label != "불충분" and not answer.evidence:
                return "근거 번호가 없음"
            return ""

        return self.llm.ask(JUDGE_PROMPT, user, Judgement, check), ()


def _weak(quote: str, reason: str, text: str, names: tuple[str, ...]) -> bool:
    """"공시와 반대"라면서 댄 까닭이 약한지."""
    said, filed = _amounts(quote), _amounts(reason)
    if said and filed and not _AGAINST.search(reason):
        # "공시에는 41.91%로 적혀 있습니다"라면서 41.91%라는 주장을 틀렸다고 하는 일이 있다
        same = [any(f.quantize(s, ROUND_HALF_UP) == s for s in said) for f in filed]
        if all(same):
            return True
    # 폴리머 매출을 말하는데 폴리머라는 말이 없는 줄을 대고 틀렸다고 한다
    part = part_name(quote, text, names) if names else ""
    if not part:
        around = in_brackets(quote, text)
        return bool(around) and not any(word in reason for word in around)
    if re.search(rf"[&ㆍ·/]\s*{re.escape(_squeeze(part)[:4])}", _squeeze(reason)):
        return True  # "반도체 소재"를 말하는데 "첨단&반도체 소재"의 값을 댄다
    words = re.findall(r"[가-힣A-Za-z]{2,}", part)
    named = [w for w in words if not _KIND.fullmatch(w)] or words
    return 2 * sum(word[:2] in reason for word in named) <= len(named)


def _amounts(text: str) -> list[Decimal]:
    return [Decimal(n.replace(",", "")) for n in _NUMBER.findall(_DATES.sub(" ", text))]


def _whole(text: str) -> Claim:
    return Claim(
        quote=text.strip(), kind="사실", item=None, metric=None, value=None, compared_with=None,
        period=None, basis=None,
    )


_PRICES = re.compile(r"가격\s*(?:변동|추이|현황)|판매\s*(?:가격|단가)")
_COST = re.compile(r"(?:값|가격|단가)[은는이가도을를의]?\s|비싸|싸[다진졌]")
_PRICE = re.compile(r"가격|단가|값|비싸|싸[다진졌]|평균|[당]\s*\d")
_SALES = re.compile(r"매출|팔[았린렸아]|판매")
_BOUGHT = re.compile(r"원재료[^.>]{0,12}(?:현황|매입)|매입\s*(?:현황|실적|금액)")
_CASH_FLOW = re.compile(r"현금\s*흐름|영업활동|창출|비현금|조정\s*내[역용]")
_MERGED = re.compile(r"합[쳐쳤친]|병합")
_SAID_MONTH = re.compile(r"(20\d\d)\s*년\s*(1[0-2]|[1-9])\s*월")
_FACE_VALUE = re.compile(r"액면[^.\n]{0,24}?(\d[\d,]*)\s*원에서\s*(\d[\d,]*)\s*원으로")
_TO_ONE = re.compile(r"(?<!\d)(\d{1,3})\s*(?::|：|대)\s*1(?!\d)(?=\s*(?:의\s*)?(?:비율|주식\s*병합|병합))")


def _readable(judgement: Judgement, quote: str, text: str, chunks: list[Chunk]) -> str:
    """중국어가 섞인 문장은 빼고, 숫자는 공시의 칸에서 다시 가져와 보여 준다. 근거와 판정은 그대로 남는다."""
    sources, evidence = [(c.text, c.unit) for c in chunks], "\n".join(c.text for c in chunks)
    reason = neat(mend(judgement.reason, sources, set().union(*(money_in(*s) for s in sources))))
    if stray_chinese(reason, evidence):
        reason = " ".join(s for s in re.split(r"(?<=\.)\s+", reason) if not stray_chinese(s, evidence))
    if judgement.label != "불충분":
        used = [chunks[int(name[1:]) - 1] for name in judgement.evidence]
        shown = "\n".join(show_chunk(c, text) for c in used)
        lines = judgement.lines if isinstance(judgement, Judged) else []
        reason = explain(reason, lines, quote, judgement.label, used, shown)
    return neat(reason)


def _merged(face: re.Match) -> str:
    """액면이 500원에서 5,000원이 됐으면 열 주를 한 주로 합친 것이다."""
    before, after = (int(face[n].replace(",", "")) for n in (1, 2))
    return f"{face[0]}({after // before}주를 1주로)" if before and after > before and after % before == 0 else face[0]


def show_chunk(chunk: Chunk, sentence: str) -> str:
    """모델에 줄 근거 하나."""
    head = f"{chunk.report_name}, 접수일 {chunk.rcept_date}, {chunk.toc.split(' > ')[-1]}"
    if chunk.unit:
        head += f", 단위 {chunk.unit}"
    if chunk.basis:
        head += f", {chunk.basis} 기준"
    if chunk.lead:
        head += f"\n소제목: {chunk.lead}"
    if chunk.table and _PRICES.search(chunk.lead[-60:]) and _SALES.search(sentence) and not _PRICE.search(sentence):
        head += "\n(이 표의 숫자는 가격이다. 매출액이 아니다.)"
    if chunk.table and _BOUGHT.search(chunk.lead[-40:]) and not _PRICES.search(chunk.lead[-60:]) and _COST.search(sentence):
        head += "\n(이 표의 숫자는 사들인 금액이다. 값(단가)이 아니다.)"
    added_back = _CASH_FLOW.search(f"{chunk.toc} {chunk.lead}")
    body = describe(chunk.table, chunk.rows, sentence, chunk.unit or "", signs=not added_back) if chunk.table else ""
    body = body or in_eok(chunk.text, sentence)
    for year, month in _SAID_MONTH.findall(sentence):  # "2026년 9월"과 공시의 "26년 9월"을 다른 때로 읽는다
        body = re.sub(rf"(?<!\d){year[2:]}년\s*0?{month}월", f"{year}년 {month}월", body)
    if _MERGED.search(sentence):  # "5:1의 비율로 병합"을 다섯 주를 한 주로 합쳤다는 말로 읽지 못한다
        body = _TO_ONE.sub(r"\g<0>(\1주를 1주로)", body)
        body = _FACE_VALUE.sub(_merged, body)
    return f"{head}\n{body}"


def _number_result(
    claim: Claim | NumberClaim, value: str, quantity: Quantity | None, compared: Comparison,
    notes: list[str],
) -> ClaimResult:
    answer = compared.answer
    fixed = ""
    kind = claim.metric if isinstance(claim, Claim) else claim.kind
    if compared.result == "다름" and quantity and kind in ("금액", "비율", "증가율"):
        actual = answer.value
        # "8% 늘었다"인데 실제로는 줄었으면 숫자만 바꿔서는 안 된다.
        turned = kind == "증가율" and quantity.value > 0 and (actual is None or actual < 0)
        if actual is not None and not turned:
            fixed = rewrite(value, quantity, actual)
    unknown = compared.reason if compared.result == "확인 불가" else ""
    return ClaimResult(
        quote=claim.quote,
        verdict=decide(Findings(unknown_reason=unknown, number=compared.result)),
        found=answer.display if answer else "",
        formula=answer.formula if answer else "",
        evidence=answer.evidence if answer else (),
        cause=compared.cause,
        reason=compared.reason,
        notes=(*notes, *(answer.notes if answer else ())),
        value=value,
        fixed=fixed,
        answer=answer,
    )


_MOVED = re.compile(r"(?P<up>늘었|늘어|증가|올랐|커졌|높아)|(?P<down>줄었|줄어|감소|내렸|작아|낮아|떨어)")
# 회사 전체가 아니라 일부의 매출을 말할 때 붙는 말
_PART_OF = re.compile(
    r"비중|차지|(?:부문|사업부?|제품|상품|품목군?|해외|국내|수출|내수|법인|지역|고객사?)(?:별|의)?\s*매출"
)


_DONE = re.compile(r"20\d{2}\s*년.*[았었했됐렸졌났갔왔]다\s*\.?\s*$")
_GUESS = re.compile(r"것(?:으로|이다|이었다)|보인다|전망|예상|기대|추정|듯")
# "비중을 30%로 본다"는 공시에 적힌 말을 옮긴 것이다
_SAID = re.compile(r"\d.*(?:본다|보고 있다|밝혔다|설명한다|설명했다|적었다|추산한다|꼽는다|꼽았다)\s*\.?\s*$")
# "건자재사업부문은 93억 원 순손실을 냈다"처럼 회사의 한 부분이 임자인 말
_PART_SUBJECT = re.compile(r"(?:부문|사업부|사업|법인|지점|공장|브랜드|점포)(?:은|는|이|가|의|에서)\s")
# 다른 회사의 숫자를 말할 때 붙는 말
_OTHER_FIRM = re.compile(r"(?:종속|관계|계열|자)\s?(?:회사|기업)|투자한|출자한|인수한|법인[은이의]")


def tidy(answer: ClaimList, text: str, names: tuple[str, ...] = ()) -> ClaimList:
    """모델이 옮겨 적으며 바꾼 띄어쓰기와 조사를 문장에 맞춘다. 다시 불러도 결과가 같다."""
    claims = []
    for claim in answer.claims:
        claim = claim.model_copy(update={"quote": _original(claim.quote, text)})
        value = claim.value
        if value and (number := re.search(r"[△▲\-−]?\s*\d[\d,.\s조억천백만원%]*", value)):
            if _squeeze(number.group()) in _squeeze(text):
                value = number.group().strip()
        kind = claim.kind
        # "순이익이 840억 원"을 순이익률로 적는 일이 있다
        not_rate = claim.metric == "손익 전환" or not re.search(r"율|률|%", text)
        if not_rate and claim.item in ("영업이익률", "순이익률"):
            claim = claim.model_copy(update={"item": claim.item.removesuffix("률")})
        if kind == "의견" and _DONE.search(text) and not _GUESS.search(text):
            kind = "사실"  # "2022년부터 2024년까지 줄었다"는 지나간 일이라 공시로 볼 수 있다
        if kind == "의견" and _SAID.search(text) and not _GUESS.search(text):
            kind = "사실"
        if kind == "재무수치" and not (_is_company_number(claim, text) and _is_own(claim, text, names)):
            kind = "사실"
        claims.append(claim.model_copy(update={"value": value, "kind": kind}))
    return ClaimList(claims=claims)


def distinct(claims: list[Claim]) -> list[Claim]:
    """되풀이해 적은 주장을 하나로 줄인다. 똑같은 것을 물을 주장이라 여러 번 대조해도 얻는 것이 없다."""
    found = {}
    for claim in claims:
        # 사실과 의견은 quote만 보고 대조한다. 숫자는 한 문장에 둘이 있으면 quote가 같아도 다른 주장이다
        same = claim.quote if claim.kind != "재무수치" else claim.model_dump_json()
        found.setdefault((claim.kind, _squeeze(same).rstrip(",.")), claim)
    return list(found.values())


def _original(quote: str, text: str) -> str:
    """문장에서 그 말이 적힌 부분. 낱말 몇 개만 다르면 문장 전체를 준다."""
    places = [i for i, char in enumerate(text) if not char.isspace()]
    wanted, squeezed = _squeeze(quote), _squeeze(text)
    at = squeezed.find(wanted)
    if wanted and at >= 0:
        return text[places[at] : places[at + len(wanted) - 1] + 1]
    numbers = set(_NUMBER.findall(quote))
    close = SequenceMatcher(None, wanted, squeezed, autojunk=False).ratio() > 0.8
    return text.strip() if close and numbers <= set(_NUMBER.findall(text)) else quote


def _is_company_number(claim: Claim, text: str) -> bool:
    """9개 계정과 그 비율을 회사 전체로 말한 것인지."""
    if not claim.item or _PART_OF.search(claim.quote):
        return False
    if _PART_SUBJECT.search(text) or "주당" in text:
        return False
    if claim.metric == "비율" and claim.item not in RATIOS:
        return False
    account = find_account(claim.item)
    if _OTHER_FIRM.search(text) or not account and claim.item not in RATIOS:
        return False
    labels = account.labels if account else (claim.item, claim.item.removesuffix("률"))
    return any(_squeeze(label) in _squeeze(text) for label in labels)


def _is_own(claim: Claim, text: str, names: tuple[str, ...]) -> bool:
    """이 회사의 숫자인지. 회사 이름을 모르면 그렇다고 본다."""
    account = find_account(claim.item)
    labels = account.labels if account else (claim.item, claim.item.removesuffix("률"))
    at = [text.find(label) for label in labels if label in text]
    return not (names and (at and other_name(text, min(at), names) or part_name(claim.quote, text, names)))


def _same_part(a: str, b: str) -> bool:
    a, b = _squeeze(a).rstrip(",."), _squeeze(b).rstrip(",.")
    return a in b or b in a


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


def _unknown(claim: Claim | NumberClaim, reason: str) -> ClaimResult:
    return ClaimResult(claim.quote, UNKNOWN, reason=reason)
