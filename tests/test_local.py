"""로컬 모델에게 묻는 방법과, 그 답을 코드로 바로잡는 규칙들"""

import json
import threading
from dataclasses import replace

import pytest
from pydantic import ValidationError

from tests.test_facts import MPLUS, repo  # noqa: F401
from tests.test_verify import chunk, searcher  # noqa: F401
from tracer.facts.calc import Calculator
from tracer.llm.client import LLMClient, LLMError, Reply
from tracer.llm.schemas import Claim, ClaimList, Finding, LocalClaims, NumberPair, Second
from tracer.pipeline.hints import kind_hints
from tracer.pipeline.local import LocalJudge, copied, in_digits, lines_with
from tracer.pipeline.settle import (
    amount,
    anothers_number,
    changed_to,
    in_lines,
    later_time,
    only_digits_differ,
    same_days,
    same_order,
    settle_finding,
    stayed,
)
from tracer.pipeline.verdict import NO_EVIDENCE, OPINION, OPPOSITE, UNKNOWN
from tracer.pipeline.verify import Verifier, distinct, show_chunk, tidy
from tracer.retrieval.search import Searcher, basis_of, caption_of
from tracer.retrieval.tables import Row
from tracer.retrieval.terms import widen


def finding(answer, reason="이유", numbers=(), lines=(), evidence=("E1",)):
    return Finding(
        lines=list(lines), evidence=list(evidence), compare="", answer=answer, reason=reason,
        numbers=[NumberPair(claimed=c, filed=f, unit=u) for c, f, u in numbers],
    )


def settled(found, quote, evidence="KT와 맺은 협정", said="틀림", unit=None, focus=lambda filed: ""):
    asked = []

    def second(numbers):
        asked.append(numbers)
        return Second(compare="다시 본 까닭", claim=said)

    return settle_finding(found, quote, {"E1": unit}, evidence, second, focus).label, asked


def test_partner_missing_from_the_filing():
    quote = "브리지텍은 SKT와 협정을 맺었다."
    assert settled(finding("맞다"), quote)[0] == "불충분"  # 이름이 없으면 맞다고 하지 않는다
    assert settled(finding("틀리다"), quote)[0] == "모순"  # 다른 상대가 적혀 있으면 틀린 말이다


@pytest.mark.parametrize(
    "quote, reason, turned",
    [
        ("여성 직원은 남성 직원보다 근속연수가 길다.", "남성(7.1년)이 여성(5.7년)보다 길다", True),
        ("여성 직원은 남성 직원보다 근속연수가 길다.", "여성(7.1년)이 남성(5.7년)보다 길다", False),
        ("제품 매출은 상품 매출보다 많다.", "상품 매출이 제품 매출보다 적다", False),
        ("수주잔고는 교통이 보안보다 많다.", "보안 17억 원, 교통 10억 원으로 보안이 더 많다", True),
        ("수주잔고는 보안이 교통보다 많다.", "보안 17억 원, 교통 10억 원으로 보안이 더 많다", None),
        ("매출이 늘었다.", "매출이 작년보다 많다", None),
        ("국내법인보다 해외법인에 더 많이 투자했다.", "국내법인 투자액이 해외법인 투자액보다 많다", True),
        ("국내법인보다 해외법인에 더 많이 투자했다.", "해외법인 투자액이 국내법인보다 많다", False),
        ("내수가 수출보다 많다.", "내수 매출이 수출 매출보다 많다", False),
        ("운임은 2024년보다 높다.", "운임이 31.40원으로 2024년 27.70원보다 높다", None),
        ("여직원이 남직원보다 평균 근속연수가 길다.", "남직원 평균 근속연수가 여직원보다 길다", True),
        ("펌프는 국내보다 해외에서 더 많이 팔린다.", "수출 매출이 내수 매출보다 많다", False),
        ("펌프는 국내보다 해외에서 더 많이 팔린다.", "내수 매출이 수출 매출보다 많다", True),
        ("등산 가방보다 여행 가방을 더 많이 팔았다.", "등산 가방 매출이 여행 가방의 70억 원보다 많다", True),
        ("등산 가방보다 여행 가방을 더 많이 팔았다.", "여행 가방 매출이 등산 가방보다 많다", False),
    ],
)
def test_comparison_turned_around(quote, reason, turned):
    order = same_order(quote, reason)
    assert order is (None if turned is None else not turned)


