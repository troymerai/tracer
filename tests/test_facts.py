"""실제 공시에서 잘라낸 재무제표로 수치 계산을 시험한다."""

import io
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

from tracer.dart_core.parser import parse_document
from tracer.dart_core.versions import Filing, select_filing
from tracer.facts.accounts import find_account
from tracer.facts.calc import (
    Answer,
    BasisMismatch,
    Calculator,
    NotFound,
    Period,
    divide,
    growth,
    parse_period,
)
from tracer.facts.loader import load_facts
from tracer.store.repo import Repo

FIXTURES = Path(__file__).with_name("fixtures")
MPLUS, DAEBO = "00833064", "01259418"


def load(repo, name, corp_code, rcept_no, report_name):
    document = parse_document(rcept_no, (FIXTURES / f"{name}.xml").read_bytes())
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.write(FIXTURES / f"{name}.xbrl", "a.xbrl")
    facts, _ = load_facts(rcept_no, document, buffer.getvalue())
    repo.save_filings(
        [
            {
                "rcept_no": rcept_no,
                "corp_code": corp_code,
                "stock_code": "",
                "report_nm": report_name,
                "category": "A",
                "rcept_dt": rcept_no[:8],
            }
        ]
    )
    repo.save_parsed(rcept_no, "test", [document], facts, [])
    return facts


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    repo = Repo(tmp_path_factory.mktemp("db") / "tracer.db")
    load(repo, "mplus_2026q3", MPLUS, "20261113001108", "분기보고서 (2026.09)")
    load(repo, "daebo_2024h1_original", DAEBO, "20240814004597", "반기보고서 (2024.06)")
    load(repo, "daebo_2024h1_corrected", DAEBO, "20240816000231", "[기재정정]반기보고서 (2024.06)")
    yield repo
    repo.close()


# 공시 원문 XML의 2026년 3분기 연결 포괄손익계산서에 적힌 값
@pytest.mark.parametrize(
    ("code", "quarter", "cumulative"),
    [
        ("revenue", 35917170806, 118925251700),
        ("cost_of_sales", 35932566739, 95549923047),
        ("gross_profit", -15395933, 23375328653),
        ("sga", 4460263919, 13623283616),
        ("operating_income", -4475659852, 9752045037),
        ("net_income", -9623282543, 5780540132),
    ],
)
def test_income_statement(repo, code, quarter, cumulative):
    calc = Calculator(repo, MPLUS, "20261225")
    assert calc.amount(code, Period(2026, 3, False)).value == quarter
    assert calc.amount(code, Period(2026, 3, True)).value == cumulative


def test_balance_sheet_uses_date(repo):
    calc = Calculator(repo, MPLUS, "20261225")
    values = [
        calc.amount(code, Period(2026, 3, False)).value
        for code in ("assets", "liabilities", "equity")
    ]
    assert values == [214450591202, 107183148113, 107267443089]


def test_operating_margin_points_to_source(repo):
    answer = Calculator(repo, MPLUS, "20261225").ratio("영업이익률", Period(2026, 3, False))
    assert round(answer.value, 2) == Decimal("-12.46")
    for fact in answer.facts:
        text, col = repo.db.execute(
            "SELECT text, col_header FROM span WHERE span_id = ?", (fact.span_id,)
        ).fetchone()
        assert text.replace(",", "").strip("()") == str(abs(fact.value))
        assert col == "제 24 기 3분기 > 3개월"


def test_writing_date_switches_filing_and_value(repo):
    period = Period(2024, 2, True)
    before = Calculator(repo, DAEBO, "20240815").amount("operating_income", period)
    after = Calculator(repo, DAEBO, "20240816").amount("operating_income", period)
    assert (before.facts[0].rcept_no, before.value) == ("20240814004597", 990405347)
    assert (after.facts[0].rcept_no, after.value) == ("20240816000231", -597403380)
    assert "20240816000231" in before.notes[0]
    assert after.notes == ()
    with pytest.raises(NotFound):
        Calculator(repo, DAEBO, "20240813").amount("operating_income", period)


def test_growth_uses_comparative_figure(repo):
    answer = Calculator(repo, DAEBO, "20241231").growth("revenue", Period(2024, 2, True))
    assert round(answer.value, 2) == Decimal("-29.52")
    assert {f.rcept_no for f in answer.facts} == {"20240816000231"}


def amount(value, period=Period(2025, 4, True), fs_div="CFS"):
    return Answer("영업이익", period, fs_div, value, "원", "", ())


@pytest.mark.parametrize(
    ("now", "before", "value", "status"),
    [
        (5, -3, None, "흑자 전환"),
        (-5, -3, None, "적자 지속"),
        (5, 0, None, "비교할 값이 0이라 계산하지 않음"),
        (-5, 10, Decimal(-150), "적자 전환"),
        (12, 10, Decimal(20), ""),
    ],
)
def test_growth_around_zero(now, before, value, status):
    answer = growth(amount(now), amount(before, Period(2024, 4, True)))
    assert (answer.value, answer.status) == (value, status)


def test_different_basis_is_refused():
    with pytest.raises(BasisMismatch):
        divide("영업이익률", amount(1), amount(2, fs_div="OFS"))
    with pytest.raises(BasisMismatch):
        divide("영업이익률", amount(1, Period(2025, 3, False)), amount(2, Period(2025, 3, True)))
    with pytest.raises(BasisMismatch):
        growth(amount(1, Period(2025, 3, False)), amount(2, Period(2024, 3, True)))


def test_negative_equity_ratio_is_not_calculated():
    assert divide("부채비율", amount(5), amount(-1)).value is None


def test_fourth_quarter_is_year_minus_nine_months(monkeypatch):
    calc = Calculator(None, MPLUS, "20261225")
    real = calc.amount
    values = {Period(2025, 4, True): 24565260931, Period(2025, 3, True): 21647441113}
    monkeypatch.setattr(
        calc,
        "amount",
        lambda code, p, fs="CFS": amount(values[p], p) if p in values else real(code, p, fs),
    )
    assert calc.amount("operating_income", Period(2025, 4, False)).value == 2917819818


def test_select_filing_skips_withdrawn_and_attachment_only():
    filings = [
        Filing("1", "원본", "20250301"),
        Filing("2", "첨부정정", "20250302", has_body=False),
        Filing("3", "정정", "20250303", withdrawn=True),
        Filing("4", "정정", "20250401"),
    ]
    selection = select_filing(filings, "20250310")
    assert selection.filing.rcept_no == "1"
    assert [f.rcept_no for f in selection.later] == ["4"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026Q3", Period(2026, 3, False)),
        ("2026년 3분기", Period(2026, 3, False)),
        ("2026.3Q 누적", Period(2026, 3, True)),
        ("2026년 상반기", Period(2026, 2, True)),
        ("2025년", Period(2025, 4, True)),
        ("2025", Period(2025, 4, True)),
    ],
)
def test_parse_period(text, expected):
    assert parse_period(text) == expected


def test_unknown_period():
    with pytest.raises(ValueError):
        parse_period("작년 3분기")


def test_account_names():
    assert find_account("Ⅴ. 영업이익(손실) (주석 3)").code == "operating_income"
    assert find_account("수익(매출액)").code == "revenue"
    assert find_account("판매 및 일반관리비").code == "sga"
    assert find_account("기타수익") is None
