"""시험할 회사, 초안의 길이, 문장마다 쓸 공시의 자리를 추첨한다. 규칙은 README.md에 있다.

uv run python -m eval.random20.draw companies    회사를 줄 세운다. 이미 뽑았으면 거절한다
uv run python -m eval.random20.draw fetch        앞에서부터 20곳의 공시를 받는다
uv run python -m eval.random20.draw slots        문장과 질문의 자리를 뽑는다. 이미 뽑았으면 거절한다
"""

import argparse
import csv
import hashlib
import json
import random
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

from eval.companies.choose import save
from eval.companies.more import SEEN, SETS, read
from tracer.config import DATA_DIR, load_api_key
from tracer.dart_core.client import DartClient
from tracer.dart_core.companies import CompanyList
from tracer.dart_core.sync import Unsupported
from tracer.pipeline.fetch import fetch_company
from tracer.store.repo import Repo

HERE = Path(__file__).parent
FOLDER = DATA_DIR / "random20"
SEED = 20270101
AS_OF = "20270101"
COUNT = 20
LENGTHS = [5] * 7 + [10] * 7 + [20] * 6
GOALS = ["공시와 일치"] * 110 + ["숫자가 다름"] * 35 + ["공시와 반대"] * 35 + ["공시에 근거 없음"] * 25 + ["의견"] * 20
MONEY_SHARE = 0.4  # 공시와 일치하는 문장 가운데 재무 숫자를 말하는 몫
SPOTS = 5

ACCOUNTS = ["매출액"] * 2 + ["영업이익"] * 2 + ["당기순이익"] * 2 + [
    "매출원가", "매출총이익", "판매비와관리비", "자산총계", "부채총계", "자본총계"]
WAYS = ["금액"] * 3 + ["증감률"] * 2 + ["비율"] + ["늘고 줄거나 흑자와 적자"]
PERIODS = ["최근 분기 석 달"] * 2 + ["최근 누적"] * 2 + ["직전 사업연도"] * 2 + ["그 앞 사업연도", "바로 앞 분기"]
MONEY_MISTAKES = ["전년 값을 씀", "누적과 석 달을 바꿔 씀", "연결과 별도를 바꿔 씀", "단위를 틀림", "숫자를 바꿔 적음",
                  "방향을 거꾸로 적음", "다른 항목의 값을 씀"]
FACT_MISTAKES = ["수량이나 비율을 바꿈", "날짜나 기간을 바꿈", "대상이나 이름을 바꿈", "방향이나 상태를 거꾸로 적음",
                 "예전 값을 씀", "순위나 범위를 바꿈"]
# (이름, 목차, 몫). 주요사항보고서는 목차가 회사마다 달라 따로 둔다
PARTS = [
    ("사업", r"^II\. ", 4), ("개요", r"^I\. ", 1), ("재무 주석과 배당", r"^III\. .*(주석|배당|자금조달|기타 재무)", 2),
    ("이사회", r"^VI\. ", 1), ("주주", r"^VII\. ", 1), ("임직원", r"^VIII\. ", 1), ("그 밖", r"^(IX|X|XI)\. ", 1),
    ("주요사항보고서", "", 1),
]


def pool() -> list[str]:
    used = set(SEEN)
    for name in ["candidates.csv", "first_draw.csv", *(f"{s}.csv" for s in SETS)]:
        # 후보 명단에는 뽑히지 않은 예비 회사도 있다. 공시를 본 적이 없어 빼지 않는다
        used |= {r["stock_code"] for r in read("bundle.csv" if name == "candidates.csv" else name)}
    with closing(sqlite3.connect(DATA_DIR / "tracer.db")) as db:
        used |= {code for (code,) in db.execute("SELECT stock_code FROM company")}
    return sorted({r["stock_code"] for r in read("frame.csv")} - used)


def companies() -> int:
    path = HERE / "order.json"
    left = pool()
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / "pool.txt").write_text("\n".join(left), encoding="utf-8")
    order = list(left)
    random.Random(SEED).shuffle(order)
    about = {"seed": SEED, "pool": len(left), "pool_sha256": hashlib.sha256("\n".join(left).encode()).hexdigest(),
             "order": order[: 2 * COUNT]}
    with path.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(about, file, ensure_ascii=False, indent=1)
    print(f"{len(left):,}곳에서 줄을 세웠습니다")
    return 0


