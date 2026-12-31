"""회사별로 공시를 받아 저장한다. 이미 있는 것은 다시 받지 않는다.

data/
  corp_code.zip                     회사 고유번호 목록
  raw/종목코드_회사명/
    company.json
    접수번호/meta.json, document.zip, xbrl.zip
    financials/2025_11011_CFS.json  (옆의 .meta.json에 받은 시각을 기록)
"""

import hashlib
import json
import os
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from tracer.dart_core.client import DartClient, NoData
from tracer.dart_core.companies import Company
from tracer.dart_core.files import read_json, write_atomic, write_json
from tracer.dart_core.versions import REPORT_CODES, ReportName, fiscal_month_of, parse_report_name

CATEGORIES = ("A", "B")  # 정기공시, 주요사항보고
FS_DIVS = ("CFS", "OFS")  # 연결, 별도

# 접수 직후에는 원문이나 재무제표가 아직 안 올라왔을 수 있다.
# 접수하고 이만큼 지난 뒤에도 없을 때만 "없음"으로 확정한다.
SETTLE = timedelta(days=7)

TOGETHER = 4  # 함께 받는 수. 1분에 몇 번 부르는지는 DartClient가 따로 지킨다

Step = Callable[[str, int, int], None]  # (하는 일, 끝낸 수, 전체 수)


class Unsupported(Exception):
    """받아도 제대로 대조할 수 없는 회사. 받기 전에 알린다."""


@dataclass
class SyncResult:
    company: Company
    folder: Path
    fiscal_month: int = 12  # 결산월
    items: list[dict] = field(default_factory=list)  # 공시 목록. 저장은 부른 쪽이 한다
    new_filings: int = 0
    documents: int = 0
    xbrl: int = 0
    financials: int = 0
    no_data: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def part(self) -> "SyncResult":
        """함께 받는 일마다 따로 적는 빈 기록. 끝나면 add로 모은다."""
        return SyncResult(self.company, self.folder, self.fiscal_month)

    def add(self, part: "SyncResult") -> None:
        for name in ("new_filings", "documents", "xbrl", "financials", "no_data", "warnings"):
            setattr(self, name, getattr(self, name) + getattr(part, name))


def now() -> datetime:
    return datetime.now().astimezone()


def company_folder(data_dir: Path, company: Company) -> Path:
    raw = data_dir / "raw"
    # 회사명이 바뀌어도 종목코드가 같은 기존 폴더를 계속 쓴다.
    for folder in sorted(raw.glob(f"{company.stock_code}_*")):
        return folder
    safe_name = re.sub(r'[\\/:*?"<>|]', "", company.name).strip(" .")
    return raw / f"{company.stock_code}_{safe_name}"


def years_before(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year - years)
    except ValueError:  # 2월 29일
        return day.replace(year=day.year - years, day=28)


def list_filings(client: DartClient, company: Company, start: date, end: date) -> list[dict]:
    """정정 전 보고서까지 포함해 끝 페이지까지 받는다."""
    items: dict[str, dict] = {}
    for category in CATEGORIES:
        page = 1
        while True:
            try:
                data, _ = client.get_json(
                    "list.json",
                    corp_code=company.corp_code,
                    bgn_de=f"{start:%Y%m%d}",
                    end_de=f"{end:%Y%m%d}",
                    last_reprt_at="N",
                    pblntf_ty=category,
                    page_no=page,
                    page_count=100,
                )
            except NoData:
                break
            for item in data["list"]:
                items[item["rcept_no"]] = {**item, "category": category}
            if page >= int(data["total_page"]):
                break
            page += 1
    return [items[key] for key in sorted(items)]