def test_reason_shown_is_the_one_behind_the_final_answer():
    found = finding("틀리다", reason="주장과 다릅니다", numbers=[("505명", "505", "명")])
    kept = settle_finding(
        found, "직원은 505명이다", {"E1": None}, "근거", lambda n: None, lambda filed: "505명으로 같다"
    )
    assert (kept.label, kept.reason) == ("지지", "505명으로 같다")


def test_reason_that_supports_the_claim_wins_over_the_answer():
    quote = "펌프는 국내보다 해외에서 더 많이 팔린다."
    assert settled(finding("틀리다", reason="수출 매출이 내수 매출보다 많다"), quote)[0] == "지지"
    missing = finding("틀리다", reason="수출 매출이 내수 매출보다 많다는 내용이 없습니다")
    assert settled(missing, quote)[0] != "지지"


def test_holder_of_the_parent_is_not_the_holder_of_the_company():
    quote = "갑전자의 최대주주는 홍길동이다."
    found = finding("맞다", reason="공시에는 (주)갑홀딩스의 최대주주가 홍길동이라고 적혀 있습니다")
    assert settled(found, quote)[0] == "모순"
    for whose in ("갑전자의", "당사의", "2026년 9월 말 기준"):
        assert settled(finding("맞다", reason=f"공시에는 {whose} 최대주주가 홍길동이다"), quote)[0] == "지지"


def test_number_of_another_row_is_not_agreement():
    evidence = (
        "[E1] 분기보고서\n[을모빌리티㈜ > 종속기업] 지분율 = 66.35%; 장부금액 = 1,691\n"
        "[㈜병코어 > 관계기업] 지분율 = 48.90%; 장부금액 = 5,278"
    )
    assert anothers_number("갑은 병코어 지분 66.35%를 갖고 있다.", ["66.35%"], evidence, ("갑",))
    assert not anothers_number("갑은 병코어 지분 48.90%를 갖고 있다.", ["48.90%"], evidence, ("갑",))
    assert not anothers_number("갑은 을모빌리티 지분 66.35%를 갖고 있다.", ["66.35%"], evidence, ("갑",))
    assert not anothers_number("갑은 정테크 지분 66.35%를 갖고 있다.", ["66.35%"], evidence, ("갑",))


def test_money_written_in_words():
    assert amount("오십일억원")[0] == 5_100_000_000
    assert amount("금일백이십억 원정")[0] == 12_000_000_000


def test_reason_that_contradicts_the_answer_is_not_agreement():
    found = finding("맞다", reason="남성(7.1년)이 여성(5.7년)보다 길다")
    assert settled(found, "여성 직원은 남성 직원보다 근속연수가 길다.")[0] == "모순"


@pytest.mark.parametrize(
    "quote, reason, label",
    [
        ("최대주주인 갑은 지분을 48.81% 갖고 있다.", "갑 및 특수관계인을 합산한 지분율이 48.81%", "모순"),
        ("갑과 특수관계인은 지분을 48.81% 갖고 있다.", "갑 및 특수관계인을 합산한 지분율이 48.81%", "지지"),
        ("갑은 지분을 36.71% 갖고 있다.", "36.71%는 특수관계인을 포함하지 않은 본인 지분", "지지"),
    ],
)
def test_share_of_one_holder_is_not_the_total(quote, reason, label):
    assert settled(finding("맞다", reason=reason), quote)[0] == label


def test_month_and_day_are_the_same_time():
    lines = ["계약일은 2026년 9월 30일입니다"]
    assert same_days("2026년 9월에 계약했다", lines) == ["2026년 9월: 공시의 2026년 9월 30일과 같은 때"]
    assert same_days("2026년 9월 29일에 계약했다", lines) == []


def test_numbers_that_differ_only_in_how_they_are_written():
    pairs = [NumberPair(claimed="5억 500만 원", filed="505", unit="백만원")]
    assert only_digits_differ("주장은 5억 500만 원이지만 공시는 505백만원이라 숫자가 다르다", pairs)
    assert not only_digits_differ("주장은 매출이라고 했지만 공시는 매입이다", pairs)


def test_reason_that_says_it_is_not_written_is_no_evidence():
    found = finding("틀리다", reason="공시에는 새 물류센터에 대한 내용이 없습니다.")
    assert settled(found, "새 물류센터를 열었다.")[0] == "불충분"


