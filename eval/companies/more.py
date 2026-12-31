"""전략을 시험할 새 회사 25곳을 뽑아 공시를 받는다.

uv run python -m eval.companies.more pick     뽑기
uv run python -m eval.companies.more fetch    받기 (OpenDART 약 1,800번 호출, 20분쯤)
uv run python -m eval.companies.more pick --set more10    고칠 때 볼 회사 10곳을 더 뽑기 (more40부터 more110까지와 fetch도 같다)
uv run python -m eval.companies.more pick --set more20    고칠 때 볼 10곳과 다음 확인용 10곳을 더 뽑기 (more30도 같다)

평가 30곳과 예비 회사, 개발과 연습에 쓴 회사는 뺀다. 업종군마다 고칠 때 볼 회사(dev) 1곳과
마지막 확인용 회사(confirm) 1곳을 무작위로 뽑고, 확인용 5곳은 업종군을 무작위로 골라 더한다.
"""

import argparse
import csv
import random
import sys
import time
from pathlib import Path

from eval.companies.choose import HERE, INDUSTRIES, save
from tracer.config import DATA_DIR, load_api_key
from tracer.dart_core.client import DartClient
from tracer.dart_core.companies import CompanyList
from tracer.dart_core.sync import Unsupported
from tracer.pipeline.fetch import fetch_company
from tracer.store.repo import Repo

SEED = 20261230
SETS = ["more25", "more10", "more20", "more30", "more40", "more50", "more60", "more70", "more80", "more90", "more100", "more110"]  # 뽑은 차례
FIELDS = ("use", "stock_code", "name", "market", "industry", "size", "fiscal_month", "statements")
SEEN = {"259630", "290670", "004310", "092440", "005180", "263750", "013580"}


def read(name: str) -> list[dict]:
    with (HERE / name).open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def draw(frame: list[dict], seen: set[str], seed: int = SEED) -> list[dict]:
    rng = random.Random(seed)
    left = {name: [r for r in frame if r["industry"] == name and r["stock_code"] not in seen]
            for name in INDUSTRIES}
    for rows in left.values():
        rng.shuffle(rows)
    chosen = [{**left[name].pop(), "use": use} for name in INDUSTRIES for use in ("dev", "confirm")]
    chosen += [{**left[name].pop(), "use": "confirm"} for name in rng.sample(list(INDUSTRIES), 5)]
    return sorted(chosen, key=lambda r: r["use"] == "confirm")


def pick(name: str) -> int:
    """앞서 뽑은 회사는 모두 뺀다."""
    turn = SETS.index(name)
    used = read("candidates.csv") + read("first_draw.csv")
    for before in SETS[:turn]:
        used += read(f"{before}.csv")
    seen = SEEN | {r["stock_code"] for r in used}
    rows = draw(read("frame.csv"), seen, SEED + turn)
    if name in ("more10", "more40", "more50", "more60", "more70", "more80", "more90", "more100", "more110"):
        rows = [r for r in rows if r["use"] == "dev"]
    if name in ("more20", "more30"):
        rows = rows[: 2 * len(INDUSTRIES)]
    save(HERE / f"{name}.csv", rows, FIELDS)
    for row in rows:
        print(*(row[f] for f in FIELDS))
    return 0


def fetch(bundle: Path, picked: Path) -> int:
    bundle.mkdir(parents=True, exist_ok=True)
    repo = Repo(bundle / "tracer.db")
    client = DartClient(load_api_key(), on_call=repo.log_call)
    companies = CompanyList(bundle)
    companies.refresh(client)
    try:
        for n, row in enumerate(read(picked.name), 1):
            started = time.monotonic()
            try:
                result = fetch_company(repo, client, bundle, companies.get(row["stock_code"]))
            except Unsupported as error:
                print(n, row["name"], "받지 못함:", error, flush=True)
                continue
            print(n, row["name"], f"{result.filings}건 {time.monotonic() - started:.0f}초", flush=True)
    finally:
        client.close()
        repo.close()
    print(f"OpenDART 호출 {client.calls:,}번")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("pick", "fetch"))
    parser.add_argument("--set", choices=SETS, default=SETS[0])
    args = parser.parse_args()
    if args.step == "pick":
        sys.exit(pick(args.set))
    sys.exit(fetch(DATA_DIR / args.set, HERE / f"{args.set}.csv"))
