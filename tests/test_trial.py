"""체험판. 링크가 있는 사람만 들어오는지, 쓴 글이 디스크에 남지 않는지, 정해 둔 것 말고는 열리지 않는지."""

import json
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from tests.test_app import question, wait
from tests.test_facts import MPLUS, repo  # noqa: F401
from tests.test_verify import FakeBackend, claim, claims, searcher  # noqa: F401
from tracer.app import server, trial
from tracer.llm.client import LLMUnavailable
from tracer.store.repo import Repo

HOST = "my-pc.tail1234.ts.net"
SECRET = "아무도 보면 안 되는 문장"


@pytest.fixture
def made(tmp_path, repo, searcher, monkeypatch):  # noqa: F811
    """시험용 DB를 옆 폴더에 둔 체험판."""
    shelf = tmp_path / "data"
    (shelf / "more" / "raw" / "_엠플러스").mkdir(parents=True)  # 시험용 공시에는 종목코드가 없다
    with sqlite3.connect(shelf / "more" / "tracer.db") as copy:
        repo.db.backup(copy)
    copy.close()
    monkeypatch.setattr(server.Library, "searcher", lambda self, *key: searcher)
    monkeypatch.setattr(server, "connect_reranker", lambda: None)
    monkeypatch.setattr(server.Repo, "latest_period", lambda self, code, as_of: "2026.09")
    monkeypatch.setattr(server.Repo, "corp_code", lambda self, code: MPLUS)
    backend = FakeBackend()
    app = trial.create_trial(shelf, frozenset({HOST}), lambda choice: backend)
    code = repo.db.execute("SELECT stock_code FROM filing WHERE corp_code = ?", (MPLUS,)).fetchone()[0]
    return app, trial.LinkFile(shelf), backend, code


def visitor(app, link=None):
    client = TestClient(app, base_url=f"https://{HOST}", raise_server_exceptions=False)
    if link:
        assert client.get(f"/t/{link.token}").status_code == 200
    return client


def test_only_the_link_opens_the_door(made):
    app, links, _, _ = made
    assert visitor(app).get("/").status_code == 403  # 링크를 만들기 전에는 아무도 못 들어온다
    link = links.issue(14)
    stranger = visitor(app)
    for path in ("/", "/api/start", "/static/app.js", "/t/", f"/t/{link.token}x", "/t/한글", "/api/history"):
        answer = stranger.get(path)
        assert answer.status_code == 403 and "Tracer" not in answer.text, path
    assert stranger.get("/", headers={"cookie": f"{trial.COOKIE}=wrong"}).status_code == 403
    assert stranger.get(f"/t/{link.token}", headers={"host": "evil.example"}).status_code == 403
    friend = visitor(app)
    sent = friend.get(f"/t/{link.token}", follow_redirects=False)
    assert (sent.status_code, sent.headers["location"]) == (303, "/")
    given = sent.headers["set-cookie"].lower()
    assert all(word in given for word in ("httponly", "secure", "samesite=lax"))
    page = friend.get("/")
    assert page.status_code == 200 and "Tracer" in page.text
    assert page.headers["x-robots-tag"].startswith("noindex")
    assert friend.get("/api/start", headers={"origin": "https://evil.example"}).status_code == 403


def test_link_ends_by_date_by_hand_and_by_a_new_one(made):
    app, links, _, _ = made
    friend = visitor(app, links.issue(14))
    assert friend.get("/api/start").status_code == 200
    fresh = links.issue(14)  # 새 링크를 만들면 앞의 것은 막힌다
    assert friend.get("/api/start").status_code == 403
    friend = visitor(app, fresh)
    links.turn_off()
    assert links.is_off() and friend.get("/api/start").status_code == 403
    ended = links.issue(-1)
    late = friend.get(f"/t/{ended.token}")
    assert late.status_code == 403 and "끝났습니다" in late.text
    assert "끝났습니다" in friend.get("/api/start", headers={"cookie": f"{trial.COOKIE}={ended.token}"}).json()["detail"]


