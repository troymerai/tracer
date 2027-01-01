"""이전 기록. 저장, 다시 열기, 찾기, 지우기, 저장 끄기."""

import sqlite3
import threading
import time
import uuid

import pytest

from tracer.app import server
from tracer.store.history import History, HistoryError
from tests.test_app import question, site, wait  # noqa: F401
from tests.test_facts import MPLUS, repo  # noqa: F401
from tests.test_verify import claim, claims, searcher  # noqa: F401

TEXT = "3분기 실적\n\n2026년 3분기 영업이익률은 8.2%다. 전망은 밝다."


@pytest.fixture
def history(tmp_path):
    return History(tmp_path / "history.db")


def new_id():
    return uuid.uuid4().hex


def titles(history, query=""):
    return [r["title"] for r in history.recent(query)[0]]


def test_questions_are_kept_in_order_and_reopened(history):
    chat = new_id()
    assert history.add_question(chat, "3분기  영업이익률이\n얼마야?", "259630", "엠플러스") == 0
    assert history.open(chat)["contents"] == [{"question": "3분기  영업이익률이\n얼마야?"}]  # 답이 나오기 전
    assert history.fill(chat, {0: {"question": "가", "reply": {"text": "-12.46%"}}}, {0: "가 -12.46%"})
    assert history.add_question(chat, "누적은?", "259630", "엠플러스") == 1
    record = history.open(chat)
    assert (record["kind"], record["title"], record["company"]) == ("ask", "3분기 영업이익률이 얼마야?", "엠플러스")
    assert record["contents"] == [{"question": "가", "reply": {"text": "-12.46%"}}, {"question": "누적은?"}]
    assert history.add_question(chat, "매출은?", "005930", "삼성전자") is None  # 다른 회사의 대화에 섞지 않는다


def test_recent_first_and_search(history):
    first, second = new_id(), new_id()
    history.add_question(first, "전환사채는?", "005180", "빙그레")
    history.start_draft(second, "가" * 200, "259630", "엠플러스", {}, [{"text": "매출이 10% 늘었다."}, {"text": "_"}])
    assert titles(history) == ["가" * 79 + "…", "전환사채는?"]
    history.add_question(first, "주식 수는?", "005180", "빙그레")
    assert titles(history)[0] == "전환사채는?"  # 이어서 물으면 위로 온다
    assert titles(history, "빙그레") == titles(history, "주식 수") == ["전환사채는?"]
    assert len(titles(history, "10%")) == len(titles(history, "259630")) == 1
    assert titles(history, "1_%") == titles(history, "question") == []  # 글자 그대로 찾고, 저장 모양은 찾지 않는다
    found, more = history.recent(limit=1)
    assert len(found) == 1 and more


def test_corrections_stay_when_the_check_ends_later(history):
    draft = new_id()
    history.start_draft(draft, "제목", "1", "회사", {"as_of": "2026-12-25"}, [{"text": "가", "waiting": True}])
    assert history.mark(draft, 0, "edit", "나")
    assert history.fill(draft, {0: {"text": "가", "check": True}})
    assert history.finish(draft, {"as_of": "2026-12-25", "calls": 3})
    record = history.open(draft)
    assert record["contents"] == [{"text": "가", "check": True, "done": "edit", "edited": "나"}]
    assert record["about"] == {"as_of": "2026-12-25", "calls": 3}
    assert titles(history, "나") == ["제목"]
    history.mark(draft, 0, None, None)
    assert history.open(draft)["contents"] == [{"text": "가", "check": True}]


def test_deleted_text_is_gone_from_the_file(history):
    chat, other = new_id(), new_id()
    history.add_question(chat, "비밀스러운 질문", "1", "회사")
    history.add_question(other, "남길 질문", "1", "회사")
    history.remove(chat)
    assert history.open(chat) is None and titles(history) == ["남길 질문"]
    assert not history.fill(chat, {0: {"question": "비밀스러운 질문", "reply": {}}})  # 지운 뒤에 온 답은 남기지 않는다
    assert "비밀스러운".encode() not in history.path.read_bytes()
    assert "남길".encode() in history.path.read_bytes()
    history.remove_all()
    assert titles(history) == [] and "남길".encode() not in history.path.read_bytes()


