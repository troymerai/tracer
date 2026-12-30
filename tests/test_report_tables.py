"""보고서의 표와 그래프를 공시 값과 견준다."""

from dataclasses import replace
from decimal import Decimal

import pytest

from tests.test_facts import MPLUS, repo  # noqa: F401
from tracer.drafts.charts import Chart, Series
from tracer.drafts.grid import Grid, Row
from tracer.facts.calc import Calculator
from tracer.facts.more import TableCalculator
from tracer.pipeline.charts import check_chart
from tracer.pipeline.tables import (
    DIFFERENT,
    FORECAST,
    NOT_TARGET,
    SAME,
    UNSURE,
    TableChecker,
    read_columns,
)

HEAD = ["3Q25", "3Q26", "4Q26E"]


@pytest.fixture(scope="module")
def checker(repo):  # noqa: F811
    return TableChecker(Calculator(repo, MPLUS, "20261230"))


def grid(*rows, unit="억원", head=HEAD, title="표 1. 실적 추이"):
    return Grid(title, 1, unit, head, [Row(label, cells=list(cells)) for label, *cells in rows])


def statuses(result):
    return {(c.row, c.column): c.status for c in result.cells}


def test_past_numbers_are_compared_and_forecasts_are_not(checker):
    result = checker.check(grid(("매출액", "881", "359", "400"), ("매출총이익", "", "-0", "30")))
    found = statuses(result)
    assert (found[0, 1], found[0, 2], found[1, 1]) == (SAME, FORECAST, SAME)
    wrong = checker.check(grid(("매출액", "881", "395", "400")))
    [cell] = [c for c in wrong.cells if c.column == 1]
    assert cell.status == DIFFERENT and cell.answer.value == 35917170806


def test_ratio_follows_rounded_amounts(checker):
    # 영업이익률은 원 단위로 계산한 값이 맞고, 크게 다르면 잡는다
    table = grid(("매출액", "", "359", ""), ("영업이익", "", "-45", ""), ("영업이익률", "", "-12.5%", ""))
    assert set(statuses(checker.check(table)).values()) == {SAME}
    table.rows[2].cells[1] = "-15.2%"
    assert statuses(checker.check(table))[2, 1] == DIFFERENT


def test_unit_written_wrong_is_said(checker):
    table = grid(("매출액", "", "35,917", ""), ("매출원가", "", "35,933", ""), ("영업이익", "", "-4,499", ""))
    result = checker.check(table)
    assert result.unit == "백만원" and "읽어야 공시와 맞습니다" in result.notes[0]


def test_missing_unit_is_worked_out(checker):
    table = grid(("매출액", "", "35,917", ""), ("매출원가", "", "35,933", ""), unit="")
    result = checker.check(table)
    assert result.unit == "백만원" and "단위가 적혀 있지 않아" in result.notes[0]


def test_tables_about_other_things_are_skipped(checker):
    assert checker.check(grid(("임직원 수", "1", "2", "3"), head=["가", "나", "다"])).skipped
    result = checker.check(grid(("목표주가(원)", "1", "2", "3")))
    assert result.skipped and set(statuses(result).values()) <= {NOT_TARGET, FORECAST}


def test_unknown_unit_is_not_called_wrong(checker):
    result = checker.check(grid(("매출액", "", "777", ""), unit=""))
    assert statuses(result)[0, 1] == UNSURE


@pytest.mark.parametrize(
    ("text", "year", "quarter", "forecast"),
    [
        ("3Q26", 2026, 3, False), ("4Q26E", 2026, 4, True), ("2025", 2025, 4, False), ("2027F", 2027, 4, True),
        ("2025.12", 2025, 4, False), ("26년 3분기", 2026, 3, False), ("FY25", 2025, 4, False),
    ],
)
def test_heads(text, year, quarter, forecast):
    [column] = read_columns([text])
    assert column.forecast == forecast
    assert {(p.year, p.quarter) for p in column.periods} == {(year, quarter)}


def test_several_years_together_are_left_out():
    assert all(c.reason for c in read_columns(["23~26E", "12MF"]))


def test_chart_heights_only_raise_a_doubt(repo):  # noqa: F811
    values = TableCalculator(Calculator(repo, MPLUS, "20261230"))
    chart = Chart("분기 매출액", 1, ["억원"], ["0~1,000"], ["3Q26", "4Q26E"], series=[Series("매출액", [370.0, 400.0])])
    assert check_chart(chart, values) == ([], 1)
    far = replace(chart, series=[Series("매출액", [600.0, 400.0])])
    [doubt], seen = check_chart(far, values)
    assert (seen, doubt.item, doubt.about) == (1, "매출액", Decimal(600) * 10**8)
    assert check_chart(replace(chart, units=[]), values) == ([], 0)
