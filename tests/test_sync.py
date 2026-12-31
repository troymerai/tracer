"""가짜 오픈다트로 수집을 시험한다. 인터넷과 인증키가 필요 없다."""

import io
import json
import logging
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import httpx
import pytest

from tracer.config import ConfigError, load_api_key
from tracer.dart_core.client import DartClient, DartError
from tracer.dart_core.companies import CompanyNotFound, find_company
from tracer.dart_core.sync import sync_company
from tracer.dart_core.versions import parse_report_name
from tracer.store.repo import Repo

KEY = "k" * 40
TODAY = date(2026, 12, 25)


def make_zip(name: str, text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, text)
    return buffer.getvalue()


CORP_XML = """<result>
<list><corp_code>00000001</corp_code><corp_name>시험회사</corp_name><stock_code>111111</stock_code></list>
<list><corp_code>00000002</corp_code><corp_name>같은이름</corp_name><stock_code>222222</stock_code></list>
<list><corp_code>00000003</corp_code><corp_name>같은이름</corp_name><stock_code>333333</stock_code></list>
<list><corp_code>00000004</corp_code><corp_name>비상장</corp_name><stock_code> </stock_code></list>
</result>"""


def filing(rcept_no: str, name: str, rm: str = "") -> dict:
    return {
        "corp_code": "00000001",
        "corp_name": "시험회사",
        "stock_code": "111111",
        "report_nm": name,
        "rcept_no": rcept_no,
        "rcept_dt": rcept_no[:8],
        "rm": rm,
    }


class FakeDart:
    def __init__(self):
        self.periodic = [
            filing("20260316000001", "사업보고서 (2025.12)", "정"),
            filing("20260731000001", "[기재정정]사업보고서 (2025.12)"),
        ]
        self.material = [filing("20260501000001", "주요사항보고서(전환사채권발행결정)")]
        self.company = {
            "status": "000", "corp_code": "00000001", "corp_name": "시험회사",
            "stock_name": "시험회사", "acc_mt": "12", "induty_code": "26110",
        }
        self.currency = "KRW"
        self.requests: list[tuple[str, dict]] = []
        self.fail_on: str | None = None

    def count(self, endpoint: str) -> int:
        return sum(name == endpoint for name, _ in self.requests)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.rsplit("/", 1)[-1]
        params = dict(request.url.params)
        assert params.pop("crtfc_key") == KEY
        self.requests.append((endpoint, params))
        if self.fail_on and params.get("rcept_no") == self.fail_on:
            raise httpx.ConnectError("끊김", request=request)
        if endpoint == "corpCode.xml":
            return httpx.Response(200, content=make_zip("CORPCODE.xml", CORP_XML))
        if endpoint == "company.json":
            return httpx.Response(200, json=self.company)
        if endpoint == "list.json":
            rows = self.periodic if params["pblntf_ty"] == "A" else self.material
            page = int(params["page_no"])  # 한 쪽에 한 건씩 줘서 쪽 넘김을 시험한다
            return httpx.Response(
                200, json={"status": "000", "total_page": len(rows), "list": rows[page - 1 : page]}
            )
        if endpoint == "document.xml":
            return httpx.Response(200, content=make_zip("a.xml", params["rcept_no"]))
        if endpoint == "fnlttXbrl.xml":
            text = "<result><status>014</status><message>파일이 없습니다</message></result>"
            return httpx.Response(200, content=text.encode())
        if endpoint == "fnlttSinglAcntAll.json":
            if params["fs_div"] == "OFS":
                return httpx.Response(200, json={"status": "013", "message": "없음"})
            rows = [
                {
                    "rcept_no": self.periodic[-1]["rcept_no"], "sj_div": "BS",
                    "account_id": "ifrs-full_Assets", "thstrm_amount": "1",
                    "currency": self.currency, "reprt_code": params["reprt_code"],
                }
            ]
            return httpx.Response(200, json={"status": "000", "list": rows})
        raise AssertionError(endpoint)


@pytest.fixture
def dart():
    return FakeDart()


@pytest.fixture
def run(dart, tmp_path):
    repo = Repo(tmp_path / "tracer.db")

    def _run(query="111111"):
        client = DartClient(
            KEY,
            on_call=repo.log_call,
            min_interval=0,
            transport=httpx.MockTransport(dart),
            sleep=lambda seconds: None,
        )
        company = find_company(client, tmp_path, query)
        result = sync_company(client, tmp_path, company, today=TODAY)
        repo.save_filings(result.items)
        return result

    _run.repo = repo
    _run.folder = tmp_path / "raw" / "111111_시험회사"
    yield _run
    repo.close()


def test_second_run_only_checks_list(dart, run):
    first = run()
    assert (len(first.items), first.documents, first.financials) == (3, 3, 1)
    dart.requests.clear()
    second = run()
    assert {name for name, _ in dart.requests} == {"list.json"}
    assert (second.new_filings, second.documents, second.financials) == (0, 0, 0)