def test_nothing_is_written_while_off(history):
    chat = new_id()
    history.add_question(chat, "켰을 때", "1", "회사")
    history.turn(False)
    assert not history.is_on()
    assert history.add_question(chat, "껐을 때", "1", "회사") is None
    assert not history.start_draft(new_id(), "껐을 때", "1", "회사", {}, [{"text": "껐을 때"}])
    assert not history.fill(chat, {0: {"question": "껐을 때"}}) and not history.mark(chat, 0, "keep", None)
    assert "껐을".encode() not in history.path.read_bytes()
    assert titles(history) == ["켰을 때"] and history.rename(chat, "새 이름") and titles(history) == ["새 이름"]
    history.turn(True)
    assert history.add_question(chat, "다시 켠 뒤", "1", "회사") == 1


def test_broken_file(tmp_path):
    path = tmp_path / "history.db"
    path.write_bytes("기록이 아닌 파일".encode() * 100)
    with pytest.raises(HistoryError):
        History(path).recent()


def order(code, text=TEXT):
    return {"company": code, "as_of": "2026-12-25", "model": "gpt-6-luna", "text": text}


def checked_claims():
    return [
        claims(),
        claims(claim(
            "영업이익률은 8.2%", "재무수치", item="영업이익률", metric="비율", value="8.2%", period="2026Q3",
        )),
        claims(claim("전망은 밝다", "의견")),
    ]


def test_checked_draft_is_reopened_without_checking_again(site):  # noqa: F811
    client, backend, code = site
    backend.answers += checked_claims()
    begun = client.post("/api/verifications", json=order(code)).json()
    assert begun["saved"]
    result = wait(client, begun["id"])["result"]
    client.delete(f"/api/jobs/{begun['id']}")
    asked = len(backend.asked)
    listed = client.get("/api/history").json()
    assert listed["on"] and not listed["more"]
    assert [(r["kind"], r["title"], r["busy"]) for r in listed["records"]] == [
        ("draft", "2026년 3분기 영업이익률은 8.2%다.", False)
    ]
    record = client.get(f"/api/history/{begun['id']}").json()
    assert record["contents"] == result["pieces"] and not record["running"]
    assert record["about"] == {k: v for k, v in result.items() if k != "pieces"}
    assert record["about"]["as_of"] == "2026-12-25" and record["about"]["calls"]
    place = next(i for i, p in enumerate(record["contents"]) if p.get("check"))
    url = f"/api/history/{begun['id']}/pieces/{place}"
    assert client.put(url, json={"done": "edit", "edited": "고친 문장."}).json() == {"saved": True}
    piece = client.get(f"/api/history/{begun['id']}").json()["contents"][place]
    assert (piece["done"], piece["edited"]) == ("edit", "고친 문장.")
    assert client.put(url, json={"done": "아무거나"}).status_code == 422
    assert len(backend.asked) == asked


def test_check_goes_on_after_leaving_and_the_next_one_waits(site):  # noqa: F811
    client, backend, code = site
    go_on, answer = threading.Event(), backend.complete

    def slow(*args):
        assert go_on.wait(10)
        return answer(*args)

    backend.complete = slow
    backend.answers += [claims(claim("전망은 밝다", "의견")), claims(claim("전망은 어둡다", "의견"))]
    first = client.post("/api/verifications", json=order(code, "전망은 밝다.")).json()["id"]
    second = client.post("/api/verifications", json=order(code, "전망은 어둡다.")).json()["id"]
    for _ in range(200):
        states = [client.get(f"/api/jobs/{i}").json()["step"] for i in (first, second)]
        if "기다리는" in states[1] and "비교" in states[0]:
            break
        time.sleep(0.02)
    assert "비교" in states[0] and "기다리는" in states[1]
    opened = client.get(f"/api/history/{first}").json()
    assert opened["running"] and opened["contents"][0]["waiting"]
    assert all(r["busy"] for r in client.get("/api/history").json()["records"])
    client.delete(f"/api/history/{second}")  # 지우면 기다리던 대조도 그만둔다
    third = client.post("/api/verifications", json=order(code, "전망은 어둡다.")).json()["id"]
    go_on.set()
    wait(client, first)
    wait(client, third)
    opened = client.get(f"/api/history/{first}").json()
    assert not opened["running"] and "waiting" not in opened["contents"][0]
    assert client.get(f"/api/history/{second}").status_code == 404
    assert len(backend.asked) == 2 and "어둡다" in backend.asked[1]


