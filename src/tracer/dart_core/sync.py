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
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from lxml import etree

from tracer.dart_core.client import DartClient, NoData
from tracer.dart_core.versions import REPORT_CODES, parse_report_name

CATEGORIES = ("A", "B")  # 정기공시, 주요사항보고
FS_DIVS = ("CFS", "OFS")  # 연결, 별도

# 접수 직후에는 원문이나 재무제표가 아직 안 올라왔을 수 있다.
# 접수하고 이만큼 지난 뒤에도 없을 때만 "없음"으로 확정한다.
SETTLE = timedelta(days=7)


class CompanyNotFound(Exception):
    pass


@dataclass(frozen=True)
class Company:
    corp_code: str
    name: str
    stock_code: str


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


def now() -> datetime:
    return datetime.now().astimezone()


def write_atomic(path: Path, data: bytes) -> None:
    """임시 파일에 다 쓴 뒤 이름을 바꾼다. 끊긴 파일이 정상 파일로 남지 않는다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".part")
    temp.write_bytes(data)
    os.replace(temp, path)


def write_json(path: Path, data: dict) -> None:
    write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def find_company(client: DartClient, data_dir: Path, query: str) -> Company:
    """종목코드나 회사명으로 상장사를 찾는다. 못 찾으면 목록을 새로 받아 한 번 더 본다."""
    cache = data_dir / "corp_code.zip"
    fresh = not cache.exists()
    if fresh:
        write_atomic(cache, client.get_zip("corpCode.xml"))
    found = _search_companies(cache, query)
    if not found and not fresh:
        write_atomic(cache, client.get_zip("corpCode.xml"))
        found = _search_companies(cache, query)
    if not found:
        raise CompanyNotFound(f"'{query}'에 맞는 상장사가 없습니다.")
    if len(found) > 1:
        names = ", ".join(f"{c.name}({c.stock_code})" for c in found)
        raise CompanyNotFound(f"여러 회사가 있습니다. 종목코드로 골라 주세요: {names}")
    return found[0]


def _search_companies(cache: Path, query: str) -> list[Company]:
    with zipfile.ZipFile(cache) as archive:
        root = etree.fromstring(archive.read(archive.namelist()[0]))
    query = query.strip()
    companies = [
        Company(
            row.findtext("corp_code").strip(),
            row.findtext("corp_name").strip(),
            (row.findtext("stock_code") or "").strip(),
        )
        for row in root.iter("list")
    ]
    return [c for c in companies if c.stock_code and query in (c.stock_code, c.name)]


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
    query: str,
    years: int = 3,
    today: date | None = None,
    report: Callable[[str], None] = lambda text: None,
) -> SyncResult:
    today = today or date.today()
    company = find_company(client, data_dir, query)
    folder = company_folder(data_dir, company)
    result = SyncResult(company, folder)

    if not (folder / "company.json").exists():
        _, body = client.get_json("company.json", corp_code=company.corp_code)
        write_atomic(folder / "company.json", body)
    result.fiscal_month = fiscal_month(folder)

    result.items = list_filings(client, company, years_before(today, years), today)
    report(f"{company.name}({company.stock_code}) 공시 {len(result.items)}건")
    for item in result.items:
        _sync_filing(client, folder, item, today, result, report)
    _sync_financials(client, folder, company, today, result, report)
    return result


def fiscal_month(folder: Path) -> int:
    return int(read_json(folder / "company.json")["acc_mt"])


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


def _sync_financials(client, folder, company, today, result, report) -> None:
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

    for (year, code), item in sorted(latest.items()):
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


def _archive(path: Path, meta_path: Path) -> None:
    """정정으로 다시 받을 때 예전 응답을 지우지 않고 옮겨 둔다."""
    old = path.parent / "old"
    old.mkdir(exist_ok=True)
    stamp = f"{datetime.fromtimestamp(path.stat().st_mtime):%Y%m%d%H%M%S}"
    for source in (meta_path, path):
        if source.exists():
            os.replace(source, old / f"{stamp}_{source.name}")
