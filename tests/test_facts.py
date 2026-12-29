"""실제 공시에서 잘라낸 재무제표로 수치 계산을 시험한다."""

import io
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

from tracer.dart_core.parser import parse_document
from tracer.dart_core.versions import Filing, fiscal_end, fiscal_quarter, select_filing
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
KISHIN, HYUNDAI, PEARL = "00106614", "00164706", "01152470"


def load(repo, name, corp_code, rcept_no, report_name, fiscal_month=12):
    document = parse_document(rcept_no, (FIXTURES / f"{name}.xml").read_bytes())
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.write(FIXTURES / f"{name}.xbrl", "a.xbrl")
        if (FIXTURES / f"{name}_lab-ko.xml").exists():
            archive.write(FIXTURES / f"{name}_lab-ko.xml", "a_lab-ko.xml")
    facts, _ = load_facts(rcept_no, document, buffer.getvalue(), fiscal_month)
    repo.save_company(corp_code, "", name, fiscal_month)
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
    load(repo, "kishin_2025q3", KISHIN, "20260213002387", "분기보고서 (2025.12)", 3)
    load(repo, "hyundai_2026q3", HYUNDAI, "20261015000435", "분기보고서 (2026.08)", 11)
    load(repo, "pearl_2024h1", PEARL, "20240814003058", "반기보고서 (2024.06)")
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
    real = calc._amount
    values = {Period(2025, 4, True): 24565260931, Period(2025, 3, True): 21647441113}
    monkeypatch.setattr(
        calc,
        "_amount",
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


@pytest.mark.parametrize(
    ("fiscal_month", "year", "quarter", "ends"),
    [
        (12, 2026, 3, (2026, 9)),
        (11, 2026, 1, (2026, 2)),
        (11, 2026, 4, (2026, 11)),
        (3, 2025, 1, (2025, 6)),
        (3, 2025, 3, (2025, 12)),
        (3, 2025, 4, (2026, 3)),
        (6, 2025, 2, (2025, 12)),
        (9, 2026, 1, (2025, 12)),
    ],
)
def test_fiscal_quarters(fiscal_month, year, quarter, ends):
    assert fiscal_end(year, quarter, fiscal_month) == ends
    assert fiscal_quarter(*ends, fiscal_month) == (year, quarter)


def test_march_year_end(repo):
    """3월 결산 회사의 2025년 3분기는 2025년 10월부터 12월까지다."""
    calc = Calculator(repo, KISHIN, "20260301")
    quarter = calc.amount("revenue", Period(2025, 3, False))
    nine = calc.amount("operating_income", Period(2025, 3, True))
    assert (quarter.value, nine.value) == (31246970742, -2217760080)
    assert quarter.notes == ("3월 결산 회사라 2025년 10월부터 2025년 12월까지로 보았습니다",)
    assert nine.notes == ("3월 결산 회사라 2025년 4월부터 2025년 12월까지로 보았습니다",)
    with pytest.raises(NotFound, match=r"2025년\(2026년 3월까지\) 보고서가"):
        calc.amount("revenue", Period(2025, 4, True))
    assert calc.period_ending("2025.12") == Period(2025, 3, False)
    assert calc.period_ending("2026.03") == Period(2025, 4, True)
    growth_rate = calc.growth("revenue", Period(2025, 3, True))
    assert round(growth_rate.value, 2) == Decimal("-9.82")
    assert len(growth_rate.notes) == 1


def test_company_without_consolidated_statements(repo):
    calc = Calculator(repo, HYUNDAI, "20261201")
    period = Period(2026, 3, False)
    fs_div, notes = calc.basis(period)
    assert fs_div == "OFS"
    assert notes == ("연결재무제표를 내지 않는 회사라 별도 기준으로 보았습니다",)
    assert calc.amount("revenue", period, fs_div).value == 56273396508
    assert calc.basis(period, "연결") == ("CFS", ())
    with pytest.raises(NotFound, match="연결재무제표가 없습니다"):
        calc.amount("revenue", period, "CFS")
    assert Calculator(repo, MPLUS, "20261225").basis(period)[0] == "CFS"


def test_company_made_account_id_is_read_by_its_korean_name(repo):
    """펄어비스는 2024년 반기까지 영업수익에 회사가 만든 계정 ID를 썼다."""
    calc = Calculator(repo, PEARL, "20241231")
    answer = calc.amount("revenue", Period(2024, 2, True))
    assert answer.facts[0].source == "xbrl_label"
    text, label = repo.db.execute(
        "SELECT text, row_header FROM span WHERE span_id = ?", (answer.facts[0].span_id,)
    ).fetchone()
    assert (label, int(text.replace(",", ""))) == ("영업수익", answer.value)


def test_figure_missing_from_the_statements_is_not_used(repo):
    # 주석에 달린 값처럼 재무제표 표에서 자리를 못 찾은 수치. 이름이 같아도 믿지 않는다.
    calc = Calculator(repo, PEARL, "20241231")
    period = Period(2024, 2, True)
    assert repo.fact("20240814003058", "sga", "CFS", "누적", "2024-06-30").span_id is None
    with pytest.raises(NotFound, match="표에서 확인하지 못했습니다"):
        calc.amount("sga", period)


def test_costs_in_parentheses_are_linked():
    raw = (FIXTURES / "mplus_2026q3.xml").read_text(encoding="utf-8")
    assert "95,549,923,047" in raw
    document = parse_document("1", raw.replace("95,549,923,047", "(95,549,923,047)").encode())
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.write(FIXTURES / "mplus_2026q3.xbrl", "a.xbrl")
    facts, _ = load_facts("1", document, buffer.getvalue())
    cost = [f for f in facts if f.account == "cost_of_sales" and f.value == 95549923047]
    assert cost and all(f.span_id for f in cost)