def sync_company(
    client: DartClient,
    data_dir: Path,
    company: Company,
    years: int = 3,
    today: date | None = None,
    report: Callable[[str], None] = lambda text: None,
    step: Step = lambda text, done, total: None,
) -> SyncResult:
    today = today or date.today()
    folder = company_folder(data_dir, company)
    result = SyncResult(company, folder)

    step("회사 정보를 확인하는 중입니다", 0, 0)
    first = not (folder / "company.json").exists()
    if first:
        info, body = client.get_json("company.json", corp_code=company.corp_code)
    else:
        info = read_json(folder / "company.json")
    result.items = list_filings(client, company, years_before(today, years), today)
    names = [parse_report_name(item["report_nm"]) for item in result.items]
    month = fiscal_month_of(names, int(info["acc_mt"]))
    if first:
        check_supported(client, company, info["induty_code"].strip(), names, month)
        write_atomic(folder / "company.json", body)
    result.fiscal_month = month or int(info["acc_mt"])

    report(f"{company.name}({company.stock_code}) 공시 {len(result.items)}건")
    _together(
        result, result.items, "공시를 받는 중입니다", step,
        lambda item, part: _sync_filing(client, folder, item, today, part, report),
    )
    _sync_financials(client, folder, company, today, result, report, step)
    return result


def _together(result: SyncResult, items: list, text: str, step: Step, work) -> None:
    """몇 개씩 함께 받는다. 하나가 실패하거나 멈추라고 하면 시작하지 않은 것은 받지 않는다."""
    def one(item) -> SyncResult:
        part = result.part()
        work(item, part)
        return part

    step(text, 0, len(items))
    with ThreadPoolExecutor(TOGETHER) as pool:
        waiting = [pool.submit(one, item) for item in items]
        try:
            for done, future in enumerate(as_completed(waiting), 1):
                future.result()
                step(text, done, len(items))
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    for future in waiting:
        result.add(future.result())


def check_supported(
    client: DartClient,
    company: Company,
    industry: str,
    names: list[ReportName],
    month: int | None,
) -> None:
    """지원하지 않는 회사면 이유를 담아 Unsupported를 낸다."""
    periodic = [n for n in names if n.kind and n.period]
    if not periodic:
        raise Unsupported(
            "최근 3년 안에 낸 정기보고서가 없습니다. "
            "상장폐지된 회사이거나 이름이 같은 다른 회사일 수 있습니다."
        )
    finance = "은행, 보험, 증권 같은 금융회사는 아직 지원하지 않습니다. 재무제표 양식이 달라 수치를 제대로 대조하지 못합니다."
    # 한국표준산업분류 64~66이 금융과 보험이다. 64992는 지주회사라 재무제표를 보고 가른다.
    if industry[:2] in ("64", "65", "66") and industry != "64992":
        raise Unsupported(finance)
    if month is None:
        raise Unsupported(
            "최근 3년 안에 결산월을 바꿨거나 리츠처럼 1년에 여러 번 결산하는 회사는 "
            "아직 지원하지 않습니다. 기간을 잘못 맞출 수 있습니다."
        )
    rows = _latest_statement(client, company, periodic, month)
    currency = next((row["currency"] for row in rows if row.get("currency")), "KRW")
    if currency != "KRW":
        raise Unsupported(
            f"재무제표를 원화가 아닌 {currency}로 쓰는 회사는 아직 지원하지 않습니다."
        )
    if industry == "64992" and not any(row["account_id"] == "ifrs-full_Revenue" for row in rows):
        raise Unsupported(finance)


def _latest_statement(client, company, periodic, month) -> list[dict]:
    latest = sorted({(n.year, n.month, n.quarter(month)) for n in periodic}, reverse=True)
    for year, _, quarter in latest[:3]:
        for fs_div in FS_DIVS:
            try:
                data, _ = client.get_json(
                    "fnlttSinglAcntAll.json",
                    corp_code=company.corp_code,
                    bsns_year=year,
                    reprt_code=REPORT_CODES[quarter],
                    fs_div=fs_div,
                )
                return data["list"]
            except NoData:
                continue
    return []


def _settled(rcept_date: str, today: date) -> bool:
    return today - datetime.strptime(rcept_date, "%Y%m%d").date() >= SETTLE


