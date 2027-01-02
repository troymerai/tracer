"""화면 API와 질문 답변. 가짜 모델을 써서 인터넷 없이 돈다."""

import io
import threading
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from tracer.app import server, views
from tracer.app.server import create_app
from tracer.chat.answer import Company, Subject, ask
from tracer.chat.write import all_sources, part_year
from tracer.drafts.extract import DraftError, extract_text
from tracer.facts.calc import Answer, Calculator, Period
from tracer.facts.compare import matches, parse_quantity, rewrite, signed, won
from tracer.llm.client import LLMClient, LLMUnavailable
from tracer.pipeline.amounts import made_up, mend, money_in, neat
from tests.test_facts import MPLUS, repo  # noqa: F401
from tests.test_verify import CHUNKS, FakeBackend, claim, claims, searcher  # noqa: F401


def question(kind="수치", **fields):
    empty = dict.fromkeys(("item", "metric", "period", "basis", "search"))
    return {"kind": kind, **empty, **fields}


def fits(how="맞음"):
    return {"asked": "", "quote": "", "fits": how}


@pytest.fixture
def talk(repo, searcher):  # noqa: F811
    def _talk(text, answer, previous=None, written=()):
        backend = FakeBackend(answer, *written)
        reply = ask(
            text, previous, Company("엠플러스", "2026.09"),
            Calculator(repo, MPLUS, "20261225"), searcher, LLMClient(backend, 4),
        )
        return reply, backend

    return _talk


def test_number_question_then_follow_up(talk):
    reply, _ = talk(
        "3분기 영업이익률?", question(item="영업이익률", metric="비율", period="2026Q3")
    )
    assert reply.text == "2026년 3분기 연결 영업이익률은 -12.46%입니다."
    assert "/" in reply.formula and len(reply.evidence) == 2
    more, backend = talk("누적으로 따지면?", question(period="2026Q3누적"), reply.subject)
    assert more.text.startswith("2026년 3분기 누적 연결 영업이익률은")
    assert "<직전>2026Q3 연결 영업이익률 비율</직전>" in backend.asked[0]


def test_growth_and_missing_period(talk):
    reply, _ = talk("매출 증가율은?", question(item="매출액", metric="증가율"))
    assert reply.text == "2026년 3분기 연결 매출액은 전년 같은 기간보다 59.2% 줄었습니다."
    assert "가장 최근 보고서" in reply.detail


def test_new_item_does_not_keep_old_metric(talk):
    before = Subject(item="매출액", metric="증가율", period="2026Q3", basis="연결")
    reply, _ = talk("영업이익은?", question(item="영업이익"), before)
    assert reply.text == "2026년 3분기 연결 영업이익은 -44.8억 원입니다."


def test_balance_is_said_as_a_day(talk):
    reply, _ = talk("자산은?", question(item="자산총계", metric="금액", period="2026Q3"))
    assert reply.text.startswith("2026년 3분기 말 연결 자산총계는")


@pytest.mark.parametrize("kind", ["투자 의견", "다른 회사", "불분명"])
def test_questions_not_answered(talk, kind):
    before = Subject(item="매출액", metric="금액", period="2026Q3", basis="연결")
    reply, _ = talk("질문", question(kind), before)
    assert reply.evidence == () and reply.subject == before


def written(answer, found="있음", evidence=("E1",)):
    return {"lines": [], "evidence": list(evidence), "found": found, "answer": answer}


CB = ("전환사채 잔액은?", question("서술", search="전환사채 잔여가액"))


def test_story_question_is_answered_in_words(talk):
    reply, backend = talk(*CB, written=[written("전환사채는 66.4억 원 남았습니다."), fits()])
    assert (reply.text, reply.evidence) == ("전환사채는 66.4억 원 남았습니다.", ("a#p-2",))
    assert not reply.passages and not reply.unsure
    assert "6,644,735,424원" in backend.asked[1]


def test_made_up_number_is_asked_again_then_dropped(talk):
    wrong = written("전환사채는 70억 원 남았습니다.")
    reply, backend = talk(*CB, written=[wrong, wrong])
    assert "70억" in backend.asked[2].split("문제로")[1]
    assert reply.passages and reply.evidence[0] == "a#p-2"


