"""브라우저 화면이 부르는 API. 이 PC에서만 접속할 수 있다. 밖에서 여는 체험판은 trial.py가 문을 지킨다.

질문과 대조 결과는 이 PC의 data/history.db에만 남긴다(store/history.py). 화면에서 저장을 끄면 디스크에 쓰지 않고,
대조 결과도 메모리에만 두었다가 화면을 떠나면 지운다. 올린 파일은 어느 때도 남기지 않는다.
"""

import sqlite3
import sys
import threading
import time
import traceback
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from queue import SimpleQueue
from typing import Literal
from urllib.parse import unquote, urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from tracer.app import views
from tracer.app.engine import Engine, Left, Waking
from tracer.app.fetching import Busy, Fetcher, connect_dart
from tracer.app.forms import ChartForm, TableForm, draft_form, marked_lines
from tracer.app.pace import Pace, left
from tracer.chat.answer import Company, Subject, ask
from tracer.config import DATA_DIR, ConfigError
from tracer.dart_core.client import DartError
from tracer.dart_core.companies import Company as Listed
from tracer.dart_core.companies import listed_names
from tracer.drafts.extract import MAX_BYTES, DraftError, read_draft
from tracer.drafts.sentences import is_heading, shared_kiwi, split_sentences
from tracer.facts.calc import Calculator
from tracer.facts.more import TableCalculator
from tracer.llm.client import LLMClient, LLMError, LLMUnavailable
from tracer.llm.models import ModelChoice, choose, connect, offered
from tracer.pipeline.charts import check_chart
from tracer.pipeline.fetch import explain
from tracer.pipeline.tables import TableChecker
from tracer.pipeline.verify import SentenceResult, Verifier
from tracer.retrieval.rerank import OFF, connect_reranker
from tracer.retrieval.search import Searcher, filings_at, load_chunks
from tracer.store.history import ASK, History, HistoryError, NoHistory
from tracer.store.repo import Repo

STATIC = Path(__file__).with_name("static")
LOCAL_HOSTS = {"localhost", "127.0.0.1"}
MAX_SENTENCES = 500  # 제목은 세지 않는다
CALLS_PER_SENTENCE = 3
LOCAL_CALLS_PER_SENTENCE = 30  # 로컬 모델은 여러 번 묻고, 돈이 들지 않는다
KEPT_JOBS = 5
LEFT_AFTER = 300  # 체험판에서 이 초 동안 화면이 묻지 않으면 떠난 것으로 본다. 뒤에 둔 창은 1분에 한 번만 묻는다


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
    record: str = Field("", pattern=r"^([0-9a-f]{32})?$")  # 이 대화의 기록. 새 대화면 화면이 지어 보내고, 비우면 남기지 않는다
    company: str
    model: str
    question: str = Field(min_length=1, max_length=500)
    previous: Subject | None = None


class Switch(BaseModel):
    on: bool