def test_nothing_else_is_open(made):
    app, links, _, code = made
    friend = visitor(app, links.issue(14))
    shut = [
        ("GET", "/api/history"), ("PUT", "/api/history"), ("DELETE", "/api/history"), ("GET", "/api/history/" + "0" * 32),
        ("POST", f"/api/companies/{code}/fetch"), ("GET", "/api/fetch"), ("DELETE", "/api/fetch"),
        ("GET", "/static/../trial.py"), ("GET", "/static/%2e%2e/trial.py"), ("GET", "/static/index.html"), ("POST", "/"),
    ]
    for method, path in shut:
        assert friend.request(method, path).status_code == 404, (method, path)
    # 여는 목록에 없는 길은 server.py에 있어도 닫혀 있다. 새 길을 더하면 여기서 한 번 생각하게 한다
    inner = {(m, r.path) for r in app._app.routes if hasattr(r, "methods") for m in r.methods - {"HEAD"}}
    opened = {(m, p) for m, p in inner if any(m == om and op.fullmatch(p) for om, op in trial.OPEN)}
    assert len(opened) == len(trial.OPEN) - 2  # 나머지 둘은 화면 파일이다
    assert friend.post("/api/drafts/extract", content=b"0" * (trial.MAX_BODY + 1)).status_code == 413


def test_start_shows_only_what_the_trial_needs(made, monkeypatch):
    app, links, _, code = made
    monkeypatch.setenv("NOVA_API_KEY", "x")
    link = links.issue(14)
    info = visitor(app, link).get("/api/start").json()
    assert [m["local"] for m in info["models"]] == [True] and info["fetch"] is None
    assert code in [c["code"] for c in info["companies"]]
    assert info["trial"]["until"] == f"{link.until:%Y-%m-%d}" and "빙그레" in info["trial"]["example"]


def test_sources_open_from_the_folder_they_are_in(made):
    app, links, _, _ = made
    friend = visitor(app, links.issue(14))
    folder = links.path.parent.parent / "more"
    with sqlite3.connect(folder / "tracer.db") as db:
        number = db.execute("SELECT rcept_no FROM filing").fetchone()[0]
    db.close()
    (folder / "html" / number).mkdir(parents=True)
    (folder / "html" / number / f"{number}.html").write_text(
        f'<article><section data-toc="I"><p id="{number}#p-1">가</p></section></article>', encoding="utf-8"
    )
    found = friend.get(f"/api/filings/{number}/section", params={"span": f"{number}#p-1"})
    assert found.status_code == 200 and "가" in found.json()["html"] and found.json()["report"]


def test_draft_and_question_leave_nothing_on_disk(made):
    app, links, backend, code = made
    friend = visitor(app, links.issue(14))
    folder = links.path.parent.parent
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    backend.answers += [claims(claim("전망은 밝다", "의견")), claims(claim(SECRET, "의견")), claims(), claims()]
    order = {"company": code, "as_of": "2026-12-25", "model": "gpt-6-luna", "text": f"전망은 밝다. {SECRET}이다."}
    begun = friend.post("/api/verifications", json=order).json()
    assert begun["saved"] is False
    result = wait(friend, begun["id"])["result"]
    assert SECRET in "".join(p["text"] for p in result["pieces"])
    assert friend.delete(f"/api/jobs/{begun['id']}").status_code == 200
    assert friend.get(f"/api/jobs/{begun['id']}").status_code == 404
    backend.answers[:] = [question("불분명")]
    asked = {"record": "0" * 32, "company": code, "model": "gpt-6-luna", "question": f"{SECRET}?"}
    reply = friend.post("/api/chat", json=asked)
    assert reply.status_code == 200 and reply.json()["saved"] is False
    after = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    assert {p.name for p in after.keys() - before.keys()} <= {"line.lock"}
    assert all(after[p] == before[p] for p in before)
    assert not any(SECRET.encode() in body for body in after.values())


def test_local_model_only(tmp_path, monkeypatch):
    """모델이 꺼져 있어도 OpenAI나 게이트웨이로 가지 않고, 주소나 명령을 알려 주지도 않는다."""
    wanted = []

    def off(choice, check=True):
        wanted.append(choice.name)
        raise LLMUnavailable("로컬 모델 서버(http://127.0.0.1:8000)에 연결할 수 없습니다.")

    monkeypatch.setattr(trial, "connect", off)
    with pytest.raises(LLMUnavailable) as error:
        trial.connect_local(trial.CHOICES["gpt-6-luna"])
    assert wanted == ["qwen3.5-9b"] and "127.0.0.1" not in str(error.value)


