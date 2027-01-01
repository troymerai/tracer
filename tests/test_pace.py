import re

import pytest

from tracer.app.pace import LAST, Pace, left, spoken

QWEN, GPT = "qwen3.5-9b", "gpt-6-luna"
# 20문장 초안을 실제로 잰 기록. 앞의 일곱은 코드가 바로 끝냈고, 마지막 문장은 길게 생각했다
ENDS = [0.1] * 7 + [9, 14, 15, 20, 23, 24, 25, 26, 27, 30, 31, 36, 50]


@pytest.mark.parametrize("seconds, said", [
    (3, "10초"), (44, "40초"), (57, "1분"), (93, "1분 30초"), (178, "3분"), (400, "7분"),
])
def test_time_is_said_roughly(seconds, said):
    assert spoken(seconds) == said


@pytest.mark.parametrize("slower", [1, 2])
def test_never_says_almost_done_while_still_waiting(slower):
    ends = [e * slower if e > 1 else e for e in ENDS]
    for now in range(int(ends[-1])):
        done = [e for e in ends if e <= now]
        said = left(len(ends), done, now, 1.0)
        waiting = len(ends) - len(done)
        if now > 1 and waiting <= LAST:
            assert said.startswith(f"마지막 {waiting}문장")
        else:
            assert re.fullmatch(r"약 [2-9]0초 남음|약 \d분( \d0초)? 남음", said), said


def test_last_sentence_that_takes_too_long_gets_no_number():
    assert left(20, ENDS[:-1], 40, 1.0) == "마지막 1문장은 길면 30초쯤 걸립니다"
    assert left(20, ENDS[:-1], 90, 1.0) == "마지막 1문장을 보고 있습니다"


def test_unknown_model_waits_for_a_few_sentences():
    assert left(20, [0.1] * 7 + [3, 4], 5, None) == ""
    assert left(20, [0.1] * 7 + [3, 4, 5, 6], 9, None) == "약 20초 남음"
    assert Pace().before(GPT, False, 20) == ""


@pytest.mark.parametrize("total, said", [
    (1, "10~30초"), (5, "10~40초"), (7, "20~40초"), (10, "20~50초"), (14, "30~50초"),
])
def test_short_draft_gets_a_range(total, said):
    """한 문장이 길게 생각하느냐에 따라 두세 배 달라지는데 모두 "20초쯤"이라고 하던 일이 있다."""
    assert Pace().before(QWEN, True, total) == f"{total}문장이면 보통 {said} 걸립니다."


def test_short_draft_range_follows_this_pc():
    pace = Pace()
    for _ in range(3):
        pace.learn(QWEN, [e * 2 for e in ENDS], 106)
    assert pace.before(QWEN, True, 10) == "10문장이면 보통 40초~1분 30초 걸립니다."


def test_learns_how_long_this_pc_takes():
    pace = Pace()
    assert pace.before(QWEN, True, 20) == "20문장이면 보통 50초쯤 걸립니다."
    pace.learn(QWEN, [0.1, 9], 40)  # 한 문장만 읽은 것으로는 배우지 않는다
    assert pace.usual(QWEN, True) == 1.0
    for _ in range(3):
        pace.learn(QWEN, [e * 2 for e in ENDS], 106)
    assert pace.before(QWEN, True, 20) == "20문장이면 보통 1분 50초쯤 걸립니다."
    assert pace.usual(GPT, False) is None
