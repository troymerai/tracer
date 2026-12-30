import pytest

from tracer.pipeline.amounts import is_filed, shares_in

TABLE = "\n".join([
    "구 분 | 품 목 | 매출구분 | 2026년도 3분기(제12기) | 2025년도(제11기)",
    "반도체소재사업부 | 이차전지소재 등 | 소 계 | 53,862 | 40,847",
    "융합소재사업부 | 접착제 | 소 계 | 12,743 | 15,963",
    "합 계 | 합 계 | 66,613 | 56,810",
])


@pytest.mark.parametrize("quote, filed", [
    ("매출의 80.9%는 반도체소재, 19.1%는 융합소재에서 나온다", True),
    ("사업부는 2개로 나뉘며 융합소재가 19.1%다", True),
    ("융합소재 매출은 127억 원이다", True),
    ("2026년 3분기 융합소재가 19.1%다", True),
    ("2024년 3분기 융합소재가 19.1%다", False),
    ("융합소재가 25.1%를 기록했다", False),
    ("융합소재 매출은 187억 원이다", False),
    ("융합소재가 가장 많이 팔렸다", False),
    ("2026년 3분기에 가장 많이 팔렸다", False),
])
def test_numbers_of_the_claim_are_in_the_filing(quote, filed):
    assert is_filed(quote, [(TABLE, "백만원")]) is filed


def test_shares_need_a_total():
    assert not shares_in("가 | 10\n나 | 20")
    assert not shares_in("글만 있는 구간")
