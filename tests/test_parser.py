from pathlib import Path

import pytest

from tracer.dart_core.parser import parse_amount, parse_document, render_html

FIXTURES = Path(__file__).with_name("fixtures")


def parse(body: str):
    return parse_document("1", f"<DOCUMENT><BODY>{body}</BODY></DOCUMENT>".encode())


def cells(doc, table=0):
    tables = [b for b in doc.blocks if b.kind == "표"]
    return {c.span_id.split("#")[-1]: c for c in tables[table].cells}


def test_angle_brackets_in_text_are_not_tags():
    doc = parse("<P><당기말> R&D 비용 A&amp;B</P><TABLE><TR><TD><전기></TD></TR></TABLE><P>끝</P>")
    assert [b.text for b in doc.blocks] == ["<당기말> R&D 비용 A&B", "<전기>", "끝"]
    assert doc.warnings == []


def test_merged_cells_get_every_header():
    doc = parse(
        "<P>(단위 : 천원)</P><TABLE><THEAD>"
        '<TR><TH ROWSPAN="2">구분</TH><TH COLSPAN="2">당기</TH><TH COLSPAN="2">전기</TH></TR>'
        "<TR><TH>3개월</TH><TH>누적</TH><TH>3개월</TH><TH>누적</TH></TR></THEAD>"
        "<TBODY><TR><TD>매출</TD><TD>1</TD><TD>2</TD><TD>3</TD><TD>4</TD></TR></TBODY></TABLE>"
    )
    cell = cells(doc)["r3c5"]
    assert (cell.row_header, cell.col_header, cell.text) == ("매출", "전기 > 누적", "4")
    assert cell.unit == "천원"


def test_row_labels_spanning_rows():
    doc = parse(
        "<TABLE><TR><TD>구분</TD><TD>종류</TD><TD>주식수</TD></TR>"
        '<TR><TD ROWSPAN="2">발행</TD><TD>보통주</TD><TD>10</TD></TR>'
        "<TR><TD>우선주</TD><TD>-</TD></TR></TABLE>"
    )
    assert cells(doc)["r3c3"].row_header == "발행 > 우선주"


def test_unit_is_not_guessed():
    table = "<TABLE><TR><TD>구분</TD><TD>당기</TD></TR><TR><TD>매출</TD><TD>5</TD></TR></TABLE>"
    assert cells(parse(table))["r2c2"].unit is None
    two = parse("<P>(단위: 천원, USD)</P>" + table)
    assert cells(two)["r2c2"].unit is None
    assert "단위가 여럿" in two.warnings[0]
    # 앞에 있는 다른 숫자 표의 단위를 가져오지 않는다.
    far = parse("<P>(단위: 원)</P>" + table + table)
    assert cells(far, 0)["r2c2"].unit == "원"
    assert cells(far, 1)["r2c2"].unit is None


def test_unit_in_header_applies_to_its_cells_only():
    doc = parse(
        "<P>(단위: 천원)</P><TABLE><TR><TD>구분</TD><TD>금액</TD><TD>단가(단위: 원)</TD></TR>"
        "<TR><TD>가</TD><TD>1</TD><TD>2</TD></TR></TABLE>"
    )
    assert [cells(doc)[k].unit for k in ("r2c2", "r2c3")] == ["천원", "원"]


def test_nested_table_is_separate():
    doc = parse(
        "<TABLE><TR><TD>바깥<TABLE><TR><TD>안쪽</TD></TR></TABLE></TD></TR></TABLE>"
    )
    assert [(b.span_id, b.text) for b in doc.blocks] == [("1#tbl-1", "바깥"), ("1#tbl-2", "안쪽")]


def test_sibling_titles_do_not_nest():
    doc = parse(
        "<SECTION-1><TITLE>I. 개요</TITLE><SECTION-2><TITLE>1. 가</TITLE><P>a</P></SECTION-2>"
        "<SECTION-2><TITLE>2. 나</TITLE><P>b</P></SECTION-2></SECTION-1>"
    )
    assert [b.toc for b in doc.blocks if b.kind == "문단"] == [
        ("I. 개요", "1. 가"),
        ("I. 개요", "2. 나"),
    ]


def test_ids_are_stable_and_used_in_html():
    raw = (FIXTURES / "mplus_2026q3.xml").read_bytes()
    first, second = parse_document("20261113001108", raw), parse_document("20261113001108", raw)
    assert first == second
    page = render_html(first)
    for block in first.blocks:
        assert f'id="{block.span_id}"' in page


def test_html_has_no_markup_from_source():
    doc = parse('<P>&lt;script&gt;alert(1)&lt;/script&gt; <A HREF="http://x">링크</A></P>')
    page = render_html(doc)
    assert "<script" not in page and "http://x" not in page
    assert "&lt;script&gt;" in page


@pytest.mark.parametrize(
    ("text", "unit", "expected"),
    [
        ("(4,475,659,852)", "원", -4475659852),
        ("△1,234", "천원", -1234000),
        ("56", "백만원", 56000000),
        ("-", "원", 0),
        ("12.5", "원", None),
        ("1,000", None, None),
        ("USD 100", "원", None),
    ],
)
def test_parse_amount(text, unit, expected):
    assert parse_amount(text, unit) == expected


def test_picture_in_a_table_is_reported():
    """그림뿐인 칸은 글자가 없어 조용히 비지 않도록 기록을 남긴다."""
    picture = "<TD><IMAGE><IMG>a.jpg</IMG></IMAGE></TD>"
    source = (
        "<DOCUMENT><BODY>"
        f"<TABLE><TBODY><TR><TD>조직도</TD>{picture}</TR></TBODY></TABLE>"
        "<TABLE><TBODY><TR><TD>매출액</TD><TD>10</TD></TR></TBODY></TABLE>"
        "</BODY></DOCUMENT>"
    )
    document = parse_document("1", source.encode())
    assert document.warnings == ["1#tbl-1: 표 안에 그림이 있어 그림 속 글자는 읽지 못함"]


def test_doubled_quote_does_not_lose_later_tables():
    """계룡건설산업 2024년 사업보고서에서 따옴표 하나 때문에 뒤쪽 표 186개가 빠졌던 꼴이다."""
    table = "<TABLE><TBODY><TR><TE{}>현금의 증가</TE><TE>1</TE></TR></TBODY></TABLE>"
    broken = table.format(' ENG=""Increase in cash" VALIGN="MIDDLE"')
    source = (
        f"<DOCUMENT><BODY><SECTION-1>{broken}</SECTION-1>"
        f"<SECTION-1>{table.format(' ENG=""')}</SECTION-1></BODY></DOCUMENT>"
    )
    document = parse_document("1", source.encode())
    assert [b.text for b in document.blocks] == ["현금의 증가 | 1"] * 2
    assert document.warnings == []


def test_lost_tables_are_counted():
    source = "<DOCUMENT><BODY></BODY></DOCUMENT><TABLE><TBODY><TR><TD>1</TD></TR></TBODY></TABLE>"
    assert "1: 표 1개를 읽지 못함" in parse_document("1", source.encode()).warnings
