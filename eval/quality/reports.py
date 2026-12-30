"""보고서 읽기와 대조를 채점한다.

공시 값으로 만든 보고서에는 틀린 숫자를 몇 개 심어 두어 무엇이 정답인지 안다. 받아 둔 증권사 보고서는
맞던 칸의 숫자를 하나씩 바꿔 넣어 잡아내는지 본다. 증권사 보고서의 글과 표는 결과에 남기지 않는다.
"""

import json
import random
import re
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from tests.pdfs import make_pdf, row
from tracer.app.labels import SETS, load_items
from tracer.config import DATA_DIR
from tracer.dart_core.companies import listed_names
from tracer.drafts.report import Draft, mark_of, read_report
from tracer.facts.calc import Calculator
from tracer.llm.client import LLMClient
from tracer.pipeline.tables import DIFFERENT, SAME, UNSURE, TableChecker
from tracer.pipeline.verdict import AGREES, NO_EVIDENCE, OPINION, OPPOSITE, OUT_OF_SCOPE, UNKNOWN
from tracer.pipeline.verdict import DIFFERENT as WRONG_NUMBER
from tracer.pipeline.verify import Verifier
from tracer.retrieval.search import Searcher, load_chunks
from tracer.store.repo import Repo

REPORTS = DATA_DIR / "reports"
AS_OF = "20261230"
COMPANIES = {"005180": "빙그레", "259630": "엠플러스", "013580": "계룡건설산업"}
LINES = (("매출액", "revenue"), ("매출총이익", "gross_profit"), ("영업이익", "operating_income"), ("당기순이익", "net_income"))
QUARTERS = {"3Q25": "2025-09-30", "2Q26": "2026-06-30", "3Q26": "2026-09-30"}
YEARS = {"2024": "2024-12-31", "2025": "2025-12-31"}
CHANGED_PER_REPORT = 60
_TRUE = {AGREES}
_FALSE = {WRONG_NUMBER, OPPOSITE}
_ASIDE = {OUT_OF_SCOPE, OPINION, UNKNOWN}


class Filed:
    """계산 코드를 거치지 않고 공시에 적힌 값을 바로 읽는다."""

    def __init__(self, path: Path, code: str):
        self.db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        self.code = code

    def value(self, account: str, end: str, kind: str, fs_div: str = "CFS") -> int:
        found = self.db.execute(
            "select value from fact join filing f using(rcept_no) where f.stock_code=? and account_code=? and end_date=?"
            " and period_type=? and fs_div=? and f.report_name like ? order by f.rcept_date desc",
            (self.code, account, end, kind, fs_div, f"%({end[:4]}.{end[5:7]})%"),
        ).fetchone()
        return found[0]


def made_report(code: str, path: Path) -> tuple[bytes, dict, dict]:
    """(PDF, 표의 정답 {(표, 줄, 칸): 상태}, 문장의 정답 {문장: 맞는 판정들})."""
    filed, name, dice = Filed(path, code), COMPANIES[code], random.Random(int(code))
    eok = lambda v: f"{round(v / 1e8):,}"  # noqa: E731
    quarter = {(n, q): filed.value(a, end, "3개월") for n, a in LINES for q, end in QUARTERS.items()}
    year = {(n, y): filed.value(a, end, "누적") for n, a in LINES for y, end in YEARS.items()}
    tables = [
        ("표 1. 분기 실적 추이", [*QUARTERS, "4Q26E"], quarter),
        ("표 2. 연간 실적과 전망", [*YEARS, "2026E", "2027E"], year),
    ]
    cells, drawn = {}, []
    for number, (title, heads, values) in enumerate(tables, 1):
        spots = [(r, c) for r in range(len(LINES)) for c in range(len(heads)) if (LINES[r][0], heads[c]) in values]
        wrong = set(dice.sample(spots, 2))
        body = [(60, 0, 10, title), *row(20, "(억원)", *heads)]
        for r, (label, _) in enumerate(LINES):
            shown = []
            for c, head in enumerate(heads):
                value = values.get((label, head))
                if value is None:  # 전망
                    shown.append(eok(values[label, heads[1]] * 1.1))
                    continue
                text = eok(value)
                if (r, c) in wrong:
                    text = changed(text, dice)
                shown.append(text)
                cells[number, r, c] = DIFFERENT if (r, c) in wrong else SAME
            body += row(36 + 16 * r, label, *shown)
        drawn.append([*body, (60, 36 + 16 * len(LINES) + 4, 8, f"자료: {name}, 시험증권")])

    now, before = quarter["매출액", "3Q26"], quarter["매출액", "3Q25"]
    profit, last = quarter["영업이익", "3Q26"], quarter["영업이익", "2Q26"]
    rate = (now - before) / abs(before) * 100
    margin = profit / now * 100
    sayings = {
        f"{name}의 3Q26 매출액은 {eok(now)}억원(YoY {rate:+.1f}%), 영업이익은 {eok(profit)}억원(영업이익률 {margin:.1f}%)을 기록했다.": _TRUE,
        f"2분기 영업이익은 {eok(last * 1.3)}억원이었다.": _FALSE,
        f"2025년 연간 매출액은 {eok(year['매출액', '2025'])}억원으로 집계됐다.": _TRUE,
        f"2024년 연간 매출액은 {eok(year['매출액', '2025'])}억원이었다.": _FALSE,
        f"4분기 매출액은 {eok(now * 1.1)}억원으로 전 분기보다 늘어날 것으로 예상한다.": {OUT_OF_SCOPE},
        "목표주가를 120,000원으로 올리고 투자의견 매수를 유지한다.": {OUT_OF_SCOPE},
        f"2027F 영업이익은 {eok(year['영업이익', '2025'] * 1.4)}억원으로 추정한다.": {OUT_OF_SCOPE},
        "현재 주가는 2027년 예상 PER 8.5배 수준이다.": {OUT_OF_SCOPE},
        "마이크로소프트의 3분기 매출액은 777억 달러로 시장 기대를 웃돌았다.": {NO_EVIDENCE, *_ASIDE},
    }
    gold = {AGREES: _TRUE, WRONG_NUMBER: _FALSE, OPPOSITE: _FALSE, NO_EVIDENCE: {NO_EVIDENCE}, UNKNOWN: _ASIDE | {NO_EVIDENCE}, OPINION: _ASIDE}
    for item_set in ("practice30", "tune60"):
        drafts = json.loads(SETS[item_set].ai_drafts.read_text(encoding="utf-8"))["labels"]
        verdicts = {d["id"]: d["verdict"] for d in drafts}
        sayings |= {i.sentence: gold[verdicts[i.id]] for i in load_items(SETS[item_set].items) if i.stock_code == code}
    said = list(sayings)
    first, second = said[:12], said[12:]
    pages = [
        [(60, 50, 18, f"{name} ({code})"), (60, 80, 12, "3분기 실적 점검"), *_written(first, 110)],
        [(60, 60, 12, "사업 현황"), *_written(second, 90)],
    ]
    for page, table in zip(pages, drawn, strict=True):
        top = max(y for _, y, _, _ in page) + 40
        page += [(x, y + top, high, text) for x, y, high, text in table]
    return make_pdf(*((page, []) for page in pages)), cells, sayings


