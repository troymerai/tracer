"""증권사 보고서 같은 PDF 초안 읽기."""

import pytest

from tests.pdfs import make_pdf, row
from tracer.drafts.charts import chart_of
from tracer.drafts.common import DraftError
from tracer.drafts.grid import Grid, Row
from tracer.drafts.layout import Box, Page, Region, Word, axes
from tracer.drafts.report import _together, mark_of, read_report
from tracer.drafts.sentences import is_heading, is_table_row, split_sentences

BODY = [
    (60, 60, 18, "엠플러스 (259630)"),
    (60, 100, 10, "회사는 이차전지 조립 장비를 만들어 국내외 배터리 회사에 납품하고 있으며 "),
    (60, 116, 10, "2026년 3분기 매출액은 187억 원이다."),
]
TABLE = [
    (60, 150, 10, "표 1. 실적 추이"),
    *row(170, "(억원)", "3Q25", "3Q26", "4Q26E"),
    *row(186, "매출액", "881", "359", "400"),
    *row(202, "영업이익", "28", "-45", "10"),
    *row(218, "영업이익률", "3.2%", "-12.5%", "2.5%"),
    (60, 236, 8, "자료: 엠플러스, 가나증권"),
]
RULES = ["60 688 340 0.5 re f", "60 640 340 0.5 re f", "60 604 340 0.5 re f"]
MORE = [(60, 60 + 16 * i, 10, "다음 쪽의 글이 이어진다. 회사는 해외 고객을 넓히고 있다.") for i in range(3)]
NOTICE = [
    (60, 60, 10, "Compliance Notice"),
    (60, 80, 9, "이 조사분석자료는 미리 나누어 준 적이 없습니다."),
    (60, 100, 9, "당사는 이해관계가 없으며 증빙자료로 쓸 수 없습니다."),
]


def test_text_and_table_are_told_apart():
    draft = read_report(make_pdf((BODY + TABLE, RULES), (MORE, []), (NOTICE, [])))
    first, body, mark, *_ = draft.text.split("\n")
    assert first == "엠플러스 (259630)"
    assert body.endswith("납품하고 있으며 2026년 3분기 매출액은 187억 원이다.")
    assert mark == "[표 1] 표 1. 실적 추이 (1쪽)"
    [table] = draft.tables
    assert (table.unit, table.head) == ("억원", ["3Q25", "3Q26", "4Q26E"])
    assert table.rows[1] == Row("영업이익", cells=["28", "-45", "10"])


def test_notice_pages_are_left_out_and_said_so():
    draft = read_report(make_pdf((BODY, []), (MORE, []), (NOTICE, [])))
    assert "사전 제공" not in draft.text
    assert draft.notes == ["3쪽의 투자 유의사항은 대조할 내용이 아니라 뺐습니다"]


def test_columns_are_read_one_after_the_other():
    left = [(50, 60 + 16 * i, 10, f"왼쪽 칸의 {i}번째 글은 왼쪽에서만 이어진다 ") for i in range(12)]
    right = [(320, 60 + 16 * i, 10, f"오른쪽 칸의 {i}번째 글은 오른쪽이다 ") for i in range(12)]
    text = read_report(make_pdf((left + right, []))).text
    assert text.index("왼쪽 칸의 7번째") < text.index("오른쪽 칸의 0번째")


def test_page_numbers_and_running_heads_are_dropped():
    pages = [([(60, 20, 8, "가나증권 리서치"), *MORE, (290, 815, 8, str(n))], []) for n in range(1, 5)]
    text = read_report(make_pdf(*pages)).text
    assert "리서치" not in text and "\n3\n" not in text


def test_broken_pdf():
    with pytest.raises(DraftError, match="열 수 없습니다"):
        read_report(b"%PDF-1.7 x")


def word(text, x0, y, wide=None, size=8.0):
    return Word(text, x0, x0 + (wide or 0.5 * size * len(text)), y, y + size, size)


