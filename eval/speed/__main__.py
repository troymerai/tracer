"""Tracer를 화면과 같은 길로 불러 걸린 시간을 잰다.

    uv run python -m eval.speed run 이름                     지금 폴더의 코드
    uv run python -m eval.speed run 이름 --code c12503f      그 커밋의 코드 (고치기 전을 다시 잴 때)
    uv run python -m eval.speed fetch 이름                   처음 보는 회사의 공시를 받는 시간 (모델은 쓰지 않는다)
    uv run python -m eval.speed show 이름 [이름 ...]          잰 것을 나란히 본다

로컬 Qwen이 켜져 있어야 하고, 다른 일이 돌고 있지 않을 때 잰다. 저장된 답은 쓰지 않는다.
서버를 새로 띄워 첫 번째로 부탁한 것은 "처음"으로 따로 센다. 잰 것은 data/speed/에 남는다.
"""

import argparse
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from eval.speed import client, work
from eval.speed.tally import add, covered, from_buckets, summary
from tracer.config import DATA_DIR, ROOT, load_api_key

FOLDER = DATA_DIR / "speed"
PORT = 8650
MODEL = "qwen3.5-9b"


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m eval.speed", description="걸린 시간을 잰다")
    commands = parser.add_subparsers(dest="command", required=True)
    run_ = commands.add_parser("run")
    run_.add_argument("name")
    run_.add_argument("--code", default="", help="커밋이나 src 폴더. 없으면 지금 폴더의 코드")
    run_.add_argument("--times", type=int, default=5)
    run_.add_argument("--only", choices=["draft", "short", "chat"], help="그것만 잰다. short는 5문장과 7문장 초안")
    run_.add_argument("--model", default=MODEL)
    run_.add_argument("--wait", type=float, default=5, help="회사를 고르고 단추를 누를 때까지의 초")
    fetch_ = commands.add_parser("fetch")
    fetch_.add_argument("name")
    fetch_.add_argument("--code", default="")
    fetch_.add_argument("--times", type=int, default=2)
    show_ = commands.add_parser("show")
    show_.add_argument("names", nargs="+")
    args = parser.parse_args()
    if args.command == "run":
        measure(args)
        show([args.name])
    elif args.command == "fetch":
        measure_fetch(args)
        show([args.name])
    else:
        show(args.names)


def new_file(name: str) -> Path:
    path = FOLDER / f"{name}.json"
    if path.exists():
        raise SystemExit(f"{path}가 이미 있습니다. 다른 이름을 쓰세요.")
    return path


def save(path: Path, args, **rows) -> None:
    result = {"name": args.name, "when": f"{datetime.now():%Y-%m-%d %H:%M}", "code": version(args.code), **rows}
    FOLDER.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


def measure_fetch(args) -> None:
    """빈 폴더에 새로 받는다. 받은 것은 재고 나서 지운다."""
    path, rows = new_file(args.name), []
    with code_folder(args.code) as source:
        for code in work.FETCHED * args.times:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
                shutil.copy2(DATA_DIR / "corp_code.zip", folder)
                with server(source, Path(folder), {"DART_API_KEY": load_api_key()}) as tracer:
                    rows.append(tracer.fetch(code))
                with closing(sqlite3.connect(Path(folder) / "tracer.db")) as db:
                    rows[-1]["calls"] = db.execute("SELECT count(*) FROM api_call").fetchone()[0]
            print(code, f"{rows[-1]['done']:.1f}초", flush=True)
    save(path, args, fetches=rows)


def measure(args) -> None:
    path = new_file(args.name)
    drafts, chats = [], []
    with code_folder(args.code) as source:
        if args.only != "chat":
            # 초안마다 서버를 새로 띄워 처음 여는 시간을 함께 잰다
            for draft in work.short() if args.only == "short" else work.drafts():
                with server(source, DATA_DIR) as tracer:
                    tracer.choose(draft.stock_code, args.wait)
                    for time_ in range(args.times + 1):
                        drafts.append({**tracer.check(draft, args.model), "cold": time_ == 0})
                        print(draft.name, f"{drafts[-1]['first']:.1f}초, {drafts[-1]['done']:.1f}초", flush=True)
        if args.only not in ("draft", "short"):
            for folder, asked in work.questions():
                with server(source, folder) as tracer:
                    seen = set()
                    for time_ in range(max(1, args.times // 2)):
                        for q in asked:
                            if q.stock_code not in seen:
                                tracer.choose(q.stock_code, args.wait)
                            chats.append({**tracer.ask(q, args.model), "cold": q.stock_code not in seen})
                            seen.add(q.stock_code)
                print(f"채팅 {asked[0].kind} 질문 {len(asked)}개를 잼", flush=True)
    save(path, args, model=args.model, server=client.settings(), drafts=drafts, chats=chats)


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], capture_output=True, check=True, cwd=ROOT).stdout


