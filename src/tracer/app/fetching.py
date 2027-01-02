"""화면에서 고른 회사의 공시를 뒤에서 받는다. 한 번에 한 회사만 받는다."""

import threading
from collections.abc import Callable, Container
from dataclasses import dataclass, field
from pathlib import Path

from tracer.config import load_api_key
from tracer.dart_core.client import DartClient, DartError
from tracer.dart_core.companies import Company, CompanyList
from tracer.dart_core.sync import Unsupported
from tracer.drafts.company import CompanyFinder, Found
from tracer.pipeline.fetch import FetchResult, explain, fetch_company
from tracer.store.repo import Repo

ConnectDart = Callable[[Repo], DartClient]


# 요청 사이의 초. 1분에 600번을 넘지 않는다. 한 회사를 받는 데 60번쯤 부른다
INTERVAL = 0.1


def connect_dart(repo: Repo) -> DartClient:
    return DartClient(load_api_key(), on_call=repo.log_call, min_interval=INTERVAL)


STOPPED = "받다가 멈췄습니다. 받은 것은 남아 있어 이어서 받을 수 있습니다."


class Busy(Exception):
    pass


class _Stopped(Exception):
    pass


@dataclass
class Fetch:
    company: Company
    first: bool
    step: str = "회사 정보를 확인하는 중입니다"
    done: int = 0
    total: int = 0
    error: str = ""
    can_retry: bool = True
    result: FetchResult | None = None
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    def view(self) -> dict:
        error = self.error or (STOPPED if self.stop.is_set() and not self.result else "")
        return {
            "code": self.company.stock_code,
            "name": self.company.name,
            "first": self.first,
            "running": not (self.result or error),
            "step": self.step,
            "done": self.done,
            "total": self.total,
            "error": error,
            "can_retry": self.can_retry,
            "message": _message(self.result) if self.result else "",
            "notes": self.result.notes if self.result else [],
        }


def _message(result: FetchResult) -> str:
    if result.first:
        return f"최근 3년 공시 {result.filings}건을 받았습니다."
    return f"새 공시 {result.added}건을 더했습니다." if result.added else "새로 나온 공시가 없습니다."


class Fetcher:
    def __init__(
        self,
        data_dir: Path,
        open_repo: Callable[[], Repo],
        connect: ConnectDart | None,  # 없으면 받아 둔 회사 목록만 보고, 새로 받지 않는다
        finished: Callable[[str, bool], None],  # (종목코드, 달라진 공시가 있는지)
    ):
        self._data_dir = data_dir
        self._open_repo = open_repo
        self._connect = connect
        self._finished = finished
        self._list = CompanyList(data_dir)
        self._finder: tuple[list[Company], CompanyFinder] | None = None
        self._lock = threading.Lock()
        self.current: Fetch | None = None

    def search(self, repo: Repo, query: str, only: Container[str] | None = None) -> list[Company]:
        with self._lock:
            if self._list.older_than(7):
                self._refresh(repo)
            found = self._list.search(query, only=only)
            # 새로 상장했거나 이름을 바꾼 회사일 수 있다.
            if not found and only is None and self._list.older_than(1):
                self._refresh(repo)
                found = self._list.search(query)
        return found

    def company_of(self, repo: Repo, draft: str) -> Found:
        """초안이 어느 회사의 이야기인지. 이 PC에 받아 둔 상장사 목록만 본다."""
        with self._lock:
            if self._list.older_than(7):
                self._refresh(repo)
            companies = self._list.all()
            if not self._finder or self._finder[0] is not companies:
                self._finder = companies, CompanyFinder(companies)
            finder = self._finder[1]
        return finder.find(draft)

    def _refresh(self, repo: Repo) -> None:
        if not self._connect:
            return
        client = self._connect(repo)
        try:
            self._list.refresh(client)
        except DartError:
            if self._list.older_than(float("inf")):
                raise
        finally:
            client.close()

    def find(self, repo: Repo, stock_code: str) -> Company | None:
        with self._lock:
            if self._list.older_than(float("inf")):
                self._refresh(repo)
            return self._list.get(stock_code)

    def start(self, company: Company, first: bool) -> Fetch:
        with self._lock:
            now = self.current
            if now and now.thread.is_alive():
                if now.stop.is_set():
                    raise Busy("앞에서 받던 것을 멈추는 중입니다. 잠시 뒤에 다시 눌러 주세요.")
                if now.company.stock_code == company.stock_code:
                    return now
                raise Busy(f"지금 {now.company.name} 공시를 받고 있습니다. 끝난 뒤에 다시 골라 주세요.")
            fetch = Fetch(company, first)
            fetch.thread = threading.Thread(target=self._run, args=(fetch,), daemon=True)
            self.current = fetch
            fetch.thread.start()
            return fetch

    def _run(self, fetch: Fetch) -> None:
        def step(text: str, done: int, total: int) -> None:
            if fetch.stop.is_set():
                raise _Stopped
            fetch.step, fetch.done, fetch.total = text, done, total

        repo = client = None
        try:
            repo = self._open_repo()
            client = self._connect(repo)
            result = fetch_company(repo, client, self._data_dir, fetch.company, step)
            self._finished(fetch.company.stock_code, result.changed)
            fetch.result = result
        except _Stopped:
            fetch.error = STOPPED
        except Exception as error:  # 화면이 끝없이 기다리지 않게 한다
            fetch.error = explain(error)
            fetch.can_retry = not isinstance(error, Unsupported)
            if not isinstance(error, (Unsupported, DartError)):
                raise
        finally:
            if client:
                client.close()
            if repo:
                repo.close()