def _sync_filing(client, folder, item, today, result, report) -> None:
    target = folder / item["rcept_no"]
    meta_path = target / "meta.json"
    meta = read_json(meta_path)
    if not meta:
        result.new_filings += 1
    before = json.dumps(meta, sort_keys=True)
    # 비고(rm)에는 나중에 "정"이나 "철"이 붙으므로 목록 정보는 늘 새로 쓴다.
    meta["listing"] = item
    files = meta.setdefault("files", {})
    missing = meta.setdefault("no_data", {})

    wanted = [("document.zip", "document.xml", {"rcept_no": item["rcept_no"]})]
    name = parse_report_name(item["report_nm"])
    quarter = name.quarter(result.fiscal_month)
    if quarter:
        params = {"rcept_no": item["rcept_no"], "reprt_code": REPORT_CODES[quarter]}
        wanted.append(("xbrl.zip", "fnlttXbrl.xml", params))

    for filename, endpoint, params in wanted:
        path = target / filename
        if path.exists():
            # 파일을 쓴 직후 멈췄다면 기록만 빠져 있을 수 있다.
            if filename not in files:
                files[filename] = _describe(path.read_bytes())
            continue
        if filename in missing:
            continue
        try:
            body = client.get_zip(endpoint, **params)
        except NoData as error:
            result.no_data.append(f"{item['rcept_no']} {filename}")
            if _settled(item["rcept_dt"], today):
                missing[filename] = {"status": error.status, "checked_at": now().isoformat()}
            continue
        write_atomic(path, body)
        files[filename] = _describe(body)
        if filename == "document.zip":
            result.documents += 1
        else:
            result.xbrl += 1
        report(f"  {item['rcept_no']} {item['report_nm'].strip()} {filename}")

    if json.dumps(meta, sort_keys=True) != before:
        write_json(meta_path, meta)


def _describe(body: bytes) -> dict:
    return {
        "saved_at": now().isoformat(),
        "bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
    }


def _sync_financials(client, folder, company, today, result, report, step) -> None:
    # 기간마다 마지막 접수번호를 찾는다. 새 정정본이 나오면 다시 받아야 한다.
    latest: dict[tuple[int, str], dict] = {}
    for item in result.items:
        name = parse_report_name(item["report_nm"])
        if not name.kind:
            continue
        quarter = name.quarter(result.fiscal_month)
        if not quarter:
            result.warnings.append(
                f"{result.fiscal_month}월 결산과 맞지 않아 재무제표를 건너뜀: {name.base}"
            )
            continue
        # API의 사업연도는 결산월과 상관없이 보고서명에 적힌 해다. 목록은 접수번호 순서다.
        latest[(name.year, REPORT_CODES[quarter])] = item

    def one(wanted, result) -> None:
        (year, code), item = wanted
        for fs_div in FS_DIVS:
            stem = f"{year}_{code}_{fs_div}"
            path = folder / "financials" / f"{stem}.json"
            meta_path = path.with_name(f"{stem}.meta.json")
            meta = read_json(meta_path)
            if meta.get("latest_filing") == item["rcept_no"] and (
                path.exists() or "no_data" in meta
            ):
                continue
            if path.exists():
                _archive(path, meta_path)
            meta = {"latest_filing": item["rcept_no"]}
            try:
                data, body = client.get_json(
                    "fnlttSinglAcntAll.json",
                    corp_code=company.corp_code,
                    bsns_year=year,
                    reprt_code=code,
                    fs_div=fs_div,
                )
            except NoData as error:
                result.no_data.append(f"재무제표 {stem}")
                if _settled(item["rcept_dt"], today):
                    meta["no_data"] = {"status": error.status, "checked_at": now().isoformat()}
                    write_json(meta_path, meta)
                continue
            write_atomic(path, body)
            # 응답이 어느 보고서의 값인지 함께 남긴다.
            meta["response_rcept_no"] = sorted({row["rcept_no"] for row in data["list"]})
            meta["file"] = _describe(body)
            write_json(meta_path, meta)
            result.financials += 1
            report(f"  재무제표 {stem}")

    _together(result, sorted(latest.items()), "재무제표를 받는 중입니다", step, one)


def _archive(path: Path, meta_path: Path) -> None:
    """정정으로 다시 받을 때 예전 응답을 지우지 않고 옮겨 둔다."""
    old = path.parent / "old"
    old.mkdir(exist_ok=True)
    stamp = f"{datetime.fromtimestamp(path.stat().st_mtime):%Y%m%d%H%M%S}"
    for source in (meta_path, path):
        if source.exists():
            os.replace(source, old / f"{stamp}_{source.name}")