@pytest.mark.parametrize(
    "claimed, line, unit, same",
    [
        ("80억 원", "2월에 7,500,000천원, 5월에 500,000천원을 갚았습니다", None, True),
        ("34.45%", "[이재용] 지분율 = 34.45; 비고 = 제61기", None, True),
        ("600억 원", "1년 이내 = 22,500,000,000(225억 원); 2년 이내 = 37,500,000,000(375억 원)", "원", True),
        ("3억 원", "가 1,000 나 2,500", "천원", False),
        ("52명", "직원 520명", None, False),
    ],
)
def test_claimed_number_found_in_the_copied_lines(claimed, line, unit, same):
    assert in_lines(claimed, [line], unit) is same


def test_unit_written_after_the_number_comes_first():
    """표의 단위가 원이어도 "131,871백만원"은 백만원이다."""
    evidence = "[E1] 자본변동표, 단위 원\n양수가액은 131,871백만원 입니다."
    found = finding("맞다", numbers=[("1,319억 원", "131,871", "백만원")])
    assert settled(found, "사업장을 1,319억 원에 샀다.", evidence, unit="원")[0] == "지지"


def test_only_the_lines_with_the_number_are_shown_again():
    evidence = "[E1] 분기보고서\n[가] 금액 = 1,200,000\n[나] 금액 = 3,400\n\n[E2] 사업보고서\n[다] 금액 = 500"
    assert lines_with(["1,200"], evidence) == "분기보고서\n[가] 금액 = 1,200,000"
    assert lines_with(["77"], evidence) == ""


def test_calculated_lines_made_up_by_the_model_are_replaced():
    evidence = "[E1] 분기보고서\n[국내] 매출 = 30\n[해외] 매출 = 70\n(계산) 해외는 국내의 2.3배"
    assert copied(["(계산) 국내 비중은 50%"], evidence, "국내 매출이 많다") == ["[국내] 매출 = 30"]
    assert copied(["(계산) 해외는 국내의 2.3배"], evidence, "국내") == ["(계산) 해외는 국내의 2.3배"]


def claims(quote, **fields):
    empty = dict.fromkeys(("item", "metric", "value", "compared_with", "period", "basis"))
    return ClaimList(claims=[Claim(**{"quote": quote, "kind": "재무수치", **empty, **fields})])


def test_a_part_of_the_company_is_not_the_company():
    text = "건자재사업부문은 2026년 1~9월 93억 원의 순손실을 냈다."
    assert tidy(claims(text, item="당기순이익", metric="금액", value="93억 원"), text).claims[0].kind == "사실"
    text = "회사는 2026년 1~9월 93억 원의 순손실을 냈다."
    assert tidy(claims(text, item="당기순이익", metric="금액", value="93억 원"), text).claims[0].kind == "재무수치"


def test_reported_view_with_a_number_can_be_checked():
    said = "회사는 해외 비중을 30%로 본다."
    assert tidy(claims(said, kind="의견"), said).claims[0].kind == "사실"
    hoped = "해외 비중은 앞으로 30%까지 늘 것으로 본다."
    assert tidy(claims(hoped, kind="의견"), hoped).claims[0].kind == "의견"


def test_hints_follow_the_sentence():
    assert any("양수인은 산 쪽" in h for h in kind_hints("회사는 토지를 팔았다."))
    assert any("존속" in h for h in kind_hints("자회사를 흡수합병했다."))


def test_note_words_are_added_to_the_search():
    assert "유동성위험" in widen("1년 안에 갚아야 하는 돈이 절반을 넘는다.", [])
    assert "환위험" in widen("환율이 오르면 손익이 는다.", [])


def test_basis_comes_from_the_table_of_contents():
    assert basis_of("III. 재무에 관한 사항 > 3. 연결재무제표 주석") == "연결"
    assert basis_of("III. 재무에 관한 사항 > 5. 재무제표 주석") == "별도"
    assert basis_of("II. 사업의 내용 > 5. 재무제표 주석") == ""


def test_title_in_its_own_table():
    assert caption_of("당분기 | (단위 : 천원)") == "당분기"
    assert caption_of("구분 | 단위 | 금액") == ""


