"""모델 없이 읽는 문장과, 모르는 말이 있어 모델에 맡기는 문장"""

from decimal import Decimal

import pytest

from tracer.pipeline.read import read_numbers
from tracer.pipeline.verdict import AGREES, DIFFERENT
from tracer.pipeline.verify import tidy
from tracer.llm.schemas import ClaimList
from tests.test_facts import MPLUS, repo  # noqa: F401
from tests.test_verify import claim, searcher, verify  # noqa: F401


def read(text):
    return read_numbers(text, ("엠플러스",), 12)


def test_amount_and_growth():
    amount, growth = read("엠플러스의 2026년 3분기 매출액은 359억 원으로 전년 동기보다 59.2% 감소했다.")
    assert (amount.item, amount.kind, amount.value) == ("매출액", "금액", "359억 원")
    assert (growth.kind, growth.up, growth.quantity.value) == ("증가율", False, Decimal("59.2"))


def test_multiples_become_growth():
    """1년 전의 세 배를 넘으면 200%보다 많이 는 것이다."""
    [found] = read("엠플러스의 2026년 3분기 매출액은 1년 전의 세 배가 넘는다.")
    assert (found.kind, found.up, found.quantity.value) == ("배수", True, Decimal(200))
    [found] = read("엠플러스의 2026년 3분기 매출액은 1년 전의 여섯 배를 넘는다.")
    assert found.quantity.value == Decimal(500)
    assert read("엠플러스의 2026년 3분기 매출액은 1년 전보다 두 배 늘었다.") is None  # 두 배인지 세 배인지 모른다


@pytest.mark.parametrize(
    ("text", "share"),
    [("1년 전의 세 배다", 300), ("1년 전보다 두 배로 늘었다", 200), ("1년 전의 4분의 1 수준이다", 25),
     ("1년 전의 4분의 1로 줄었다", 25), ("1년 전의 절반 수준이다", 50), ("1년 전의 절반 가까이로 줄었다", 50)],
)
def test_rough_shares(text, share):
    [found] = read(f"엠플러스의 2026년 3분기 매출액은 {text}.")
    assert (found.kind, found.quantity.value) == ("몇 배쯤", Decimal(share))


@pytest.mark.parametrize(
    ("text", "size", "up"),
    [("두 배를 넘는다", 200, True), ("절반에도 못 미친다", 50, False), ("3분의 1에 못 미친다", Decimal(100) / 3, False)],
)
def test_size_of_a_loss(text, size, up):
    [found] = read(f"엠플러스의 2026년 3분기 영업손실은 1년 전의 {text}.")
    assert (found.kind, found.loss, found.up, found.quantity.value) == ("손실 배수", True, up, Decimal(size))


def test_a_quarter_less_is_not_a_quarter():
    assert read("엠플러스의 2026년 3분기 매출액은 1년 전보다 4분의 1 줄었다.") is None
    [found] = read("엠플러스의 2026년 3분기 매출액은 1년 전의 4분의 1에 못 미친다.")
    assert (found.kind, found.up, found.quantity.value) == ("배수", False, Decimal(-75))


@pytest.mark.parametrize(("word", "value"), [("흑자", "흑자"), ("적자", "적자")])
def test_operating_surplus(word, value):
    [found] = read(f"엠플러스는 2026년 3분기에 연결 영업{word}를 냈다.")
    assert (found.item, found.kind, found.value) == ("영업이익", "손익", value)


def test_small_words_do_not_stop_reading():
    [found] = read("엠플러스의 2026년 3분기 영업손실은 1년 전보다 조금 줄었다.")
    assert (found.kind, found.up, found.loss) == ("증감", False, True)
    [found] = read("엠플러스의 2026년 3분기 순이익은 1년 전보다 크게 줄었다.")
    assert (found.kind, found.up, found.loss) == ("증감", False, False)