def version(commit: str) -> str:
    if commit and Path(commit).is_dir():
        return f"{Path(commit).resolve().parent.name} 폴더"
    if commit:
        return git("rev-parse", "--short", commit).decode().strip()
    changed = git("status", "--porcelain", "--", "src").decode().strip()
    return git("rev-parse", "--short", "HEAD").decode().strip() + (" + 고친 것" if changed else "")


@contextmanager
def code_folder(commit: str):
    """그 커밋의 src를 잠깐 풀어 둔다. 지금 폴더는 건드리지 않는다."""
    if not commit or Path(commit).is_dir():
        yield Path(commit).resolve() if commit else ROOT / "src"
        return
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        with tarfile.open(fileobj=io.BytesIO(git("archive", commit, "src"))) as tar:
            tar.extractall(folder, filter="data")
        yield Path(folder) / "src"


@contextmanager
def server(source: Path, data_dir: Path, more: dict[str, str] | None = None, port: int = PORT):
    env = {**os.environ, "PYTHONPATH": str(source), "PYTHONUTF8": "1", **(more or {})}
    # 풀어 둔 예전 코드는 .env를 제 옆에서 찾는다. 주소와 모델 이름은 기본값을 쓰므로 없어도 된다
    script = Path(__file__).with_name("serve.py")
    process = subprocess.Popen([sys.executable, str(script), str(data_dir), str(port)], env=env, cwd=source)
    tracer = client.Tracer(port)
    try:
        until = time.monotonic() + 60
        while not tracer.ready():
            if process.poll() is not None or time.monotonic() > until:
                raise SystemExit("Tracer 서버를 띄우지 못했습니다.")
            time.sleep(0.2)
        yield tracer
    finally:
        process.terminate()
        process.wait(30)


def show(names: list[str]) -> None:
    runs = [json.loads((FOLDER / f"{n}.json").read_text(encoding="utf-8")) for n in names]
    for run in runs:
        print(f"\n## {run['name']} ({run['when']}, 코드 {run['code']})")
        if "fetches" in run:
            show_fetch(run["fetches"])
            continue
        print("모델 서버:", ", ".join(f"{k}={v}" for k, v in run["server"].items()))
        if missing := {m for d in run["drafts"] for m in d.get("missing", [])}:
            print("재지 못한 단계:", ", ".join(missing))
        for title, rows in groups(run).items():
            print(f"\n{title} ({len(rows)}번)")
            print(line("첫 결과까지", [r["first"] for r in rows]))
            if all(r.get("half") for r in rows):
                print(line("절반이 보일 때까지", [r["half"] for r in rows]))
            print(line("모두 끝날 때까지", [r["done"] for r in rows]))
        warm = [d for d in run["drafts"] if not d["cold"]]
        if warm:
            print("\n초안 대조의 단계 (한 번 부를 때, 처음 것은 뺌)")
            stages(warm)
        written = [c for c in run["chats"] if not c["cold"] and c["name"] == "글"]
        if written:
            print("\n글로 답하는 채팅의 단계")
            stages(written)


def show_fetch(rows: list[dict]) -> None:
    print(line("공시 받기 전체", [r["done"] for r in rows]))
    for name in dict.fromkeys(name for r in rows for name in r["steps"]):
        print(line(f"  {name}", [r["steps"].get(name, 0) for r in rows]))
    print("  오픈다트를 부른 횟수", ", ".join(str(r["calls"]) for r in rows))


def groups(run: dict) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {}
    for d in run["drafts"]:
        found.setdefault(f"초안 {d['name'].split()[0]}" + (", 처음" if d["cold"] else ""), []).append(d)
    for c in run["chats"]:
        found.setdefault(f"채팅 {c['name']}" + (", 처음" if c["cold"] else ""), []).append(c)
    return found


def stages(rows: list[dict]) -> None:
    by: dict[str, list[float]] = {}
    busy: dict[str, float] = {}
    for row in rows:
        spans: dict[str, list] = {}
        for name, a, b in row["stages"]:
            by.setdefault(name, []).append(b - a)
            spans.setdefault(name, []).append((a, b))
        for name, places in spans.items():
            busy[name] = busy.get(name, 0) + covered(places)
    whole = sum(r["done"] for r in rows)
    for name, values in sorted(by.items(), key=lambda x: -busy[x[0]]):
        print(line(name, values), f"돌고 있던 시간 {busy[name] / whole:4.0%}")
    total = add([r["model"] for r in rows])
    for name in client.MODEL_TIMES:
        if isinstance(total.get(name), dict) and (p50 := from_buckets(total[name], 0.5)) is not None:
            print(f"  모델 서버, {name:<12} p50 약 {p50:6.2f}초  p95 약 {from_buckets(total[name], 0.95):6.2f}초")
    print("  모델 서버,", ", ".join(f"{k} {total.get(k, 0) / len(rows):,.0f}" for k in client.MODEL_COUNTS), "(한 번에)")


def line(name: str, values: list[float]) -> str:
    s = summary(values)
    return f"  {name:<18} p50 {s['p50']:7.2f}초  p95 {s['p95']:7.2f}초  평균 {s['mean']:7.2f}초  {s['n']}개"


if __name__ == "__main__":
    main()
