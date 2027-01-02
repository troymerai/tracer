"""명령줄 실행.

tracer sync 259630                         공시 받기
tracer parse 259630                        받은 공시를 문단, 표, 수치로 나누기
tracer unread 259630                       읽지 못한 표 목록
tracer show 259630 영업이익률 2026년3분기    수치 조회
tracer verify 259630 초안.docx              초안 대조
tracer app                                 브라우저 화면. 회사를 고르면 공시도 받는다
tracer trial                               체험판. 링크를 받은 사람이 인터넷에서 써 본다 (--off 바로 끄기, --new 새 링크)
tracer label                               라벨 검수 화면
"""

import argparse
import csv
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from tracer.config import DATA_DIR, ConfigError, load_api_key
from tracer.dart_core.client import DartClient, DartError
from tracer.dart_core.companies import CompanyNotFound, find_company, listed_names
from tracer.dart_core.sync import Unsupported, sync_company
from tracer.facts.calc import RATIOS, Answer, Calculator, NotFound, parse_period
from tracer.facts.compare import Target, look_up
from tracer.pipeline.ingest import ingest_company
from tracer.pipeline.unread import unread_tables
from tracer.store.repo import Repo


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="tracer")
    commands = parser.add_subparsers(dest="command", required=True)
    sync = commands.add_parser("sync", help="회사의 공시를 받아 저장")
    sync.add_argument("company", help="종목코드 또는 정확한 회사명")
    sync.add_argument("--years", type=int, default=3, help="최근 몇 년치 (기본 3)")
    parse = commands.add_parser("parse", help="받은 공시를 나눠 DB에 저장")
    parse.add_argument("stock_code")
    unread = commands.add_parser("unread", help="읽지 못한 표 목록을 CSV로 저장")
    unread.add_argument("stock_code")
    show = commands.add_parser("show", help="수치 조회")
    show.add_argument("stock_code")
    show.add_argument("item", help="영업이익, 영업이익률, 매출액증가율 등")
    show.add_argument("period", help="2026년3분기, 2026년3분기누적, 2025년 등")
    show.add_argument("--separate", action="store_true", help="연결 대신 별도 기준")
    show.add_argument("--as-of", default=f"{date.today():%Y%m%d}", help="작성일 YYYYMMDD")
    verify = commands.add_parser("verify", help="초안을 공시와 대조")
    verify.add_argument("stock_code")
    verify.add_argument("draft", type=Path, help="docx, hwp, hwpx, pdf, txt 파일")
    verify.add_argument("--as-of", default=f"{date.today():%Y%m%d}", help="작성일 YYYYMMDD")
    verify.add_argument("--model", default="", help="gpt-6-luna 또는 qwen3.5-9b (기본: .env의 LLM_MODEL)")
    verify.add_argument("--max-calls", type=int, default=40, help="모델 호출 한도")
    verify.add_argument(
        "--keep-answers",
        action="store_true",
        help="모델의 답을 data/에 저장해 다시 쓴다. 답에 초안 문장이 들어가므로 시험용 초안에만 쓴다",
    )
    app = commands.add_parser("app", help="브라우저 화면 열기")
    app.add_argument("--port", type=int, default=8600)
    app.add_argument("--no-open", action="store_true", help="브라우저를 열지 않는다")
    trial = commands.add_parser("trial", help="링크를 받은 사람만 들어오는 체험판 켜기")
    what = trial.add_mutually_exclusive_group()
    what.add_argument("--off", action="store_true", help="링크를 바로 막고 체험판을 끈다")
    what.add_argument("--new", action="store_true", help="새 링크를 만들고 앞의 링크를 막는다")
    trial.add_argument("--days", type=float, default=14, help="링크를 쓸 수 있는 날수 (기본 14)")
    commands.add_parser("label", help="라벨 검수 화면 열기")
    commands.add_parser("grade", help="답을 채점하는 화면 열기")
    args = parser.parse_args()
    run = {
        "sync": run_sync, "parse": run_parse, "unread": run_unread, "show": run_show, "verify": run_verify,
        "app": run_app, "trial": run_trial, "label": run_label, "grade": run_grade,
    }
    return run[args.command](args)