def test_stray_chinese_is_not_shown():
    assert made_up("공장은 화성而不是 천안에 있습니다.", "천안 공장", set()) == ["而不是"]
    assert made_up("持分率은 높습니다.", "持分率", set()) == []


def test_only_the_wrong_sentence_is_dropped(talk):
    said = "전환사채는 66.4억 원 남았습니다. 처음에는 70억 원이었습니다."
    reply, backend = talk(*CB, written=[written(said), fits()])
    assert reply.text == "전환사채는 66.4억 원 남았습니다."
    assert len(backend.asked) == 3


def test_no_answer_in_the_filings_shows_passages(talk):
    reply, _ = talk(*CB, written=[written("", "없음", ())])
    assert reply.text == "공시에서 답을 찾지 못했습니다."
    assert reply.passages and reply.evidence[0] == "a#p-2"
    assert "직접 확인할 곳: " in reply.detail


@pytest.mark.parametrize(
    ("answer", "evidence", "unit", "made"),
    [
        ("수주잔고는 12조 1,676억 원입니다.", "수주잔고 = 12,167,554", "백만원", []),
        ("328억 원을 발행합니다.", "권면총액 32,800,000,000", "원", []),
        ("매입액은 521억 원입니다.", "매입액 = 52,141(521.41억 원)", "백만원", []),
        ("매입액은 52,141억 원입니다.", "매입액 = 52,141(521.41억 원)", "백만원", ["52,141억 원"]),
        ("매입액은 52,141백만원입니다.", "매입액 = 52,141(521.41억 원)", "백만원", []),
        ("배당금은 1,532억 원입니다.", "현금배당금총액(백만원) = 1,532(15.32억 원)", "원, %", ["1,532억 원"]),
        ("한 주에 80원입니다.", "주당 현금배당금(원) = 80", "원, %", []),
        ("과징금은 4억 6천 2만 3만 4천 원입니다.", "과징금 460,234,000원", None, ["4억 6천 2만 3만 4천 원"]),
        ("직원은 24명이고 비중은 5.40%입니다.", "박사 24, 비중 5.4", None, []),
        ("가입자는 330만 명입니다.", "가입자 3,302,114명", None, []),
        ("지분은 31%입니다.", "지분율 30.70", None, ["31"]),
        ("2026년 1~9월 가동률은 87.1%입니다.", "가동률(2026년 1~9월) = 87.1%", None, []),
    ],
)
def test_numbers_must_come_from_the_filings(answer, evidence, unit, made):
    assert made_up(answer, evidence, money_in(evidence, unit)) == made


@pytest.mark.parametrize(
    ("answer", "text", "unit", "mended"),
    [
        ("매출은 780,171억 원입니다.", "매출액(비율) = 780,171(64.44%)", "백만원, %", "매출은 7,802억 원입니다."),
        ("배당은 1,532억 원입니다.", "총액(백만원) = 1,532(15.32억 원)", "원, %", "배당은 15.3억 원입니다."),
        ("매출은 780,171억 원입니다.", "매출액 = 780,171", None, "매출은 780,171억 원입니다."),
        ("매출은 7,801억 원입니다.", "매출액 = 780,171", "백만원", "매출은 7,801억 원입니다."),
    ],
)
def test_only_the_unit_is_wrong(answer, text, unit, mended):
    assert mend(answer, [(text, unit)], money_in(text, unit)) == mended


@pytest.mark.parametrize(
    ("answer", "mended"),
    [
        ("계약금은 202.39억 원 (2,023,890,000원)입니다.", "계약금은 20.2억 원입니다."),
        ("상각비는 13.7억 원 (13.71억 원)입니다.", "상각비는 13.7억 원입니다."),
        ("연구비 (11.2억 원)가 가장 큽니다.", "연구비 (11.2억 원)가 가장 큽니다."),
    ],
)
def test_amount_written_twice(answer, mended):
    assert mend(answer, [], set()) == mended


