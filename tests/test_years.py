"""여러 해나 여러 분기를 묻는 질문"""

import pytest

from tests.test_app import question, searcher, talk  # noqa: F401
from tests.test_facts import MPLUS, repo  # noqa: F401
from tracer.chat.answer import Subject
from tracer.chat.question import in_years
from tracer.chat.years import codes, read_several, spell_years
from tracer.facts.calc import Period

LATEST = Period(2026, 3, False)
YEARS = "2023Q4누적,2024Q4누적,2025Q4누적"


def read(text, before=None):
    return read_several(in_years(spell_years(text, 2026), 2026, "엠플러스"), before, LATEST)


@pytest.mark.parametrize(
    ("text", "items", "periods", "growth"),
    [
        ("회사의 최근 3개년 매출 성장률은 얼마야?", ["매출액"], YEARS, True),
        ("최근 3년간 매출은?", ["매출액"], YEARS, False),
        ("지난 2년 동안 영업이익이 얼마나 늘었어?", ["영업이익"], "2024Q4누적,2025Q4누적", True),
        ("3년 연속 매출이 늘었어?", ["매출액"], YEARS, True),
        ("엠플러스 매출 추이는?", ["매출액"], YEARS, False),
        ("연도별 매출과 영업이익 알려줘", ["매출액", "영업이익"], YEARS, False),
        ("23~25년 순이익", ["당기순이익"], YEARS, False),
        ("재작년부터 올해까지 매출은?", ["매출액"], "2024Q4누적,2025Q4누적,2026Q3누적", False),
        ("2024년과 2025년 3분기 매출은?", ["매출액"], "2024Q3,2025Q3", False),
        ("최근 3년 3분기 영업이익은?", ["영업이익"], "2024Q3,2025Q3,2026Q3", False),
        ("최근 4개 분기 영업이익은?", ["영업이익"], "2025Q4,2026Q1,2026Q2,2026Q3", False),
        ("올해 분기별 매출은?", ["매출액"], "2026Q1,2026Q2,2026Q3", False),
        ("2025년 3분기부터 2026년 1분기까지 매출은?", ["매출액"], "2025Q3,2025Q4,2026Q1", False),
    ],
)
def test_every_year_that_was_asked(text, items, periods, growth):
    asked = read(text)
    assert (list(asked.items), codes(asked.periods), asked.growth) == (items, periods, growth)


@pytest.mark.parametrize(
    ("text", "periods"),
    [
        ("2023년 대비 2025년 매출은 얼마나 늘었어?", "2023Q4누적,2025Q4누적"),
        ("3년 전보다 매출이 늘었어?", "2023Q4누적,2025Q4누적"),
        ("2025년보다 매출이 늘었어?", "2025Q3누적,2026Q3누적"),
        ("올해 매출은 2023년보다 많아?", "2023Q3누적,2026Q3누적"),
    ],
)
def test_two_times_are_compared_over_the_same_months(text, periods):
    asked = read(text)
    assert asked.versus and codes(asked.periods) == periods


@pytest.mark.parametrize(
    ("text", "item", "periods", "best"),
    [
        ("최근 3년 중 매출이 가장 컸던 해는?", "매출액", YEARS, "up"),
        ("영업이익이 가장 적었던 해는 언제야?", "영업이익", YEARS, "down"),
        ("영업손실이 가장 컸던 해는?", "영업이익", YEARS, "down"),
        ("영업이익률이 가장 높았던 분기는?", "영업이익률", "2025Q4,2026Q1,2026Q2,2026Q3", "up"),
    ],
)
def test_the_best_year(text, item, periods, best):
    asked = read(text)
    assert (asked.items, codes(asked.periods), asked.best) == ((item,), periods, best)


@pytest.mark.parametrize(
    "text", ["매출이 가장 큰 제품은?", "영업손실이 가장 작았던 해는?", "최근 3년간 해외 매출은?", "최근 3년 중 매출이 왜 줄었어?", "3년 만기 회사채는?", "3분기 매출은?", "작년 매출은?"]
)
def test_left_to_the_rest(text):
    assert read(text) is None


def test_the_years_carry_over_to_the_next_question():
    before = ("매출액", tuple(Period(y, 4, True) for y in (2024, 2025)))
    assert codes(read("영업이익은?", before).periods) == "2024Q4누적,2025Q4누적"
    assert read("성장률은?", before).items == ("매출액",)
    assert read("작년에는?", before) is None


def test_years_after_a_quarter(talk):  # noqa: F811
    before = Subject(item="영업이익률", metric="비율", period="2026Q3", basis="연결")
    reply, backend = talk("2026년 3분기와 2025년 3분기 매출은?", question(), before)
    assert not backend.asked
    assert [row[0] for row in reply.tables[0]] == ["", "2025년 3분기", "2026년 3분기"]
    assert reply.tables[0][2][2] == "-59.2%"


def test_a_part_of_the_company_over_years_is_looked_up(talk):  # noqa: F811
    reply, _ = talk("최근 3년간 해외 매출은?", question(item="매출액", metric="금액"))
    assert not reply.tables and not reply.formula


def test_missing_years_are_said(talk):  # noqa: F811
    reply, _ = talk("최근 3개년 매출 성장률은?", question())
    assert "받아 둔 공시에 없습니다" in reply.detail and "3분기" not in reply.text


def test_every_button_gets_an_answer_without_the_model(talk):  # noqa: F811
    """답 아래에 권한 질문을 누르면 코드가 바로 읽어야 한다."""
    reply, _ = talk("3분기 영업이익률이 얼마야?", question())
    assert {"누적으로는?", "작년 같은 기간에는?", "최근 3년은?"} <= set(reply.more)
    for button in reply.more:
        more, backend = talk(button, question(), reply.subject)
        assert not backend.asked and more.subject.item == "영업이익률", button


@pytest.mark.parametrize(
    ("text", "before", "said"),
    [
        ("2026년 3분기 누적 매출은?", None, "2026년 3분기 누적 연결 매출액은"),
        ("3분기 누적 영업이익률은?", None, "2026년 3분기 누적 연결 영업이익률은"),
        ("작년 같은 기간에는?", "2026Q3", "2025년 3분기 연결 영업이익률은"),
        ("작년 같은 기간에는?", "2026Q3누적", "2025년 3분기 누적 연결 영업이익률은"),
        ("누적으로는?", "2026Q3", "2026년 3분기 누적 연결 영업이익률은"),
        ("작년 같은 기간보다 매출이 늘었어?", "2026Q3", "2026년 3분기 연결 매출액은 전년 같은 기간보다"),
    ],
)
def test_the_months_that_were_asked(talk, text, before, said):  # noqa: F811
    previous = before and Subject(item="영업이익률", metric="비율", period=before, basis="연결")
    reply, backend = talk(text, question(), previous)
    assert not backend.asked and reply.text.startswith(said)
