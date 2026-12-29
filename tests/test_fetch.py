"""회사를 찾아 고르고 공시를 받는 과정. 가짜 오픈다트를 써서 인터넷 없이 돈다."""

import time

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_sync import KEY, FakeDart, filing, make_zip
from tracer.app.server import create_app
from tracer.dart_core.client import DartClient
from tracer.dart_core.companies import CompanyList
from tracer.dart_core.versions import fiscal_month_of, parse_report_name
from tracer.store.repo import Repo

DOCUMENT = """<?xml version="1.0" encoding="utf-8"?>
<DOCUMENT><DOCUMENT-NAME ACODE="11011">사업보고서</DOCUMENT-NAME><BODY>
<SECTION-1><TITLE ATOC="Y">II. 사업의 내용</TITLE><P>반도체 장비를 만듭니다.</P></SECTION-1>
</BODY></DOCUMENT>"""


class Dart(FakeDart):
    """원문까지 읽을 수 있는 공시를 준다. limit번 넘게 부르면 한도 초과를 돌려준다."""

    limit = None
    hold = None

    def __call__(self, request):
        endpoint = request.url.path.rsplit("/", 1)[-1]
        if self.limit is not None and len(self.requests) >= self.limit:
            if endpoint.endswith(".json"):
                return httpx.Response(200, json={"status": "020", "message": "한도 초과"})
            text = "<result><status>020</status><message>한도 초과</message></result>"
            return httpx.Response(200, content=text.encode())
        if self.hold and endpoint == "document.xml":
            self.hold.wait(5)
        response = super().__call__(request)
        if endpoint == "document.xml":
            number = request.url.params["rcept_no"]
            return httpx.Response(200, content=make_zip(f"{number}.xml", DOCUMENT))
        return response


@pytest.fixture
def dart():
    return Dart()


@pytest.fixture
def page(dart, tmp_path):
    def connect(repo):
        return DartClient(
            KEY, on_call=repo.log_call, min_interval=0,
            transport=httpx.MockTransport(dart), sleep=lambda seconds: None,
        )

    client = TestClient(
        create_app(tmp_path, connect_dart=connect), base_url="http://localhost:8600"
    )
    client.folder = tmp_path
    return client


def fetch(page, code="111111"):
    started = page.post(f"/api/companies/{code}/fetch")
    assert started.status_code == 200, started.text
    for _ in range(500):
        state = page.get("/api/fetch").json()
        if not state["running"]:
            return state
        time.sleep(0.01)
    raise AssertionError("끝나지 않음")


def ready(page):
    return [c["code"] for c in page.get("/api/start").json()["companies"]]


def test_same_names_are_listed_to_choose_from(page):
    found = page.get("/api/companies", params={"q": "같은이름"}).json()
    assert [c["code"] for c in found] == ["222222", "333333"]
    assert page.get("/api/companies", params={"q": "비상장"}).json() == []


def test_first_fetch_then_only_new_filings(page, dart):
    state = fetch(page)
    assert (state["error"], state["message"]) == ("", "최근 3년 공시 3건을 받았습니다.")
    assert state["notes"] == ["수치 자료가 없어 글로만 찾는 보고서: 사업보고서 (2025.12)"]
    assert ready(page) == ["111111"]

    dart.requests.clear()
    assert fetch(page)["message"] == "새로 나온 공시가 없습니다."
    assert {name for name, _ in dart.requests} == {"list.json"}

    dart.material.append(filing("20261201000001", "주요사항보고서(유상증자결정)"))
    dart.requests.clear()
    assert fetch(page)["message"] == "새 공시 1건을 더했습니다."
    assert dart.count("document.xml") == 1


def test_call_limit_is_explained_and_resumed(page, dart):
    page.get("/api/companies", params={"q": "시험"})
    dart.limit = len(dart.requests) + 8
    state = fetch(page)
    assert "하루 호출 한도" in state["error"] and state["can_retry"]
    assert ready(page) == []  # 덜 받은 회사로 대조하지 못하게 한다
    got = {p["rcept_no"] for name, p in dart.requests if name == "document.xml"}
    assert got

    dart.limit = None
    dart.requests.clear()
    assert fetch(page)["message"] == "최근 3년 공시 3건을 받았습니다."
    assert not got & {p["rcept_no"] for name, p in dart.requests if name == "document.xml"}
    assert ready(page) == ["111111"]


