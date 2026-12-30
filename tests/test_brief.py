"""증권사 보고서에서 줄여 쓴 실적을 모델 없이 읽는다."""

import pytest

from tracer.facts.calc import Period
from tracer.pipeline.brief import read_brief

LAST = Period(2026, 3, False)
NAMES = ("엠플러스",)


def read(text):
    claims, more = read_brief(text, NAMES, 12, LAST)
    return [(c.item, c.kind, c.value, str(c.period) if c.period else "") for c in claims], more


def test_growth_and_margin_in_brackets():
    found, more = read("엠플러스의 2026년 3분기 매출액은 359억원(YoY -59.2%), 영업이익은 45억원(영업이익률 12.5%)을 기록했다.")
    quarter = str(Period(2026, 3, False))
    assert found == [
        ("매출액", "금액", "359억원", quarter), ("매출액", "증가율", "-59.2%", quarter),
        ("영업이익", "금액", "45억원", quarter), ("영업이익률", "비율", "12.5%", quarter),
    ]
    assert not more


def test_values_in_a_row():
    found, _ = read("2026년 3분기 매출액, 영업이익은 각각 2.5조 원, 1,200억 원이다.")
    assert [f[:3] for f in found] == [("매출액", "금액", "2.5조 원"), ("영업이익", "금액", "1,200억 원")]


def test_part_of_the_company_is_not_read():
    found, more = read("2026년 3분기 매출액은 359억 원이고 이 중 조립장비 부문 매출액은 200억 원이다.")
    assert [f[2] for f in found] == ["359억 원"] and more


def test_quarters_in_a_row_have_their_own_times():
    found, _ = read("분기별 매출 추이를 보면 1분기 100억 원(+10.5% YoY), 2분기 120억 원(+20.1% YoY), 3분기 130억 원이다.")
    assert [(value, when) for _, kind, value, when in found if kind == "금액"] == [
        (f"{value} 원", str(Period(2026, quarter, False))) for quarter, value in ((1, "100억"), (2, "120억"), (3, "130억"))
    ]
    assert [value for _, kind, value, _ in found if kind == "증가율"] == ["+10.5%", "+20.1%"]


def test_year_ago_in_brackets_is_the_year_ago():
    found, _ = read("2026년 3분기 누적 영업이익은 40억 원으로 전년 동기(-7억 원, 영업이익률 -2.1%) 대비 흑자전환했다.")
    now, before = str(Period(2026, 3, True)), str(Period(2025, 3, True))
    assert found == [
        ("영업이익", "금액", "40억 원", now), ("영업이익", "금액", "-7억 원", before),
        ("영업이익률", "비율", "-2.1%", before), ("영업이익", "손익", "흑자 전환", now),
    ]


@pytest.mark.parametrize("text", ["직원은 291명이다.", "공장을 2곳 운영한다."])
def test_nothing_to_read(text):
    assert read(text) == ([], True)


def test_old_value_comes_before_the_new_one():
    found, _ = read("2026년 3분기 연결 누적 영업이익은 전년 동 기간(50억 원) 대비 두 배로 늘어난 100억 원이다.")
    now, before = str(Period(2026, 3, True)), str(Period(2025, 3, True))
    assert found == [("영업이익", "금액", "100억 원", now), ("영업이익", "금액", "50억 원", before)]
