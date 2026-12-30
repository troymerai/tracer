"""공시로 맞고 틀림을 가릴 수 없는 문장과, 다른 회사나 일부 제품의 이야기."""

from types import SimpleNamespace

import pytest

from tests.test_facts import MPLUS, repo  # noqa: F401
from tests.test_verify import FakeBackend, searcher  # noqa: F401
from tracer.drafts.names import name_places, other_name, subject_firm
from tracer.drafts.sentences import split_sentences
from tracer.facts.calc import Calculator, Period
from tracer.llm.client import LLMClient
from tracer.pipeline.scope import PRICE, out_of_scope
from tracer.pipeline.verify import Verifier, _weak
from tracer.pipeline.whose import part_name

LAST = Period(2026, 3, False)




@pytest.mark.parametrize(
    "text",
    [
        "목표주가를 120,000원으로 상향한다.",
        "현재 주가는 2027년 예상 PER 8.5배 수준이다.",
        "4분기 매출액은 400억 원으로 늘어날 것으로 예상한다.",
        "영업적자 전망을 1조원에서 2조원으로 확대했다.",
        "내년에도 성장이 이어질 것으로 보인다.",
        "수익성은 점차 나아질 전망.",
    ],
)
def test_views_of_the_writer_are_left_out(text):
    assert out_of_scope(text, [], LAST)


@pytest.mark.parametrize(
    "text",
    [
        "회사는 2027년까지 공장을 증설할 계획이다.",
        "자기주식 1만 주를 주당 5,000원에 취득했다.",
        "매출이 늘어난 것으로 보인다.",
        "2026년 3분기 매출액은 187억 원이다.",
    ],
)
def test_what_a_filing_may_say_is_kept(text):
    assert not out_of_scope(text, [], LAST)


def test_price_goes_on_in_the_next_sentence():
    text = "7월과 10월 두 차례 가격 조정 이후 악재를 소화하는 모습이다."
    assert out_of_scope(text, [], LAST, PRICE) == PRICE
    assert not out_of_scope(text, [], LAST)
    assert not out_of_scope("매출은 급등했다.", [], LAST, PRICE)


def test_unfinished_year_is_a_forecast():
    text = "2026년 연간 매출은 2조 원으로 전망된다."
    assert out_of_scope(text, [Period(2026, 4, True)], LAST)
    assert not out_of_scope("2025년 매출은 회사 전망을 웃돌았다.", [Period(2025, 4, True)], LAST)


NAMES = ("켐트로스",)


@pytest.mark.parametrize(
    ("quote", "part"),
    [
        ("코팅용 폴리머가 150억 원", "폴리머"),
        ("3Q26 누적 식품소재 매출 120억 원", "식품소재"),
        ("국내 제과 5개사의 합산 실적은 매출액 1조 원", "5개사"),
        ("Sauce가 30억 원의 매출을 기록", "Sauce"),
    ],
)
def test_amount_of_a_part_is_known(quote, part):
    assert part in part_name(quote, quote, NAMES)


@pytest.mark.parametrize(
    "quote",
    [
        "2026년 3분기 누적 매출액은 300억 원으로 전년 동기(200억 원) 대비 50% 늘었다.",
        "켐트로스의 3분기 영업이익은 98억 원이다.",
        "분기별 매출은 1분기 174억 원",
        "영업이익은 30억 원(OPM 10.0%)",
    ],
)
def test_amount_of_the_company_is_not_a_part(quote):
    assert part_name(quote, quote, NAMES) == ""


def test_names_of_other_firms():
    assert name_places("심텍홀딩스의 매출", ("심텍",)) == []
    assert name_places("심텍의 매출", ("심텍",)) == [(0, 2)]
    text = "SK하이닉스의 매출액은 10조 원이다."
    assert other_name(text, len(text), ("삼성전자",)) == "SK하이닉스"
    assert subject_firm(text, ("삼성전자",), {"SK하이닉스"}) == "SK하이닉스"
    assert subject_firm("삼성전자와 SK하이닉스의 매출", ("삼성전자",), {"SK하이닉스"}) == ""
    assert subject_firm("반도체 업황이 좋아졌다.", ("삼성전자",), {"SK하이닉스"}) == ""


def test_only_the_other_firm_is_left_out(repo, searcher, monkeypatch):  # noqa: F811
    text = "가나화학은 국내 1위 업체다. 매출은 777억 원이다. 엠플러스는 이차전지 조립장비를 만든다.\n조립장비를 판다."
    verifier = Verifier(Calculator(repo, MPLUS, "20261225"), searcher, LLMClient(FakeBackend()), {"가나화학"})
    verifier.names = ("엠플러스",)
    monkeypatch.setattr("tracer.pipeline.verify.subject_firm", lambda text, names, firms: "가나화학" if "가나화학" in text else "")
    assert verifier._others(text, split_sentences(text)) == ["가나화학", "가나화학", "", ""]
    # 공시에 나오는 회사(자회사, 거래처)의 이야기는 견줄 수 있다
    text = "당사가 아닌 가나화학의 이야기다."
    assert verifier._others(text, split_sentences(text)) == [""]