def test_unit_is_taken_from_the_table_with_the_number():
    """백만원 표와 원으로 적은 공시를 함께 근거로 들어도 30억 원은 30억 원이다."""
    evidence = "[E1] 신탁계약 현황, 단위 백만원\n계약금액 = 3,000\n\n[E2] 신탁계약 체결 결정\n계약금액(원) | 3,000,000,000"
    found = finding("맞다", numbers=[("30억 원", "3,000,000,000", "원")], evidence=("E1", "E2"))
    label = settle_finding(
        found, "30억 원 규모의 신탁계약을 맺었다.", {"E1": "백만원", "E2": None}, evidence,
        lambda numbers: "틀림", lambda filed: False,
    ).label
    assert label == "지지"


@pytest.mark.parametrize(
    "quote, line, label",
    [
        ("주당 215원의 순이익을 냈다.", "[기본주당순이익] 당분기 3개월 = (215); 누적 = 27", "모순"),
        ("주당 215원의 순손실을 냈다.", "[기본주당순이익] 당분기 3개월 = (215); 누적 = 27", "지지"),
        ("주당 215원의 순이익을 냈다.", "[기본주당순이익] 당분기 3개월 = 215; 누적 = 27", "지지"),
    ],
)
def test_loss_in_brackets_is_not_a_profit(quote, line, label):
    found = finding("맞다", numbers=[("215원", "215", "원")], lines=[line])
    assert settled(found, quote, evidence=line)[0] == label


def test_matching_numbers_are_shown_with_their_lines_before_disagreeing():
    """주장한 숫자가 다 있는데 틀리다고 하면 그 숫자가 적힌 줄만 두고 묻는다."""
    found = finding("틀리다", numbers=[("505명", "505", "명")])
    shown = []
    assert settled(found, "직원은 505명이다", focus=lambda filed: shown.append(filed) or "같은 값")[0] == "지지"
    assert shown == [["505"]]
    assert settled(found, "직원은 505명이다", focus=lambda filed: "") == (
        "모순", ["505명: 공시에 같은 숫자가 있음"]
    )


def answered(answer):
    return {
        "lines": ["공장은 안산에 있습니다"], "evidence": [] if answer == "모른다" else ["E1"],
        "compare": "", "answer": answer, "numbers": [], "reason": answer,
    }


class Votes:
    """몇 번째 물음인지(sample)와 생각하게 했는지에 따라 정해 둔 답을 준다."""

    model, local = "fake", True

    def __init__(self, *answers, thought=None):
        self.answers, self.thought, self.thinking = answers, thought, 0
        self.lock = threading.Lock()

    def complete(self, system, user, name, schema, sample=0, think=False):
        with self.lock:
            self.thinking += think
        if name == "Second":
            return Reply(json.dumps({"compare": "", "claim": "틀림"}))
        answer = self.thought if think else self.answers[sample - 1]
        return Reply(json.dumps(answered(answer)) if answer else "{}")


def judged(backend, text="공장은 안산에 있다."):
    return LocalJudge(LLMClient(backend), text, text, "[E1] 공장은 안산에 있습니다", [], ()).run().label


@pytest.fixture(autouse=True)
def one_evidence(monkeypatch):
    monkeypatch.setattr(LocalJudge, "_check", lambda self, answer: "")


def test_same_answers_are_taken_without_thinking():
    backend = Votes("맞다", "맞다", "맞다")
    assert judged(backend) == "지지" and backend.thinking == 0


def test_split_answers_are_thought_over():
    backend = Votes("맞다", "맞다", "틀리다", thought="틀리다")
    assert judged(backend) == "모순" and backend.thinking == 1


def test_sentence_called_an_opinion_is_looked_at_again(repo, searcher):  # noqa: F811
    """"매출의 대부분을 채굴로 번다"는 공시를 보면 가릴 수 있는 말이다."""
    text = "회사는 매출의 대부분을 장비 제조로 번다."

    class Backend(Votes):
        def __init__(self, kind):
            super().__init__(*["모른다"] * 3)
            self.kind = kind

        def complete(self, system, user, name, schema, sample=0, think=False):
            if name == "LocalClaims":
                [asked] = claims(text, kind="의견").claims
                return Reply(json.dumps({"claims": [asked.model_dump()]}))
            if name == "Opinion":
                return Reply(json.dumps({"why": "", "kind": self.kind}))
            return super().complete(system, user, name, schema, sample, think)

    for kind, verdict in (("의견", OPINION), ("자료로 가림", NO_EVIDENCE)):
        calc = Calculator(repo, MPLUS, "20261225")
        [result] = Verifier(calc, searcher, LLMClient(Backend(kind))).run(text)
        assert [c.verdict for c in result.claims] == [verdict]