def test_lost_connection_keeps_the_old_filings_usable(page, dart):
    fetch(page)
    dart.material.append(filing("20261201000001", "주요사항보고서(유상증자결정)"))
    dart.fail_on = "20261201000001"
    state = fetch(page)
    assert "연결되지 않습니다" in state["error"] and KEY not in str(state)
    assert ready(page) == ["111111"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"industry": "66121"}, "금융회사"),
        ({"industry": "64992"}, "금융회사"),  # 매출액이 없는 지주회사
        ({"currency": "USD"}, "USD"),
        ({"periodic": []}, "정기보고서가 없습니다"),
        (
            {"periodic": [
                filing("20250916000001", "사업보고서 (2025.06)"),
                filing("20260316000001", "사업보고서 (2025.12)"),
            ]},
            "결산월",
        ),
    ],
)
def test_unsupported_company_is_told_before_downloading(page, dart, change, reason):
    dart.company["induty_code"] = change.get("industry", "26110")
    dart.currency = change.get("currency", "KRW")
    dart.periodic = change.get("periodic", dart.periodic)
    state = fetch(page)
    assert reason in state["error"] and not state["can_retry"]
    assert dart.count("document.xml") == 0
    assert not (page.folder / "raw").exists() and ready(page) == []


def test_one_company_at_a_time_and_stop(page, dart):
    import threading

    dart.hold = threading.Event()
    page.get("/api/companies", params={"q": "시험"})
    assert page.post("/api/companies/111111/fetch").json()["running"]
    busy = page.post("/api/companies/222222/fetch")
    assert busy.status_code == 409 and "시험회사" in busy.json()["detail"]
    page.delete("/api/fetch")
    dart.hold.set()
    state = page.get("/api/fetch").json()
    assert not state["running"] and "이어서 받을 수 있습니다" in state["error"]


def test_missing_key_is_explained(tmp_path, monkeypatch):
    from tracer.app import fetching
    from tracer.config import ConfigError

    def no_key():
        raise ConfigError(".env 파일에 DART_API_KEY가 없습니다.")

    monkeypatch.setattr(fetching, "load_api_key", no_key)
    page = TestClient(create_app(tmp_path), base_url="http://localhost:8600")
    answer = page.get("/api/companies", params={"q": "시험"})
    assert answer.status_code == 400 and "DART_API_KEY" in answer.json()["detail"]


def test_search_order(tmp_path):
    def row(code, name, stock, english="", day="20260101"):
        return (
            f"<list><corp_code>{code}</corp_code><corp_name>{name}</corp_name>"
            f"<corp_eng_name>{english}</corp_eng_name><stock_code>{stock}</stock_code>"
            f"<modify_date>{day}</modify_date></list>"
        )

    rows = [
        row("1", "현대차증권", "001500"), row("2", "현대자동차", "005380", "HYUNDAI MOTOR CO"),
        row("3", "SK", "003600", day="20170630"), row("4", "SK", "034730"),
        row("5", "LG전자", "066570"), row("6", "삼성전자", "005930"),
    ]
    (tmp_path / "corp_code.zip").write_bytes(
        make_zip("CORPCODE.xml", f"<result>{''.join(rows)}</result>")
    )
    companies = CompanyList(tmp_path)

    def names(query):
        return [c.stock_code for c in companies.search(query)]

    assert names("현대차") == ["001500", "005380"]
    assert names("hyundai") == ["005380"]
    assert names("sk") == ["034730", "003600"]  # 예전 회사는 뒤에
    assert names("엘지") == ["066570"] and names("(주)LG전자") == ["066570"]
    assert names("005930") == ["005930"] and names("삼전") == ["005930"]
    assert names(" ") == [] and names("없는회사") == []


@pytest.mark.parametrize(
    ("names", "registered", "month"),
    [
        (["사업보고서 (2025.12)", "분기보고서 (2026.03)"], 12, 12),
        (["사업보고서 (2025.03)", "반기보고서 (2025.09)"], 12, 3),  # 등록된 결산월이 틀린 회사
        (["분기보고서 (2026.09)"], 12, 12),  # 새로 상장해 사업보고서가 없다
        (["사업보고서 (2025.04)", "사업보고서 (2025.10)"], 4, None),
        (["사업보고서 (2024.12)", "사업보고서 (2025.12)", "[기재정정]사업보고서 (2019.06)"], 12, 12),
    ],
)
def test_fiscal_month_comes_from_the_reports(names, registered, month):
    assert fiscal_month_of(map(parse_report_name, names), registered) == month


def test_half_parsed_company_is_not_ready(tmp_path):
    repo = Repo(tmp_path / "tracer.db")
    repo.save_filings([{**filing("20260316000001", "사업보고서 (2025.12)"), "category": "A"}])
    repo.start_fetch("111111")
    repo.save_parsed("20260316000001", "1", [], [], [])
    assert repo.stock_codes() == []
    repo.finish_fetch("111111")
    assert repo.stock_codes() == ["111111"]
    repo.close()
