"""고른 회사의 공시를 받아 바로 쓸 수 있게 만든다.

처음이면 3년치를 받고, 받은 적이 있으면 새 공시만 더한다. 중간에 멈춰도 받은
파일과 나눈 공시는 남아 있어, 다시 부르면 이어서 한다.
"""

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from tracer.config import ConfigError
from tracer.dart_core.client import DartClient, DartError
from tracer.dart_core.companies import Company
from tracer.dart_core.sync import Step, SyncResult, Unsupported, sync_company
from tracer.dart_core.versions import parse_report_name
from tracer.pipeline.ingest import ingest_company
from tracer.store.repo import Repo

_REASONS = {
    "020": "오픈다트의 하루 호출 한도를 넘었습니다. 내일 다시 이어서 받아 주세요.",
    "800": "오픈다트가 점검 중입니다. 잠시 뒤에 다시 이어서 받아 주세요.",
    "연결": "오픈다트에 연결되지 않습니다. 인터넷 연결을 확인하고 다시 이어서 받아 주세요.",
}
_KEY_PROBLEMS = {"010", "011", "012", "901"}


@dataclass(frozen=True)
class FetchResult:
    first: bool
    filings: int  # 받아 둔 공시 전체
    added: int  # 이번에 새로 더한 공시
    changed: bool  # 새로 나누었거나 다시 나눈 공시가 있는지
    notes: list[str] = field(default_factory=list)  # 자료가 없어 빠진 것


def fetch_company(
    repo: Repo,
    client: DartClient,
    data_dir: Path,
    company: Company,
    step: Step = lambda text, done, total: None,
) -> FetchResult:
    code = company.stock_code
    first = code not in repo.stock_codes()
    synced = sync_company(client, data_dir, company, step=step)
    repo.start_fetch(code)
    repo.save_filings(synced.items)
    parsed = ingest_company(repo, data_dir, code, step=step)
    repo.finish_fetch(code)
    return FetchResult(first, len(synced.items), parsed.added, parsed.parsed > 0, _missing(synced))


def _missing(synced: SyncResult) -> list[str]:
    no_text, no_figures = [], {}
    for item in synced.items:
        folder = synced.folder / item["rcept_no"]
        name = parse_report_name(item["report_nm"])
        day = f"{item['rcept_dt'][:4]}.{item['rcept_dt'][4:6]}.{item['rcept_dt'][6:]}"
        if not (folder / "document.zip").exists():
            no_text.append(f"{item['report_nm'].strip()} {day}")
        if name.kind:
            found = (folder / "xbrl.zip").exists()
            no_figures[name.base] = no_figures.get(name.base, True) and not found
    notes = []
    if no_text:
        notes.append(f"오픈다트에 원문이 없어 뺀 공시: {_some(no_text)}")
    if any(no_figures.values()):
        names = [name for name, missing in no_figures.items() if missing]
        notes.append(f"수치 자료가 없어 글로만 찾는 보고서: {_some(names)}")
    return notes + synced.warnings


def _some(names: list[str]) -> str:
    more = f" 외 {len(names) - 2}건" if len(names) > 2 else ""
    return ", ".join(names[-2:]) + more


def explain(error: Exception) -> str:
    """화면에 보일 이유. 오류에 든 주소나 경로는 옮기지 않는다."""
    if isinstance(error, (Unsupported, ConfigError)):
        return str(error)
    if isinstance(error, DartError):
        if error.status in _KEY_PROBLEMS:
            return "오픈다트 인증키를 쓸 수 없습니다. .env 파일의 DART_API_KEY를 확인해 주세요."
        return _REASONS.get(
            error.status, f"오픈다트가 요청을 처리하지 못했습니다 (오류 {error.status})."
        )
    if isinstance(error, (OSError, sqlite3.Error)):
        return "받은 공시를 저장하지 못했습니다. 디스크의 남은 용량을 확인하고 다시 이어서 받아 주세요."
    return f"공시를 읽다가 멈췄습니다 ({type(error).__name__})."