def fetch() -> int:
    frame = {r["stock_code"]: r for r in read("frame.csv")}
    order = json.loads((HERE / "order.json").read_text(encoding="utf-8"))["order"]
    repo = Repo(FOLDER / "tracer.db")
    client = DartClient(load_api_key(), on_call=repo.log_call)
    listed = CompanyList(FOLDER)
    listed.refresh(client)
    rows, skipped = [], []
    try:
        for code in order:
            if len(rows) == COUNT:
                break
            started = time.monotonic()
            try:
                result = fetch_company(repo, client, FOLDER, listed.get(code))
            except Unsupported as error:
                skipped.append({"stock_code": code, "why": f"{error}"})
                print(code, "받지 못함:", error, flush=True)
                continue
            rows.append({**frame[code], "filings": result.filings})
            print(len(rows), frame[code]["name"], f"{result.filings}건 {time.monotonic() - started:.0f}초", flush=True)
    finally:
        client.close()
        repo.close()
    lengths = list(LENGTHS)
    random.Random(f"{SEED}-lengths").shuffle(lengths)
    for row, length in zip(rows, lengths, strict=True):
        row["sentences"] = length
    save(HERE / "companies.csv", rows,
         ("stock_code", "name", "market", "industry", "size", "fiscal_month", "statements", "filings", "sentences"))
    (HERE / "skipped.json").write_text(json.dumps(skipped, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"OpenDART 호출 {client.calls:,}번, 바꾼 회사 {len(skipped)}곳")
    return 0


def spots(db, rng: random.Random, code: str, count: int) -> list[str]:
    """쓸 만한지는 보지 않고 자리만 뽑는다. 표는 통째로, 문단은 하나씩이다."""
    filings = db.execute(
        "SELECT rcept_no, kind, category FROM filing WHERE stock_code = ? AND rcept_date <= ? AND withdrawn = 0"
        " AND rcept_no IN (SELECT rcept_no FROM span) ORDER BY rcept_no DESC", (code, AS_OF)).fetchall()
    regular = [r for r, kind, _ in filings if kind]
    yearly = next((r for r, kind, _ in filings if kind == "사업보고서"), regular[0])
    events = [r for r, kind, _ in filings if not kind]
    found: list[str] = []
    while len(found) < count:
        name, toc, _ = rng.choices(PARTS, [p[2] for p in PARTS])[0]
        if name == "주요사항보고서":
            if not events:
                continue
            filing, toc = rng.choice(events), ""
        else:
            filing = rng.choices([regular[0], yearly, rng.choice(regular)], [60, 25, 15])[0]
        by: dict[str, list[str]] = {}
        for span, place in db.execute(
            "SELECT span_id, COALESCE(toc_path, '') FROM span WHERE rcept_no = ? AND kind IN ('문단', '표')"
            " AND length(text) >= 30 ORDER BY rowid", (filing,)):
            if re.search(toc, place):
                by.setdefault(place, []).append(span)
        if not by:
            continue
        span = rng.choice(by[rng.choice(sorted(by))])  # 긴 주석이 몰리지 않게 목차를 먼저 고른다
        if span not in found:
            found.append(span)
    return found


def money(rng: random.Random) -> dict:
    account = rng.choice(ACCOUNTS)
    return {"account": account, "way": rng.choice(WAYS), "period": rng.choice(PERIODS)}


def slots() -> int:
    rows = list(csv.DictReader((HERE / "companies.csv").open(encoding="utf-8-sig", newline="")))
    goals = list(GOALS)
    random.Random(f"{SEED}-goals").shuffle(goals)
    sentences, questions = [], []
    with closing(sqlite3.connect(FOLDER / "tracer.db")) as db:
        for n, row in enumerate(rows, 1):
            code, rng = row["stock_code"], random.Random(f"{SEED}-{row['stock_code']}")
            for k in range(int(row["sentences"])):
                goal = goals.pop()
                slot = {"id": f"R{n:02}-{k + 1:02}", "stock_code": code, "goal": goal}
                if goal == "숫자가 다름" or goal == "공시와 일치" and rng.random() < MONEY_SHARE:
                    slot |= {"money": [money(rng) for _ in range(3)]}
                else:
                    slot |= {"spots": spots(db, rng, code, SPOTS)}
                if goal in ("숫자가 다름", "공시와 반대"):
                    mistakes = list(MONEY_MISTAKES if goal == "숫자가 다름" else FACT_MISTAKES)
                    rng.shuffle(mistakes)
                    slot["mistakes"] = mistakes[:3]
                sentences.append(slot)
            questions += [
                {"id": f"Q{n:02}-1", "stock_code": code, "kind": "수치", "money": [money(rng) for _ in range(3)]},
                {"id": f"Q{n:02}-2", "stock_code": code, "kind": "글", "spots": spots(db, rng, code, SPOTS)},
                {"id": f"Q{n:02}-3", "stock_code": code, "kind": "없음", "spots": spots(db, rng, code, SPOTS)},
            ]
    with (HERE / "slots.json").open("x", encoding="utf-8", newline="\n") as file:
        json.dump({"seed": SEED, "sentences": sentences, "questions": questions}, file, ensure_ascii=False, indent=1)
    print(f"문장 {len(sentences)}개, 질문 {len(questions)}개의 자리를 뽑았습니다")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("companies", "fetch", "slots"))
    sys.exit({"companies": companies, "fetch": fetch, "slots": slots}[parser.parse_args().step]())