def test_resumes_after_interruption(dart, run):
    dart.fail_on = "20260731000001"
    with pytest.raises(DartError):
        run()
    dart.fail_on = None
    dart.requests.clear()
    run()
    got = [p["rcept_no"] for name, p in dart.requests if name == "document.xml"]
    assert "20260316000001" not in got
    assert "20260731000001" in got
    assert not list(run.folder.rglob("*.part"))


def test_new_correction_refetches_financials_and_keeps_old(dart, run):
    run()
    dart.periodic.append(filing("20261001000001", "[기재정정]사업보고서 (2025.12)"))
    dart.requests.clear()
    result = run()
    assert result.documents == 1
    assert dart.count("fnlttSinglAcntAll.json") == 2
    financials = run.folder / "financials"
    current = json.loads((financials / "2025_11011_CFS.json").read_text(encoding="utf-8"))
    assert current["list"][0]["rcept_no"] == "20261001000001"
    assert len(list((financials / "old").glob("*_CFS.json"))) == 1


def test_missing_file_is_rechecked_while_filing_is_fresh(dart, run):
    dart.periodic = [filing("20261224000001", "사업보고서 (2025.12)")]
    run()
    dart.requests.clear()
    run()
    assert dart.count("fnlttXbrl.xml") == 1
    assert dart.count("document.xml") == 0


def test_filing_table_orders_corrections(run):
    run()
    rows = run.repo.db.execute(
        "SELECT rcept_no, correction_order FROM filing WHERE kind = '사업보고서' ORDER BY rcept_no"
    ).fetchall()
    assert rows == [("20260316000001", 0), ("20260731000001", 1)]


def test_key_never_leaks(dart, run, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    dart.fail_on = "20260731000001"
    with pytest.raises(DartError) as caught:
        run()
    assert KEY not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert KEY not in caplog.text
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert KEY.encode() not in path.read_bytes()


def test_broken_zip_is_retried():
    bodies = [make_zip("a.xml", "내용" * 100)[:-30], make_zip("a.xml", "내용")]
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=bodies.pop(0)))
    client = DartClient(KEY, min_interval=0, transport=transport, sleep=lambda s: None)
    assert client.get_zip("document.xml", rcept_no="1")[:2] == b"PK"
    assert client.calls == 2


def test_calls_made_together_still_keep_the_interval():
    waits = []
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"status": "000"}))
    client = DartClient(KEY, min_interval=10, transport=transport, sleep=waits.append)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: client.get_json("list.json"), range(4)))
    assert [round(w) for w in sorted(waits)] == [10, 20, 30]


def test_company_name_must_be_unique(run):
    with pytest.raises(CompanyNotFound, match="222222.*333333"):
        run("같은이름")
    with pytest.raises(CompanyNotFound):
        run("비상장")


def test_other_fiscal_month_asks_with_its_own_quarter(dart, run):
    """3월 결산이면 12월에 끝나는 분기보고서가 3분기다. 사업연도는 보고서명의 해로 묻는다."""
    dart.company["acc_mt"] = "03"
    dart.periodic = [
        filing("20260213000001", "분기보고서 (2025.12)"),
        filing("20260611000001", "사업보고서 (2026.03)"),
    ]
    result = run()
    asked = {
        (p["bsns_year"], p["reprt_code"])
        for name, p in dart.requests
        if name == "fnlttSinglAcntAll.json"
    }
    assert result.fiscal_month == 3
    assert asked == {("2025", "11014"), ("2026", "11011")}
    assert dart.count("fnlttXbrl.xml") == 2


def test_report_name():
    name = parse_report_name("[첨부정정][기재정정]반기보고서 (2025.06)")
    assert (name.kind, name.period, name.quarter(12)) == ("반기보고서", "2025.06", 2)
    assert name.is_correction
    assert parse_report_name("분기보고서 (2025.09)").quarter(12) == 3
    assert parse_report_name("분기보고서 (2025.08)").quarter(11) == 3
    assert parse_report_name("분기보고서 (2025.12)").quarter(3) == 3
    # 결산월을 바꾼 회사의 옛 보고서처럼 달이 맞지 않으면 짐작하지 않는다.
    assert parse_report_name("사업보고서 (2025.03)").quarter(12) is None
    assert parse_report_name("반기보고서 (2025.09)").quarter(12) is None
    assert parse_report_name("주요사항보고서(유상증자결정)").kind is None


def test_env_reading(tmp_path, monkeypatch):
    monkeypatch.delenv("DART_API_KEY", raising=False)
    with pytest.raises(ConfigError):
        load_api_key(tmp_path)
    (tmp_path / ".env.txt").write_text(f"DART_API_KEY = '{KEY}'\n", encoding="utf-8-sig")
    assert load_api_key(tmp_path) == KEY
    (tmp_path / ".env").write_text("DART_API_KEY=secretvalue\n", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_api_key(tmp_path)
    assert "secretvalue" not in str(caught.value)
