"""설명의 숫자와 때를 공시의 칸에서 다시 가져오는지 시험한다. 회사와 숫자는 지어낸 것이다."""

import re

import pytest

from tracer.llm.schemas import Judged
from tracer.pipeline.amounts import neat
from tracer.pipeline.explain import explain
from tracer.pipeline.verify import _readable, show_chunk
from tracer.retrieval.periods import When
from tracer.retrieval.search import Chunk
from tracer.retrieval.tables import Cell, Row

END26, END25 = When("2026년 9월 말", 2026 * 12 + 9, 0), When("2025년 12월 말", 2025 * 12 + 12, 0)
SO_FAR, YEAR25 = When("2026년 1~9월", 2026 * 12 + 9, 9), When("2025년", 2025 * 12 + 12, 12)


def table(unit, *rows, lead=""):
    """rows는 (줄 이름, {때나 열 이름: 값})."""
    made = []
    for i, (name, values) in enumerate(rows, 1):
        cells = tuple(
            Cell((h.label,), v, h, ()) if isinstance(h, When) else Cell((h,), v, None, (h,)) for h, v in values.items()
        )
        made.append(Row(tuple(name.split(" > ")), cells, i))
    text = "\n".join(["머리글", *(" | ".join([*r.name, *(c.value for c in r.cells)]) for r in made)])
    return Chunk("a#t-1", "20261113000001", "분기보고서 (2026.09)", "20261113", "III. 재무", text, unit, lead, tuple(made), tuple(made))


def lines_of(chunk):
    return [f"[{' > '.join(r.name)}] " + "; ".join(f"{' '.join(c.head)} = {c.value}" for c in r.cells) for r in chunk.table]


def told(reason, quote, chunk, label="지지", lines=None):
    return explain(reason, lines_of(chunk) if lines is None else lines, quote, label, [chunk], show_chunk(chunk, quote))


LOANS = table("천원", ("차입금 합계", {END26: "64,812,309", END25: "61,204,118"}))


def test_right_explanation_stays():
    reason = "공시에는 차입금 합계가 2025년 12월 말 612억 원에서 2026년 9월 말 648억 원으로 늘었다고 적혀 있습니다."
    assert told(reason, "차입금은 2026년 들어 늘었다", LOANS) == reason


def test_amount_with_a_wrong_scale_is_taken_from_the_cell():
    reason = "공시에는 차입금 합계가 2026년 9월 말 64억 원으로 적혀 있습니다."
    assert told(reason, "차입금이 많다", LOANS) == "공시에는 차입금 합계가 2026년 9월 말 648억 원으로 적혀 있습니다."


def test_amount_copied_without_a_unit_becomes_money():
    reason = "64,812,309는 2026년 9월 말 차입금 합계이다."
    assert told(reason, "차입금이 많다", LOANS) == "648억 원은 2026년 9월 말 차입금 합계이다."


@pytest.mark.parametrize("reason", [
    "공시에는 차입금이 648억 원에서 612억 원으로 늘었다고 적혀 있습니다.",  # 앞뒤가 바뀜
    "공시에는 차입금이 2026년 9월 말 911억 원이라고 적혀 있습니다.",  # 공시에 없는 숫자
    "공시에는 2024년 차입금이 648억 원이라고 적혀 있습니다.",  # 때가 다름
    "공시의 차입금은 648억 원으로 주장과 다릅니다.",  # 판정은 일치인데 다르다고 함
])
def test_explanation_that_cannot_be_trusted_is_written_from_the_cells(reason):
    assert told(reason, "차입금은 2026년 들어 늘었다", LOANS) == (
        "공시에는 이렇게 적혀 있습니다. 차입금 합계: 612억 원(2025년 12월 말), 648억 원(2026년 9월 말)"
    )


def test_time_is_narrowed_or_added():
    sales = table("백만원", ("펌프", {SO_FAR: "48,120", YEAR25: "70,455"}))
    assert told("공시에는 펌프 매출이 2026년 3분기 481억 원으로 적혀 있습니다.", "펌프 매출은 481억 원이다", sales) == (
        "공시에는 펌프 매출이 2026년 1~9월 481억 원으로 적혀 있습니다."
    )
    assert told("공시에는 펌프 매출이 481억 원으로 적혀 있습니다.", "펌프 매출은 481억 원이다", sales) == (
        "공시에는 펌프 매출이 481억 원(2026년 1~9월)으로 적혀 있습니다."
    )


