"""어느 보고서의 표를 줄지, 다르게 적은 이름을 찾는지 본다."""

from dataclasses import replace

import pytest

from tests.test_verify import chunk
from tracer.drafts.names import called, spoken, written_as
from tracer.retrieval.periods import ReportPeriod
from tracer.retrieval.search import _WHOSE, Searcher, dated_title
from tracer.retrieval.sounds import index, same_sound
from tracer.retrieval.tables import Row
from tracer.retrieval.terms import widen

TOC = "III. 재무에 관한 사항 > 3. 연결재무제표 주석"


def table(name, month, rcept_no, count):
    text = f"지역 | 매출액 | 비중 | 이익\n유럽 | {count} | {count}.1 | {count * 3}\n아시아 | {count + 7} | {count}.2 | {count * 5}"
    made = chunk(name, text, rcept_no, TOC)
    row = Row(("유럽",), (), 1)
    return replace(made, report_name=f"분기보고서 (2026.{month})", rows=(row,), table=(row,))


@pytest.mark.parametrize(
    "sentence, first",
    [
        ("유럽 매출액은 아시아보다 적다.", "newest"),
        ("2026년 1~9월 유럽 매출액은 없다.", "newest"),
        ("2026년 3월 말 유럽 매출액은 없다.", "march"),
        ("2026년 1분기 유럽 매출액은 없다.", "march"),
    ],
)
def test_table_of_the_time_in_the_sentence(sentence, first):
    places = [table("march", "03", "20260515000001", 11), table("newest", "09", "20261116000001", 35)]
    places += [chunk(f"p{i}", f"공장 {i}의 설비를 고쳤다") for i in range(4)]
    assert [c.span_id for c in Searcher(places).search(sentence)] == [first]


def test_tables_whose_headings_name_the_time():
    """"당반기가동시간"과 "당분기가동시간"은 같은 표의 다른 때다."""
    texts = [
        f"사업소 | {said}가동가능시간 | {said}실제가동시간 | 평균가동률\n평택공장 | {count} | {count - 5} | 39"
        for said, count in (("당반기", 1000), ("당분기", 1512))
    ]
    places = Searcher([chunk("june", texts[0]), chunk("newest", texts[1]), chunk("other", "거래처 | 금액 | 비고")])
    assert places._alike(0, 1) == 1
    assert places._alike(0, 2) == 0


def test_segment_table_is_given_for_the_largest_business():
    """부문마다 매출과 영업이익, 자산을 적은 표는 어느 회사에나 있다."""
    toc = "II. 사업의 내용 > 2. 주요 제품 및 서비스"
    places = [chunk(f"p{i}", f"의약품 사업은 {i}개 품목이 가장 큰 매출을 낸다", toc=toc) for i in range(8)]
    segments = "부문 | 구 분 | 당분기\n금속 | 총매출액 | 24,132\n영업이익 | 1,481\n총자산 | 32,615\n제약 | 총매출액 | 43,271"
    found = Searcher([*places, chunk("segments", segments, toc=toc)]).search("가장 큰 사업은 의약품이다.")
    assert "segments" in [c.span_id for c in found]


def test_tables_with_the_same_title_and_heading():
    """수주 현황은 분기마다 공사 이름이 바뀌어도 같은 표다."""
    def orders(name, works):
        return replace(chunk(name, "발주처 | 공사명 | 수주잔고\n" + works), lead="사. 수주상황")

    places = Searcher([orders("june", "가나시 | 다라교 | 10"), orders("newest", "마바공사 | 사아역 | 12")])
    assert places._alike(0, 1) >= 1


def test_both_tables_are_kept_for_a_change():
    places = [table("march", "03", "20260515000001", 11), table("newest", "09", "20261116000001", 35)]
    places += [chunk(f"p{i}", f"공장 {i}의 설비를 고쳤다") for i in range(4)]
    assert len(Searcher(places).search("유럽 매출액은 봄보다 늘었다.")) == 2


