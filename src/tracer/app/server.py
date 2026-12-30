"""브라우저 화면이 부르는 API. 이 PC에서만 접속할 수 있다.

초안과 채팅은 디스크에 쓰지 않는다. 대조 결과는 메모리에만 두고 화면을 떠나면 지운다.
"""

import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import unquote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from tracer.app import views
from tracer.app.fetching import Busy, Fetcher, connect_dart
from tracer.app.forms import ChartForm, TableForm, draft_form, marked_lines
from tracer.chat.answer import Company, Subject, ask
from tracer.config import DATA_DIR, ConfigError
from tracer.dart_core.client import DartError
from tracer.dart_core.companies import Company as Listed
from tracer.dart_core.companies import listed_names
from tracer.drafts.extract import MAX_BYTES, DraftError, read_draft
from tracer.drafts.sentences import is_heading, split_sentences
from tracer.facts.calc import Calculator
from tracer.facts.more import TableCalculator
from tracer.llm.client import LLMClient, LLMError, LLMUnavailable
from tracer.llm.models import CHOICES, choose, connect
from tracer.pipeline.charts import check_chart
from tracer.pipeline.fetch import explain
from tracer.pipeline.tables import TableChecker
from tracer.pipeline.verify import SentenceResult, Verifier
from tracer.retrieval.rerank import OFF, connect_reranker
from tracer.retrieval.search import Searcher, load_chunks
from tracer.store.repo import Repo

STATIC = Path(__file__).with_name("static")
LOCAL_HOSTS = {"localhost", "127.0.0.1"}
MAX_SENTENCES = 500  # 제목은 세지 않는다
CALLS_PER_SENTENCE = 3
LOCAL_CALLS_PER_SENTENCE = 30  # 로컬 모델은 여러 번 묻고, 돈이 들지 않는다
KEPT_JOBS = 5


class Verification(BaseModel):
    company: str
    as_of: date
    model: str
    text: str = Field(max_length=200_000)
    tables: list[TableForm] = Field([], max_length=200)
    charts: list[ChartForm] = Field([], max_length=200)


class DraftText(BaseModel):
    text: str = Field(max_length=200_000)


class ChatQuestion(BaseModel):
    company: str
    model: str
    question: str = Field(min_length=1, max_length=500)
    previous: Subject | None = None


class Stopped(Exception):
    pass


@dataclass
class Job:
    total: int
    step: str = "공시를 읽는 중입니다"
    done: int = 0
    error: str = ""
    result: dict | None = None
    stop: threading.Event = field(default_factory=threading.Event)


