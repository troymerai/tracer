"""로컬 모델이 옮겨 적은 내용으로 코드가 판정하는 부분"""

import pytest

from tracer.llm.schemas import Finding, NumberPair, Second
from tracer.pipeline.settle import limit_of, same_number, same_order, settle_finding


@pytest.mark.parametrize(
    "claimed, filed, unit, table_unit, same",
    [
        ("57.7%", "57.73%", "%", None, True),
        ("57.8%", "57.73%", "%", None, False),
        ("99억 원", "9,929,391", "천원", "천원", True),
        ("99억 원", "9,929,391", "천원", "백만원", False),  # 표의 단위를 따른다
        ("200억 원", "20,000", "억원", None, True),  # 표에 단위가 없으면 백만원으로도 본다
        ("243만 7,310주", "2,437,310", "주", None, True),
        ("440명", "400", "명", None, False),
        ("52명", "없음", "", None, None),
    ],
)
def test_same_number(claimed, filed, unit, table_unit, same):
    assert same_number(claimed, filed, unit, table_unit) is same


def finding(answer="맞다", numbers=(), evidence=("E1",)):
    return Finding(
        lines=["줄"], evidence=list(evidence), compare="견준 말", answer=answer,
        numbers=[NumberPair(claimed=c, filed=f, unit=u) for c, f, u in numbers], reason="이유",
    )


def decide(found, quote, unit=None, again="틀림", evidence="근거", names=()):
    asked = []

    def second(numbers):
        asked.append(numbers)
        return Second(compare="다시 본 까닭", claim=again)

    label = settle_finding(
        found, quote, {"E1": unit}, evidence, second, lambda filed: "", names
    ).label
    return label, asked


def test_agreement_is_checked_with_the_numbers():
    quote = "매출은 약 229억 원이다"
    assert decide(finding(numbers=[("229억 원", "22,855", "백만원")]), quote, "백만원")[0] == "지지"
    assert decide(finding(numbers=[("229억 원", "32,855", "백만원")]), quote, "백만원")[0] == "모순"
    assert decide(finding(numbers=[("229억 원", "없음", "")]), quote, "백만원")[0] == "불충분"
    # 억 원으로 풀어 붙인 값을 옮겨도 같다.
    assert decide(finding(numbers=[("229억 원", "228.55", "억 원")]), quote, "백만원")[0] == "지지"


def test_one_matching_pair_is_enough():
    pairs = [("52명", "17", "명"), ("52명", "52", "명")]
    assert decide(finding(numbers=pairs), "연구원은 52명이다")[0] == "지지"


def test_disagreement_is_asked_again():
    numbers = [("505명", "505", "명")]
    label, asked = decide(finding("틀리다", numbers), "직원은 505명이다", again="맞음")
    assert label == "지지" and asked[0] == "505명: 공시에 같은 숫자가 있음"
    assert decide(finding("틀리다"), "공장을 지었다", again="나오지 않음")[0] == "불충분"
    assert decide(finding("틀리다"), "공장을 지었다", again="틀림")[0] == "모순"
    # 다시 봐서 맞다고 해도 숫자가 다르면 맞다고 하지 않는다.
    assert decide(finding("틀리다", [("505명", "400", "명")]), "직원은 505명이다", again="맞음")[0] == "모순"


def test_invented_numbers_and_dates_are_ignored():
    pairs = [("2026년 6월", "2025", ""), ("0.0%", "3.1", "%")]
    assert decide(finding(numbers=pairs), "2026년 6월 공장을 지었다")[0] == "지지"


def test_unknown_names_and_empty_answers_are_not_agreement():
    assert decide(finding("모른다"), "공장을 지었다") == ("불충분", [])
    assert decide(finding(evidence=()), "공장을 지었다")[0] == "불충분"
    assert decide(finding(), "CATL에 판다")[0] == "불충분"
    assert decide(finding(), "KEC는 부품을 판다", names=("KEC",))[0] == "지지"


@pytest.mark.parametrize(
    "claimed, filed, limit, same",
    [
        ("4분의 3", "75.82", "", True),
        ("4분의 3", "60.1", "", False),
        ("28%", "28.43", "대", True),
        ("28%", "29.1", "대", False),
        ("20%", "19.94", "이상", False),
        ("100억 원", "10,400", "이상", True),
        ("3분의 1", "31.5", "이하", True),
        ("3분의 1", "107/310", "이상", True),
        ("3분의 1", "31.5", "이상", False),
    ],
)
def test_ranges_and_fractions(claimed, filed, limit, same):
    assert same_number(claimed, filed, "%", "백만원" if "원" in claimed else None, limit) is same


def test_limits_are_read_from_the_claim():
    assert limit_of("지분율이 20%를 넘어섰다", "20%") == "이상"
    assert limit_of("비중은 28%대다", "28%") == "대"
    assert limit_of("약 229억 원이다", "229억 원") == "약"
    assert limit_of("229억 원이다", "229억 원") == ""
    assert limit_of("3분의 1에 못 미친다", "3 분의 1") == "이하"
    assert limit_of("7%가 채 되지 않는다", "7%") == "이하"


def test_scale_split_from_the_number():
    assert same_number("330만 명", "330", "만 명", None) is True
    assert same_number("330만 명", "340", "만 명", None) is False


@pytest.mark.parametrize(("claimed", "filed", "unit"), [("8 천만 원", "80", "백만원"), ("8천만 원", "8,000", "만 원")])
def test_salary_written_in_millions(claimed, filed, unit):
    assert same_number(claimed, filed, unit, "백만원") is True


def test_order_is_read_with_words_in_between():
    """까닭에는 "두 해 모두 더 크다"고 적고 답은 반대로 고르는 일이 있다."""
    found = finding().model_copy(update={"reason": "비누는 내수 매출이 수출 매출보다 모두 더 크다고 적혀 있습니다."})
    assert decide(found, "비누는 국내보다 해외에서 더 많이 팔린다")[0] == "모순"
    assert same_order("동물 분야보다 인체 분야에서 매출을 더 많이 올렸다", "동물 분야 매출이 306억 원으로 인체 분야 매출보다 적다") is True
    assert same_order("인체 분야보다 동물 분야에서 매출을 더 많이 올렸다", "동물 분야 매출이 306억 원으로 인체 분야 매출보다 적다") is False
