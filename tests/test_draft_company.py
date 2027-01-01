"""초안의 회사 찾기. 지어낸 글과 실제 상장사 이름을 쓴다."""

import pytest

from tests.test_fetch import dart, page  # noqa: F401
from tracer.dart_core.companies import Company
from tracer.drafts.company import CompanyFinder

NAMES = {
    "005930": "삼성전자", "000660": "SK하이닉스", "373220": "LG에너지솔루션", "259630": "엠플러스",
    "005380": "현대자동차", "035420": "NAVER", "035900": "JYP Ent.", "001680": "대상", "030200": "케이티",
    "016360": "삼성증권", "222800": "심텍", "036710": "심텍홀딩스", "000080": "하이트진로", "000270": "기아",
}
FINDER = CompanyFinder(
    [Company("", name, code, "", "20260101") for code, name in NAMES.items()]
    + [Company("", "본느", "242420", "", "20260101"), Company("", "본느", "226340", "", "20260101")]
    + [Company("", "옛회사", "000001", "", "20100101")]
)


def found(text):
    company = FINDER.find(text).company
    return company.name if company else None


@pytest.mark.parametrize("text, name", [
    ("엠플러스 3분기 점검\n매출이 늘었다.", "엠플러스"),
    ("엠플러스의 2026년 3분기 매출액은 187억 원이다.", "엠플러스"),
    ("(주)엠플러스는 2026년 3분기에 영업손실을 냈다.", "엠플러스"),
    ("현대차는 3분기에 매출이 늘었다.", "현대자동차"),
    ("네이버가 3분기에 매출을 늘렸다.", "NAVER"),
    ("에스케이하이닉스는 매출이 늘었다.", "SK하이닉스"),
    ("LG 에너지솔루션의 매출은 늘었다.", "LG에너지솔루션"),
    ("JYP엔터테인먼트의 매출은 늘었다.", "JYP Ent."),
    ("JYP Ent.의 매출은 늘었다.", "JYP Ent."),
    ("KT의 3분기 매출은 늘었다.", "케이티"),
    ("하이트진로는 3분기에 매출이 늘었다.", "하이트진로"),
    ("대상의 3분기 매출은 늘었다.", "대상"),
    ("심텍홀딩스는 3분기에 매출이 늘었다.", "심텍홀딩스"),
])
def test_ways_to_write_the_name(text, name):
    assert found(text) == name


def test_customers_and_rivals_are_not_the_company():
    text = (
        "엠플러스는 3분기에 매출 187억 원을 냈다. 주요 고객사는 삼성전자와 LG에너지솔루션이다. "
        "주요 고객사인 삼성전자는 투자를 늘렸다. 엠플러스는 삼성전자에 새 장비를 보냈다."
    )
    assert found(text) == "엠플러스"


def test_code_in_the_heading_decides():
    text = "반도체 부품\n심텍 (222800)\n삼성전자는 투자를 늘렸다. 삼성전자는 SK하이닉스를 앞섰다.\n자료: 삼성증권"
    assert found(text) == "심텍"


def test_six_digits_alone_are_not_a_code():
    assert FINDER.find("매출액은 005930 백만원이다.").maybe == []


def test_two_companies_are_asked():
    result = FINDER.find("삼성전자는 매출이 늘었다. SK하이닉스는 매출이 줄었다.")
    assert result.company is None and {c.name for c in result.maybe} == {"삼성전자", "SK하이닉스"}


def test_same_name_is_asked():
    result = FINDER.find("본느의 3분기 매출은 늘었다.")
    assert result.company is None and len(result.maybe) == 2


@pytest.mark.parametrize("text", [
    "", "회사는 3분기에 매출이 늘었다.", "조사 대상을 넓혔다.", "- 대상은 주원재료이다.", "자료: 엠플러스",
    "옛회사는 매출이 늘었다.",
])
def test_no_name_no_company(text):
    assert found(text) is None


def test_customer_named_once_is_only_a_candidate():
    result = FINDER.find("당사는 장비를 만든다. 삼성전자는 투자를 늘렸다.")
    assert result.company is None and [c.name for c in result.maybe] == ["삼성전자"]


def test_page_finds_the_company(page):  # noqa: F811
    answer = page.post("/api/drafts/company", json={"text": "시험회사 (111111)\n매출이 늘었다."})
    company = answer.json()["company"]
    assert (company["code"], company["name"], company["ready"]) == ("111111", "시험회사", False)
    nothing = page.post("/api/drafts/company", json={"text": "매출이 늘었다."})
    assert (nothing.json()["company"], nothing.json()["maybe"]) == (None, [])
    # 재 본 적이 없는 GPT의 시간은 지어내지 않는다
    times = nothing.json()["times"]
    assert (times["gpt-6-luna"], times["qwen3.5-9b"]) == ("", "1문장이면 보통 10~30초 걸립니다.")