class Title(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class Mark(BaseModel):
    """초안의 문장을 사람이 어떻게 했는지. 되돌리면 둘 다 비운다."""

    done: Literal["fix", "source", "edit", "del", "keep", "seen"] | None = None
    edited: str | None = Field(None, max_length=20_000)


class Stopped(Exception):
    pass


@dataclass
class Job:
    total: int
    step: str = "앞에서 시작한 대조가 끝나기를 기다리는 중입니다"
    waking: str = ""  # 체험판에서 모델이 켜지기를 기다리는 동안 보여 줄 말
    error: str = ""
    result: dict | None = None
    began: float = 0  # 문장을 대조하기 시작한 때
    ends: list[float] = field(default_factory=list)  # 끝난 문장마다, 시작하고 몇 초 뒤였는지. 제목은 세지 않는다
    usual: float | None = None  # 이 모델이 평소보다 몇 배 걸리는지
    pieces: list[dict] = field(default_factory=list)  # 초안의 조각. 문장이 끝날 때마다 결과로 바뀐다
    finished: list[int] = field(default_factory=list)  # 끝난 차례대로, 몇 번째 조각인지
    showing: bool = False  # 보여 줄 만한 결과가 하나라도 나왔는지
    saved: bool = False  # 이전 기록에 남기고 있는지
    stop: threading.Event = field(default_factory=threading.Event)
    asked_at: float = field(default_factory=time.monotonic)  # 화면이 마지막으로 물은 때

    def running(self) -> bool:
        return not (self.error or self.result or self.stop.is_set())

    def time_left(self) -> str:
        if self.waking:  # 모델이 켜진 뒤에 걸릴 시간만 어림할 수 있다
            return ""
        return left(self.total, [*self.ends], time.monotonic() - self.began if self.began else 0, self.usual)

    def part(self, seen: int) -> dict | None:
        """지금까지 나온 결과. seen은 화면이 받아 간 문장 수다. 처음(-1)이면 전부, 아니면 그 뒤에 끝난 것만 준다."""
        if not self.showing:
            return None
        count = len(self.finished)  # 세는 동안에도 문장이 끝난다. 덜 센 것은 다음번에 준다
        if seen < 0:
            return {"pieces": self.pieces, "seen": count}
        return {"changed": {i: self.pieces[i] for i in self.finished[seen:count]}, "seen": count}


class Library:
    """회사의 공시. 낱말로 나누는 데 몇 초가 걸려 최근에 쓴 것을 기억한다."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        # (종목코드, 읽은 공시들) → 찾을 준비가 된 것. 만드는 동안 부르면 다 될 때까지 기다린다
        self._searchers: OrderedDict[tuple[str, ...], Future] = OrderedDict()
        self._lock = threading.Lock()

    def folder(self, stock_code: str = "", doc_id: str = "") -> Path:
        """그 회사나 공시가 든 폴더. 체험판은 여러 폴더를 함께 본다."""
        return self.data_dir

    def repo(self, stock_code: str = "", doc_id: str = "") -> Repo:
        return Repo(self.folder(stock_code, doc_id) / "tracer.db")

    def companies(self, repo: Repo) -> dict[str, str]:
        return company_names(self.data_dir, repo)

    def checked(self, repo: Repo) -> dict[str, str | None]:
        return repo.fetched()

    def fetched(self, stock_code: str, changed: bool) -> None:
        """새 공시를 받았으면 예전에 나눈 낱말은 버리고 새로 준비한다."""
        with self._lock:
            for key in [k for k in self._searchers if changed and k[0] == stock_code]:
                del self._searchers[key]
        self.prepare(stock_code, f"{date.today():%Y%m%d}")

    def prepare(self, stock_code: str, as_of: str) -> None:
        """회사를 고르면 뒤에서 미리 읽어 둔다. 대조나 질문을 누를 때쯤이면 끝나 있다."""
        def work() -> None:
            repo = self.repo(stock_code)
            try:
                self.searcher(repo, stock_code, as_of)
            except sqlite3.Error:
                pass  # 정말로 쓸 때 다시 읽고, 그때도 안 되면 알린다
            finally:
                repo.close()

        threading.Thread(target=work, daemon=True).start()

    def searcher(self, repo: Repo, stock_code: str, as_of: str) -> Searcher:
        # 작성일이 달라도 읽을 공시가 같으면 다시 만들지 않는다
        key = (stock_code, *(f.rcept_no for f in filings_at(repo, stock_code, as_of)))
        with self._lock:
            mine = key not in self._searchers
            made = self._searchers.setdefault(key, Future())
            self._searchers.move_to_end(key)
            while len(self._searchers) > 3:
                self._searchers.popitem(last=False)
        if mine:
            try:
                made.set_result(Searcher(load_chunks(repo, stock_code, as_of)))
            except BaseException as error:
                with self._lock:
                    self._searchers.pop(key, None)
                made.set_exception(error)
        return made.result()


@dataclass(frozen=True)
class Trial:
    """체험판에서 달라지는 것. 기록을 남기지 않고, 공시를 새로 받지 않고, 이 모델만 쓴다."""

    library: Library
    model: ModelChoice
    hosts: frozenset[str]
    view: Callable[[], dict]  # 화면에 알려 줄 것. 끝나는 날, 예시 초안
    engine: Engine | None = None  # 모델을 쓸 때만 켠다. 없으면 켜져 있는 모델을 그대로 쓴다


def create_app(
    data_dir: Path = DATA_DIR, connect_model=connect, connect_dart=connect_dart, trial: Trial | None = None
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        threading.Thread(target=load_tools, daemon=True).start()
        if trial:
            threading.Thread(target=forget_left, daemon=True).start()
        yield

    app = FastAPI(title="Tracer", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    library = trial.library if trial else Library(data_dir)
    history = NoHistory() if trial else History(data_dir / "history.db")
    hosts = trial.hosts if trial else LOCAL_HOSTS
    jobs: OrderedDict[str, Job] = OrderedDict()  # 기록으로 남기면 기록의 번호가 된다
    line = Line(data_dir / "line.lock", quiet=bool(trial))
    answering: set[tuple[str, int]] = set()  # 답을 만들고 있는 질문. (기록, 몇 번째)
    # 체험판에는 오픈다트를 부를 길을 주지 않는다. 다른 사람이 만든 사람의 키를 쓰게 되기 때문이다
    fetcher = Fetcher(data_dir, library.repo, None if trial else connect_dart, library.fetched)
    pace = Pace()
    engine = trial.engine if trial else None

    def models() -> list[ModelChoice]:
        return [trial.model] if trial else offered()

    def model_of(name: str) -> ModelChoice:
        return trial.model if trial else choose(name)

    def forget_left() -> None:
        """창을 닫지 않고 떠난 사람의 초안을 메모리에서 지우고 대조를 멈춘다."""
        while True:
            time.sleep(LEFT_AFTER / 10)
            for job_id, job in jobs.copy().items():
                if time.monotonic() - job.asked_at > LEFT_AFTER:
                    forget(job_id)

    @app.middleware("http")
    async def only_this_pc(request: Request, call_next):
        # 다른 웹사이트가 이 서버로 요청을 보내 모델을 부르거나 결과를 읽지 못하게 한다.
        origin = request.headers.get("origin")
        host = urlsplit(f"//{request.headers.get('host', '')}")
        if host.hostname not in hosts or (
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

    @app.exception_handler(HistoryError)
    async def say_why_history(request: Request, error: HistoryError):
        return JSONResponse({"detail": str(error)}, 500)

    @app.exception_handler(Waking)
    async def say_waking(request: Request, error: Waking):
        return JSONResponse({"detail": str(error)}, 503)  # 화면은 이 번호를 보고 조금 뒤에 다시 묻는다

    @app.exception_handler(Busy)
    async def say_busy(request: Request, error: Busy):
        return JSONResponse({"detail": str(error)}, 409)

    @app.get("/api/start")
    def start() -> dict:
        repo = library.repo()
        try:
            companies = library.companies(repo)
            checked = library.checked(repo)
        finally:
            repo.close()
        return {
            "companies": [
                {"code": c, "name": n, "checked": checked.get(c)} for c, n in companies.items()
            ],
            "fetch": fetcher.current.view() if fetcher.current else None,
            "models": [
                {"name": c.name, "label": c.label, "local": c.local, "to": c.goes_to, "price": c.price}
                for c in models()
            ],
            "model": model_of("").name,
            "today": f"{date.today():%Y-%m-%d}",
            "trial": trial.view() if trial else None,
        }

    @app.get("/api/companies")
    def search(q: str) -> list[dict]:
        repo = library.repo()
        try:
            ready = library.companies(repo)
            found = fetcher.search(repo, q[:50], only=ready if trial else None)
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
        count = sum(not is_heading(s.text) for s in split_sentences(draft.text))
        return {
            "company": company_view(found.company, ready) if found.company else None,
            "maybe": [company_view(c, ready) for c in found.maybe],
            "times": {c.name: pace.before(c.name, c.local, count) for c in models()} if count else {},
        }

    @app.post("/api/companies/{code}/open")
    def open_company(code: str) -> dict:
        """화면에서 회사를 골랐다. 대조를 누르기 전에 공시를 읽어 둔다."""
        repo = library.repo()
        try:
            ready = code in library.companies(repo)
        finally:
            repo.close()
        if ready:
            library.prepare(code, f"{date.today():%Y%m%d}")
        return {"ready": ready}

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
            company = library.companies(repo).get(wanted.company)
        finally:
            repo.close()
        if company is None:
            raise HTTPException(404, "받아 둔 공시가 없는 회사입니다.")
        # 여기서 연결되지 않으면 초안은 아무 데도 보내지 않은 채 끝난다.
        choice = model_of(wanted.model)
        backend = connect_model(choice)
        wanted.model = choice.name
        each = LOCAL_CALLS_PER_SENTENCE if backend.local else CALLS_PER_SENTENCE
        llm = LLMClient(backend, max_calls=max(1, sentences) * each)
        job_id, job = uuid.uuid4().hex, Job(total=max(1, sentences))
        job.usual = pace.usual(wanted.model, backend.local)
        about = {"as_of": f"{wanted.as_of}"}
        title = next((s.text for s in found if not is_heading(s.text)), text.strip().split("\n")[0])
        try:
            pieces, _ = views.draft_pieces(text, found)
            job.saved = history.start_draft(job_id, title, wanted.company, company, about, pieces)
        except HistoryError:
            pass  # 기록하지 못해도 대조는 한다. 화면에는 저장하지 못했다고 나온다
        jobs[job_id] = job
        while len(jobs) > KEPT_JOBS:  # 끝난 것부터 잊는다
            old = next((i for i, j in jobs.items() if not j.running()), next(iter(jobs)))
            jobs.pop(old).stop.set()
        keep = Keeper(history, job_id, job, about)

        def work() -> None:
            try:
                with engine.ready(lambda step: setattr(job, "waking", step), job.stop.is_set) if engine else nullcontext():
                    run_job(library, pace, job, wanted, text, marks, llm, keep)
            except Left:
                pass
            except LLMUnavailable as error:
                job.error = str(error)

        line.add(work)
        return {"id": job_id, "saved": job.saved}

    @app.get("/api/jobs/{job_id}")
    def job_state(job_id: str, seen: int = -1) -> dict:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, "대조 결과가 없습니다. 다시 시작해 주세요.")
        job.asked_at = time.monotonic()
        error, result = job.error, job.result  # 끝났는지 먼저 보아야 마지막 문장을 빠뜨리지 않는다
        return {
            "step": job.waking or job.step, "done": len(job.ends), "total": job.total, "left": job.time_left(),
            "part": job.part(seen), "error": error, "result": result, "saved": job.saved,
        }

    @app.delete("/api/jobs/{job_id}")
    def forget(job_id: str) -> dict:
        job = jobs.pop(job_id, None)
        if job:
            job.stop.set()
        return {}

    @app.post("/api/chat")
    def chat(wanted: ChatQuestion) -> dict:
        with engine.ready_or_wake() if engine else nullcontext():
            return answer_to(wanted)

    def answer_to(wanted: ChatQuestion) -> dict:
        repo = library.repo(wanted.company)
        asked = None
        try:
            as_of = f"{date.today():%Y%m%d}"
            name = library.companies(repo).get(wanted.company)
            latest = repo.latest_period(wanted.company, as_of) if name else None
            if not latest:
                raise HTTPException(404, "받아 둔 공시가 없는 회사입니다.")
            place = None
            if wanted.record:
                try:
                    place = history.add_question(wanted.record, wanted.question, wanted.company, name)
                except HistoryError:
                    pass  # 기록하지 못해도 답은 한다
            asked = (wanted.record, place)
            if place is not None:
                answering.add(asked)
            llm = LLMClient(connect_model(model_of(wanted.model)), max_calls=8)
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
            answer = {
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
            saved = False
            if place is not None:
                words = f"{wanted.question}\n{reply.text}\n{reply.detail}"
                try:
                    saved = history.fill(
                        wanted.record, {place: {"question": wanted.question, "reply": answer}}, {place: words}
                    )
                except HistoryError:
                    pass
            return answer | {"saved": saved}
        finally:
            answering.discard(asked)
            repo.close()

    @app.get("/api/history")
    def records(q: str = "", limit: int = Query(100, ge=1, le=10_000)) -> dict:
        found, more = history.recent(q[:100], limit)
        busy = {i for i, _ in answering.copy()} | {i for i, job in jobs.copy().items() if job.running()}
        return {
            "on": history.is_on(), "more": more,
            "records": [r | {"busy": r["id"] in busy} for r in found],
        }

    @app.put("/api/history")
    def turn_history(wanted: Switch) -> dict:
        history.turn(wanted.on)
        return {}

    @app.delete("/api/history")
    def forget_all() -> dict:
        history.remove_all()
        for job in jobs.copy().values():
            if job.saved:
                job.stop.set()
        return {}

    @app.get("/api/history/{record_id}")
    def open_record(record_id: str) -> dict:
        # 아직 하고 있는지 먼저 보아야, 읽는 사이에 끝난 문장이나 답을 빠뜨리지 않는다
        job = jobs.get(record_id)
        running = bool(job and job.running())
        busy = {place for i, place in answering.copy() if i == record_id}
        record = history.open(record_id)
        if not record:
            raise HTTPException(404, "지워졌거나 없는 기록입니다.")
        if record["kind"] == ASK:
            record["contents"] = [c | {"waiting": i in busy} for i, c in enumerate(record["contents"])]
        return record | {"running": running}

    @app.patch("/api/history/{record_id}")
    def rename(record_id: str, wanted: Title) -> dict:
        if not wanted.title.strip() or not history.rename(record_id, wanted.title):
            raise HTTPException(404, "이름을 바꾸지 못했습니다.")
        return {}

    @app.delete("/api/history/{record_id}")
    def forget_record(record_id: str) -> dict:
        history.remove(record_id)
        if record_id in jobs:
            jobs[record_id].stop.set()
        return {}

    @app.put("/api/history/{record_id}/pieces/{place}")
    def mark(record_id: str, place: int, wanted: Mark) -> dict:
        return {"saved": history.mark(record_id, place, wanted.done, wanted.edited)}

    @app.get("/api/filings/{doc_id}/section")
    def section(doc_id: str, span: str = "", index: int | None = None) -> dict:
        try:
            found = views.Section(views.filing_path(library.folder(doc_id=doc_id), doc_id), span, index)
        except LookupError:
            raise HTTPException(404, "저장된 원문에서 이 부분을 찾지 못했습니다.") from None
        repo = library.repo(doc_id=doc_id)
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


def load_tools() -> None:
    """처음 쓸 때 1초씩 걸리는 것들을 화면이 열리는 동안 불러 둔다."""
    import openai  # noqa: F401

    shared_kiwi()


def company_names(folder: Path, repo: Repo) -> dict[str, str]:
    """그 폴더에 받아 둔 회사. {종목코드: 이름}"""
    names = {}
    for code in repo.stock_codes():
        raw = next((folder / "raw").glob(f"{code}_*"), None)
        names[code] = raw.name.partition("_")[2] if raw else code
    return names


def company_view(company: Listed, ready: dict[str, str]) -> dict:
    return {
        "code": company.stock_code, "name": company.name,
        "ready": company.stock_code in ready, "old": company.is_old,
    }


class Keeper:
    """대조하는 동안 끝난 문장을 기록에 남긴다. 저장하지 못하거나 저장을 끄면 그만 남기고, 대조는 계속한다."""

    def __init__(self, history: History, record_id: str, job: Job, about: dict):
        self.history, self.record_id, self.job, self.about = history, record_id, job, about

    def pieces(self, done: dict[int, dict]) -> None:
        self._try(self.history.fill, done)

    def end(self, more: dict) -> None:
        self._try(self.history.finish, self.about | more)

    def _try(self, save, what: dict) -> None:
        if not self.job.saved or not what:
            return
        try:
            self.job.saved = save(self.record_id, what)
        except HistoryError:
            self.job.saved = False


class Line:
    """대조를 부탁한 차례대로 한 번에 하나씩 한다. 함께 돌리면 둘 다 느려지고 남은 시간도 틀리게 나온다.

    Tracer와 체험판을 함께 켜 두면 프로그램이 둘이라, 파일 하나를 잠가 서로의 대조가 끝나기를 기다린다.
    """

    def __init__(self, lock: Path, quiet: bool = False):
        self._lock = lock
        self._quiet = quiet  # 오류 문구에 초안의 글이 섞일 수 있어, 체험판에서는 종류와 자리만 적는다
        self._waiting: SimpleQueue = SimpleQueue()
        threading.Thread(target=self._work, daemon=True).start()

    def add(self, work) -> None:
        self._waiting.put(work)

    def _work(self) -> None:
        while True:
            work = self._waiting.get()
            try:
                with self._turn():
                    work()
            except Exception as error:  # 까닭은 명령 창에 남기고 다음 것을 한다
                print(where(error), file=sys.stderr) if self._quiet else traceback.print_exc()

    @contextmanager
    def _turn(self) -> Iterator[None]:
        # 프로그램이 죽으면 잠금도 저절로 풀리는 SQLite의 잠금을 빌려 쓴다. 파일에 적는 것은 없다
        db = None
        try:
            self._lock.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self._lock, timeout=3600, isolation_level=None)
            db.execute("BEGIN EXCLUSIVE")
        except (OSError, sqlite3.Error):
            pass  # 잠그지 못해도 대조는 한다
        try:
            yield
        finally:
            if db:
                db.close()


def where(error: BaseException) -> str:
    """오류의 종류와 난 자리. 문구에는 사용자의 글이 들어 있을 수 있어 뺀다."""
    last = traceback.extract_tb(error.__traceback__)[-1]
    return f"{type(error).__name__} ({Path(last.filename).name}:{last.lineno})"


def run_job(
    library: Library, pace: Pace, job: Job, wanted: Verification, text: str, marks: dict, llm: LLMClient,
    keep: Keeper,
) -> None:
    if job.stop.is_set():
        return
    job.step = "공시를 읽는 중입니다"
    repo = library.repo(wanted.company)

    def report(result: SentenceResult) -> None:
        if job.stop.is_set():
            raise Stopped
        place, counted = places[result.sentence.number - 1], not is_heading(result.sentence.text)
        job.pieces[place] = views.sentence_view(repo, result)
        keep.pieces({place: job.pieces[place]})
        job.finished.append(place)
        if counted:
            job.ends.append(time.monotonic() - job.began)
        # 모델이 꺼져 모든 문장을 대조하지 못했으면 결과 대신 까닭만 보여 준다
        job.showing = job.showing or counted and not result.problem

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
        job.pieces, places = views.draft_pieces(text, split_sentences(text, marks), parts)
        keep.pieces({i: p for i, p in enumerate(job.pieces) if "kind" in p})
        job.showing = bool(parts)
        job.began = time.monotonic()
        results = Verifier(calc, searcher, llm, listed_names(library.data_dir)).run(text, report, marks)
        if results and all(r.problem for r in results):
            keep.end({"problem": results[0].problem})
            job.error = results[0].problem
            return
        if sum(bool(r.problem) for r in results) * 10 <= len(results):  # 도중에 모델이 꺼지면 빨리 끝난 것처럼 보인다
            pace.learn(wanted.model, job.ends, time.monotonic() - job.began)
        cost = llm.usage.cost(llm.backend.model)
        about = {
            "model": llm.backend.model,
            "calls": llm.usage.calls,
            "cost": f"{cost:.4f}" if cost is not None else "",
            "notice": "" if searcher.rerank else OFF,
        }
        keep.end(about)
        job.result = {"pieces": job.pieces, **keep.about, **about}
    except Stopped:
        pass
    except Exception as error:  # 화면이 끝없이 기다리지 않게 한다
        problem = f"대조하다가 멈췄습니다 ({type(error).__name__})"
        keep.end({"problem": problem})
        job.error = problem
        raise
    finally:
        repo.close()