def test_names_written_in_the_other_script():
    english = index({"nugel", "texollini", "austria", "spike", "outlook"})
    assert same_sound("누겔", english) == ["nugel"]
    assert same_sound("텍솔리니", english) == ["texollini"]
    for other in ("사우디아라비아", "스팩", "들어가", "공장"):
        assert same_sound(other, english) == []
    places = [chunk("drug", "NuGel은 위약과 차이가 없었다"), *(chunk(f"p{i}", f"공장 {i}의 설비") for i in range(4))]
    assert [c.span_id for c in Searcher(places).search("누겔은 효과가 있었다.")] == ["drug"]


def test_company_called_by_another_name():
    assert spoken("JYP Ent.") == spoken("㈜제이와이피엔터테인먼트")
    assert called("JYP엔터테인먼트는 순이익이 늘었다.", ("JYP Ent.",)) == ("JYP엔터테인먼트",)
    assert called("한국철강에서는 줄었다.", ("한국철강",)) == ("한국철강",)
    assert called("한국 매출은 늘었다.", ("한국철강",)) == ()


def test_title_says_what_and_when():
    report = ReportPeriod(2026, 3, 12, None)
    first, subject = dated_title("기타비용 당분기", "", report)
    assert (first, subject) == ("기타비용 당분기(2026년 1~9월)", "기타비용")
    assert dated_title("전분기", subject, report)[0] == "기타비용 전분기(2025년 1~9월)"
    assert dated_title("<전기말>", "", report)[0] == "<전기말>(2025년 12월 말)"
    assert dated_title("다음과 같습니다.", "", report)[0] == "다음과 같습니다."


def test_letters_of_a_name_written_in_hangul():
    rows = "1위 케이지모빌리티주식회사(41,164), 2위 에스케이하이닉스(3)"
    assert written_as("가장 큰 매출처는 KG모빌리티다.", rows) == rows.replace("케이지", "KG")
    assert written_as("SK와 계약했다.", rows) == rows  # 에스케이하이닉스는 다른 회사다
    assert written_as("SK와 계약했다.", "에스케이(주)와 계약") == "SK(주)와 계약"


def test_current_matters_come_from_the_newest_report():
    old = replace(chunk("old", "계류 중인 소송사건은 아래와 같습니다. 임금 소송", "20251114000001"), report_name="분기보고서 (2025.09)")
    new = chunk("new", "당분기말 회사가 계류 중인 소송사건은 없습니다. 담보와 보증 약정은 따로 적습니다.", "20261113000001")
    places = [old, new, *(chunk(f"p{i}", f"공장 {i}의 설비를 고쳤다") for i in range(4))]
    assert Searcher(places).search("현재 계류 중인 임금 소송이 있다.")[0].span_id == "new"


def test_the_paragraph_of_the_latest_report_replaces_the_old_one():
    toc = "II. 사업의 내용 > 7. 기타 참고사항"
    body = " ".join(f"낱말{n}가공 설비{n}투자 품질{n}관리" for n in range(12))
    old = replace(chunk("june", f"미국 법인 순손실 {body} 관세 정책", "20260814000001", toc), report_name="반기보고서 (2026.06)")
    new = replace(chunk("newest", f"{body} 분기순손익", "20261113000001", toc), report_name="분기보고서 (2026.09)")
    found = Searcher([old, new, *(chunk(f"p{i}", f"공장 {i}") for i in range(4))]).search("미국 법인은 순손실을 냈다.", 1)
    assert [c.span_id for c in found] == ["newest"]


def test_the_subsidiary_a_section_is_about():
    assert _WHOSE.findall("[나투라페이퍼(주)] (1) 매출실적") == [("나투라페이퍼(주)", "")]
    assert _WHOSE.findall("○ Aju Steel USA, Inc. (1) 영업개황") == [("", "Aju Steel USA, Inc.")]
    assert not _WHOSE.findall("당사는 [가나(주)]의 지분을 샀다")


def test_overseas_subsidiaries_are_also_looked_up_in_english():
    assert "USA" in widen("미국 법인은 순손실을 냈다", [])
    assert "USA" not in widen("미국 달러가 올랐다", [])


