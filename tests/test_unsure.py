"""모르는 것은 모른다고 하고, 확실하지 않으면 그렇게 말하는지 본다."""

import pytest

from tests.test_app import CB, fits, question, searcher, talk, written  # noqa: F401
from tests.test_facts import repo  # noqa: F401
from tracer.chat.unsure import left_out, too_fine
from tracer.llm.client import LLMClient, LLMError


@pytest.mark.parametrize(
    ("text", "when"),
    [
        ("5월 매출은 얼마야?", "5월"), ("최근 6개월 매출은?", "최근 6개월"), ("월별 매출은?", "월별"),
        ("하반기 매출은?", "하반기"), ("어제 매출은?", "어제"), ("이번 달 매출은?", "이번 달"),
        ("2026년 1~9월 매출은?", ""), ("9월 말 부채비율은?", ""), ("최근 3년 매출은?", ""), ("상반기 매출은?", ""),
        ("최근 4개 분기 매출은?", ""), ("11월 결산이야?", ""),
    ],
)
def test_times_the_statements_do_not_have(text, when):
    assert too_fine(text) == when


def test_a_month_is_not_answered_with_a_quarter(talk):  # noqa: F811
    reply, backend = talk("5월 매출은 얼마야?", question())
    assert reply.text == "5월 매출액은 알 수 없습니다." and not backend.asked
    assert reply.more[0] == "최근 4개 분기 매출액은?"
    assert talk(reply.more[0], question())[0].tables


def test_numbers_that_were_not_read_are_said(talk):  # noqa: F811
    assert left_out("2026년 3분기 매출의 30%는 얼마야?") == ["30%"]
    assert left_out("2026년 3분기 매출은?") == []
    reply, _ = talk("3분기 매출의 30%는 얼마야?", question(item="매출액", metric="금액", period="2026Q3"))
    assert "'30%' 부분은 계산에 넣지 못했습니다" in reply.detail


def test_years_that_are_not_filed(talk):  # noqa: F811
    assert talk("2027년 매출은?", question())[0].text == "2027년 값은 아직 공시되지 않았습니다."
    assert "찾지 못했습니다" in talk("2019년 매출은?", question())[0].text


@pytest.mark.parametrize("how", ["다름", "모자람"])
def test_an_answer_that_does_not_fit_is_marked(talk, how):  # noqa: F811
    reply, _ = talk(*CB, written=[written("전환사채는 66.4억 원 남았습니다."), fits(how)])
    assert reply.unsure and "직접 확인할 곳: " in reply.detail


def test_a_failed_check_is_marked(talk, monkeypatch):  # noqa: F811
    ask = LLMClient.ask

    def broken(self, name, *rest, **more):
        if name == "fits_v1":
            raise LLMError("모델이 답하지 못함")
        return ask(self, name, *rest, **more)

    monkeypatch.setattr(LLMClient, "ask", broken)
    reply, _ = talk(*CB, written=[written("전환사채는 66.4억 원 남았습니다.")])
    assert reply.unsure and "다시 확인하지 못했습니다" in reply.detail


def test_a_goal_that_is_not_in_the_evidence(talk):  # noqa: F811
    reply, backend = talk("전환사채 상환 목표는?", CB[1], written=[written("전환사채는 66.4억 원 남았습니다.")])
    assert reply.unsure and "'목표'" in reply.detail and len(backend.asked) == 2