def test_errors_do_not_print_what_was_written(made, monkeypatch, capsys):
    app, links, _, code = made
    friend = visitor(app, links.issue(14))

    def broken(*args, **more):
        raise ValueError(SECRET)

    monkeypatch.setattr(server, "ask", broken)
    asked = {"company": code, "model": "", "question": f"{SECRET}?"}
    answer = friend.post("/api/chat", json=asked)
    assert answer.status_code == 500 and SECRET not in answer.text
    line = server.Line(links.path.parent / "line.lock", quiet=True)
    line.add(broken)
    ended = threading.Event()
    line.add(ended.set)
    assert ended.wait(5)
    said = "".join(capsys.readouterr())
    assert "ValueError" in said and SECRET not in said


def test_left_draft_is_forgotten(made, monkeypatch):
    app, links, backend, code = made
    monkeypatch.setattr(server, "LEFT_AFTER", 0.5)
    with TestClient(app, base_url=f"https://{HOST}") as friend:
        friend.get(f"/t/{links.issue(14).token}")
        backend.answers.append(claims(claim("전망은 밝다", "의견")))
        order = {"company": code, "as_of": "2026-12-25", "model": "", "text": "전망은 밝다."}
        job = friend.post("/api/verifications", json=order).json()["id"]
        time.sleep(1)
        assert friend.get(f"/api/jobs/{job}").status_code == 404


def test_two_programs_take_turns(tmp_path):
    """Tracer와 체험판은 다른 프로그램이지만 대조는 하나씩 한다."""
    here, there = server.Line(tmp_path / "line.lock"), server.Line(tmp_path / "line.lock")
    done, go_on = [], threading.Event()
    here.add(lambda: (done.append("앞 시작"), go_on.wait(5), done.append("앞 끝")))
    while not done:
        time.sleep(0.01)
    ended = threading.Event()
    there.add(lambda: (done.append("뒤"), ended.set()))
    time.sleep(0.3)
    assert done == ["앞 시작"]
    go_on.set()
    assert ended.wait(5) and done == ["앞 시작", "앞 끝", "뒤"]


def test_reading_only(repo):  # noqa: F811
    path = server.Path(repo.db.execute("PRAGMA database_list").fetchone()[2])
    reader = Repo(path, read_only=True)
    assert reader.stock_codes() == repo.stock_codes()
    with pytest.raises(sqlite3.OperationalError):
        reader.db.execute("DELETE FROM filing")
    reader.close()


def config(port=443, inside=trial.PORT, public=True):
    name = f"{HOST}:{port}"
    return {
        "TCP": {str(port): {"HTTPS": True}},
        "Web": {name: {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{inside}"}}}},
        "AllowFunnel": {name: public},
    }


class Said:
    """tailscale 대신 답하는 것."""

    def __init__(self, monkeypatch, before, lines=(), after=None):
        self.ran, self.state, self.lines, self.after = [], before, lines, after
        monkeypatch.setattr(trial, "tailscale", lambda: "tailscale")
        monkeypatch.setattr(trial.subprocess, "Popen", self.popen)
        monkeypatch.setattr(trial.subprocess, "run", self.run)

    def popen(self, command, **more):
        self.ran.append(command[1:])
        self.state = self.after or self.state
        self.stdout = [f"{line}\n" for line in self.lines]
        return self

    def run(self, command, **more):
        if command[1:] != ["serve", "status", "--json"]:
            self.ran.append(command[1:])
        return type("Done", (), {"stdout": json.dumps(self.state)})

    def wait(self, *args):
        return 0

    def poll(self):
        return 0


def test_funnel_shows_where_to_allow_it(monkeypatch):
    page = "https://login.tailscale.com/f/funnel?node=abc"
    Said(monkeypatch, {}, ["", "Funnel is not enabled on your tailnet.", "To enable, visit:", "", f"         {page}"], config())
    heard = []
    assert trial.Funnel(HOST).open(heard.append) == 443
    assert len(heard) == 1 and heard[0].endswith(page)


def test_funnel_leaves_other_programs_alone(monkeypatch):
    other = config(inside=3000)
    fake = Said(monkeypatch, other, after={k: other[k] | config(8443)[k] for k in other})
    funnel = trial.Funnel(HOST)
    assert funnel.open(print) == 8443
    funnel.close()
    assert fake.ran == [["funnel", "--bg", "--https=8443", str(trial.PORT)], ["funnel", "--https=8443", "off"]]
    fake = Said(monkeypatch, other)
    trial.Funnel(HOST).close()
    assert fake.ran == []


def test_funnel_that_did_not_open_says_why(monkeypatch):
    Said(monkeypatch, {}, ["error: not allowed"])
    with pytest.raises(trial.NotReady, match="not allowed"):
        trial.Funnel(HOST).open(print)