def _written(sentences: list[str], y: int, wide: int = 46) -> list[tuple]:
    """한 문단으로 이어 쓴다. 줄은 낱말 사이에서 바꾼다."""
    lines, line, size = [], "", 0.0
    for word in " ".join(sentences).split(" "):
        more = sum(1 if ord(char) > 255 else 0.5 for char in word + " ")
        if size + more > wide:
            lines, line, size = [*lines, line], "", 0.0
        line, size = f"{line}{word} ", size + more
    return [(60, y + 16 * i, 10, text) for i, text in enumerate([*lines, line])]


def changed(text: str, dice: random.Random) -> str:
    """눈에 띄게 다른 숫자. 앞쪽 두 자리 가운데 하나를 바꾸거나 두 자리의 순서를 바꾼다."""
    places = [i for i, char in enumerate(text) if char.isdigit()]
    if len(places) > 1 and text[places[0]] != text[places[1]] and text[places[1]] != "0" and dice.random() < 0.5:
        a, b = places[:2]
        swapped = list(text)
        swapped[a], swapped[b] = swapped[b], swapped[a]
        return "".join(swapped)
    at = places[0] if len(places) < 3 else dice.choice(places[:2])
    digit = int(text[at])
    new = dice.choice([d for d in range(1, 10) if abs(d - digit) >= 2])
    return f"{text[:at]}{new}{text[at + 1 :]}"


def score_made(llm: LLMClient, rerank: Callable) -> dict:
    """만든 보고서를 PDF로 읽어 끝까지 대조한다."""
    counts, wrong = Counter(), []
    path = DATA_DIR / "tracer.db"
    repo = Repo(path)
    try:
        for code in COMPANIES:
            body, cells, sayings = made_report(code, path)
            draft = read_report(body)
            calc = Calculator(repo, repo.corp_code(code), AS_OF)
            checker = TableChecker(calc)
            got = {
                (number, c.row, c.column): c.status
                for number, grid in enumerate(draft.tables, 1) for c in checker.check(grid).cells
            }
            for key, truth in cells.items():
                counts[f"표 {truth}"] += 1
                right = got.get(key) == truth
                counts[f"표 {truth} 맞음"] += right
                if not right:
                    wrong.append({"company": code, "cell": key, "want": truth, "got": got.get(key)})
            extra = [k for k, status in got.items() if k not in cells and status in (SAME, DIFFERENT, UNSURE)]
            counts["표 전망을 대조함"] += len(extra)
            searcher = Searcher(load_chunks(repo, code, AS_OF), rerank=rerank)
            results = Verifier(calc, searcher, llm, listed_names(DATA_DIR)).run(draft.text, marks=marks_in(draft))
            told = {_squeeze(r.sentence.text): r for r in results}
            for saying, want in sayings.items():
                result = told.get(_squeeze(saying))
                verdicts = {c.verdict for c in result.claims} if result else set()
                right = bool(verdicts) and (verdicts <= want if want != _FALSE else bool(verdicts & want))
                kind = "틀린 문장" if want == _FALSE else "맞는 문장" if want == _TRUE else "대조할 수 없는 문장"
                counts[kind] += 1
                counts[f"{kind} 맞음"] += right
                if want == _TRUE and verdicts & _FALSE:
                    counts["맞는 문장을 틀렸다고 함"] += 1
                if not right:
                    wrong.append({"company": code, "sentence": saying, "want": sorted(want), "got": sorted(verdicts) or "문장으로 읽지 못함"})
    finally:
        repo.close()
    return {"counts": dict(counts), "wrong": wrong}


