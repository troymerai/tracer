"""앞 문장이 말한 때를 이어받는 말을 푸는지 시험한다."""

import threading
import time

import pytest

from tracer.facts.calc import Calculator, Period
from tracer.llm.client import LLMClient, LLMUnavailable, Reply
from tracer.pipeline.linking import link
from tracer.pipeline.verify import Verifier
from tracer.retrieval.search import Searcher
from tests.test_facts import MPLUS, repo  # noqa: F401
from tests.test_verify import CHUNKS

NINE = "회사의 2026년 1~9월 매출은 늘었다."


@pytest.mark.parametrize(
    ("before", "text", "read"),
    [
        (NINE, "같은 기간 영업이익은 줄었다.", "2026년 1~9월 영업이익은 줄었다."),
        (NINE, "수출은 이 기간에 줄었다.", "수출은 2026년 1~9월에 줄었다."),
        (NINE, "이 시기는 어려웠다.", "2026년 1~9월은 어려웠다."),
        (NINE, "3분기에는 순이익을 냈다.", "2026년 3분기에는 순이익을 냈다."),
        (NINE, "9월 말 직원은 100명이다.", "2026년 9월 말 직원은 100명이다."),
        ("2026년 3분기 영업이익을 냈다.", "같은 분기 순이익도 냈다.", "2026년 3분기 순이익도 냈다."),
        ("회사는 2026년 4월 감자를 했다.", "같은 해 8월 최대주주가 바뀌었다.", "2026년 8월 최대주주가 바뀌었다."),
        ("2025년 매출은 2024년의 절반이다.", "그해 배당은 없었다.", "2025년 배당은 없었다."),
        ("2024년 매출은 100억 원이다.", "이듬해 매출은 줄었다.", "2025년 매출은 줄었다."),
        # 지난해와 견준 문장 다음에도 견준 쪽이 아니라 말한 쪽을 따른다
        ("2026년 1~9월 매출은 2025년 한 해 매출을 넘었다.", "같은 기간 이익도 늘었다.", "2026년 1~9월 이익도 늘었다."),
    ],
)
def test_time_of_the_sentence_before(before, text, read):
    assert link([before, text], 12, 2026)[1].text == read


@pytest.mark.parametrize(
    "text",
    [
        "전년 같은 기간보다 영업이익이 줄었다.",
        "2025년 같은 기간보다 영업이익이 줄었다.",
        "작년 3분기보다 영업이익이 줄었다.",
        "3분기 연속 영업이익을 냈다.",
        "매년 3월에 배당한다.",
        "2025년 영업이익은 3분기에 나왔다.",
        "본사는 서울에 있다.",
    ],
)
def test_left_as_written(text):
    assert link([NINE, text], 12, 2026)[1].text == text


@pytest.mark.parametrize(
    ("text", "read"),
    [
        ("올해 3분기 매출은 늘었다.", "2026년 3분기 매출은 늘었다."),
        ("온라인 비중은 올해 들어 늘었다.", "온라인 비중은 2026년 들어 늘었다."),
        ("지난해 매출은 100억 원이다.", "2025년 매출은 100억 원이다."),
        ("작년에는 적자를 냈지만 올해는 흑자다.", "2025년에는 적자를 냈지만 2026년은 흑자다."),
        ("지난해보다 매출이 늘었다.", "지난해보다 매출이 늘었다."),
        ("지난해 같은 기간보다 매출이 늘었다.", "지난해 같은 기간보다 매출이 늘었다."),
        ("지난해 매출보다 많다.", "지난해 매출보다 많다."),
        ("지난해 말보다 부채가 늘었다.", "지난해 말보다 부채가 늘었다."),
    ],
)
def test_this_year_and_last_year(text, read):
    [found] = link([text], 12, 2026)
    assert found.text == read
    assert found.back(read) == text


def test_two_changes_in_one_sentence():
    text = "같은 기간 이익은 줄었고 올해 배당도 없었다."
    found = link([NINE, text], 12, 2026)[1]
    assert found.text == "2026년 1~9월 이익은 줄었고 2026년 배당도 없었다."
    assert found.back("이익은 줄었고") == "이익은 줄었고"
    assert found.back("2026년 배당도 없었다") == "올해 배당도 없었다"
    assert len(found.notes_for(found.original)) == 2


def test_nothing_before():
    assert [x.text for x in link(["같은 기간 매출은 늘었다.", "3분기 매출도 늘었다."], 12, 2026)] == [
        "같은 기간 매출은 늘었다.", "3분기 매출도 늘었다.",
    ]


def test_period_goes_on_until_another_is_said():
    said = [
        NINE, "이익은 줄었다.", "공장은 두 곳이다.", "부채는 2025년보다 늘었다.",
        "2025년 매출은 100억 원이다.", "이익은 10억 원이다.",
    ]
    nine, year = Period(2026, 3, True), Period(2025, 4, True)
    assert [x.period for x in link(said, 12, 2026)] == [None, nine, nine, nine, nine, year]


@pytest.mark.parametrize(
    ("quote", "original"),
    [
        ("2026년 1~9월 줄었다", "같은 기간 줄었다"),
        ("줄었다", "줄었다"),
        ("수출은", "수출은"),
        ("1~9월 줄었다", "같은 기간 줄었다"),
        ("수출은 2026년", "수출은 같은 기간"),
        ("없는 말", "없는 말"),
    ],
)
def test_quote_goes_back_to_the_draft(quote, original):
    assert link([NINE, "수출은 같은 기간 줄었다."], 12, 2026)[1].back(quote) == original


