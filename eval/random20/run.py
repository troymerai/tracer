"""고정한 초안을 Tracer에 대조하게 하고 시간과 판정을 남긴다. 화면과 같은 길로 부른다.

uv run python -m eval.random20.run qwen        로컬 Qwen. 고치기 전과 후를 초안마다 3번씩, 순서를 섞어 돌린다
uv run python -m eval.random20.run gateway     학교 게이트웨이의 GPT로 지금 버전을 한 번 돌린다
uv run python -m eval.random20.run questions --model qwen3.5-9b    질문 60개를 지금 버전으로 한 번 푼다

도중에 멈추면 다시 불러 이어서 한다. 결과는 data/random20/runs에 남고, 끝난 것은 덮어쓰지 않는다.
Qwen은 VLLM_SERVER_DEV_MODE=1로 켜야 한다. 잴 때마다 모델 서버에 남은 앞선 물음을 비우기 때문이다.
"""

import argparse
import json
import random
import sys
import time
from collections import defaultdict
from datetime import datetime
from urllib.request import ProxyHandler, Request, build_opener

from eval.random20.draw import AS_OF, FOLDER, HERE, SEED
from eval.random20.freeze import changed
from eval.speed import client
from eval.speed.__main__ import PORT, code_folder, server
from eval.speed.work import Draft
from tracer.config import read_setting
from tracer.llm.models import GATEWAY

RUNS = FOLDER / "runs"
CODES = {"전": "d558c19", "후": "055ac02"}
QWEN = "qwen3.5-9b"
TIMES = 3
WAIT = 6  # 회사를 고르고 단추를 누를 때까지의 초
MOST_CREDITS = 250
_open = build_opener(ProxyHandler({})).open


def drafts() -> list[Draft]:
    rows = json.loads((HERE / "drafts.json").read_text(encoding="utf-8"))
    return [Draft(r["id"], r["stock_code"], AS_OF, r["text"]) for r in rows]


