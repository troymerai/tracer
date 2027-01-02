"""모델을 쓸 때만 켜는 일. ARBITER와 그래픽카드를 번갈아 쓰는 차례."""

import os
import threading
import time
from types import SimpleNamespace

import pytest

from tests.test_app import question, wait
from tests.test_facts import repo  # noqa: F401
from tests.test_trial import HOST, made, visitor  # noqa: F401
from tests.test_verify import claim, claims, searcher  # noqa: F401
from tracer.app import engine as engines
from tracer.app import trial
from tracer.app.engine import LOADING, WAITING, Engine, Left, Turn, Waking
from tracer.llm.client import LLMUnavailable


class FakeServer:
    """모델 서버 대신 켜지고 꺼지는 것."""

    def __init__(self):
        self.up = self.dead = self.refuses = False
        self.space, self.used, self.did = True, (0.0, 0.0), []

    def room(self):
        return self.space

    def start(self):
        self.did.append("켬")
        self.dead = self.refuses

    def stop(self):
        self.did.append("끔")
        self.up = self.dead = False

    def died(self):
        return self.dead

    def ready(self):
        return self.up

    def count(self):
        return self.used

    def last_words(self):
        return "까닭"


@pytest.fixture
def clock(monkeypatch):
    """시간을 손으로 돌린다."""
    now = SimpleNamespace(at=10_000.0)
    monkeypatch.setattr(engines, "time", SimpleNamespace(monotonic=lambda: now.at, time=time.time, sleep=time.sleep))
    return now


@pytest.fixture
def still(tmp_path, clock):
    """스스로 움직이지 않는 Engine. look()을 부를 때만 한 걸음 나아간다."""
    server, said = FakeServer(), []
    made = Engine(Turn(tmp_path), server, said.append, "꺼져 있음", pause=3600)
    yield made, server, said
    made.close()


def ask(engine):
    with engine.ready_or_wake():
        return "답"


def turn_on(engine, server):
    with pytest.raises(Waking):
        ask(engine)
    engine.look()
    server.up = True
    engine.look()
    assert ask(engine) == "답"


def test_model_starts_when_someone_asks_and_leaves_after_ten_minutes(still, clock):
    engine, server, _ = still
    engine.look()
    assert server.did == []  # 아무도 쓰지 않으면 켜지 않는다
    with pytest.raises(Waking, match=LOADING):
        ask(engine)
    engine.look()
    assert server.did == ["켬"]
    with pytest.raises(Waking, match=LOADING):
        ask(engine)
    server.up = True
    engine.look()
    assert ask(engine) == "답"
    clock.at += engines.IDLE - 1
    engine.look()
    assert server.did == ["켬"]
    clock.at += 2
    engine.look()
    assert server.did == ["켬", "끔"]


def test_model_used_by_another_screen_stays(still, clock):
    engine, server, _ = still
    turn_on(engine, server)
    for used in ((0.0, 50.0), (1.0, 50.0)):  # 평소 화면이 이 모델로 대조하고 있다
        clock.at += engines.IDLE + 1
        server.used = used
        engine.look()
    assert server.did == ["켬"]


def test_model_started_by_hand_is_never_stopped(still, clock):
    engine, server, _ = still
    server.up = True
    with pytest.raises(Waking):
        ask(engine)
    engine.look()
    assert ask(engine) == "답"
    clock.at += engines.IDLE * 2
    engine.look()
    engine.close()
    assert server.did == []


def test_model_gives_way_when_the_other_waits(still, clock, tmp_path):
    engine, server, _ = still
    other = Turn(tmp_path, "arbiter")
    turn_on(engine, server)
    assert not other.take()
    with engine.ready(lambda step: None, lambda: False):  # 하던 일은 마친다
        clock.at += engines.QUIET * 5
        engine.look()
        assert server.did == ["켬"]
    engine.look()
    assert server.did == ["켬"]  # 답을 읽고 바로 더 물을 수 있다
    clock.at += engines.QUIET + 1
    engine.look()
    assert server.did == ["켬", "끔"]
    # 비켜 준 사이에 누가 다시 물어도 먼저 기다린 쪽이 먼저다
    with pytest.raises(Waking):
        ask(engine)
    engine.look()
    with pytest.raises(Waking, match=WAITING):
        ask(engine)
    assert other.take() and other.wanted()
    engine.look()
    assert server.did == ["켬", "끔"]
    other.give()
    engine.look()
    assert server.did == ["켬", "끔", "켬"]