def test_reputation_is_not_in_filings(repo, searcher):  # noqa: F811
    text = "장비는 불량이 가장 적다는 평가를 고객들에게 받는다."
    backend = Votes("맞다")
    backend.complete = lambda *a, **k: Reply(claims(text).model_dump_json())
    [result] = Verifier(Calculator(repo, MPLUS, "20261225"), searcher, LLMClient(backend)).run(text)
    assert [c.verdict for c in result.claims] == [UNKNOWN]


def test_thinking_starts_as_soon_as_two_answers_differ():
    thinking = threading.Event()

    class Backend(Votes):
        def complete(self, system, user, name, schema, sample=0, think=False):
            if think:
                thinking.set()
            elif sample == 3:  # 셋째 답은 길게 생각하기를 시작한 뒤에야 온다
                assert thinking.wait(5)
            return super().complete(system, user, name, schema, sample, think)

    backend = Backend("맞다", "틀리다", "맞다", thought="틀리다")
    assert judged(backend) == "모순" and backend.thinking == 1


def test_majority_is_used_when_thinking_fails():
    backend = Votes("맞다", "틀리다", "맞다")
    assert judged(backend) == "지지" and backend.thinking == 2  # 형식이 틀리면 한 번 다시 묻는다


def test_nothing_usable_is_an_error():
    with pytest.raises(LLMError):
        judged(Votes(None, None, None))


def test_claim_written_over_and_over_is_checked_once(repo, searcher):  # noqa: F811
    """한 문장을 여덟 번 적어 주어, 같은 것을 스물네 번 묻고 여덟 번 길게 생각한 일이 있다."""
    text = "회사는 자기주식을 소각했다."
    asked = []

    class Backend(Votes):
        def complete(self, system, user, name, schema, sample=0, think=False):
            if name == "LocalClaims":
                [one] = claims(text, kind="사실").claims
                return Reply(json.dumps({"claims": [one.model_dump()] * 3 + [one.model_dump() | {"quote": text[:-1]}]}))
            asked.append(name)
            return super().complete(system, user, name, schema, sample, think)

    verifier = Verifier(Calculator(repo, MPLUS, "20261225"), searcher, LLMClient(Backend(*["모른다"] * 3)))
    [result] = verifier.run(text)
    assert [(c.quote, c.verdict) for c in result.claims] == [(text, NO_EVIDENCE)]
    assert asked.count("Finding") == 3


def test_two_numbers_in_one_quote_are_two_claims():
    text = "매출은 300억 원으로 10% 늘었다."
    money = claims(text, item="매출액", metric="금액", value="300억 원").claims
    rate = claims(text, item="매출액", metric="증가율", value="10%").claims
    assert distinct([*money, *rate, *money]) == [*money, *rate]


def test_local_model_cannot_fill_in_an_item_for_a_fact():
    """사실에 매출액, 영업이익을 차례로 붙여 가며 같은 주장을 되풀이하던 것을 답의 모양에서 막는다."""
    fact = claims("회사는 자기주식을 소각했다.", kind="사실").claims[0].model_dump()
    assert LocalClaims.model_validate({"claims": [fact]})
    with pytest.raises(ValidationError):
        LocalClaims.model_validate({"claims": [fact | {"item": "매출액"}]})


def test_sentence_that_cannot_be_split_is_checked_whole(repo, searcher):  # noqa: F811
    class Backend(Votes):
        def complete(self, system, user, name, schema, sample=0, think=False):
            if name == "LocalClaims":
                return Reply("{}")
            return super().complete(system, user, name, schema, sample, think)

    text = "회사는 자기주식을 소각했다."
    verifier = Verifier(Calculator(repo, MPLUS, "20261225"), searcher, LLMClient(Backend(*["모른다"] * 3)))
    [result] = verifier.run(text)
    assert [(c.quote, c.verdict) for c in result.claims] == [(text, NO_EVIDENCE)]