def done(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def add(path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps({"at": f"{datetime.now():%Y-%m-%d %H:%M:%S}", **row}, ensure_ascii=False) + "\n")


def forget() -> None:
    """모델 서버가 기억하는 앞선 물음을 비운다. 그대로 두면 나중에 돌린 쪽이 빨라 보인다."""
    with _open(Request("http://127.0.0.1:8000/reset_prefix_cache", b"", method="POST"), timeout=30) as answer:
        answer.read()


def qwen() -> None:
    path = RUNS / "qwen.jsonl"
    had = {(r["draft"], r["version"], r["time"]) for r in done(path)}
    plan = []
    for time_ in range(1, TIMES + 1):
        order = drafts()
        random.Random(f"{SEED}-run-{time_}").shuffle(order)
        for draft in order:
            versions = list(CODES)
            random.Random(f"{SEED}-run-{time_}-{draft.name}").shuffle(versions)
            plan.append((time_, draft, versions))
    with code_folder(CODES["전"]) as old, code_folder(CODES["후"]) as new:
        with server(old, FOLDER) as before, server(new, FOLDER, port=PORT + 1) as after:
            tracers = {"전": before, "후": after}
            for time_, draft, versions in plan:
                left = [v for v in versions if (draft.name, v, time_) not in had]
                for version in left:
                    tracers[version].choose(draft.stock_code, 0)
                time.sleep(WAIT if left else 0)
                for version in left:
                    tracer = tracers[version]
                    told = tracer.times(draft.text)
                    forget()
                    tracer.verdicts()
                    row = tracer.check(draft, QWEN)
                    add(path, {
                        "draft": draft.name, "version": version, "time": time_, "code": CODES[version],
                        "place": versions.index(version) + 1, "told": told["times"][QWEN],
                        "company": (told["company"] or {}).get("code"), "first": row["first"], "half": row["half"],
                        "done": row["done"], "calls": row["calls"], "stages": row["stages"],
                        "sentences": tracer.verdicts(),
                    })
                    print(time_, draft.name, version, f"{row['done']:.1f}초 (예상: {told['times'][QWEN]})", flush=True)


def credits() -> float:
    url, key = read_setting("NOVA_BASE_URL").rstrip("/") + "/credits/", read_setting("NOVA_API_KEY")
    with _open(Request(url, headers={"Authorization": f"Bearer {key}", "User-Agent": "tracer"}), timeout=30) as answer:
        return json.load(answer)["total"]["used"]


def started(path) -> float:
    """시험을 시작할 때까지 쓴 크레딧. 이어서 할 때도 처음 값을 쓴다."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{credits()}", encoding="utf-8")
    return float(path.read_text(encoding="utf-8"))


def watch(begun: float) -> float:
    spent = credits() - begun
    if spent > MOST_CREDITS:
        raise SystemExit(f"크레딧을 {spent:.0f} 써서 멈춥니다.")
    return spent


def gateway() -> None:
    path, begun = RUNS / "gateway.jsonl", started(RUNS / "credits.txt")
    client.model_metrics = dict  # 로컬 모델 서버의 계기판은 보지 않는다
    had = {r["draft"] for r in done(path)}
    with server(HERE.parents[1] / "src", FOLDER, port=PORT + 2) as tracer:
        for draft in drafts():
            if draft.name in had:
                continue
            tracer.choose(draft.stock_code, WAIT)
            tracer.verdicts()
            row = tracer.check(draft, GATEWAY)
            add(path, {"draft": draft.name, "first": row["first"], "done": row["done"], "calls": row["calls"],
                       "sentences": tracer.verdicts()})
            print(draft.name, f"{row['done']:.1f}초, 지금까지 {watch(begun):.1f}크레딧", flush=True)


def answers(asked: list[dict], llm, rerank) -> list[dict]:
    """품질 채점(eval.quality)과 같은 방법으로 묻고 채점한다."""
    from eval.quality.answers import _question
    from tracer.chat.answer import Company
    from tracer.facts.calc import Calculator
    from tracer.retrieval.search import Searcher, load_chunks
    from tracer.store.repo import Repo

    rows, repo = [], Repo(FOLDER / "tracer.db")
    try:
        for code in dict.fromkeys(q["stock_code"] for q in asked):
            corp, chunks = repo.corp_code(code), defaultdict(list)
            searcher = Searcher(load_chunks(repo, code, AS_OF), rerank=rerank)
            for chunk in searcher.chunks:
                chunks[chunk.span_id].append(chunk)
            company = Company(repo.company_name(corp), repo.latest_period(code, AS_OF))
            for q in asked:
                if q["stock_code"] == code:
                    begun = time.monotonic()
                    row = _question(q, company, Calculator(repo, corp, AS_OF), searcher, chunks, llm)
                    rows.append(row | {"seconds": round(time.monotonic() - begun, 2)})
            print(len(rows), "개 답함", flush=True)
    finally:
        repo.close()
    return rows


def questions(model: str) -> None:
    from tracer.llm.client import LLMClient
    from tracer.llm.models import choose, connect
    from tracer.retrieval.rerank import OFF, connect_reranker

    path = RUNS / f"questions-{model}.json"
    if path.exists():
        raise SystemExit(f"{path}가 이미 있습니다.")
    begun = started(RUNS / "credits.txt") if model == GATEWAY else None
    rerank = connect_reranker()
    if not rerank:
        raise SystemExit(OFF)
    llm = LLMClient(connect(choose(model)), max_calls=600)
    asked = json.loads((HERE / "questions.json").read_text(encoding="utf-8"))
    rows = answers(asked, llm, rerank)
    path.parent.mkdir(parents=True, exist_ok=True)
    about = {"model": model, "tokens": [llm.usage.input_tokens, llm.usage.output_tokens], "calls": llm.usage.calls}
    path.write_text(json.dumps({**about, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(about, f"{watch(begun):.1f}크레딧" if begun is not None else "")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("what", choices=("qwen", "gateway", "questions"))
    parser.add_argument("--model", default=QWEN)
    args = parser.parse_args()
    if found := changed():
        raise SystemExit(f"고정하지 않았거나 고정한 뒤에 바뀌었습니다: {', '.join(found)}")
    {"qwen": qwen, "gateway": gateway, "questions": lambda: questions(args.model)}[args.what]()
