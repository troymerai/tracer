"""표 머리글의 기수와 "당기"를 해로 바꾸는 부분"""

import pytest

from tracer.retrieval.periods import ReportPeriod, no_quarters

HEADERS = ["제56기 3분기", "제55기", "제54기", "제56기 3분기"]
Q3 = ReportPeriod.of("2026.09", 12, HEADERS)


@pytest.mark.parametrize(
    "header, label, length",
    [
        ("제56기 3분기", "2026년 1~9월", 9),
        ("제 55 기", "2025년", 12),
        ("당분기", "2026년 1~9월", 9),
        ("전기말", "2025년 12월 말", 0),
        ("당분기말", "2026년 9월 말", 0),
        ("2025년 12월 31일", "", 0),  # 이미 적혀 있으면 되풀이하지 않는다
    ],
)
def test_headers(header, label, length):
    when = Q3.when(header)
    assert (when.label, when.length) == (label, length)


def test_other_headers_are_not_periods():
    assert Q3.term == 56
    for header in ("금액", "수주잔고", "제12기계", "기말"):
        assert Q3.when(header) is None
    assert Q3.when("기말", "VII. 주주에 관한 사항").label == "2026년 9월 말"


def test_order_follows_time():
    orders = [Q3.when(h).order for h in ("제54기", "제55기", "제56기 3분기")]
    assert orders == sorted(orders)


def test_company_whose_year_ends_in_march():
    """3월 결산 회사의 2025년 12월 보고서는 2025 사업연도 아홉 달이다."""
    period = ReportPeriod.of("2025.12", 3, ["제30기 3분기"])
    assert period.when("제30기 3분기").label == "2025년 사업연도 9개월(2025년 12월까지)"


def test_quarter_beside_whole_years_is_nine_months():
    toc = "II. 사업의 내용 > 3. 원재료 및 생산설비"
    assert Q3.when("2026년 3분기(제62기)", toc, True).label == "2026년 1~9월"
    assert Q3.when("2026년 3분기(제62기)", toc, False).label == ""  # 분기를 나란히 놓은 표
    assert Q3.when("2026년 3분기", "III. 재무에 관한 사항", True).label == ""
    assert Q3.when("2026년 3분기 말", toc, True).label == ""


def test_tables_that_list_quarters():
    assert no_quarters(["2026년 3분기(제62기)", "2025년(제61기)"])
    assert not no_quarters(["2026년 1분기", "2026년 2분기", "2026년 3분기"])
    assert not no_quarters(["2026년", "3분기"])
