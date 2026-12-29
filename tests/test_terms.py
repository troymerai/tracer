"""초안의 말을 공시의 말로 넓히는 부분"""

from tests.test_verify import chunk
from tracer.retrieval.search import Searcher
from tracer.retrieval.terms import INDUSTRIES, find_industries, widen


def test_industry_is_read_from_the_business_section():
    assert find_industries("반도체 웨이퍼 " * 10) == ["반도체·전자"]
    assert find_industries("회사는 사업을 합니다") == []
    assert find_industries("건설 시공 도급 " * 10 + "의류 " * 2) == ["건설·건자재"]
    assert len(find_industries("건설 " * 10 + "의류 " * 10 + "게임 " * 10)) == 2


def test_everyday_words_become_filing_words():
    assert widen("국내에서만 팔렸다", []) == "내수 매출액 판매"
    assert "gold wire" in widen("금선 가격", ["반도체·전자"])
    assert "gold" not in widen("금선 가격", [])
    assert "상환" not in widen("상환했다", []).split()  # 이미 있는 말은 더하지 않는다
    assert widen("이익이 났다", list(INDUSTRIES)) == ""


def test_search_finds_the_filing_word():
    others = [chunk(f"x{i}", f"배당 정책과 주주총회 안내 {i}") for i in range(6)]
    found = Searcher([*others, chunk("a", "품목 내수 120 수출 0")]).search("국내에서만 팔았다")
    assert found[0].span_id == "a"
