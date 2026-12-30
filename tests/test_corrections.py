"""띄어 쓴 항목 이름과, 앞의 답을 바로잡는 질문. 2026-12-30에 "매출 총이익"을 매출로 답한 일이 있었다."""

import pytest

from tests.test_app import fits, question, searcher, talk, written  # noqa: F401
from tests.test_facts import repo  # noqa: F401
from tracer.chat.answer import Subject
from tracer.chat.question import corrected, read_question
from tracer.chat.unsure import asked_items, misread
from tracer.chat.write import other_years
from tracer.facts.calc import Period, _unit
from tracer.pipeline.read import item_name, read_numbers, scan

LATEST = Period(2026, 3, False)
SALES = Subject(item="매출액", metric="금액", period="2026Q3", basis="연결")


def items(text):
    return [item_name(t.match.group("item")) for t in scan(text) if t.kind == "항목"]


@pytest.mark.parametrize(
    ("text", "item"),
    [
        ("매출 총이익", "매출총이익"), ("매출 총 이익", "매출총이익"), ("매출 이익", "매출총이익"), ("매출 총이익률", "매출총이익률"),
        ("매출 원가", "매출원가"), ("영업 이익", "영업이익"), ("영업 이익률", "영업이익률"), ("당기 순이익", "당기순이익"),
        ("부채 비율", "부채비율"), ("자산 총계", "자산총계"), ("자기 자본", "자본총계"), ("판매비와 관리비", "판매비와관리비"),
        ("판매 관리비", "판매비와관리비"), ("매출", "매출액"),
    ],
)
def test_names_with_spaces(text, item):
    assert items(f"{text}은 얼마야?") == [item]
    assert list(asked_items(f"최근 분기 {text}은 얼마야?")) == [item]


def test_a_name_that_is_not_known_is_not_cut_short():
    assert items("매출 이익률은?") == [] and items("매출채권은?") == []
    assert read_question("3분기 매출의 손실은?", None, LATEST, 2026, "엠플러스") is None


def test_drafts_read_the_same_names():
    [claim] = read_numbers("2026년 3분기 매출 총이익은 317억 원이다.", (), 12)
    assert claim.item == "매출총이익"


@pytest.mark.parametrize(
    ("said", "wish"),
    [
        ("매출이 아니라 매출 총이익", "매출 총이익"), ("매출원가 말고 판관비 알려줘", "판관비 알려줘"),
        ("아니 매출총이익을 물어본 거야", "매출총이익을"), ("아니, 매출원가 물어본 거야", "매출원가"),
        ("3분기 매출 말고 영업이익", "3분기 영업이익"), ("3분기 매출 말고 2분기", "2분기 매출"),
        ("3분기 누적 매출 말고 영업이익", "3분기 누적 영업이익"), ("별도 매출 말고 영업이익", "별도 영업이익"), ("연결 말고 별도로", "별도로"), ("누적 말고 3개월치로", "3개월치로"),
        # 다른 것을 묻는 말은 그대로 둔다
        ("공장 말고 연구소는 어디야?", "공장 말고 연구소는 어디야?"), ("3분기 매출은?", "3분기 매출은?"),
        ("매출이 줄어든 게 아니라 이익이 줄어든 이유는?", "매출이 줄어든 게 아니라 이익이 줄어든 이유는?"),
    ],
)
def test_what_is_left_of_a_correction(said, wish):
    assert corrected(said, 2026, "엠플러스") == wish


def test_the_newest_quarter_is_not_the_last_one_asked(talk):  # noqa: F811
    before = Subject(item="매출액", metric="금액", period="2025", basis="연결")
    reply, backend = talk("최근 분기의 매출 총이익은 얼마야?", question(), before)
    assert not backend.asked and reply.text.startswith("2026년 3분기 연결 매출총이익은")
    assert "가장 최근에 공시된 분기" in reply.detail


@pytest.mark.parametrize(
    ("text", "item", "metric", "period", "basis"),
    [
        ("매출이 아니라 매출 총이익", "매출총이익", "금액", "2026Q3", "연결"),
        ("누적으로 말고 3개월치로", "매출액", "금액", "2026Q3", "연결"),
        ("3분기 말고 3분기 누적", "매출액", "금액", "2026Q3누적", "연결"),
        ("연결 말고 별도", "매출액", "금액", "2026Q3", "별도"),
    ],
)
def test_corrections_keep_the_rest(talk, text, item, metric, period, basis):  # noqa: F811
    reply, backend = talk(text, question(), SALES)
    assert not backend.asked
    assert (reply.subject.item, reply.subject.metric, reply.subject.period, reply.subject.basis) == (item, metric, period, basis)


def test_a_corrected_item_keeps_the_growth(talk):  # noqa: F811
    growth = SALES.model_copy(update={"metric": "증가율"})
    assert talk("매출이 아니라 매출원가", question(), growth)[0].subject.metric == "증가율"
    assert talk("매출이 아니라 매출원가 금액", question(), growth)[0].subject.metric == "금액"