@pytest.mark.parametrize(
    ("text", "up", "size"),
    [
        ("영업이익은 4.7억 원으로 1년 전보다 80% 넘게 줄었다", False, "-80"),
        ("영업이익은 1년 전보다 30% 이상 늘었다", True, "30"),
    ],
)
def test_growth_with_a_limit(text, up, size):
    *_, growth = read(f"엠플러스의 2026년 3분기 {text}.")
    assert (growth.kind, growth.up, growth.quantity.value) == ("배수", up, Decimal(size))


@pytest.mark.parametrize(
    ("text", "kind", "up"),
    [
        ("1년 전보다 절반 넘게 줄었다", "배수", False),
        ("1년 전의 절반에 못 미친다", "배수", False),
        ("1년 전의 절반을 넘는다", "배수", True),
    ],
)
def test_half_of_last_year(text, kind, up):
    [half] = read(f"엠플러스의 2026년 3분기 매출액은 {text}.")
    assert (half.kind, half.up, half.quantity.value) == (kind, up, Decimal(-50))


@pytest.mark.parametrize(("text", "verdict"), [("절반 수준이다", DIFFERENT), ("절반에 못 미친다", AGREES)])
def test_half_is_checked_by_code(verify, text, verdict):  # noqa: F811
    results, backend = verify(f"2026년 3분기 매출액은 1년 전의 {text}.")  # 59.2% 줄었다
    assert [c.verdict for c in results[0].claims] == [verdict]
    assert backend.asked == []


@pytest.mark.parametrize(
    ("text", "verdict"),
    [  # 공시 값은 358.8억 원이고 1년 전보다 59.2% 줄었다
        ("350억 원대다", AGREES),
        ("300억 원대다", AGREES),
        ("340억 원대다", DIFFERENT),
        ("3천억 원대다", DIFFERENT),
        ("1년 전보다 두 배 넘게 늘었다", DIFFERENT),
    ],
)
def test_rough_amounts_are_checked_by_code(verify, text, verdict):  # noqa: F811
    results, backend = verify(f"2026년 3분기 매출액은 {text}.")
    assert [c.verdict for c in results[0].claims] == [verdict]
    assert backend.asked == []


def test_hundreds_of_billions():
    [found] = read("엠플러스의 2026년 9월 말 연결 부채는 1조 5천억 원대다.")
    assert (found.kind, found.quantity.value) == ("범위", Decimal(1_500_000_000_000))


def test_operating_deficit_is_a_loss():
    [found] = read("엠플러스는 2026년 3분기 연결 기준으로 45억 원의 영업적자를 냈다.")
    assert (found.item, found.kind, found.loss) == ("영업이익", "금액", True)


@pytest.mark.parametrize(
    ("text", "up"),
    [("100억 원에 못 미쳤다", False), ("100억 원을 밑돈다", False), ("100억 원을 넘는다", True)],
)
def test_amount_with_a_limit(text, up):
    [size] = read(f"엠플러스의 2026년 3분기 매출액은 {text}.")
    assert (size.kind, size.up) == ("크기", up)


def test_growing_loss():
    [change] = read("엠플러스의 2026년 3분기 영업손실은 1년 전보다 커졌다.")
    assert (change.kind, change.up, change.loss) == ("증감", True, True)


def test_multiple_is_checked_by_code(verify):  # noqa: F811
    results, backend = verify("2026년 3분기 매출액은 1년 전의 두 배를 넘었다.")
    assert [c.verdict for c in results[0].claims] == [DIFFERENT]
    assert backend.asked == []


@pytest.mark.parametrize(
    "text",
    [
        "엠플러스의 2026년 3분기 해외 매출액은 359억 원이다.",
        "엠플러스의 2026년 매출액은 1,000억 원을 넘을 전망이다.",
        "엠플러스의 직원은 359명이다.",
        "엠플러스는 매출액 359억 원 규모의 공장을 팔았다.",
    ],
)
def test_unknown_words_are_left_to_the_model(text):
    assert read(text) is None


def test_code_read_sentence_is_checked(verify):  # noqa: F811
    results, backend = verify("2026년 3분기 매출액은 395억 원이다.")
    assert [c.verdict for c in results[0].claims] == [DIFFERENT]
    results, backend = verify("2026년 3분기 매출액은 359억 원이다.")
    assert [c.verdict for c in results[0].claims] == [AGREES]
    assert backend.asked == []


