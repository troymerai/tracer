"""모델 없이 읽는 질문과, 모르는 말이 있어 모델에 맡기는 질문"""

import pytest

from tracer.chat.question import about_a_part, read_question, until_month
from tracer.facts.calc import Period

LATEST = Period(2026, 3, True)


def read(question, before=None):
    return read_question(question, before, LATEST, 2026, "엠플러스")


@pytest.mark.parametrize(
    ("question", "item", "metric", "period"),
    [
        ("3분기 영업이익은?", "영업이익", "금액", "2026Q3"),
        ("작년 매출 알려줘", "매출액", "금액", "2025Q4누적"),
        ("작년 3분기 영업이익은 얼마였어?", "영업이익", "금액", "2025Q3"),
        ("올해 3분기까지 순이익이 얼마나 늘었어?", "당기순이익", "증가율", "2026Q3누적"),
        ("엠플러스 매출이 작년보다 얼마나 줄었어?", "매출액", "증가율", None),
        ("영업이익 전년 동기 대비 몇 % 증가했어?", "영업이익", "증가율", None),
        ("상반기 매출은?", "매출액", "금액", "2026Q2누적"),
        ("4분기 매출은?", "매출액", "금액", "2025Q4"),
        ("부채비율은?", "부채비율", "비율", None),
        ("영업이익률 알려줘", "영업이익률", "비율", None),
        ("자산총계는 얼마야?", "자산총계", "금액", None),
    ],
)
def test_read_without_a_model(question, item, metric, period):
    found = read(question)
    assert (found.item, found.metric, found.period) == (item, metric, period)


def test_the_rest_comes_from_the_last_question():
    before = ("영업이익", Period(2026, 3, False))
    assert read("작년에는?", before).period == "2025Q3"
    assert read("2분기는?", before).period == "2026Q2"
    assert read("별도 기준으로는?", before).basis == "별도"
    assert read("작년에는?") is None


@pytest.mark.parametrize(
    "question",
    ["해외 매출은?", "삼성전자 매출은 얼마야?", "매출이 가장 큰 제품은?", "그건 왜 줄었어?", "주당 순이익은?",
     "매출채권은?", "매출 비중은?", "영업이익이랑 매출은?", "지금 사도 돼?", "수주잔고는 얼마야?"],
)
def test_left_to_the_model(question):
    assert read(question, ("매출액", LATEST)) is None


@pytest.mark.parametrize(
    ("question", "part"),
    [("마이크로디스플레이 매출은 1년 전보다 어떻게 됐어?", True), ("해외 매출은?", True), ("신선육 매출은 얼마야?", True),
     ("매출이 1조를 넘었어?", False), ("3분기 영업이익은 왜 이렇게 적어?", False)],
)
def test_part_of_the_company(question, part):
    assert about_a_part(question, "엠플러스") is part


@pytest.mark.parametrize(
    ("question", "month", "wanted"),
    [
        ("9월까지 매출은?", 12, "3분기 누적"), ("6월까지 영업이익은?", 12, "2분기 누적"), ("9월까지 매출은?", 3, "2분기 누적"),
        ("5월까지 매출은?", 12, "5월까지"), ("12월까지 매출은?", 12, "올해"),
    ],
)
def test_until_a_month_is_a_quarter(question, month, wanted):
    assert wanted in until_month(question, month)


@pytest.mark.parametrize("question", ["3분기 영업이익은 흑자야?", "영업적자 났어?", "영업이익이 흑자로 돌아섰어?"])
def test_profit_or_loss_is_read_without_a_model(question):
    assert read(question).item == "영업이익"
