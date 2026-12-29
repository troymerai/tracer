"""평가 기업 30곳을 고른다. 규칙은 같은 폴더의 README.md에 있다.

uv run python -m eval.companies.choose frame    모집단 만들기 (OpenDART 약 3,000번 호출)
uv run python -m eval.companies.choose pick     시드로 뽑기 (인터넷 없이)
"""

import argparse
import csv
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from tracer.config import DATA_DIR, load_api_key
from tracer.dart_core.client import DartClient, NoData
from tracer.dart_core.sync import write_atomic, years_before
from tracer.dart_core.versions import parse_report_name
from tracer.store.repo import Repo

HERE = Path(__file__).parent
CACHE = DATA_DIR / "frame"
AS_OF = date(2026, 12, 29)
SIZE_YEAR = 2025
SEED = 20261229

DEVELOPMENT = {"259630", "290670", "004310", "092440", "005180", "263750", "013580"}
FINANCE = {"64", "65", "66"}
INDUSTRIES = {
    "식품/섬유": range(10, 16),
    "화학/소재": (*range(16, 21), 22, 23),
    "의약/연구개발": (21, 70),
    "금속": (24, 25),
    "전자부품/통신장비": (26,),
    "정밀/전기장비": (27, 28),
    "기계/운송장비/기타 제조": range(29, 35),
    "건설/에너지/운송": (*range(35, 43), *range(49, 53)),
    "정보통신": range(58, 64),
    "유통/서비스/그 밖": (*range(1, 9), 45, 46, 47, 55, 56, 68, *range(71, 77), *range(84, 100)),
}
GROUP_OF = {f"{code:02d}": name for name, codes in INDUSTRIES.items() for code in codes}
SIZES = ("대", "중", "소")
FIELDS = (
    "corp_code", "stock_code", "name", "market", "industry_code", "industry", "size",
    "assets", "fiscal_month", "statements", "corrections",
)


# 모집단


def collect_reports(client: DartClient) -> list[dict]:
    """3년 동안 상장사가 낸 정기보고서 목록. 회사를 정하지 않으면 석 달씩만 물을 수 있다."""
    path = CACHE / "reports.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    items = {}
    start = years_before(AS_OF, 3) + timedelta(days=1)
    while start <= AS_OF:
        end = min(start + timedelta(days=88), AS_OF)
        for market in ("Y", "K"):
            page = pages = 1
            while page <= pages:
                try:
                    data, _ = client.get_json(
                        "list.json", bgn_de=f"{start:%Y%m%d}", end_de=f"{end:%Y%m%d}",
                        last_reprt_at="N", pblntf_ty="A", corp_cls=market,
                        page_no=page, page_count=100,
                    )
                except NoData:
                    break
                items.update((row["rcept_no"], row) for row in data["list"])
                pages = int(data["total_page"])
                page += 1
        print(f"{start} ~ {end} 누적 {len(items):,}건")
        start = end + timedelta(days=1)
    rows = [items[key] for key in sorted(items)]
    write_atomic(path, json.dumps(rows, ensure_ascii=False).encode("utf-8"))
    return rows


def steady_filers(rows: list[dict]) -> dict[str, dict]:
    """최근 3년 사업보고서를 해마다, 같은 결산월로 낸 회사. 그보다 오래된 보고서의 정정은 보지 않는다."""
    annual, corrected, names = defaultdict(set), Counter(), {}
    for row in rows:
        name = parse_report_name(row["report_nm"])
        corp = row["corp_code"]
        if not name.period:
            continue
        names[corp] = row
        if name.kind == "사업보고서":
            annual[corp].add((name.year, name.month))
        if "기재정정" in row["report_nm"]:
            corrected[corp] += 1
    found = {}
    for corp, periods in annual.items():
        year, month = max(periods)
        recent = {period for period in periods if period > (year - 3, month)}
        if recent == {(year - i, month) for i in range(3)}:
            found[corp] = {
                "stock_code": names[corp]["stock_code"].strip(),
                "fiscal_month": month,
                "corrections": corrected[corp],
            }
    return found