def test_profit_after_a_margin(talk):  # noqa: F811
    margin = Subject(item="영업이익률", metric="비율", period="2026Q3", basis="연결")
    reply, backend = talk("3분기 누적 이익은?", question(), margin)
    assert not backend.asked and reply.subject.item == "영업이익"


def test_an_answer_about_something_else_is_marked(talk):  # noqa: F811
    assert "매출액으로 답했습니다" in misread("매출 총이익은?", "매출 총이익은?", "매출액", LATEST)
    assert "2026년 3분기 값으로" in misread("2024년 매출은?", "2024년 매출은?", "매출액", LATEST)
    assert misread("2026년 3분기 매출은?", "2026년 3분기 매출은?", "매출액", LATEST) == ""
    # 모델이 기간을 잘못 정리했을 때
    reply, _ = talk("2025년 매출이 1조를 넘겼어?", question(item="매출액", metric="금액", period="2026Q3"))
    assert reply.unsure and "질문에 적힌 때와 다른" in reply.detail


def test_what_the_model_guessed_is_said(talk):  # noqa: F811
    reply, _ = talk("3분기에 얼마 남겼어?", question(item="영업이익", metric="금액", period="2026Q3"))
    assert "영업이익으로 보고 답했습니다" in reply.detail


def test_values_of_another_year():
    row = ["[법인세비용] 제9기(2025년) = 7,318(7,318억 원); 제8기(2024년) = 4,984(4,984억 원)"]
    assert other_years("작년 법인세비용은 4,984억 원입니다.", {2025}, row) == {2024}
    assert other_years("작년 법인세비용은 7,318억 원입니다.", {2025}, row) == set()
    assert other_years("2024년 법인세비용은 4,984억 원입니다.", {2025}, row) == set()  # 다른 해라고 밝혔다
    assert other_years("법인세비용은 4,984억 원입니다.", set(), row) == set()


@pytest.mark.parametrize(
    ("text", "item", "metric", "period"),
    [
        ("제일 최근 분기 매출 총이익 좀", "매출총이익", "금액", "2026Q3"), ("최신 분기 매출 총이익 말해줘", "매출총이익", "금액", "2026Q3"),
        ("총이익은?", "매출총이익", "금액", "2026Q3"), ("요즘 영업이익 어때?", "영업이익", "금액", "2026Q3"), ("매출 대비 영업이익은?", "영업이익률", "비율", "2026Q3"),
        ("이번 분기 영업 손실 있어?", "영업이익", "금액", "2026Q3"), ("작년이랑 비교하면?", "매출액", "증가율", "2026Q3"),
        ("그럼 원가는?", "매출원가", "금액", "2026Q3"), ("매출 원가율은?", "매출원가율", "비율", "2026Q3"), ("영업이익율이 몇 프로야?", "영업이익률", "비율", "2026Q3"),
        ("영업이익 좀 알려줄래?", "영업이익", "금액", "2026Q3"),
    ],
)
def test_other_ways_to_ask(talk, text, item, metric, period):  # noqa: F811
    reply, backend = talk(text, question(), SALES)
    assert not backend.asked
    assert (reply.subject.item, reply.subject.metric, reply.subject.period) == (item, metric, period)


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("최근 실적 알려줘", ["매출액", "영업이익", "당기순이익"]), ("이번에 얼마 벌었어?", ["매출액", "영업이익", "당기순이익"]), ("올해 영업실적 요약해줘", ["매출액", "영업이익", "당기순이익"]),
        ("매출총이익이랑 영업이익은?", ["매출총이익", "영업이익"]), ("자산, 부채, 자본 각각 알려줘", ["자산총계", "부채총계", "자본총계"]),
    ],
)
def test_several_items_of_one_period(talk, text, named):  # noqa: F811
    reply, backend = talk(text, question())
    assert not backend.asked and [row[0] for row in reply.tables[0][1:]] == named
    assert reply.text.startswith("2026년 3분기") and all(n in reply.text for n in named)


def test_several_items_against_the_year_before(talk):  # noqa: F811
    assert "전년 대비 -59.2%" in talk("3분기 매출과 영업이익이 전년 대비 얼마나 늘었어?", question())[0].text
    assert talk("작년 같은 기간 실적은?", question())[0].subject.period == "2025Q3"


@pytest.mark.parametrize("text", ["수주 실적은?", "매출과 영업이익 중 뭐가 더 커?", "영업이익에서 순이익을 뺀 값은?"])
def test_not_the_results_of_the_company(talk, text):  # noqa: F811
    said = [written("공시에 적힌 내용입니다."), fits()]
    assert not talk(text, question("서술", search="실적"), written=said)[0].tables


def test_a_year_the_model_chose_is_not_used(talk):  # noqa: F811
    reply, _ = talk("매출이 1조 넘어?", question(item="매출액", metric="금액", period="2025"))
    assert reply.text.startswith("2026년 3분기") and "'1조'" in reply.detail


def test_a_change_of_unit_is_not_a_correction():
    assert _unit(995_432_000_000) == 1_000_000 and _unit(995_432_001_000) == 1_000 and _unit(995_431_807_616) == 1
    assert abs(995_431_807_616 - 995_432_000_000) < _unit(995_432_000_000)