def test_chart_bars_are_read_as_rough_values():
    ticks = [word(str(v), 40 - 4 * len(str(v)), 200 - v) for v in (0, 50, 100, 150)]
    years = [word(str(y), 60 + 40 * i, 214) for i, y in enumerate((2023, 2024, 2025))]
    bars = [
        {"object_type": "rect", "x0": 62 + 40 * i, "x1": 74 + 40 * i, "top": 204 - v, "bottom": 204,
         "fill": True, "non_stroking_color": (0.2, 0.3, 0.8)}
        for i, v in enumerate((40, 80, 120))
    ]
    swatch = {"object_type": "rect", "x0": 70, "x1": 76, "top": 31, "bottom": 37, "fill": True,
              "non_stroking_color": (0.2, 0.3, 0.8)}
    words = [*ticks, *years, word("매출액", 80, 30, 24), word("(억원)", 20, 30, 24)]
    region = Region("그래프", Box(10, 25, 220, 230), "그림 1. 매출", words)
    assert len(axes(words)) == 1
    chart = chart_of(Page(1, 595, 842, words, [], [], [*bars, swatch], []), region)
    assert (chart.units, chart.scales, chart.ticks) == (["억원"], ["0~150"], ["2023", "2024", "2025"])
    assert [(s.name, s.values) for s in chart.series] == [("매출액", [40, 80, 120])]


def test_marks_and_headings_are_not_sentences():
    text = "주주환원 확대\n[표 1] 실적 (1쪽)\n매출액 | 412 | 380\n매출은 412억 원이다."
    assert mark_of("[표 1] 실적 (1쪽)") == ("표", 1) and mark_of("[별표 1] 실적") is None
    assert [s.text for s in split_sentences(text, {"[표 1] 실적 (1쪽)"})] == ["주주환원 확대", "매출은 412억 원이다."]
    assert is_table_row("매출액 | 412 | 380") and not is_table_row("회사는 | 412억 원을 | 벌었다")


@pytest.mark.parametrize("line", ["Company Brief", "자료: 엠플러스, 가나증권", "무난한 실적.", "중국 수요가 필요"])
def test_lines_without_a_claim(line):
    assert is_heading(line)


@pytest.mark.parametrize("line", ["매출 3조 원 돌파", "장비를 만든다", "새 공장을 지었음", "수주가 늘었고,", "얼마나 늘었나?"])
def test_lines_with_a_claim(line):
    assert not is_heading(line)


def test_quoted_year_starts_a_new_sentence():
    found = [s.text for s in split_sentences("목표주가를 7만원으로 내린다. '27년 EPS에 12배를 곱했다.")]
    assert found == ["목표주가를 7만원으로 내린다.", "'27년 EPS에 12배를 곱했다."]


def test_grid_is_a_plain_table():
    assert Grid("제목", 1).rows == []


def test_sentence_cut_by_a_page_goes_on():
    wide = "회사는 이차전지 조립 장비를 만들어 국내외 배터리 회사에 납품한다. 장비는 청주 공장에서 "
    first = [(60, 60 + 16 * i, 10, wide) for i in range(3)] + [(60, 108, 10, "장비를 만들고 시험한다. 회사는 2026년에 두 번째 공장을 지었고 이 공장에서 나온 매출은 ")]
    rest = [(60, 60, 10, "전체의 절반을 넘는다. 회사는 해외 고객을 넓히고 있다."), *[(60, 90 + 16 * i, 10, wide) for i in range(3)]]
    text = read_report(make_pdf((first, []), (rest, []))).text
    assert "이 공장에서 나온 매출은 전체의 절반을 넘는다." in text.replace("  ", " ")


def test_heading_is_not_joined_with_the_next_page():
    first = [*BODY, (60, 200, 10, "국내외 고객사를 넓히며 해외 매출 비중을 크게 늘려 가는 중장기 성장 국면")]
    rest = [(60, 60, 10, "회사는 해외 고객을 넓히고 있다. 매출은 늘었다.")]
    assert "국면회사는" not in read_report(make_pdf((first, []), (rest, []))).text.replace(" ", "")


def test_long_word_moved_to_the_next_line():
    lines = ["회사는 이차전지 조립 장비를 만들어 국내외 배터리 회사에 납품하고 있다. ", "매출은 해외에서 많이 나오고 있으며 새로 만든 장비는 ", "한국산업기술시험원에서 시험을 받았다."]
    text = read_report(make_pdf(([(60, 60 + 16 * i, 10, t) for i, t in enumerate(lines)], []))).text
    assert "장비는 한국산업기술시험원에서 시험을 받았다." in text


def test_same_notes_are_put_together():
    notes = ["1쪽의 사진에 적힌 글은 대조하지 않습니다", "암호가 있습니다", "3쪽의 사진에 적힌 글은 대조하지 않습니다"]
    assert _together(notes) == ["1, 3쪽의 사진에 적힌 글은 대조하지 않습니다", "암호가 있습니다"]