def company_info(client: DartClient, corp: str) -> dict:
    path = CACHE / "company" / f"{corp}.json"
    if not path.exists():
        write_atomic(path, client.get_json("company.json", corp_code=corp)[1])
    return json.loads(path.read_text(encoding="utf-8"))


def total_assets(client: DartClient, corps: list[str]) -> dict[str, dict[str, int]]:
    """회사별 {CFS나 OFS: 자산총계}. 100곳씩 물으면 HTTP 302로 실패하는 묶음이 있어 50곳씩 묻는다."""
    found: dict[str, dict[str, int]] = defaultdict(dict)
    for i in range(0, len(corps), 50):
        codes = ",".join(corps[i : i + 50])
        path = CACHE / "assets" / f"{hashlib.sha256(codes.encode()).hexdigest()[:16]}.json"
        if not path.exists():
            _, body = client.get_json(
                "fnlttMultiAcnt.json", corp_code=codes,
                bsns_year=SIZE_YEAR, reprt_code="11011",
            )
            write_atomic(path, body)
        for row in json.loads(path.read_text(encoding="utf-8"))["list"]:
            amount = re.sub(r"[,\s]", "", row["thstrm_amount"])
            if row["account_nm"] == "자산총계" and row.get("currency", "KRW") == "KRW":
                if re.fullmatch(r"\d+", amount):
                    found[row["corp_code"]][row["fs_div"]] = int(amount)
    return found