def test_a_crash_does_not_block_the_next_draft(site, monkeypatch):  # noqa: F811
    client, backend, code = site
    fine = server.Verifier
    monkeypatch.setattr(server, "Verifier", lambda *args: 1 / 0)
    broken = client.post("/api/verifications", json=order(code, "전망은 밝다.")).json()["id"]
    assert "ZeroDivisionError" in wait(client, broken)["error"]
    assert "ZeroDivisionError" in client.get(f"/api/history/{broken}").json()["about"]["problem"]
    monkeypatch.setattr(server, "Verifier", fine)
    backend.answers += [claims(claim("전망은 밝다", "의견"))]
    after = client.post("/api/verifications", json=order(code, "전망은 밝다.")).json()["id"]
    assert wait(client, after)["result"]


@pytest.fixture
def chat(site, repo, monkeypatch):  # noqa: F811
    """회사 이름이 있어야 질문할 수 있다."""
    client, backend, code = site
    monkeypatch.setattr(server.Library, "companies", lambda self, repo: {code: "엠플러스"})
    monkeypatch.setattr(server.Repo, "latest_period", lambda self, code, as_of: "2026.09")
    monkeypatch.setattr(server.Repo, "corp_code", lambda self, code: MPLUS)

    def say(text, record, previous=None):
        return client.post("/api/chat", json={
            "record": record, "company": code, "model": "gpt-6-luna", "question": text, "previous": previous,
        })

    return client, backend, say


def test_chat_is_reopened_and_goes_on(chat):
    client, backend, say = chat
    backend.answers += [question(period="2026Q3누적")]  # 첫 질문은 모델을 부르지 않고 답한다
    record = new_id()
    reply = say("3분기 영업이익률?", record).json()
    assert reply.pop("saved") and reply["sources"]
    opened = client.get(f"/api/history/{record}").json()
    assert opened["contents"] == [{"question": "3분기 영업이익률?", "reply": reply, "waiting": False}]
    more = say("누적으로 따지면?", record, opened["contents"][0]["reply"]["subject"]).json()
    assert "누적 연결 영업이익률" in more["text"]
    assert len(client.get(f"/api/history/{record}").json()["contents"]) == 2
    assert client.get("/api/history", params={"q": "-12.46"}).json()["records"][0]["id"] == record
    assert client.patch(f"/api/history/{record}", json={"title": " "}).status_code == 404
    assert client.patch(f"/api/history/{record}", json={"title": "이익률"}).status_code == 200
    assert client.get("/api/history").json()["records"][0]["title"] == "이익률"
    client.delete("/api/history")
    assert client.get("/api/history").json()["records"] == []


def test_question_stays_when_the_answer_fails(chat, monkeypatch):
    client, _, say = chat
    record = new_id()
    monkeypatch.setattr(server, "ask", lambda *args: (_ for _ in ()).throw(server.LLMError("모델이 답하지 않습니다.")))
    assert say("영업이익률?", record).status_code == 400
    assert client.get(f"/api/history/{record}").json()["contents"] == [{"question": "영업이익률?", "waiting": False}]


def test_answers_without_saving(chat, tmp_path):
    client, _, say = chat
    client.put("/api/history", json={"on": False})
    reply = say("3분기 영업이익률?", new_id()).json()
    assert reply["text"] and not reply["saved"]
    client.put("/api/history", json={"on": True})
    assert not say("3분기 영업이익률?", "").json()["saved"]  # 기록을 정하지 않은 부탁은 켜져 있어도 남기지 않는다
    client.put("/api/history", json={"on": False})
    assert client.get("/api/history").json() == {"on": False, "more": False, "records": []}
    (tmp_path / "history.db").write_bytes(b"broken" * 1000)
    reply = say("3분기 영업이익률?", new_id()).json()  # 기록 파일이 깨져도 답은 한다
    assert reply["text"] and not reply["saved"]
    broken = client.get("/api/history")
    assert broken.status_code == 500 and "history.db" in broken.json()["detail"]