def test_the_same_table_is_taken_from_the_newest_report_even_if_the_section_was_renamed():
    old = table("march", "03", "20260515000001", 11)
    new = replace(table("newest", "09", "20261116000001", 35), toc=f"{TOC} > 29. 영업부문 정보")
    other = replace(chunk("other", "구분 | 임차 | 보증\n본사 | 3 | 4", "20261116000001", TOC), report_name=new.report_name, table=new.table)
    words = chunk("words", "유럽에 공장이 있다", "20260515000001", TOC)
    found = Searcher([old, new, other, words]).newest([old, words, new])
    assert [c.span_id for c in found] == ["newest", "words"]


def test_an_old_note_is_dropped_when_the_newest_report_has_the_same_note():
    """줄이 바뀐 담보 표. 지난 표의 공장까지 함께 답하면 틀린다."""
    def pledge(span, number, text, rcept, month):
        made = chunk(span, text, rcept, f"III. 재무에 관한 사항 > 3. 연결재무제표 주석 > {number}. 담보제공자산 (연결)")
        return replace(made, report_name=f"분기보고서 (2026.{month})", table=(Row(("가나은행",), (), 1),))

    old, new = pledge("old", 15, "남양주공장 경산공장", "20260515000001", "03"), pledge("new", 14, "남양주공장", "20261116000001", "09")
    other = replace(old, span_id="lease", toc=old.toc.replace("담보제공자산", "리스"))
    assert [c.span_id for c in Searcher([old, new, other]).newest([old, other, new])] == ["lease", "new"]


SALES = "II. 사업의 내용 > 4. 매출 및 수주상황"


def test_sales_by_place_are_given_when_only_one_place_is_named():
    places = [chunk(f"p{i}", f"국내 매출의 절반 이상을 공장 {i}에서 올린다", toc=SALES) for i in range(8)]
    region = replace(chunk("region", "구분 | 제55기\n국내 | 128\n미국 | 494\n합계 | 825", toc=SALES), lead="지역별 매출실적")
    found = Searcher([*places, region]).search("매출의 절반 이상을 국내에서 올린다.")
    assert "region" in [c.span_id for c in found]


def test_separate_sales_are_not_taken_from_the_group_table():
    text = "부문 | 매출액 | 비율\n신발 | 170 | 3.0\n임대 | 5,459 | 96.9"
    group = replace(chunk("group", text, toc=SALES), lead="연결재무제표 기준 현황")
    own = replace(chunk("own", text.replace("170", "50"), toc=SALES), lead="재무제표 기준 현황")
    places = [chunk(f"p{i}", f"별도 매출의 절반을 신발 사업에서 번 {i}번째 해", toc=SALES) for i in range(8)]
    searcher = Searcher([*places, group, own])
    assert "own" in [c.span_id for c in searcher.search("별도 매출의 절반을 신발 사업에서 벌었다.")]


def test_the_filing_of_that_month_is_given():
    places = [chunk(f"p{i}", f"자기주식 {i}주를 사기로 한 2026년 1월 이사회") for i in range(8)]
    bought = replace(
        chunk("bought", "취득예정금액 | 100,000,000,000", "20261026000084", "자기주식 취득 결정"),
        report_name="주요사항보고서(자기주식취득결정)",
    )
    searcher = Searcher([*places, bought])
    assert "bought" in [c.span_id for c in searcher.search("2026년 10월 자기주식을 1,000억 원어치 사기로 했다.")]
    assert "bought" not in [c.span_id for c in searcher.search("2026년 1월 자기주식을 1,000억 원어치 사기로 했다.")]


def test_words_found_nowhere_in_the_filings():
    searcher = Searcher([chunk("p", "당사는 2019년에 전장부품 회사를 인수하였습니다. 서울에 있습니다.")])
    assert searcher.absent("2026년 드론 회사를 인수했다") == ["드론"]
    assert searcher.absent("전장부품 회사를 인수했다") == []


def test_lending_is_not_borrowing():
    assert "임대" in widen("건물을 빌려주고 돈을 번다", []) and "차입금" not in widen("건물을 빌려주고 돈을 번다", [])
    assert "차입금" in widen("은행에서 돈을 빌렸다", [])


def test_foreign_names_heard_in_korean():
    assert "Silgan(실간) Holdings" in written_as("기술을 실간에서 들여온다", "계약상대방 : Silgan Holdings Inc.")
    assert written_as("기술을 들여온다", "계약상대방 : Silgan Holdings Inc.") == "계약상대방 : Silgan Holdings Inc."