def make_frame() -> int:
    repo = Repo(DATA_DIR / "tracer.db")
    client = DartClient(load_api_key(), on_call=repo.log_call)
    left = Counter()
    try:
        reports = collect_reports(client)
        left["정기보고서를 낸 상장사"] = len({r["corp_code"] for r in reports})
        filers = steady_filers(reports)
        left["3년 연속 같은 결산월"] = len(filers)
        rows = []
        for n, (corp, filer) in enumerate(sorted(filers.items()), 1):
            info = company_info(client, corp)
            rows.append({"corp_code": corp, "name": info["stock_name"], **filer,
                         "market": info["corp_cls"], "industry_code": info["induty_code"].strip()})
            if n % 500 == 0:
                print(f"회사 정보 {n:,}/{len(filers):,}")
        rules = (
            ("지금도 상장", lambda r: r["market"] in "YK"),
            ("금융업 제외", lambda r: r["industry_code"][:2] not in FINANCE),
            ("외국 기업 제외", lambda r: not r["stock_code"].startswith("9")),
            ("개발에 쓴 회사 제외", lambda r: r["stock_code"] not in DEVELOPMENT),
        )
        for title, rule in rules:
            rows = [r for r in rows if rule(r)]
            left[title] = len(rows)
        assets = total_assets(client, [r["corp_code"] for r in rows])
    finally:
        client.close()
        repo.close()
    rows = [r for r in rows if assets.get(r["corp_code"])]
    left["자산총계 있음"] = len(rows)

    for row in rows:
        amounts = assets[row["corp_code"]]
        row["statements"] = "연결" if "CFS" in amounts else "별도만"
        row["assets"] = amounts.get("CFS", amounts.get("OFS"))
        row["market"] = {"Y": "코스피", "K": "코스닥"}[row["market"]]
        row["industry"] = GROUP_OF[row["industry_code"][:2]]
    rows.sort(key=lambda r: (-r["assets"], r["corp_code"]))
    for rank, row in enumerate(rows):
        row["size"] = SIZES[rank * 3 // len(rows)]
    rows.sort(key=lambda r: r["corp_code"])
    save(HERE / "frame.csv", rows, FIELDS)
    for title, count in left.items():
        print(f"{title}: {count:,}")
    print(f"OpenDART 호출 {client.calls:,}번")
    print_counts(rows)
    return 0


def print_counts(rows: list[dict]) -> None:
    cells = Counter((r["industry"], r["size"]) for r in rows)
    for industry in INDUSTRIES:
        print(f"{industry}: " + ", ".join(f"{s} {cells[industry, s]}" for s in SIZES))
    for field in ("market", "statements"):
        print(dict(Counter(r[field] for r in rows)))
    print("결산월", dict(sorted(Counter(int(r["fiscal_month"]) for r in rows).items())))
    print("기재정정 있음", sum(int(r["corrections"]) > 0 for r in rows))


# 뽑기


def counts(rows: list[dict]) -> dict[str, int]:
    return {
        "코스피": sum(r["market"] == "코스피" for r in rows),
        "코스닥": sum(r["market"] == "코스닥" for r in rows),
        "12월 아님": sum(r["fiscal_month"] != "12" for r in rows),
        "별도만": sum(r["statements"] == "별도만" for r in rows),
        "정정 있음": sum(r["corrections"] != "0" for r in rows),
        "정정 없음": sum(r["corrections"] == "0" for r in rows),
        **{size: sum(r["size"] == size for r in rows) for size in SIZES},
    }


ALL_MINIMUM = {
    "코스피": 12, "코스닥": 12, "12월 아님": 3, "별도만": 6, "정정 있음": 10, "정정 없음": 10,
}
FIRST_MINIMUM = {
    "코스피": 4, "코스닥": 4, "12월 아님": 1, "별도만": 2, "정정 있음": 3, "정정 없음": 3,
    "대": 3, "중": 3, "소": 3,
}


def enough(rows: list[dict], minimum: dict[str, int]) -> bool:
    have = counts(rows)
    return all(have[name] >= least for name, least in minimum.items())


def draw(frame: list[dict], seed: int = SEED) -> tuple[list[dict], int, int]:
    """(뽑은 회사와 예비 회사, 30곳을 다시 뽑은 횟수, 10곳을 다시 뽑은 횟수)"""
    rng = random.Random(seed)
    cells = defaultdict(list)
    for row in sorted(frame, key=lambda r: r["corp_code"]):
        cells[row["industry"], row["size"]].append(row)
    order = [(industry, size) for industry in INDUSTRIES for size in SIZES]

    tries = 1
    while not enough(chosen := [rng.choice(cells[cell]) for cell in order], ALL_MINIMUM):
        tries += 1
    by_industry = [chosen[i : i + 3] for i in range(0, len(chosen), 3)]
    first_tries = 1
    while not enough(first := [rng.choice(three) for three in by_industry], FIRST_MINIMUM):
        first_tries += 1

    early = {r["corp_code"] for r in first}

    def can_replace(old: dict, new: dict) -> bool:
        def swap(rows):
            return [new if r is old else r for r in rows]

        return enough(swap(chosen), ALL_MINIMUM) and enough(swap(first), FIRST_MINIMUM)

    result = []
    for cell, row in zip(order, chosen):
        rest = [r for r in cells[cell] if r is not row]
        rng.shuffle(rest)
        use = "6월" if row["corp_code"] in early else "8월"
        result.append({**row, "use": use})
        spare = [r for r in rest if can_replace(row, r)] or rest
        result += [{**r, "use": f"예비 {n}"} for n, r in enumerate(spare[:3], 1)]
    return result, tries, first_tries


def pick() -> int:
    with (HERE / "frame.csv").open(encoding="utf-8-sig", newline="") as file:
        frame = list(csv.DictReader(file))
    rows, tries, first_tries = draw(frame)
    save(HERE / "candidates.csv", rows, ("use", *FIELDS))
    chosen = [r for r in rows if not r["use"].startswith("예비")]
    print(f"모집단 {len(frame):,}곳, 시드 {SEED}, 30곳은 {tries}번째, 10곳은 {first_tries}번째 묶음")
    print("30곳", counts(chosen))
    print("6월 10곳", counts([r for r in chosen if r["use"] == "6월"]))
    return 0


def save(path: Path, rows: list[dict], fields) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("frame", "pick"))
    sys.exit({"frame": make_frame, "pick": pick}[parser.parse_args().step]())
