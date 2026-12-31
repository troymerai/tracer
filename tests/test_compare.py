from dataclasses import replace
from decimal import Decimal

import pytest

from tracer.facts.calc import Answer, Calculator, Period
from tracer.facts.compare import (
    Target,
    compare_quantity,
    compare_turn,
    matches,
    parse_quantity,
    signed,
)
from tests.test_facts import DAEBO, MPLUS, repo  # noqa: F401


@pytest.mark.parametrize(
    ("text", "value", "unit", "step"),
    [
        ("359억 원", 35_900_000_000, "원", 10**8),
        ("1조 2,345억원", 1_234_500_000_000, "원", 10**8),
        ("1.2조 원", 1_200_000_000_000, "원", 10**11),
        ("4,476백만 원", 4_476_000_000, "원", 10**6),
        ("35,917,170,806원", 35_917_170_806, "원", 1),
        ("△12.5%", Decimal("-12.5"), "%", Decimal("0.1")),
        ("8%", 8, "%", 1),
    ],
)
def test_parse_quantity(text, value, unit, step):
    quantity = parse_quantity(text)
    assert (quantity.value, quantity.unit, quantity.step) == (value, unit, step)


@pytest.mark.parametrize("text", ["3%포인트", "3%p", "116,872주", "15명", "많이"])
def test_other_units_are_refused(text):
    assert parse_quantity(text) is None


@pytest.mark.parametrize(
    ("text", "approximate"),
    [("약 359억 원", True), ("350억여 원", True), ("359억 원 가량", True), ("359억 원", False)],
)
def test_approximate_words(text, approximate):
    assert parse_quantity(text).approximate is approximate


def test_rounding_follows_the_draft():
    assert matches(parse_quantity("359억 원"), 35_917_170_806)
    assert not matches(parse_quantity("360억 원"), 35_917_170_806)
    assert matches(parse_quantity("359.2억 원"), 35_917_170_806)
    assert matches(parse_quantity("0.5%"), Decimal("0.45"))  # 반은 올린다
    assert matches(parse_quantity("△45억 원"), -4_475_659_852)


def test_words_that_mean_minus():
    amount = parse_quantity("45억 원")
    assert signed(amount, "영업손실은 45억 원", False).value == -4_500_000_000
    assert signed(amount, "영업이익은 45억 원", False).value == 4_500_000_000
    assert signed(parse_quantity("15%"), "15% 줄었다", True).value == -15
    # 매출이 줄어 남은 금액은 음수가 아니다.
    assert signed(amount, "매출은 45억 원으로 감소", False).value == 4_500_000_000


Q3 = Period(2026, 3, False)
NINE = Period(2026, 3, True)


@pytest.mark.parametrize(
    ("target", "text", "result", "cause"),
    [
        (Target("매출액", "금액", Q3), "359억 원", "일치", ""),
        (Target("영업이익률", "비율", Q3), "8.2%", "다름", "누적 값을 씀"),
        (Target("매출총이익", "금액", NINE), "317억 원", "다름", "전년 값을 씀"),
        (Target("매출액", "금액", NINE), "118.9억 원", "다름", "단위 착오 (10배 작게 씀)"),
        (Target("매출액", "금액", Q3), "500억 원", "다름", ""),
        (Target("매출액", "금액", Q3), "359.1억 원", "일치", ""),  # 359.17억 원에서 끝자리를 버렸다
        (Target("매출액", "금액", Q3), "358억 원", "다름", ""),
        (Target("매출액", "금액", Q3), "약 360억 원", "일치", ""),
        (Target("매출액", "금액", Q3), "350억 원 정도", "일치", ""),
        (Target("매출액", "금액", Q3), "약 385억 원", "확인 불가", ""),  # 조금 벗어나면 사람이 본다
        (Target("매출액", "금액", Q3), "약 500억 원", "다름", ""),
        (Target("매출액", "금액", Q3), "10%", "확인 불가", ""),
        (Target("매출액", "금액", Period(2020, 4, True)), "10억 원", "확인 불가", ""),
        (Target("자산총계", "금액", NINE), "2,145억 원", "일치", ""),
    ],
)
def test_compare(repo, target, text, result, cause):  # noqa: F811
    calc = Calculator(repo, MPLUS, "20261225")
    compared = compare_quantity(calc, target, parse_quantity(text))
    assert (compared.result, compared.cause) == (result, cause)


def test_quarter_before(repo, monkeypatch):  # noqa: F811
    assert str(Period(2026, 1, False).quarter_before()) == "2025년 4분기"
    calc = Calculator(repo, MPLUS, "20261225")
    this_quarter = calc.amount("revenue", Q3)
    real = calc._amount

    def amount(code, period, fs_div="CFS"):  # 2분기 보고서는 시험 자료에 없다
        if period == Period(2026, 2, False):
            return replace(this_quarter, period=period, value=this_quarter.value * 2)
        return real(code, period, fs_div)

    monkeypatch.setattr(calc, "_amount", amount)
    target = Target("매출액", "증가율", Q3, against="직전 분기")
    assert compare_quantity(calc, target, parse_quantity("-50.0%")).result == "일치"
    wrong = compare_quantity(calc, target, parse_quantity("-59.2%"))
    assert (wrong.result, wrong.cause) == ("다름", "전년 동기 대비 값을 씀")
    nine = compare_quantity(calc, replace(target, period=NINE), parse_quantity("-50.0%"))
    assert (nine.result, nine.reason) == ("확인 불가", "누적 값은 직전 분기와 비교하지 않습니다")


def test_turn(repo):  # noqa: F811
    calc = Calculator(repo, DAEBO, "20241231")
    target = Target("영업이익", "손익 전환", Period(2024, 2, True))
    assert compare_turn(calc, target, "적자 전환").result == "일치"
    assert compare_turn(calc, target, "흑자 전환").result == "다름"


def test_huge_growth_from_rounded_amounts(monkeypatch):
    calc = Calculator(None, "00000000", "20261225")
    answer = Answer("영업이익 증가율", NINE, "CFS", Decimal("10988.01"), "%", "", ())
    monkeypatch.setattr(calc, "growth", lambda *a: answer)
    target = Target("영업이익", "증가율", NINE)
    assert compare_quantity(calc, target, parse_quantity("+10,987%")).result == "일치"
    monkeypatch.setattr("tracer.facts.compare.find_cause", lambda *a: "")
    assert compare_quantity(calc, target, parse_quantity("+10,887%")).result == "다름"