class Library:
    """회사의 공시. 낱말로 나누는 데 몇 초가 걸려 최근에 쓴 것을 기억한다."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self._searchers: OrderedDict[tuple[str, str], Searcher] = OrderedDict()
        self._lock = threading.Lock()

    def repo(self) -> Repo:
        return Repo(self.data_dir / "tracer.db")

    def companies(self, repo: Repo) -> dict[str, str]:
        names = {}
        for code in repo.stock_codes():
            folder = next((self.data_dir / "raw").glob(f"{code}_*"), None)
            names[code] = folder.name.partition("_")[2] if folder else code
        return names

    def forget(self, stock_code: str) -> None:
        """새 공시를 받았으니 예전에 나눈 낱말은 버린다."""
        with self._lock:
            for key in [k for k in self._searchers if k[0] == stock_code]:
                del self._searchers[key]

    def searcher(self, repo: Repo, stock_code: str, as_of: str) -> Searcher:
        key = (stock_code, as_of)
        with self._lock:
            if key not in self._searchers:
                self._searchers[key] = Searcher(load_chunks(repo, stock_code, as_of))
            self._searchers.move_to_end(key)
            while len(self._searchers) > 3:
                self._searchers.popitem(last=False)
            return self._searchers[key]


def create_app(
    data_dir: Path = DATA_DIR, connect_model=connect, connect_dart=connect_dart
) -> FastAPI:
    app = FastAPI(title="Tracer", docs_url=None, redoc_url=None, openapi_url=None)
    library = Library(data_dir)
    jobs: OrderedDict[str, Job] = OrderedDict()
    fetcher = Fetcher(data_dir, library.repo, connect_dart, library.forget)

    @app.middleware("http")
    async def only_this_pc(request: Request, call_next):
        # 다른 웹사이트가 이 서버로 요청을 보내 모델을 부르거나 결과를 읽지 못하게 한다.
        origin = request.headers.get("origin")
        host = urlsplit(f"//{request.headers.get('host', '')}")
        if host.hostname not in LOCAL_HOSTS or (
            origin and urlsplit(origin).netloc != host.netloc
        ):
            return JSONResponse({"detail": "이 PC에서만 쓸 수 있습니다."}, 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'"
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ConfigError)
    @app.exception_handler(LLMUnavailable)
    @app.exception_handler(LLMError)
    @app.exception_handler(DraftError)
    async def say_why(request: Request, error: Exception):
        return JSONResponse({"detail": str(error)}, 400)

    @app.exception_handler(DartError)
    async def say_why_dart(request: Request, error: DartError):
        return JSONResponse({"detail": explain(error)}, 502)

    @app.exception_handler(Busy)
    async def say_busy(request: Request, error: Busy):
        return JSONResponse({"detail": str(error)}, 409)

    @app.get("/api/start")
    def start() -> dict:
        repo = library.repo()
        try:
            companies = library.companies(repo)
            checked = repo.fetched()
        finally:
            repo.close()
        return {
            "companies": [
                {"code": c, "name": n, "checked": checked.get(c)} for c, n in companies.items()
            ],
            "fetch": fetcher.current.view() if fetcher.current else None,
            "models": [
                {"name": c.name, "label": c.label, "local": c.local} for c in CHOICES.values()
            ],
            "model": choose().name,
            "today": f"{date.today():%Y-%m-%d}",
        }

    @app.get("/api/companies")
    def search(q: str) -> list[dict]:
        repo = library.repo()
        try:
            found = fetcher.search(repo, q[:50])
            ready = library.companies(repo)
        finally:
            repo.close()
        return [company_view(c, ready) for c in found]

    @app.post("/api/drafts/company")
    def company_of(draft: DraftText) -> dict:
        repo = library.repo()
        try:
            found = fetcher.company_of(repo, draft.text)
            ready = library.companies(repo)
        finally:
            repo.close()
        return {
            "company": company_view(found.company, ready) if found.company else None,
            "maybe": [company_view(c, ready) for c in found.maybe],
        }

    @app.post("/api/companies/{code}/fetch")
    def fetch(code: str) -> dict:
        repo = library.repo()
        try:
            company = fetcher.find(repo, code)
            if not company:
                raise HTTPException(404, "상장사 목록에 없는 종목코드입니다.")
            first = code not in library.companies(repo)
        finally:
            repo.close()
        return fetcher.start(company, first).view()

    @app.get("/api/fetch")
    def fetch_state() -> dict:
        return fetcher.current.view() if fetcher.current else {}

    @app.delete("/api/fetch")
    def stop_fetch() -> dict:
        if fetcher.current:
            fetcher.current.stop.set()
        return {}

    @app.post("/api/drafts/extract")
    async def extract(request: Request) -> dict:
        body = bytearray()
        async for part in request.stream():
            body += part
            if len(body) > MAX_BYTES:
                raise DraftError("파일이 10MB를 넘습니다.")
        name = unquote(request.headers.get("x-file-name", ""))
        # 사진을 읽는 동안 다른 요청이 멈추지 않게 한다
        return draft_form(await run_in_threadpool(read_draft, name, bytes(body)))

    @app.post("/api/verifications")
    def verify(wanted: Verification) -> dict:
        text = wanted.text.replace("\r\n", "\n")
        marks = marked_lines(text, wanted.tables, wanted.charts)
        found = split_sentences(text, marks)
        sentences = sum(not is_heading(s.text) for s in found) or len(found)
        if not sentences and not marks:
            raise DraftError("초안에 글이 없습니다.")
        if sentences > MAX_SENTENCES:
            raise DraftError(
                f"한 번에 {MAX_SENTENCES}문장까지 대조합니다. 지금은 {sentences}문장입니다."
            )
        repo = library.repo()
        try:
            if wanted.company not in library.companies(repo):
                raise HTTPException(404, "받아 둔 공시가 없는 회사입니다.")
        finally:
            repo.close()
        # 여기서 연결되지 않으면 초안은 아무 데도 보내지 않은 채 끝난다.
        backend = connect_model(choose(wanted.model))
        each = LOCAL_CALLS_PER_SENTENCE if backend.local else CALLS_PER_SENTENCE
        llm = LLMClient(backend, max_calls=max(1, sentences) * each)
        job_id, job = uuid.uuid4().hex, Job(total=max(1, sentences))
        jobs[job_id] = job
        while len(jobs) > KEPT_JOBS:
            _, old = jobs.popitem(last=False)
            old.stop.set()
        threading.Thread(
            target=run_job, args=(library, job, wanted, text, marks, llm), daemon=True
        ).start()
        return {"id": job_id}

    @app.get("/api/jobs/{job_id}")
    def job_state(job_id: str) -> dict:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, "대조 결과가 없습니다. 다시 시작해 주세요.")
        return {
            "step": job.step, "done": job.done, "total": job.total,
            "error": job.error, "result": job.result,
        }

    @app.delete("/api/jobs/{job_id}")
    def forget(job_id: str) -> dict:
        job = jobs.pop(job_id, None)
        if job:
            job.stop.set()
        return {}

    @app.post("/api/chat")
    def chat(wanted: ChatQuestion) -> dict:
        repo = library.repo()
        try:
            as_of = f"{date.today():%Y%m%d}"
            name = library.companies(repo).get(wanted.company)
            latest = repo.latest_period(wanted.company, as_of) if name else None
            if not latest:
                raise HTTPException(404, "받아 둔 공시가 없는 회사입니다.")
            llm = LLMClient(connect_model(choose(wanted.model)), max_calls=8)
            searcher = library.searcher(repo, wanted.company, as_of)
            searcher.rerank = connect_reranker()
            reply = ask(
                wanted.question,
                wanted.previous,
                Company(name, latest),
                Calculator(repo, repo.corp_code(wanted.company), as_of),
                searcher,
                llm,
            )
            return {
                "text": reply.text,
                "detail": reply.detail,
                "formula": reply.formula,
                "passages": reply.passages,
                "tables": reply.tables,
                "more": reply.more,
                "unsure": reply.unsure,
                "sources": views.sources(
                    repo, reply.evidence, f"{wanted.question} {reply.search}"
                ),
                "subject": reply.subject.model_dump() if reply.subject else None,
            }
        finally:
            repo.close()

    @app.get("/api/filings/{doc_id}/section")
    def section(doc_id: str, span: str = "", index: int | None = None) -> dict:
        try:
            found = views.Section(views.filing_path(data_dir, doc_id), span, index)
        except LookupError:
            raise HTTPException(404, "저장된 원문에서 이 부분을 찾지 못했습니다.") from None
        repo = library.repo()
        try:
            report, day = repo.filing_name(doc_id[:14])
        finally:
            repo.close()
        return {
            "report": report,
            "date": f"{day[:4]}.{day[4:6]}.{day[6:]}",
            "title": found.title,
            "html": found.body,
            "index": found.index,
            "count": found.count,
        }

    @app.get("/")
    def page() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def company_view(company: Listed, ready: dict[str, str]) -> dict:
    return {
        "code": company.stock_code, "name": company.name,
        "ready": company.stock_code in ready, "old": company.is_old,
    }


def run_job(
    library: Library, job: Job, wanted: Verification, text: str, marks: dict, llm: LLMClient
) -> None:
    repo = library.repo()

    def report(result: SentenceResult) -> None:
        job.done += not is_heading(result.sentence.text)
        if job.stop.is_set():
            raise Stopped

    try:
        as_of = f"{wanted.as_of:%Y%m%d}"
        calc = Calculator(repo, repo.corp_code(wanted.company), as_of)
        searcher = library.searcher(repo, wanted.company, as_of)
        searcher.rerank = connect_reranker()
        if job.stop.is_set():
            return
        if marks:
            job.step = "표와 그래프를 공시와 비교하는 중입니다"
        checker, values = TableChecker(calc), TableCalculator(calc)
        parts = {
            line: views.table_view(repo, form, checker) if isinstance(form, TableForm)
            else views.chart_view(repo, form, *check_chart(form.chart(), values))
            for line, form in marks.items()
        }
        if job.stop.is_set():
            return
        job.step = "문장을 공시와 비교하는 중입니다"
        results = Verifier(calc, searcher, llm, listed_names(library.data_dir)).run(text, report, marks)
        if results and all(r.problem for r in results):
            job.error = results[0].problem
            return
        cost = llm.usage.cost(llm.backend.model)
        job.result = {
            "pieces": views.draft_view(repo, text, results, parts),
            "model": llm.backend.model,
            "calls": llm.usage.calls,
            "cost": f"{cost:.4f}" if cost is not None else "",
            "notice": "" if searcher.rerank else OFF,
        }
    except Stopped:
        pass
    except Exception as error:  # 화면이 끝없이 기다리지 않게 한다
        job.error = f"대조하다가 멈췄습니다 ({type(error).__name__})"
        raise
    finally:
        repo.close()