def run_app(args) -> int:
    import threading
    import webbrowser

    import uvicorn

    from tracer.app.server import create_app

    url = f"http://localhost:{args.port}"
    print(f"{url} 에서 열립니다. 끝내려면 이 창에서 Ctrl+C를 누르세요.")
    if not args.no_open:
        threading.Timer(1.5, webbrowser.open, [url]).start()
    # 같은 와이파이의 다른 기기에서도 접속하지 못하게 이 PC 주소에만 연다.
    uvicorn.run(create_app(), host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def run_trial(args) -> int:
    from tracer.app import trial

    if args.off:
        return trial.turn_off()
    return trial.renew(args.days) if args.new else trial.serve(days=args.days)


def run_label(args) -> int:
    return open_page("label.py", 8601)


def run_grade(args) -> int:
    return open_page("grade.py", 8602)


def open_page(name: str, port: int) -> int:
    import subprocess

    page = Path(__file__).with_name("app") / name
    command = [sys.executable, "-m", "streamlit", "run", str(page)]
    options = {
        "server.address": "localhost", "server.port": port, "server.showEmailPrompt": "false",
        "browser.gatherUsageStats": "false", "client.toolbarMode": "viewer",
        "logger.hideWelcomeMessage": "true",  # 화면에 뜨는 영어 안내 창도 함께 없어진다
    }
    print(f"http://localhost:{port} 화면을 엽니다. 끝내려면 Ctrl+C를 누르세요.", flush=True)
    return subprocess.call(command + [f"--{name}={value}" for name, value in options.items()])


def run_verify(args) -> int:
    # 검색과 모델 라이브러리는 불러오는 데 시간이 걸려 이 명령에서만 쓴다.
    from tracer.drafts.extract import DraftError, extract_text
    from tracer.llm.client import LLMClient, LLMUnavailable
    from tracer.llm.models import choose, connect
    from tracer.pipeline.verify import Verifier
    from tracer.retrieval.rerank import OFF, connect_reranker
    from tracer.retrieval.search import Searcher, load_chunks

    repo = Repo(DATA_DIR / "tracer.db")
    try:
        text = extract_text(args.draft.name, args.draft.read_bytes())
        corp_code = repo.corp_code(args.stock_code)
        if not corp_code:
            raise NotFound(f"받아 둔 공시가 없습니다. 먼저 tracer sync {args.stock_code}")
        cache = DATA_DIR / "llm_cache" if args.keep_answers else None
        choice = choose(args.model)
        llm = LLMClient(connect(choice), args.max_calls, cache)
        print(choice.notice)
        reranker = connect_reranker()
        if not reranker:
            print(OFF)
        searcher = Searcher(load_chunks(repo, args.stock_code, args.as_of), rerank=reranker)
        calc = Calculator(repo, corp_code, args.as_of)
        Verifier(calc, searcher, llm, listed_names(DATA_DIR)).run(text, print_sentence)
    except (ConfigError, DraftError, LLMUnavailable, NotFound, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        repo.close()
    usage = llm.usage
    cost = usage.cost(llm.backend.model)
    print(
        f"\n판정한 모델 {llm.backend.model}, 호출 {usage.calls}번 (다시 쓴 답 {usage.reused}개), "
        f"토큰 입력 {usage.input_tokens:,} / 출력 {usage.output_tokens:,}"
        + (f", 약 ${cost:.4f}" if cost is not None else "")
    )
    return 0


def print_sentence(result) -> None:
    print(f"\n[{result.sentence.number}] {result.sentence.text}")
    if result.problem:
        print(f"  처리하지 못함: {result.problem}")
    for claim in result.claims:
        found = f" (공시: {claim.found})" if claim.found else ""
        print(f"  {claim.verdict}{found}: {claim.quote}")
        details = (
            ("원인", claim.cause),
            ("계산식", claim.formula),
            ("이유", claim.reason),
            ("원문", ", ".join(claim.evidence)),
            ("안내", " / ".join(claim.notes)),
        )
        for name, value in details:
            if value:
                print(f"    {name}: {value}")
    if result.unchecked_numbers:
        print(f"  확인하지 않은 숫자: {', '.join(result.unchecked_numbers)}")


def run_parse(args) -> int:
    repo = Repo(DATA_DIR / "tracer.db")
    try:
        result = ingest_company(repo, DATA_DIR, args.stock_code, report=print)
    except FileNotFoundError as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        repo.close()
    print(f"새로 나눈 공시 {result.parsed}건, 이미 나눈 공시 {result.skipped}건")
    print(f"수치 {result.facts}개, 이 중 원문 표에서 자리를 못 찾은 것 {result.unlinked}개")
    print(f"재무제표 API와 견준 값 {result.api_compared}개")
    for text in result.problems:
        print(f"확인 필요: {text}")
    return 0


def run_unread(args) -> int:
    repo = Repo(DATA_DIR / "tracer.db")
    try:
        found = unread_tables(repo, args.stock_code)
    finally:
        repo.close()
    path = DATA_DIR / "unread" / f"{args.stock_code}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    # 엑셀에서 바로 열어도 한글이 깨지지 않는 인코딩이다.
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["이유", "보고서", "접수일", "목차", "위치", "내용"])
        writer.writerows(
            (u.reason, u.report_name, u.rcept_date, u.toc, u.place, u.detail) for u in found
        )
    for reason, count in Counter(u.reason for u in found).most_common():
        print(f"{reason}: {count}개")
    print(f"목록 {len(found)}줄을 저장했습니다: {path}")
    return 0


def run_show(args) -> int:
    repo = Repo(DATA_DIR / "tracer.db")
    try:
        corp_code = repo.corp_code(args.stock_code)
        if not corp_code:
            raise NotFound(f"받아 둔 공시가 없습니다. 먼저 tracer sync {args.stock_code}")
        item = args.item.replace(" ", "")
        metric = "비율" if item in RATIOS else "증가율" if item.endswith("증가율") else "금액"
        calc = Calculator(repo, corp_code, args.as_of)
        period = parse_period(args.period)
        fs_div, assumed = calc.basis(period, "별도" if args.separate else None)
        answer = look_up(calc, Target(item.removesuffix("증가율"), metric, period, fs_div))
    except (NotFound, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        repo.close()
    print_answer(answer)
    if fs_div == "OFS" and assumed:
        print(f"안내: {assumed[0]}")
    return 0


def print_answer(answer: Answer) -> None:
    basis = "연결" if answer.fs_div == "CFS" else "별도"
    print(f"{answer.period} {basis} {answer.name}: {answer.display}")
    print(f"계산식: {answer.formula}")
    for fact in answer.facts:
        print(f"원문: {fact.label} {fact.value:,}원 ({fact.span_id or fact.rcept_no})")
    for note in answer.notes:
        print(f"안내: {note}")


def run_sync(args) -> int:
    try:
        key = load_api_key()
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 1
    repo = Repo(DATA_DIR / "tracer.db")
    client = DartClient(key, on_call=repo.log_call)
    try:
        company = find_company(client, DATA_DIR, args.company)
        result = sync_company(client, DATA_DIR, company, args.years, report=print)
        repo.save_filings(result.items)
    except (CompanyNotFound, Unsupported) as error:
        print(error, file=sys.stderr)
        return 1
    except DartError as error:
        print(f"멈췄습니다. {error}", file=sys.stderr)
        print("다시 실행하면 이미 받은 것은 건너뛰고 이어서 받습니다.", file=sys.stderr)
        return 1
    finally:
        client.close()
        repo.close()

    size = sum(p.stat().st_size for p in result.folder.rglob("*") if p.is_file())
    print(
        f"\n새 공시 {result.new_filings}건, 원문 {result.documents}개, "
        f"XBRL {result.xbrl}개, 재무제표 {result.financials}개를 받았습니다."
    )
    print(f"API 호출 {client.calls}번, 회사 폴더 크기 {size / 1024 / 1024:.1f}MB")
    print(f"저장 위치: {result.folder}")
    for text in result.no_data:
        print(f"오픈다트에 없음: {text}")
    for text in result.warnings:
        print(f"주의: {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