@pytest.mark.parametrize(
    ("quote", "reason", "weak"),
    [
        ("매출 비중은 41.91%다", "공시에는 매출 비중이 41.91%로 적혀 있습니다.", True),
        ("가동률은 88%다", "공시에는 가동률이 87.7%로 적혀 있습니다.", True),
        ("직원은 291명이다", "공시에는 직원이 339명으로 적혀 있습니다.", False),
        ("공장을 2026년에 지었다", "공시에는 공장을 2025년에 지었다고 적혀 있습니다.", False),
        ("이미 100억 원을 넘었다", "공시에는 100억 원을 넘지 않는다고 적혀 있습니다.", False),
    ],
)
def test_contradiction_that_repeats_the_claim_is_weak(quote, reason, weak):
    assert _weak(quote, reason, quote, ()) is weak


def test_contradiction_about_another_line_is_weak():
    quote = "코팅용 폴리머가 150억 원이다"
    assert _weak(quote, "공시에는 매출이 500억 원으로 적혀 있습니다.", quote, NAMES)
    assert not _weak(quote, "공시에는 폴리머 매출이 180억 원으로 적혀 있습니다.", quote, NAMES)


@pytest.mark.parametrize(
    ("quote", "text", "part"),
    [
        ("영업이익은 30조 원", "반도체(DS) 부문 매출액은 80조 원, 영업이익은 30조 원이다.", "반도체(DS) 부문"),
        ("자본총계는 3,739억 원", "켐트로스홀딩스 자산총계, 자본총계는 3,739억 원이다.", "켐트로스홀딩스"),
        ("영업이익은 90억 원", "켐트로스의 매출은 100억 원, 영업이익은 90억 원이다.", ""),
        ("영업이익은 90억 원", "폴리머 매출은 10억 원이고 회사 영업이익은 90억 원이다.", ""),
        ("당기순이익은 90억 원", "폴리머 매출은 10억 원이고 당기순이익은 90억 원이다.", ""),
    ],
)
def test_part_goes_on_to_the_next_item(quote, text, part):
    assert part_name(quote, text, NAMES) == part


def test_similar_name_in_the_reason_is_weak():
    quote = "반도체 소재 매출액은 300억 원"
    assert _weak(quote, "공시에는 첨단&반도체 소재 매출이 538억 원으로 적혀 있습니다.", quote, NAMES)
    assert not _weak(quote, "공시에는 반도체 소재 매출이 538억 원으로 적혀 있습니다.", quote, NAMES)
    quote = "카메라용 기판 매출액은 70억 원"
    assert _weak(quote, "공시에는 Module PCB 매출액이 3,467억 원으로 적혀 있습니다.", quote, NAMES)


@pytest.mark.parametrize(
    ("text", "period"),
    [
        ("2025년 들어서며 매출 1.41조 원을 기록했다.", Period(2025, 4, True)),
        ("2026년 들어서며 매출 1.41조 원을 기록했다.", None),
        ("2025년 3분기 매출은 100억 원이다.", Period(2025, 3, False)),
        ("2024년 매출은 100억 원, 2025년 매출은 120억 원이다.", None),
        ("2025년 4월에 합병한 회사의 매출은 100억 원이다.", None),
    ],
)
def test_time_said_in_the_sentence_itself(text, period):
    verifier = Verifier.__new__(Verifier)
    verifier.calc = SimpleNamespace(fiscal_month=12, as_of="20261224")
    assert verifier._own_period(text) == period


def test_reason_about_something_else_than_the_words_before_the_bracket_is_weak():
    text = "아직 전환하지 않은 CB 물량은 70억 원(지분율 4.2%)이다."
    assert _weak("지분율 4.2%", "공시에는 최대주주와 특수관계인의 지분율이 15.54%로 적혀 있습니다.", text, NAMES)
    assert not _weak("지분율 4.2%", "공시에는 CB 물량의 지분율이 6.1%로 적혀 있습니다.", text, NAMES)


def test_part_goes_on_over_the_year_ago():
    text = "소형 가전 사업 2026년 3분기 누적 매출액은 300억 원을 기록, 전년 동 기간 매출액 200억 원 대비 50% 늘었다."
    assert "가전" in part_name("전년 동 기간 매출액 200억 원 대비 50% 늘었다", text, NAMES)