def test_waiting_ends_when_the_visitor_leaves(still, clock, tmp_path):
    engine, server, _ = still
    other = Turn(tmp_path, "arbiter")
    assert other.take()
    with pytest.raises(Waking):
        ask(engine)
    engine.look()
    assert other.wanted()
    clock.at += engines.ASKING + 1
    engine.look()
    assert not other.wanted() and server.did == []
    other.give()


def test_no_room_on_the_card_waits_without_blocking_the_other(still, tmp_path):
    engine, server, _ = still
    server.space = False  # 게임이 쓰고 있다
    with pytest.raises(Waking):
        ask(engine)
    engine.look()
    with pytest.raises(Waking, match=WAITING):
        ask(engine)
    other = Turn(tmp_path, "arbiter")
    assert server.did == [] and other.take() and not other.wanted()
    other.give()
    server.space = True
    engine.look()
    assert server.did == ["켬"]


def test_model_that_will_not_start_says_so(still, clock):
    engine, server, said = still
    server.refuses = True
    with pytest.raises(Waking):
        ask(engine)
    for _ in range(4):
        engine.look()
    assert server.did == ["켬", "끔"] * 2 and "까닭" in said[0]
    with pytest.raises(LLMUnavailable, match="꺼져 있음"):
        ask(engine)
    with pytest.raises(LLMUnavailable), engine.ready(lambda step: None, lambda: False):
        pass
    server.refuses = False
    clock.at += 61
    with pytest.raises(Waking):
        ask(engine)
    engine.look()
    assert server.did[-1] == "켬"


def test_turn_survives_a_dead_program(tmp_path):
    here, there = Turn(tmp_path, "tracer"), Turn(tmp_path, "arbiter")
    assert here.take() and not there.take() and here.wanted()
    old = time.time() - Turn.FRESH - 1
    os.utime(tmp_path / "arbiter.wants", (old, old))
    assert not here.wanted()  # 기다리던 프로그램이 죽었다
    here._db.close()  # 쓰던 프로그램이 죽으면 잠금이 풀린다
    assert there.take()
    there.give()
    alone = Turn(tmp_path / "없는 폴더")
    assert alone.take() and not alone.wanted()
    alone.give()


def test_visitor_sees_why_and_gets_the_result(made, tmp_path):  # noqa: F811
    gate, links, backend, code = made
    (tmp_path / "turn").mkdir()
    server = FakeServer()
    engine = Engine(Turn(tmp_path / "turn"), server, lambda text: None, "꺼져 있음", pause=0.02)
    app = trial.create_trial(links.path.parent.parent, frozenset({HOST}), lambda choice: backend, engine)
    friend = visitor(app, links.issue(14))
    asked = {"company": code, "model": "", "question": "전망은?"}
    answer = friend.post("/api/chat", json=asked)
    assert answer.status_code == 503 and answer.json()["detail"] == LOADING
    backend.answers.append(claims(claim("전망은 밝다", "의견")))
    order = {"company": code, "as_of": "2026-12-25", "model": "", "text": "전망은 밝다."}
    job = friend.post("/api/verifications", json=order).json()["id"]
    time.sleep(0.2)
    state = friend.get(f"/api/jobs/{job}").json()
    assert (state["step"], state["left"], state["result"]) == (LOADING, "", None)
    server.up = True
    assert wait(friend, job)["result"]
    backend.answers[:] = [question("불분명")]
    assert friend.post("/api/chat", json=asked).status_code == 200
    engine.close()
    assert server.did == ["켬", "끔"]


def test_left_visitor_stops_waiting(tmp_path):
    engine = Engine(Turn(tmp_path), FakeServer(), lambda text: None, pause=0.02)
    gone = threading.Event()
    threading.Timer(0.1, gone.set).start()
    with pytest.raises(Left), engine.ready(lambda step: None, gone.is_set):
        pass
    engine.close()