def test_standard_tables_of_the_newest_report_are_always_shown():
    """직원 수는 어느 보고서에나 같은 표에 있다. 낱말이 덜 맞아도 가장 최근 것을 함께 준다."""
    staff, others = "사업부문 | 직원수 | 평균근속연수 | 연간급여총액\n전체 | {} | 5.1 | 900", "플랫폼 직원은 40명이 안 됩니다"
    toc = "VIII. 임원 및 직원 등에 관한 사항 > 1. 임원 및 직원 등의 현황"
    places = [chunk(f"p{i}", f"{others} {i}") for i in range(8)]
    places += [chunk("old", staff.format(52), "20260813000001", toc), chunk("new", staff.format(38), toc=toc)]
    found = [c.span_id for c in Searcher(places).search("플랫폼 직원은 40명이 안 된다.")]
    assert len(found) == 5 and "new" in found and "old" not in found


def test_change_to_the_named_holder_is_agreement():
    filed = "공시에는 2026 년 3 월 31 일에 최대주주가 ㈜가나에서 ㈜다라 외 1 인으로 변경되었다고 적혀 있습니다."
    assert changed_to("2026년에 최대주주가 다라로 바뀌었다", filed)
    assert not changed_to("2026년에 최대주주가 가나로 바뀌었다", filed)
    assert not changed_to("2025년에 최대주주가 다라로 바뀌었다", filed)


def test_answer_about_a_later_year_is_not_taken():
    later = "매출액은 2025년(956,610)에서 2026년 1~9월(759,052)로 감소하였습니다."
    assert later_time("자체공사 매출은 2025년에 전년보다 줄었다", later)
    assert not later_time("자체공사 매출은 2024년부터 계속 줄었다", later)
    assert not later_time("자체공사 매출은 2026년 1~9월 1년 전보다 줄었다", later)


def test_counts_are_written_in_digits():
    assert in_digits("주식 열 주를 한 주로 합쳤다.") == "주식 10주를 1주로 합쳤다."
    assert in_digits("거래처가 두 곳 있다.") == "거래처가 2곳 있다."
    for text in ("한 해를 넘었다.", "두 배로 늘었다.", "세 개발사가 있다.", "이 한 건설사", "유한 주식"):
        assert in_digits(text) == text


def test_praise_is_asked_about_even_when_called_a_fact(repo, searcher):  # noqa: F811
    text = "장비는 업계에서 가장 뛰어난 제품이다."

    class Backend(Votes):
        def complete(self, system, user, name, schema, sample=0, think=False):
            if name == "LocalClaims":
                return Reply(claims(text, kind="사실").model_dump_json())
            if name == "Opinion":
                return Reply(json.dumps({"why": "", "kind": "의견"}))
            return super().complete(system, user, name, schema, sample, think)

    [result] = Verifier(Calculator(repo, MPLUS, "20261225"), searcher, LLMClient(Backend(*["맞다"] * 3))).run(text)
    assert [c.verdict for c in result.claims] == [OPINION]


def test_units_are_not_names():
    found = finding("맞다", numbers=[("1,000원", "1,001.70", "원")])
    assert settled(found, "강판 값은 1kg에 1,000원을 조금 넘는다.", "강판 1,001.70", unit="원")[0] == "지지"


def test_head_office_and_credit_ratings_have_their_places():
    toc = "I. 회사의 개요 > 1. 회사의 개요"
    places = [chunk(f"p{i}", f"본사 건물 {i}층을 고쳤다") for i in range(8)]
    places += [chunk("office", "본사의 주소 : 부산광역시 기장군 장안읍 산단로 1", toc=toc)]
    places += [chunk(f"q{i}", f"공장 {i}의 설비를 고쳤다") for i in range(4)]
    places += [chunk("rating", "평가일 | 평가대상 | 신용등급\n2026.06.19 | 기업어음 | A3+\n2025.12.23 | 기업어음 | A3+", toc=toc)]
    found = Searcher(places)
    assert "office" in [c.span_id for c in found.search("본사는 양산에 있다.")]
    assert "rating" in [c.span_id for c in found.search("기업어음 신용등급은 올랐다.")]


def test_who_is_ahead():
    quote, reason = "롯데렌탈이 AJ네트웍스를 앞선다.", "AJ네트웍스가 63%로 롯데렌탈의 19%보다 앞서 있다고 적혀 있습니다."
    assert same_order(quote, reason) is False
    assert same_order("AJ네트웍스가 롯데렌탈을 앞선다.", reason) is True
    label, asked = settled(finding("틀리다", reason), quote, "롯데렌탈 19% AJ네트웍스 63%", said="맞음")
    assert (label, asked) == ("모순", [])  # 다시 물으면 같은 까닭을 대며 맞다고 하는 일이 있다