def test_numbers_worked_out_from_copied_cells_are_kept():
    staff = table(None, ("생산 > 남", {"직원 수": "41"}), ("생산 > 여", {"직원 수": "22"}), ("연구 > 남", {"직원 수": "18"}))
    reason = "공시에는 생산 부문 직원이 63명으로 연구 부문의 3.5배라고 적혀 있습니다."
    assert told(reason, "직원은 생산 부문이 연구 부문보다 많다", staff).startswith("공시에는 이렇게 적혀 있습니다.")  # 배수는 두 칸 사이만 본다
    reason = "공시에는 생산 부문 직원이 63명으로 연구 부문 18명보다 많다고 적혀 있습니다."
    assert told(reason, "직원은 생산 부문이 연구 부문보다 많다", staff) == reason
    sales = table("백만원", ("밸브", {SO_FAR: "20,000", When("2025년 1~9월", 2025 * 12 + 9, 9): "50,000"}))
    reason = "공시에는 2026년 1~9월 밸브 매출이 2025년 1~9월보다 60% 줄었다고 적혀 있습니다."
    assert told(reason, "밸브 매출은 절반 넘게 줄었다", sales) == reason


def test_number_from_the_claim_is_not_looked_up():
    rate = table(None, ("연구개발비 비율", {SO_FAR: "7.18%", YEAR25: "10.28%"}))
    reason = "공시에는 2026년 1~9월 연구개발비 비율이 7.18%로 10%보다 적다고 적혀 있습니다."
    assert told(reason, "연구개발비 비율은 10%를 넘는다", rate, "모순") == reason


def test_columns_side_by_side_are_both_shown():
    ships = table("천원", ("수익", {"벌크선": "527,381,814", "LNG선": "297,553,742"}), ("매출원가", {"벌크선": "427,508,955", "LNG선": "203,996,063"}))
    reason = "공시에는 벌크선이 52억 7천 381만 814원으로 LNG선보다 많다고 적혀 있습니다."
    assert told(reason, "수익은 벌크선이 LNG선보다 많다", ships) == (
        "공시에는 이렇게 적혀 있습니다. 수익 벌크선: 5,274억 원; 수익 LNG선: 2,976억 원"
    )


def test_text_is_quoted_when_there_is_no_table():
    text = "당사는 2026년 5월 12일 자기주식 31,400주를 소각하였습니다."
    chunk = Chunk("a#p-1", "20261113000001", "분기보고서 (2026.09)", "20261113", "I. 회사의 개요", text, None)
    assert told("공시에는 31,400주를 소각했다고 적혀 있습니다.", "자기주식을 소각했다", chunk, lines=[text]) == (
        "공시에는 31,400주를 소각했다고 적혀 있습니다."
    )
    assert told("공시에는 45,000주를 소각했다고 적혀 있습니다.", "자기주식을 소각했다", chunk, lines=[text]) == (
        f"공시에는 이렇게 적혀 있습니다. “{text}”"
    )


def test_verdict_and_evidence_are_not_touched():
    judged = Judged(label="지지", reason="공시에는 차입금 합계가 2026년 9월 말 64억 원으로 적혀 있습니다.", evidence=["E1"], lines=lines_of(LOANS))
    before = judged.model_dump()
    assert "648억 원" in _readable(judged, "차입금이 많다", "차입금이 많다", [LOANS])
    assert judged.model_dump() == before
    lacking = judged.model_copy(update={"label": "불충분", "reason": "2024년 값은 근거에 없습니다."})
    assert _readable(lacking, "차입금이 많다", "차입금이 많다", [LOANS]) == "2024년 값은 근거에 없습니다."


def test_every_number_shown_comes_from_the_filing():
    """무엇을 적어 오든 내보내는 금액은 공시의 칸에 있는 값이다."""
    for wrong in ("6억 원", "6,481억 원", "65조 원", "1,234억 원", "0.6억 원"):
        shown = told(f"공시에는 차입금 합계가 {wrong}으로 적혀 있습니다.", "차입금이 많다", LOANS)
        assert set(re.findall(r"[\d.,]+(?=억 원)", shown)) <= {"648", "612"}, (wrong, shown)


def test_amount_and_share_in_one_cell():
    goods = table("백만원", ("식품", {"개시일": "2022.02", "매출액(비율)": "75,400 (67.7%)"}), ("부품", {"개시일": "2024.04", "매출액(비율)": "33,200 (29.8%)"}))
    lines = ["[식품] 개시일 = 2022.02; 매출액(비율) = 75,400 (67.7%)", "[부품] 개시일 = 2024.04; 매출액(비율) = 33,200 (29.8%)"]
    reason = "공시에는 부품이 911억 원으로 식품보다 크다고 적혀 있습니다."
    assert told(reason, "매출은 식품이 부품보다 크다", goods, lines=lines) == (
        "공시에는 이렇게 적혀 있습니다. 식품 매출액: 754억 원; 부품 매출액: 332억 원"
    )
    reason = "공시에는 식품이 754억 원으로 매출의 67.7%라고 적혀 있습니다."
    assert told(reason, "매출은 대부분 식품에서 나온다", goods, lines=lines) == reason