def test_result_keeps_the_draft_and_says_the_period(repo):  # noqa: F811
    text = "2026년 1~9월 영업손실을 냈다. 같은 기간 매출은 줄었다."
    results = Verifier(Calculator(repo, MPLUS, "20261225"), Searcher(CHUNKS), LLMClient(SlowBackend())).run(text)
    second = results[1].claims[0]
    assert second.quote == "같은 기간 매출은 줄었다"
    assert second.notes[0] == "'같은 기간'을 2026년 1~9월로 보았습니다"
    assert str(second.answer.period) == "2026년 3분기 누적"


class SlowBackend:
    """앞 문장일수록 늦게 답한다."""

    model = "slow"
    local = False

    def __init__(self):
        self.running = self.most = 0
        self.lock = threading.Lock()

    def complete(self, system, user, name, schema):
        with self.lock:
            self.running += 1
            self.most = max(self.most, self.running)
        time.sleep(0.2 if "첫째" in user else 0.05)
        with self.lock:
            self.running -= 1
        if "멈춤" in user.split("<문장>")[1]:
            raise LLMUnavailable("연결할 수 없음")
        return Reply('{"claims": []}', 1, 1)


def test_sentences_run_together_and_come_back_in_order(repo):  # noqa: F811
    backend, seen = SlowBackend(), []
    llm = LLMClient(backend)
    results = Verifier(Calculator(repo, MPLUS, "20261225"), Searcher(CHUNKS), llm).run(
        "첫째 공장이 좋다.\n둘째 공장이 좋다.\n셋째 공장이 좋다.\n넷째 공장이 좋다.",
        lambda result: seen.append(result.sentence.number),
    )
    assert [r.sentence.number for r in results] == sorted(seen) == [1, 2, 3, 4]
    assert backend.most > 1
    assert (llm.usage.calls, llm.usage.input_tokens) == (4, 4)


def test_sentences_that_need_no_model_come_first(repo):  # noqa: F811
    seen = []
    text = "\n".join(["첫째 공장이 좋다."] * 6 + ["2026년 3분기 매출은 늘었다."])
    Verifier(Calculator(repo, MPLUS, "20261225"), Searcher(CHUNKS), LLMClient(SlowBackend())).run(
        text, lambda result: seen.append(result.sentence.number)
    )
    assert seen[0] == 7


def test_nothing_more_is_asked_after_the_model_is_gone(repo):  # noqa: F811
    llm = LLMClient(SlowBackend())
    text = "\n".join(["멈춤이 좋다."] + [f"공장 {i}번이 좋다." for i in range(20)])
    results = Verifier(Calculator(repo, MPLUS, "20261225"), Searcher(CHUNKS), llm).run(text)
    assert results[0].problem == results[-1].problem == "연결할 수 없음"
    assert llm.usage.calls < 12


def test_many_sentences_read_the_filings_at_once(repo):  # noqa: F811
    text = "\n".join(f"2026년 {q}분기 {item}은 늘었다." for q in (1, 2, 3) for item in ("매출", "영업이익", "순이익") * 8)
    results = Verifier(Calculator(repo, MPLUS, "20261225"), Searcher(CHUNKS), LLMClient(SlowBackend())).run(text)
    assert all(r.claims[0].verdict for r in results)


def test_quarter_without_a_year_is_the_filed_one():
    last = Period(2026, 2, False)
    read = [x.text for x in link(["상반기 매출은 늘었다.", "4분기 매출은 늘었다."], 12, 2026, last)]
    assert read[0] == "2026년 상반기 매출은 늘었다."
    assert link(["3분기 매출은 늘었다."], 12, 2026, last)[0].text == "3분기 매출은 늘었다."
    assert link(["2025년 매출은 줄었다.", "2분기 매출도 줄었다."], 12, 2026, last)[1].text == "2025년 2분기 매출도 줄었다."


def test_note_stays_with_its_own_part():
    [found] = link(["1분기 매출은 174억 원, 2분기 매출은 239억 원이다."], 12, 2026, Period(2026, 3, False))
    assert len(found.notes_for("1분기 매출은 174억 원")) == 1
    assert not found.notes_for("2분기 매출은 239억 원")
    assert len(found.notes_for("매출은 174억 원")) == 1


@pytest.mark.parametrize(
    ("text", "filed", "read"),
    [
        ("4분기 매출액은 3,000억 원으로 예상된다.", Period(2026, 3, False), "2026년 4분기 매출액은 3,000억 원으로 예상된다."),
        ("1분기 매출액은 늘어날 전망이다.", Period(2025, 4, False), "2026년 1분기 매출액은 늘어날 전망이다."),
        ("4분기 매출액은 3,000억 원이었다.", Period(2026, 3, False), "2025년 4분기 매출액은 3,000억 원이었다."),
        ("3분기 매출액이 늘어 4분기도 좋을 전망이다.", Period(2026, 3, False), "2025년 3분기 매출액이 늘어 4분기도 좋을 전망이다."),
    ],
)
def test_expected_quarter_is_the_one_not_filed_yet(text, filed, read):
    linked = link(["2025년 매출액은 1조 원이었다.", text], 12, 2026, filed)
    assert linked[1].text == read