def test_unchanged_is_against_a_change():
    reason = "신용등급은 A3+로 유지되었습니다."
    assert stayed("기업어음 신용등급은 2026년에 올랐다.", reason)
    assert not stayed("신용등급은 바뀌지 않았다.", reason) and not stayed("등급은 A3+다.", reason)
    assert settled(finding("틀리다", reason), "신용등급은 올랐다.", said="나오지 않음")[0] == "모순"


@pytest.mark.parametrize(
    ("text", "verdict"),
    [("장비는 고객이 믿고 찾는 제품이다.", OPINION), ("장비는 널리 사랑받는다.", OPINION), ("동인기연은 장비를 만든다.", NO_EVIDENCE)],
)
def test_loved_products_are_opinions(repo, searcher, text, verdict):  # noqa: F811
    class Backend(Votes):
        def complete(self, system, user, name, schema, sample=0, think=False):
            assert name != "Opinion"
            if name == "LocalClaims":
                return Reply(claims(text, kind="사실").model_dump_json())
            return super().complete(system, user, name, schema, sample, think)

    [result] = Verifier(Calculator(repo, MPLUS, "20261225"), searcher, LLMClient(Backend(*["모른다"] * 3))).run(text)
    assert [c.verdict for c in result.claims] == [verdict]


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        ("공장 직원들은 다른 회사 직원보다 일에 만족한다.", UNKNOWN),
        ("아파트에 사는 사람들은 대부분 집에 만족한다.", UNKNOWN),
        ("배송 서비스는 고객 만족도가 업계에서 가장 높다.", OPINION),
    ],
)
def test_feelings_are_not_in_filings(repo, searcher, text, verdict):  # noqa: F811
    class Backend(Votes):
        def complete(self, system, user, name, schema, sample=0, think=False):
            if name == "Opinion":
                return Reply(json.dumps({"why": "", "kind": "의견"}))
            return Reply(claims(text, kind="의견").model_dump_json())

    [result] = Verifier(Calculator(repo, MPLUS, "20261225"), searcher, LLMClient(Backend())).run(text)
    assert [c.verdict for c in result.claims] == [verdict]


def test_buying_what_the_filings_never_mention(repo, searcher):  # noqa: F811
    """다른 회사를 인수한 일을 대고 틀렸다고 하지 않는다."""
    class Backend(Votes):
        def complete(self, system, user, name, schema, sample=0, think=False):
            if name == "LocalClaims":
                return Reply(claims(text).model_dump_json())
            return super().complete(system, user, name, schema, sample, think)

    for text, verdict in (("2026년 드론 회사를 인수했다.", NO_EVIDENCE), ("2026년 이차전지 장비를 수출했다.", OPPOSITE)):
        backend = Backend("틀리다", "틀리다", "틀리다")
        [result] = Verifier(Calculator(repo, MPLUS, "20261225"), searcher, LLMClient(backend)).run(text)
        assert [c.verdict for c in result.claims] == [verdict]


def test_notes_on_the_evidence():
    bought = replace(chunk("t", "패널 | 755"), lead="가. 주요 원재료 등의 현황", table=(Row(("패널",), (), 0),))
    assert "값(단가)이 아니다" in show_chunk(bought, "패널 값은 내렸다") and "아니다" not in show_chunk(bought, "패널을 산다")
    merged = chunk("p", "26년 9월 1일 5:1의 비율로 보통주를 병합하였습니다.")
    assert "2026년 9월 1일 5:1(5주를 1주로)의 비율로" in show_chunk(merged, "2026년 9월 5주를 1주로 합쳤다")
    assert "(5주를 1주로)" not in show_chunk(merged, "주식 수가 줄었다")
    face = chunk("p", "1주의 액면 금액이 500원에서 5,000원으로 변경되었습니다.")
    assert "5,000원으로(10주를 1주로) 변경" in show_chunk(face, "2026년 주식 열 주를 한 주로 합쳤다")
    assert any("몫" in h or "차지한다" in h for h in kind_hints("고객 한 곳에서 매출의 30% 넘게 올렸다."))
