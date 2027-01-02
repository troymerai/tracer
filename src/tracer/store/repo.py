"""SQLite 읽기와 쓰기."""

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from tracer.dart_core.parser import ParsedDocument
from tracer.dart_core.versions import Filing, group_id, parse_report_name
from tracer.facts.model import Fact

SCHEMA = Path(__file__).with_name("schema.sql")


class Repo:
    def __init__(self, path: Path, read_only: bool = False):
        self.path = path
        self._read_only = read_only  # 체험판은 읽기만 한다
        self._own = threading.local()
        self._opened: list[sqlite3.Connection] = []
        if read_only:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db.executescript(SCHEMA.read_text(encoding="utf-8"))

    @property
    def db(self) -> sqlite3.Connection:
        """스레드마다 따로 연다. 여러 문장을 함께 대조할 때 연결 하나를 나누어 쓰면 읽다가 오류가 난다."""
        if not hasattr(self._own, "db"):
            # 공시를 저장하는 동안 다른 화면에서 읽으면 서로 기다린다. 닫는 일은 다른 스레드에서 한다.
            name = f"{self.path.absolute().as_uri()}?mode=ro" if self._read_only else self.path
            self._own.db = sqlite3.connect(name, timeout=60, check_same_thread=False, uri=self._read_only)
            self._opened.append(self._own.db)
        return self._own.db

    def close(self) -> None:
        for db in self._opened:
            db.close()

    def log_call(self, endpoint: str, params: dict, status: str, size: int) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO api_call (called_at, endpoint, params, status, bytes)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                    endpoint,
                    json.dumps(params, ensure_ascii=False),
                    status,
                    size,
                ),
            )

    def save_company(self, corp_code: str, stock_code: str, name: str, fiscal_month: int) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO company VALUES (?, ?, ?, ?)",
                (corp_code, stock_code, name, fiscal_month),
            )

    def fiscal_month(self, corp_code: str) -> int:
        row = self.db.execute(
            "SELECT fiscal_month FROM company WHERE corp_code = ?", (corp_code,)
        ).fetchone()
        return row[0] if row else 12

    def company_name(self, corp_code: str) -> str:
        row = self.db.execute(
            "SELECT name FROM company WHERE corp_code = ?", (corp_code,)
        ).fetchone()
        return row[0] if row else ""

    def save_filings(self, items: list[dict]) -> None:
        """공시 목록 항목을 저장하고, 묶음마다 정정 순서를 다시 매긴다."""
        rows = []
        for item in items:
            name = parse_report_name(item["report_nm"])
            rows.append(
                (
                    item["rcept_no"],
                    item["corp_code"],
                    item["stock_code"],
                    item["report_nm"].strip(),
                    item["category"],
                    name.kind,
                    item["rcept_dt"],
                    name.period,
                    group_id(item["corp_code"], name),
                    int("철" in item.get("rm", "")),
                )
            )
        with self.db:
            self.db.executemany(
                "INSERT INTO filing (rcept_no, corp_code, stock_code, report_name, category,"
                " kind, rcept_date, period, group_id, withdrawn)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (rcept_no) DO UPDATE SET"
                " report_name = excluded.report_name, kind = excluded.kind,"
                " period = excluded.period,"
                " group_id = COALESCE(excluded.group_id, filing.group_id),"
                " withdrawn = excluded.withdrawn",
                rows,
            )
            self._number_corrections()

    def clear_ambiguous_groups(self, stock_code: str) -> None:
        """같은 날 같은 이름으로 낸 별개의 주요사항보고서는 묶지 않는다."""
        with self.db:
            self.db.execute(
                "UPDATE filing SET group_id = NULL, correction_order = NULL"
                " WHERE stock_code = ? AND kind IS NULL AND group_id IN ("
                "  SELECT group_id FROM filing WHERE report_name NOT LIKE '[%'"
                "  GROUP BY group_id HAVING COUNT(*) > 1)",
                (stock_code,),
            )

    def _number_corrections(self) -> None:
        self.db.execute(
            "UPDATE filing SET correction_order = ("
            " SELECT COUNT(*) FROM filing AS earlier"
            " WHERE earlier.group_id = filing.group_id"
            " AND earlier.rcept_no < filing.rcept_no)"
            " WHERE group_id IS NOT NULL"
        )

    def company_filings(self, stock_code: str) -> list[tuple[str, str | None, str, str, str]]:
        """(접수번호, 정기보고서 종류, 보고서명, 접수일, 이미 나눈 버전) 목록."""
        return self.db.execute(
            "SELECT f.rcept_no, f.kind, f.report_name, f.rcept_date,"
            " COALESCE(p.parser_version, '')"
            " FROM filing AS f LEFT JOIN parse_run AS p USING (rcept_no)"
            " WHERE f.stock_code = ? ORDER BY f.rcept_no",
            (stock_code,),
        ).fetchall()

    def corp_code(self, stock_code: str) -> str | None:
        row = self.db.execute(
            "SELECT corp_code FROM filing WHERE stock_code = ? LIMIT 1", (stock_code,)
        ).fetchone()
        return row[0] if row else None

    def save_parsed(
        self,
        rcept_no: str,
        version: str,
        documents: list[ParsedDocument],
        facts: list[Fact],
        warnings: list[str],
    ) -> None:
        """한 공시의 결과를 통째로 바꾼다. 중간에 멈추면 아무것도 바뀌지 않는다."""
        spans = []
        for doc in documents:
            for block in doc.blocks:
                toc = " > ".join(block.toc)
                tail = (doc.source_hash, version)
                spans.append(
                    (block.span_id, rcept_no, block.kind, block.text, toc, "", "", block.unit)
                    + tail
                )
                spans.extend(
                    (c.span_id, rcept_no, "셀", c.text, toc, c.row_header, c.col_header, c.unit)
                    + tail
                    for c in block.cells
                    if c.text and not c.is_header
                )
        with self.db:
            self.db.execute("DELETE FROM fact WHERE rcept_no = ?", (rcept_no,))
            self.db.execute("DELETE FROM span WHERE rcept_no = ?", (rcept_no,))
            self.db.executemany("INSERT INTO span VALUES (?,?,?,?,?,?,?,?,?,?)", spans)
            self.db.executemany(
                "INSERT INTO fact (account_code, label, value, start_date, end_date,"
                " period_type, fs_div, rcept_no, span_id, source)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                [
                    (f.account, f.label, f.value, f.start_date, f.end_date)
                    + (f.period_type, f.fs_div, f.rcept_no, f.span_id, f.source)
                    for f in facts
                ],
            )
            self.db.execute(
                "INSERT OR REPLACE INTO parse_run VALUES (?, ?, ?, ?)",
                (
                    rcept_no,
                    version,
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                    json.dumps(warnings, ensure_ascii=False),
                ),
            )

    def group_filings(self, group: str, need_body: bool = True) -> list[Filing]:
        rows = self.db.execute(
            "SELECT rcept_no, report_name, rcept_date, withdrawn, EXISTS ("
            "  SELECT 1 FROM span WHERE span.rcept_no = filing.rcept_no"
            "  AND toc_path LIKE '%재무에 관한 사항%')"
            " FROM filing WHERE group_id = ?",
            (group,),
        ).fetchall()
        return [
            Filing(no, name, day, bool(gone), bool(body) or not need_body)
            for no, name, day, gone, body in rows
        ]

    def fact(
        self, rcept_no: str, account: str, fs_div: str, period_type: str, end_date: str
    ) -> Fact | None:
        row = self.db.execute(
            "SELECT account_code, label, value, start_date, end_date, period_type, fs_div,"
            " rcept_no, span_id, source FROM fact WHERE rcept_no = ? AND account_code = ?"
            " AND fs_div = ? AND period_type = ? AND end_date = ?",
            (rcept_no, account, fs_div, period_type, end_date),
        ).fetchone()
        return Fact(*row) if row else None

    def has_statement(self, rcept_no: str, fs_div: str) -> bool:
        """그 보고서에 연결(CFS)이나 별도(OFS) 재무제표 수치가 있는지."""
        return bool(
            self.db.execute(
                "SELECT 1 FROM fact WHERE rcept_no = ? AND fs_div = ? LIMIT 1", (rcept_no, fs_div)
            ).fetchone()
        )

    def parse_warnings(self, stock_code: str) -> list[tuple[str, str, str]]:
        """(보고서명, 접수일, 문구). 공시를 나눌 때 남긴 기록이다."""
        rows = self.db.execute(
            "SELECT report_name, rcept_date, warnings FROM parse_run JOIN filing USING (rcept_no)"
            " WHERE stock_code = ? ORDER BY rcept_no",
            (stock_code,),
        )
        return [(name, day, text) for name, day, texts in rows for text in json.loads(texts)]

    def unlinked_facts(self, stock_code: str) -> list[tuple]:
        """원문 표에서 자리를 못 찾은 수치."""
        return self.db.execute(
            "SELECT report_name, rcept_date, rcept_no, label, period_type, end_date, fs_div"
            " FROM fact JOIN filing USING (rcept_no)"
            " WHERE stock_code = ? AND span_id IS NULL ORDER BY rcept_no, end_date, label",
            (stock_code,),
        ).fetchall()

    def filing_groups(self, stock_code: str) -> list[list[Filing]]:
        """정정 관계인 공시끼리 묶은 목록. 묶음을 모르는 공시는 혼자 둔다."""
        rows = self.db.execute(
            "SELECT DISTINCT COALESCE(group_id, '') FROM filing WHERE stock_code = ?",
            (stock_code,),
        ).fetchall()
        groups = [self.group_filings(g, need_body=not g.count("주요사항")) for (g,) in rows if g]
        alone = self.db.execute(
            "SELECT rcept_no, report_name, rcept_date, withdrawn FROM filing"
            " WHERE stock_code = ? AND group_id IS NULL",
            (stock_code,),
        ).fetchall()
        return groups + [[Filing(no, name, day, bool(gone))] for no, name, day, gone in alone]

    def latest_period(self, stock_code: str, as_of: str) -> str | None:
        """작성일까지 나온 정기보고서 중 가장 최근 기간. 2026.09"""
        row = self.db.execute(
            "SELECT MAX(period) FROM filing WHERE stock_code = ? AND rcept_date <= ?"
            " AND kind IS NOT NULL AND withdrawn = 0"
            " AND rcept_no IN (SELECT rcept_no FROM fact)",
            (stock_code, as_of),
        ).fetchone()
        return row[0]

    def span_place(self, span_id: str) -> tuple[str, str, str, str] | None:
        """(접수번호, 보고서명, 접수일, 목차)"""
        return self.db.execute(
            "SELECT rcept_no, report_name, rcept_date, toc_path"
            " FROM span JOIN filing USING (rcept_no) WHERE span_id = ?",
            (span_id,),
        ).fetchone()

    def filing_name(self, rcept_no: str) -> tuple[str, str]:
        """(보고서명, 접수일)"""
        return self.db.execute(
            "SELECT report_name, rcept_date FROM filing WHERE rcept_no = ?", (rcept_no,)
        ).fetchone()

    def stock_codes(self) -> list[str]:
        """원문까지 다 나눠 둔 회사. 처음 받다가 멈춘 회사는 뺀다."""
        rows = self.db.execute(
            "SELECT DISTINCT stock_code FROM filing JOIN parse_run USING (rcept_no)"
            " WHERE stock_code NOT IN (SELECT stock_code FROM fetch WHERE finished_at IS NULL)"
            " ORDER BY 1"
        )
        return [code for (code,) in rows]

    def start_fetch(self, stock_code: str) -> None:
        if stock_code in self.stock_codes():
            return  # 예전에 받은 것은 새 공시를 받는 동안에도 쓸 수 있다
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO fetch VALUES (?, NULL)", (stock_code,))

    def finish_fetch(self, stock_code: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO fetch VALUES (?, ?)",
                (stock_code, datetime.now().astimezone().isoformat(timespec="seconds")),
            )

    def fetched(self) -> dict[str, str | None]:
        """{종목코드: 마지막으로 끝까지 받은 시각}"""
        return dict(self.db.execute("SELECT stock_code, finished_at FROM fetch"))

    def blocks(self, rcept_no: str) -> list[tuple[str, str, str, str, str | None]]:
        """본문의 문단과 표를 문서 순서대로 준다. 첨부 감사보고서는 주석과 겹쳐 뺀다."""
        return self.db.execute(
            "SELECT span_id, kind, text, toc_path, unit FROM span"
            " WHERE rcept_no = ? AND kind IN ('문단', '표') AND span_id LIKE ? ORDER BY rowid",
            (rcept_no, f"{rcept_no}#%"),
        ).fetchall()

    def table_rows(self, table_id: str) -> list[list[tuple[str, str, str]]]:
        """표의 값 칸을 줄마다 (값, 행 이름, 열 이름)으로 준다."""
        rows: dict[str, list[tuple[str, str, str]]] = {}
        found = self.db.execute(
            "SELECT span_id, text, row_header, col_header FROM span"
            " WHERE span_id > ? AND span_id < ? AND kind = '셀' ORDER BY rowid",
            (f"{table_id}#r", f"{table_id}#s"),
        )
        for span_id, text, row, col in found:
            number = span_id.rpartition("#r")[2].partition("c")[0]
            rows.setdefault(number, []).append((text, row or "", col or ""))
        return list(rows.values())

    def filing_cells(self, rcept_no: str) -> dict[str, list[list[tuple[str, str, str]]]]:
        """보고서 한 건의 표마다, 줄마다 (값, 행 이름, 열 이름)."""
        tables: dict[str, dict[str, list[tuple[str, str, str]]]] = {}
        found = self.db.execute(
            "SELECT span_id, text, row_header, col_header FROM span"
            " WHERE span_id > ? AND span_id < ? AND kind = '셀' ORDER BY rowid",
            (f"{rcept_no}#", f"{rcept_no}$"),
        )
        for span_id, text, row, col in found:
            table, _, place = span_id.rpartition("#r")
            number = place.partition("c")[0]
            tables.setdefault(table, {}).setdefault(number, []).append((text, row or "", col or ""))
        return {table: list(rows.values()) for table, rows in tables.items()}

    def save_first_label(
        self, item_id: str, labeler: str, verdict: str, evidence: list[str], seconds: float,
        memo: str,
    ) -> None:
        """AI 답을 보기 전의 판정. 한 번 저장하면 바꾸지 못한다."""
        with self.db:
            self.db.execute(
                "INSERT INTO label (item_id, labeler, first_verdict, evidence_spans, seconds,"
                " memo, saved_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    item_id, labeler, verdict, json.dumps(evidence), seconds, memo,
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                ),
            )

    def accept_draft(
        self, item_id: str, labeler: str, verdict: str, evidence: list[str], memo: str
    ) -> None:
        """AI 초안을 그대로 확정한다. 직접 푼 답이 아니므로 첫 답과 시간은 비워 둔다."""
        with self.db:
            self.db.execute(
                "INSERT INTO label (item_id, labeler, verdict, evidence_spans, memo, saved_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    item_id, labeler, verdict, json.dumps(evidence), memo,
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                ),
            )

    def confirm_label(
        self, item_id: str, labeler: str, verdict: str, evidence: list[str], memo: str
    ) -> None:
        with self.db:
            self.db.execute(
                "UPDATE label SET verdict = ?, evidence_spans = ?, memo = ?"
                " WHERE item_id = ? AND labeler = ?",
                (verdict, json.dumps(evidence), memo, item_id, labeler),
            )

    def labels(self, labeler: str) -> dict[str, dict]:
        rows = self.db.execute(
            "SELECT item_id, first_verdict, verdict, evidence_spans, seconds, memo FROM label"
            " WHERE labeler = ?",
            (labeler,),
        )
        return {
            item: {
                "first": first, "verdict": final, "evidence": json.loads(spans),
                "seconds": seconds, "memo": memo,
            }
            for item, first, final, spans, seconds, memo in rows
        }

    def set_group(self, rcept_no: str, group: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE filing SET group_id = ? WHERE rcept_no = ?", (group, rcept_no)
            )
            self._number_corrections()