def test_same_amount_is_not_said_twice():
    orders = table("백만원", ("합계", {"수주잔고": "12,167,599"}))
    assert told("12,167,599(12조 1,676억 원)은 수주잔고이다.", "수주잔고는 12조 원을 넘는다", orders) == "12조 1,676억 원은 수주잔고이다."


def test_same_span_of_an_earlier_year_is_left_as_it_is():
    profit = table("백만원", ("순이익", {SO_FAR: "1,441", When("2022년 1~9월", 2022 * 12 + 9, 9): "7,196"}))
    reason = "공시에는 2026년 1~9월 순이익이 14.4억 원으로 2022년 같은 기간 72.0억 원보다 적다고 적혀 있습니다."
    assert told(reason, "순이익이 줄었다", profit) == reason


def test_share_said_in_words():
    staff = table(None, ("남", {"직원수": "697"}), ("여", {"직원수": "57"}), ("합계", {"직원수": "754"}))
    reason = "공시에는 남성 직원 697명, 여성 직원 57명으로 합계 754명이라 남성 비율이 90%를 넘습니다."
    assert told(reason, "직원은 열 명 가운데 아홉 명 이상이 남성이다", staff) == reason
    assert told("남성은 911명입니다.", "직원은 남성이 여성보다 많다", staff) == (
        "공시에는 이렇게 적혀 있습니다. 남 직원수: 697명; 여 직원수: 57명; 합계 직원수: 754명"
    )


def test_won_copied_from_a_table_in_millions():
    sales = table("백만원", ("동물용", {SO_FAR: "30,615"}), ("인체용", {SO_FAR: "59,502"}))
    reason = "2026년 1~9월 동물용 매출은 30,615원이고 인체용 매출은 59,502원으로 인체용이 더 많다."
    assert told(reason, "인체용 매출이 동물용보다 많다", sales) == (
        "2026년 1~9월 동물용 매출은 306억 원이고 인체용 매출은 595억 원으로 인체용이 더 많다."
    )
    loss = table("천원", ("1공장", {SO_FAR: "(3,473,738)"}))
    reason = "공시에는 1공장 2026년 1~9월 영업이익이 (3,473,738) 원으로 손실이라고 적혀 있습니다."
    assert told(reason, "1공장은 이익을 냈다", loss, "모순") == (
        "공시에는 1공장 2026년 1~9월 영업이익이 -34.74억 원으로 손실이라고 적혀 있습니다."
    )


def test_amount_with_its_unit_in_the_cell():
    suits = table(None, ("고등법원", {"소송금액": "82,315백만원"}), ("지방법원", {"소송금액": "41,207백만원"}))
    lines = ["[고등법원] 소송금액 = 82,315백만원", "[지방법원] 소송금액 = 41,207백만원"]
    reason = "공시에는 고등법원 소송금액이 82억 원이라고 적혀 있습니다."
    assert told(reason, "823억 원을 물어 달라는 소송을 하고 있다", suits, lines=lines) == (
        "공시에는 고등법원 소송금액이 823억 원이라고 적혀 있습니다."
    )
    fees = table(None, ("자문", {SO_FAR: "25,000,000원"}))
    reason = "공시에는 2026년 5월 20일 맺은 자문 계약이 25,000,000원으로 적혀 있습니다."
    assert told(reason, "자문을 1억 원에 맡겼다", fees, "모순") == reason


@pytest.mark.parametrize("said, now", [
    ("2026년 3분기는 13.5%로", "2026년 1~9월은 13.5%로"),
    ("2026년 3분기와 2025년이 13.5%와 12.1%로", "2026년 1~9월과 2025년이 13.5%와 12.1%로"),
    ("2026년 3분기부터 13.5%로", "2026년 1~9월부터 13.5%로"),
])
def test_particle_follows_the_new_period(said, now):
    share = table(None, ("할인점", {SO_FAR: "13.5%", YEAR25: "12.1%"}))
    assert told(f"공시에는 할인점 비중이 {said} 적혀 있습니다.", "할인점 비중이 커졌다", share) == (
        f"공시에는 할인점 비중이 {now} 적혀 있습니다."
    )


def test_equity_method_results_are_money():
    """"지분"이 들어 있다고 지분율로 여기지 않는다."""
    joint = table("천원", ("가나홀딩스", {"지분법손익": "(29,447,321)"}))
    assert "지분법손익: -294억 원" in told("틀린 말", "가나홀딩스 때문에 지분법손실을 봤다", joint)


def test_a_loss_in_brackets_keeps_its_unit():
    margin = table("천원", ("설치 > 매출총이익", {SO_FAR: "(160,925)"}))
    assert neat(told("공시에는 설치의 매출총이익이 (160,925)천원이라고 적혀 있습니다.", "설치는 매출총이익이 적자다", margin)) == (
        "공시에는 설치의 매출총이익이 -1.6억 원(2026년 1~9월)이라고 적혀 있습니다."
    )