def test_every_number_has_a_source():
    shown = [("계약금액 20억 원", None), ("직원 30명", None), ("이사회 결의일 2026년 1월 21일", None)]
    answer = "2026년 1월 21일에 20억 원을 계약했습니다."
    assert all_sources(answer, "계약했어?", shown, [0]) == [0, 2]
    assert all_sources("20억 원입니다.", "계약했어?", shown, [0]) == [0]


def test_right_amount_is_not_mended():
    """맞는 "3,500만 원"을 다른 줄의 3,500(백만원)으로 고치면 안 된다."""
    shown = [("평균 급여 = 35(3,500만 원); 비용 = 3,500(35억 원)", "백만원")]
    assert mend("급여는 3,500만 원입니다.", shown, money_in(*shown[0])) == "급여는 3,500만 원입니다."


@pytest.mark.parametrize(
    ("report", "month", "span"),
    [("분기보고서 (2026.09)", 12, "2026년 1~9월"), ("반기보고서 (2025.09)", 3, "2025년 4~9월"),
     ("분기보고서 (2026.02)", 5, "2025년 6월~2026년 2월")],
)
def test_reports_add_up_from_the_first_month(report, month, span):
    assert part_year(report, month) == span
    assert part_year("사업보고서 (2025.12)", 12) == ""


def test_neat():
    assert neat("2026 년 3 월 동국씨엠 ( 주) 로 바뀌었습니다.") == "2026년 3월 동국씨엠 (주)로 바뀌었습니다."
    assert neat("35,474,748 천원입니다.") == "355억 원입니다."
    assert neat("수주잔고는 121,675.99억 원입니다.") == "수주잔고는 12조 1,676억 원입니다."
    assert neat("비중은 84% 를, 회사는 덕원산업 (주) 입니다. 3S 의 1,245억 원") == (
        "비중은 84%를, 회사는 덕원산업 (주)입니다. 3S의 1,245억 원"
    )


def test_period_without_report(talk):
    reply, _ = talk("2019년 매출은?", question(item="매출액", metric="금액", period="2019"))
    assert "찾지 못했습니다" in reply.text and not reply.formula


def test_won():
    assert won(35_917_170_806) == "359억 원"
    assert won(-4_475_659_852) == "-44.8억 원"
    assert won(1_234_500_000_000) == "1조 2,345억 원"
    assert won(2_000_000_000_000) == "2조 원"


@pytest.mark.parametrize(
    ("text", "quote", "actual", "wanted"),
    [
        ("317억 원", "매출총이익은 317억 원", 23_375_328_653, "234억 원"),
        ("1조 2,345억 원", "매출은 1조 2,345억 원", 987_600_000_000, "9,876억 원"),
        ("1조2,345억원", "매출은 1조2,345억원", 2_000_100_000_000, "2조1억원"),
        ("41.2억 원", "매출은 41.2억 원", 3_991_000_000, "39.9억 원"),
        ("45억 원", "영업손실 45억 원", -5_120_000_000, "51억 원"),
        ("△45억 원", "영업이익 △45억 원", -5_120_000_000, "-51억 원"),
        ("45억 원", "영업손실 45억 원", 5_120_000_000, ""),
        ("317억 원", "매출총이익은 317억 원", -15_395_933, ""),
        ("30억 원", "영업이익은 30억 원", -4_475_659_852, "-45억 원"),
    ],
)
def test_rewrite_keeps_the_unit_of_the_draft(text, quote, actual, wanted):
    quantity = signed(parse_quantity(text), quote, False)
    fixed = rewrite(text, quantity, actual)
    assert fixed == wanted
    if fixed:
        assert matches(signed(parse_quantity(fixed), quote, False), actual)


