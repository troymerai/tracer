"""받아 둔 원본을 문단, 표, 수치로 나눠 DB와 HTML로 저장한다."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from tracer.dart_core.parser import PARSER_VERSION, parse_zip, render_html
from tracer.dart_core.files import read_json, write_atomic
from tracer.dart_core.sync import Step
from tracer.dart_core.versions import fiscal_month_of, material_group_id, parse_report_name
from tracer.facts.loader import check_with_api, load_facts
from tracer.store.repo import Repo

# 수치를 뽑는 코드가 바뀌어도 다시 나눠야 하므로 두 버전을 합쳐 기록한다.
FACT_VERSION = "3"
VERSION = f"{PARSER_VERSION}.{FACT_VERSION}"


@dataclass
class IngestResult:
    parsed: int = 0
    added: int = 0  # 이 중 처음 나눈 공시. 나머지는 코드가 바뀌어 다시 나눈 것이다
    skipped: int = 0
    facts: int = 0
    unlinked: int = 0  # 원문 표에서 자리를 못 찾은 수치
    api_compared: int = 0
    problems: list[str] = field(default_factory=list)


def ingest_company(
    repo: Repo,
    data_dir: Path,
    stock_code: str,
    report: Callable[[str], None] = lambda text: None,
    step: Step = lambda text, done, total: None,
) -> IngestResult:
    result = IngestResult()
    folder = next((data_dir / "raw").glob(f"{stock_code}_*"), None)
    if not folder:
        raise FileNotFoundError(f"받아 둔 공시가 없습니다. 먼저 tracer sync {stock_code}")
    api = _api_responses(folder)
    info = read_json(folder / "company.json")
    filings = repo.company_filings(stock_code)
    registered = int(info["acc_mt"])
    month = fiscal_month_of([parse_report_name(row[2]) for row in filings], registered) or registered
    repo.save_company(info["corp_code"], stock_code, info["stock_name"], month)

    for done, (rcept_no, kind, report_name, rcept_date, version) in enumerate(filings):
        step("받은 공시를 읽는 중입니다", done, len(filings))
        path = folder / rcept_no / "document.zip"
        if version == VERSION or not path.exists():
            result.skipped += 1
            continue
        documents = parse_zip(rcept_no, path.read_bytes())
        for doc in documents:
            target = data_dir / "html" / rcept_no / f"{doc.doc_id}.html"
            write_atomic(target, render_html(doc).encode("utf-8"))

        facts, warnings = [], [w for doc in documents for w in doc.warnings]
        xbrl = folder / rcept_no / "xbrl.zip"
        if kind and xbrl.exists():
            facts, problems = load_facts(rcept_no, documents[0], xbrl.read_bytes(), month)
            for fs_div, body in api.get(rcept_no, []):
                compared, different = check_with_api(facts, body, fs_div)
                result.api_compared += compared
                problems += different
            warnings += problems
            result.problems += problems
        if not kind:
            corp_code = repo.corp_code(stock_code)
            text = "\n".join(b.text for b in documents[0].blocks if b.kind != "제목")
            group = material_group_id(corp_code, report_name, rcept_date, text)
            if group:
                repo.set_group(rcept_no, group)
        repo.save_parsed(rcept_no, VERSION, documents, facts, warnings)
        result.parsed += 1
        result.added += not version
        result.facts += len(facts)
        result.unlinked += sum(f.span_id is None for f in facts)
        report(f"  {rcept_no} 문서 {len(documents)}개, 수치 {len(facts)}개")
    repo.clear_ambiguous_groups(stock_code)
    return result


def _api_responses(folder: Path) -> dict[str, list[tuple[str, bytes]]]:
    """응답에 적힌 접수번호별로 재무제표 API 응답을 모은다."""
    found: dict[str, list[tuple[str, bytes]]] = {}
    for meta_path in sorted((folder / "financials").glob("*.meta.json")):
        path = meta_path.with_name(meta_path.name.replace(".meta.json", ".json"))
        numbers = read_json(meta_path).get("response_rcept_no", [])
        if path.exists() and len(numbers) == 1:
            fs_div = path.stem.rsplit("_", 1)[-1]
            found.setdefault(numbers[0], []).append((fs_div, path.read_bytes()))
    return found