def saved_reports() -> dict[str, dict]:
    """받아 둔 보고서 {이름: {code, as_of}}. 저작권이 있는 글이라 data/ 밖에 두지 않는다."""
    path = REPORTS / "info.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def score_changed_cells() -> dict:
    """맞던 칸의 숫자를 하나 바꿔 넣고 잡아내는지 본다."""
    rows = {}
    repo = Repo(DATA_DIR / "tracer.db")
    try:
        for name, info in saved_reports().items():
            draft = read_report((REPORTS / name / "report.pdf").read_bytes())
            checker = TableChecker(Calculator(repo, repo.corp_code(info["code"]), info["as_of"]))
            results = [checker.check(grid) for grid in draft.tables]
            spots = [(i, c) for i, result in enumerate(results) for c in result.cells if c.status == SAME and re.search(r"\d", c.text)]
            told = Counter(c.status for result in results for c in result.cells)
            dice = random.Random(name)
            found = Counter()
            for i, cell in dice.sample(spots, min(CHANGED_PER_REPORT, len(spots))):
                grid = draft.tables[i]
                old = grid.rows[cell.row].cells[cell.column]
                line = grid.rows[cell.row]
                cells = [*line.cells[: cell.column], changed(old, dice), *line.cells[cell.column + 1 :]]
                again = replace(grid, rows=[*grid.rows[: cell.row], replace(line, cells=cells), *grid.rows[cell.row + 1 :]])
                status = next((c.status for c in checker.check(again).cells if (c.row, c.column) == (cell.row, cell.column)), "없음")
                found[status] += 1
            rows[name] = {"before": dict(told), "changed": sum(found.values()), "after": dict(found)}
    finally:
        repo.close()
    return rows


def check_reports(llm: LLMClient, rerank: Callable, report: Callable[[str], None] = print) -> None:
    """받아 둔 보고서의 문장을 끝까지 대조해 보고서 옆의 run.json에 남긴다."""
    repo = Repo(DATA_DIR / "tracer.db")
    firms = listed_names(DATA_DIR)
    try:
        for name, info in saved_reports().items():
            draft = read_report((REPORTS / name / "report.pdf").read_bytes())
            calc = Calculator(repo, repo.corp_code(info["code"]), info["as_of"])
            chunks = load_chunks(repo, info["code"], info["as_of"])
            texts = {c.span_id: c.text for c in reversed(chunks)}
            results = Verifier(calc, Searcher(chunks, rerank=rerank), llm, firms).run(draft.text, marks=marks_in(draft))
            rows = [
                {
                    "sentence": r.sentence.text, "problem": r.problem,
                    "claims": [
                        {
                            "quote": c.quote, "verdict": c.verdict, "found": c.found, "reason": c.reason,
                            "votes": c.votes, "unsure": c.unsure, "notes": c.notes,
                            "evidence": [texts.get(e, "")[:600] for e in c.evidence],
                        }
                        for c in r.claims
                    ],
                }
                for r in results
            ]
            (REPORTS / name / "run.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
            failed = sum(bool(r["problem"]) for r in rows)
            report(f"보고서 {name}: {len(rows)}문장" + (f", {failed}문장은 대조하지 못함" if failed else ""))
    finally:
        repo.close()


def score_labelled(run: str = "run.json") -> dict:
    """받아 둔 보고서에서 "틀렸다"고 한 문장이 정말 틀렸는지. 라벨은 Claude가 공시를 보고 달았다."""
    rows = {}
    for name in saved_reports():
        path, answers = REPORTS / name / "truth.json", REPORTS / name / run
        if not answers.exists():
            continue
        truth = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        counts = Counter()
        for sentence in json.loads(answers.read_text(encoding="utf-8")):
            counts["문장"] += 1
            counts["대조하지 못함"] += bool(sentence["problem"])
            for claim in sentence["claims"]:
                counts[claim["verdict"]] += 1
                if claim["verdict"] not in _FALSE or claim.get("unsure"):
                    counts["확실하지 않지만 틀렸다고 봄"] += claim["verdict"] in _FALSE
                    continue
                label = truth.get(_squeeze(claim["quote"]))
                counts["틀렸다고 함"] += 1
                counts[f"틀렸다고 함: {label or '라벨 없음'}"] += 1
        rows[name] = dict(counts)
    return rows


def marks_in(draft: Draft) -> set[str]:
    return {line for line in draft.text.split("\n") if mark_of(line)}


def _squeeze(text: str) -> str:
    return re.sub(r"\s", "", text)