def hwpx(section, **extra):
    head = (
        '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"'
        ' xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("Contents/section0.xml", f"{head}{section}</hs:sec>")
        for name, body in extra.items():
            archive.writestr(name.replace("__", "/") + ".xml", body)
    return buffer.getvalue()


def test_hwpx_text_tables_and_notes():
    def p(inside):
        return f"<hp:p><hp:run>{inside}</hp:run></hp:p>"

    def cell(text):
        return f"<hp:tc><hp:subList>{p(f'<hp:t>{text}</hp:t>')}</hp:subList></hp:tc>"

    body = hwpx(
        "<hp:p><hp:run><hp:secPr/><hp:ctrl><hp:header><hp:subList>"
        + p("<hp:t>머리말</hp:t>")
        + "</hp:subList></hp:header></hp:ctrl><hp:t>매출은 </hp:t></hp:run>"
        "<hp:run><hp:t>359억 원이다.<hp:lineBreak/>다음 줄</hp:t></hp:run></hp:p>"
        + p(f"<hp:tbl><hp:tr>{cell('매출')}{cell('10')}</hp:tr></hp:tbl><hp:t/>")
        + p("<hp:t>끝</hp:t>")
    )
    lines = [line for line in extract_text("초안.hwpx", body).split("\n") if line]
    assert lines == ["매출은 359억 원이다.", "다음 줄", "매출 | 10", "끝"]


def test_unreadable_hwpx():
    locked = hwpx("", **{"META-INF__manifest": "<a><encryption-data/></a>"})
    for body, reason in ((locked, "암호"), (b"x", "열 수 없습니다"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "열 수 없습니다")):
        with pytest.raises(DraftError, match=reason):
            extract_text("a.hwpx", body)


@pytest.fixture
def site(tmp_path, repo, searcher, monkeypatch):  # noqa: F811
    """시험용 DB를 그대로 쓰는 서버."""
    path = repo.db.execute("PRAGMA database_list").fetchone()[2]
    monkeypatch.setattr(server.Library, "repo", lambda self, *which, **where: server.Repo(server.Path(path)))
    monkeypatch.setattr(server.Library, "searcher", lambda self, *key: searcher)
    monkeypatch.setattr(server, "connect_reranker", lambda: None)
    code = repo.db.execute(
        "SELECT stock_code FROM filing WHERE corp_code = ?", (MPLUS,)
    ).fetchone()[0]
    backend = FakeBackend()

    def connect(choice):
        if choice.local:
            raise LLMUnavailable("로컬 모델 서버에 연결할 수 없습니다.")
        return backend

    client = TestClient(create_app(tmp_path, connect), base_url="http://localhost:8600")
    return client, backend, code


def wait(client, job):
    for _ in range(200):
        state = client.get(f"/api/jobs/{job}").json()
        if state["error"] or state["result"]:
            return state
        time.sleep(0.02)
    raise AssertionError("끝나지 않음")


def test_draft_goes_through_the_page(site):
    client, backend, code = site
    text = "3분기 실적\n\n2026년 3분기 영업이익률은 8.2%다. 전망은 밝다."
    backend.answers += [
        claims(),
        claims(
            claim(
                "영업이익률은 8.2%", "재무수치", item="영업이익률", metric="비율",
                value="8.2%", period="2026Q3",
            )
        ),
        claims(claim("전망은 밝다", "의견")),
    ]
    order = {"company": code, "as_of": "2026-12-25", "model": "gpt-6-luna", "text": text}
    job = client.post("/api/verifications", json=order).json()["id"]
    result = wait(client, job)["result"]
    assert "".join(p["text"] for p in result["pieces"]) == text
    checked = [p for p in result["pieces"] if p.get("check")]
    assert [p["fixed"] for p in checked] == ["2026년 3분기 영업이익률은 -12.5%다."]
    assert {"text": "8.2%", "wrong": True} in checked[0]["parts"]
    assert checked[0]["claims"][0]["sources"][0]["spans"]
    client.delete(f"/api/jobs/{job}")
    assert client.get(f"/api/jobs/{job}").status_code == 404


def test_finished_sentences_are_shown_while_the_rest_is_checked(site):
    client, backend, code = site
    go_on = threading.Event()
    answer = backend.complete

    def slow(*args):
        assert go_on.wait(10)
        return answer(*args)

    backend.complete = slow
    backend.answers += [claims(claim("전망은 밝다", "의견"))]
    text = "2026년 3분기 매출은 늘었다. 전망은 밝다."
    order = {"company": code, "as_of": "2026-12-25", "model": "gpt-6-luna", "text": text}
    job = client.post("/api/verifications", json=order).json()["id"]
    for _ in range(200):
        state = client.get(f"/api/jobs/{job}").json()
        if state["part"]:
            break
        time.sleep(0.02)
    assert state["result"] is None and state["part"]["seen"] == 1
    first, gap, second = state["part"]["pieces"]
    assert first["check"] and "waiting" not in first
    assert second["waiting"] and second["text"] == "전망은 밝다."
    assert client.get(f"/api/jobs/{job}?seen=1").json()["part"] == {"changed": {}, "seen": 1}
    go_on.set()
    result = wait(client, job)["result"]
    assert client.get(f"/api/jobs/{job}?seen=1").json()["part"]["changed"] == {"2": result["pieces"][2]}
    assert not any(p.get("waiting") for p in result["pieces"])


def test_filings_are_read_once_and_ahead(tmp_path, repo, monkeypatch):  # noqa: F811
    path = repo.db.execute("PRAGMA database_list").fetchone()[2]
    code = repo.db.execute("SELECT stock_code FROM filing WHERE corp_code = ?", (MPLUS,)).fetchone()[0]
    monkeypatch.setattr(server.Library, "repo", lambda self, *which, **where: server.Repo(server.Path(path)))
    read = []
    monkeypatch.setattr(server, "load_chunks", lambda *args: read.append(args) or time.sleep(0.1) or CHUNKS)
    library = server.Library(tmp_path)
    library.prepare(code, "20261225")
    while not read:
        time.sleep(0.01)
    made = library.searcher(repo, code, "20261225")  # 읽는 중이면 기다렸다가 같은 것을 쓴다
    assert library.searcher(repo, code, "20261224") is made and len(read) == 1
    library.fetched(code, changed=False)
    assert library.searcher(repo, code, "20261225") is made and len(read) == 1
    library.fetched(code, changed=True)
    assert library.searcher(repo, code, "20261225") is not made and len(read) == 2


def test_local_model_off_sends_nothing(site):
    client, backend, code = site
    order = {"company": code, "as_of": "2026-12-25", "model": "qwen3.5-9b", "text": "글이다."}
    answer = client.post("/api/verifications", json=order)
    assert answer.status_code == 400 and "연결할 수 없습니다" in answer.json()["detail"]
    assert backend.asked == []


def test_other_sites_are_refused(site):
    client, _, _ = site
    assert client.get("/api/start").status_code == 200
    assert client.get("/api/start", headers={"origin": "http://evil.example"}).status_code == 403
    assert client.get("/api/start", headers={"host": "evil.example"}).status_code == 403


def test_section_of_filing(tmp_path):
    folder = tmp_path / "html" / "20261113001108"
    folder.mkdir(parents=True)
    (folder / "20261113001108.html").write_text(
        '<article><section id="s1" data-toc="I"><p id="20261113001108#p-1">가</p></section>'
        '<section id="s2" data-toc="I &gt; 2"><p id="20261113001108#p-2">나 &lt;b&gt;</p></section>'
        "</article>",
        encoding="utf-8",
    )
    path = views.filing_path(tmp_path, "20261113001108")
    found = views.Section(path, "20261113001108#p-2")
    assert (found.title, found.index, found.count) == ("I > 2", 1, 2)
    assert "나 &lt;b&gt;" in found.body
    for bad in ("../../.env", "20261113001109"):
        with pytest.raises(LookupError):
            views.filing_path(tmp_path, bad)
    with pytest.raises(LookupError):
        views.Section(path, "없는 구간")


def test_an_answer_with_two_items_names_each_once():
    answer = Answer(
        "부채총계", Period(2026, 3, False), "CFS", None, "원", "", (), status="부채총계 30억 원, 자본총계 50억 원"
    )
    line = views._answer_line(answer)
    assert line.endswith(" 연결 부채총계 30억 원, 자본총계 50억 원입니다")
    assert line.count("부채총계") == 1