def test_tidy_restores_what_the_model_changed():
    text = "2026년 3분기 해외 매출액은 359억 원이다."
    answer = ClaimList(
        claims=[
            claim("2026 년 3 분기 해외 매출액은 359 억 원이다", "재무수치", item="매출액", metric="금액",
                  value="359억 원이다", period="2026Q3")
        ]
    )
    [found] = tidy(answer, text).claims
    assert found.quote == "2026년 3분기 해외 매출액은 359억 원이다"
    assert found.kind == "사실"  # 회사 전체 매출이 아니다
    assert found.value == "359억 원"


def test_tidy_does_not_take_profit_for_a_rate():
    text = "3분기만 놓고 보면 순이익이 840억 원가량이다."
    answer = ClaimList(claims=[claim(text, "재무수치", item="순이익률", metric="금액", value="840억 원", period="2026Q3")])
    assert tidy(answer, text).claims[0].item == "순이익"


def test_looking_at_one_quarter():
    [found] = read("2026년 3분기만 떼어 보면 연결 순이익이 840억 원가량이다.")
    assert (found.item, found.kind) == ("당기순이익", "금액")


@pytest.mark.parametrize(("said", "up"), [("더 냈다", True), ("덜 냈다", False)])
def test_earning_more_or_less_than_last_year(said, up):
    [found] = read(f"엠플러스는 2026년 3분기 영업이익을 1년 전보다 {said}.")
    assert found.up is up


@pytest.mark.parametrize("opening", ["", "다만 ", "하지만 ", "반면 "])
def test_profit_without_a_number(opening):
    [found] = read(f"{opening}2026년 3분기에는 연결 순이익을 냈다.")
    assert (found.item, found.kind, found.value, found.basis) == ("당기순이익", "손익", "흑자", "연결")


def test_no_profit_is_left_to_the_model():
    assert read("2026년 3분기에는 영업이익을 내지 못했다.") is None
    assert read("2026년 3분기에는 매출을 냈다.") is None


def test_part_is_found_even_if_the_model_spaced_the_amount():
    text = "2026년 3분기 매출 300억 원 중 폴리머가 200억 원이고, 기타 첨가제 30억 원 순이다."
    answer = ClaimList(claims=[
        claim("기타 첨가제 30 억 원", "재무수치", item="매출액", metric="금액", value="30 억 원", period="2026Q3")
    ])
    assert tidy(answer, text, ("켐트로스",)).claims[0].kind == "사실"


@pytest.mark.parametrize(
    ("text", "up", "size"),
    [
        ("부채가 자본보다 많다", True, 100),
        ("부채는 자본보다 적다", False, 100),
        ("부채가 자본을 넘는다", True, 100),
        ("부채는 자본의 세 배가 넘는다", True, 300),
    ],
)
def test_two_amounts_of_the_same_day(text, up, size):
    [both] = read(f"2026년 9월 말 엠플러스의 {text}.")
    assert (both.kind, both.item, both.other, both.up) == ("두 항목", "부채총계", "자본총계", up)
    assert both.quantity.value == size


def test_two_amounts_are_checked_by_code(verify):  # noqa: F811
    found = []
    for text in ("부채가 자본보다 많다", "부채가 자본보다 적다"):
        results, backend = verify(f"2026년 9월 말 {text}.")
        [checked] = results[0].claims
        found.append(checked)
        assert "부채총계" in checked.found and "자본총계" in checked.found and backend.asked == []
    assert [c.verdict for c in found] == [DIFFERENT, AGREES]  # 1,072억 원과 1,073억 원
    results, _ = verify("2026년 9월 말 부채는 자본의 두 배가 넘는다.")
    assert results[0].claims[0].verdict == DIFFERENT and results[0].claims[0].found.endswith("(1.00배)")


def test_below_half_of_the_loss():
    [half] = read("엠플러스의 2026년 1~9월 영업손실은 1년 전의 절반 아래로 줄었다.")
    assert (half.kind, half.up) == ("손실 배수", False)
