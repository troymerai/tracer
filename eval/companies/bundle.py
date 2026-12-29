"""평가 기업 30곳의 공시를 받고, 받은 묶음을 기록해 고정한다.

uv run python -m eval.companies.bundle fetch    받기 (OpenDART 약 2,100번 호출, 20분쯤)
uv run python -m eval.companies.bundle check    받은 뒤로 바뀐 것이 없는지 보기

평소 쓰는 자료와 섞이지 않게 data/eval30에 따로 둔다.
"""

import argparse
import csv
import hashlib
import sys
import time
from collections import defaultdict
from datetime import date

from eval.companies.choose import ALL_MINIMUM, HERE, enough, save
from tracer.config import DATA_DIR, load_api_key
from tracer.dart_core.client import DartClient
from tracer.dart_core.companies import CompanyList
from tracer.dart_core.sync import Unsupported
from tracer.pipeline.fetch import fetch_company
from tracer.store.repo import Repo

BUNDLE = DATA_DIR / "eval30"
COMPANY_FIELDS = (
    "use", "stock_code", "name", "market", "industry", "size", "fiscal_month", "statements",
    "filings", "replaced", "reason", "notes",
)
FILING_FIELDS = ("stock_code", "rcept_no", "report_name", "rcept_date", "sha256")


def cells() -> list[list[dict]]:
    """칸마다 [뽑은 회사, 예비 1, 예비 2, 예비 3]"""
    with (HERE / "candidates.csv").open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    found = defaultdict(list)
    for row in rows:
        found[row["industry"], row["size"]].append(row)
    return list(found.values())


def fetch() -> int:
    if date.today() != date(2026, 12, 29) and not (HERE / "bundle.csv").exists():
        print("기준일이 지났습니다. 묶음은 2026-12-29에 받은 것으로 고정합니다.")
        return 1
    BUNDLE.mkdir(parents=True, exist_ok=True)
    repo = Repo(BUNDLE / "tracer.db")
    client = DartClient(load_api_key(), on_call=repo.log_call)
    companies = CompanyList(BUNDLE)
    companies.refresh(client)
    chosen = [cell[0] for cell in cells()]
    rows = []
    try:
        for n, cell in enumerate(cells()):
            replaced = reason = ""
            for row in cell:
                swapped = [row if i == n else r for i, r in enumerate(chosen)]
                if replaced and not enough(swapped, ALL_MINIMUM):
                    continue
                started = time.monotonic()
                try:
                    result = fetch_company(repo, client, BUNDLE, companies.get(row["stock_code"]))
                except Unsupported as error:
                    print(row["name"], "바꿈:", error, flush=True)
                    replaced, reason = replaced or row["name"], reason or str(error)
                    continue
                chosen = swapped
                rows.append({
                    **row, "use": cell[0]["use"], "filings": result.filings,
                    "replaced": replaced, "reason": reason, "notes": " / ".join(result.notes),
                })
                print(f"{n + 1}/30 {row['name']} {result.filings}건 {time.monotonic() - started:.0f}초",
                      *result.notes, flush=True)
                break
            else:
                raise SystemExit(f"{cell[0]['name']} 칸에 쓸 수 있는 회사가 없습니다")
    finally:
        client.close()
        repo.close()
    save(HERE / "bundle.csv", rows, COMPANY_FIELDS)
    save(HERE / "bundle_filings.csv", filings(), FILING_FIELDS)
    print(f"OpenDART 호출 {client.calls:,}번")
    return 0


def filings() -> list[dict]:
    """받은 공시와 원문 파일의 지문"""
    repo = Repo(BUNDLE / "tracer.db")
    try:
        rows = []
        for code in sorted(repo.stock_codes()):
            [folder] = (BUNDLE / "raw").glob(f"{code}_*")
            for rcept_no, _, name, day, _ in repo.company_filings(code):
                path = folder / rcept_no / "document.zip"
                digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""
                rows.append({"stock_code": code, "rcept_no": rcept_no, "report_name": name,
                             "rcept_date": day, "sha256": digest})
        return rows
    finally:
        repo.close()


def check() -> int:
    with (HERE / "bundle_filings.csv").open(encoding="utf-8-sig", newline="") as file:
        saved = list(csv.DictReader(file))
    same = saved == filings()
    print(f"공시 {len(saved):,}건, " + ("그대로입니다" if same else "받은 뒤에 바뀌었습니다"))
    return 0 if same else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("fetch", "check"))
    sys.exit({"fetch": fetch, "check": check}[parser.parse_args().step]())
