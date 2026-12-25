"""XBRL의 수치를 원문 표의 칸과 연결해 Fact로 만든다.

재무제표 API는 마지막 정정본의 값만 준다. 그래서 접수번호별로 받아 둔 XBRL을
기준으로 삼고, API 응답은 맞는지 견주는 데만 쓴다.
"""

import io
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from lxml import etree

from tracer.dart_core.parser import Cell, ParsedDocument, parse_amount
from tracer.facts.accounts import ACCOUNTS, BY_XBRL_ID, find_account
from tracer.facts.model import Fact

_XBRLI = "{http://www.xbrl.org/2003/instance}"
_FS_DIV = {"ConsolidatedMember": "CFS", "SeparateMember": "OFS"}
_STATEMENT = re.compile(r"^\d+(?:-\d+)?\.?\s*(?:연결\s*)?재무제표$")


@dataclass(frozen=True)
class Context:
    fs_div: str
    start: str | None
    end: str

    @property
    def period_types(self) -> tuple[str, ...]:
        if self.start is None:
            return ("기준일",)
        start, end = date.fromisoformat(self.start), date.fromisoformat(self.end)
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        first_quarter = start.month == 1 and months == 3
        if first_quarter:
            return ("3개월", "누적")
        if months == 3:
            return ("3개월",)
        return ("누적",) if start.month == 1 else ()


def load_facts(
    rcept_no: str, document: ParsedDocument, xbrl_zip: bytes
) -> tuple[list[Fact], list[str]]:
    root = _instance(xbrl_zip)
    contexts = _contexts(root)
    tagged, statement_cells = _index_cells(document)
    facts: dict[tuple, Fact] = {}
    warnings: list[str] = []

    for node in root:
        if not isinstance(node.tag, str) or not (node.text or "").strip():
            continue
        xbrl_id = f"{node.prefix}_{etree.QName(node).localname}"
        account = BY_XBRL_ID.get(xbrl_id)
        context = contexts.get(node.get("contextRef"))
        if not account or not context:
            continue
        try:
            value = int(Decimal(node.text.strip()))
        except InvalidOperation:
            warnings.append(f"{rcept_no}: {account.name} 값을 읽을 수 없음")
            continue
        for period_type in context.period_types:
            key = (account.code, context.fs_div, period_type, context.end)
            if key in facts:
                if facts[key].value != value:
                    warnings.append(f"{rcept_no}: {account.name} {key[1:]} 값이 둘")
                continue
            cell = _tagged_cell(tagged.get((xbrl_id, node.get("contextRef")), []), value)
            cell = cell or _matching_cell(
                statement_cells.get((context.fs_div, account.code), []), value, period_type
            )
            if not cell:
                warnings.append(
                    f"{rcept_no}: {account.name} {' '.join(key[1:])} 값을 원문 표에서 못 찾음"
                )
            facts[key] = Fact(
                account=account.code,
                label=cell.row_header if cell else account.name,
                value=value,
                start_date=context.start,
                end_date=context.end,
                period_type=period_type,
                fs_div=context.fs_div,
                rcept_no=rcept_no,
                span_id=cell.span_id if cell else None,
                source="xbrl",
            )

    if facts:
        for fs_div in {key[1] for key in facts}:
            found = {key[0] for key in facts if key[1] == fs_div}
            missing = [a.name for a in ACCOUNTS.values() if a.code not in found]
            if missing:
                warnings.append(f"{rcept_no}: {fs_div} 계정 사전에 없는 항목 {', '.join(missing)}")
    return list(facts.values()), warnings


def check_with_api(facts: list[Fact], body: bytes, fs_div: str) -> tuple[int, list[str]]:
    """API 응답의 당기 값과 견준다. (견준 개수, 다른 항목)"""
    by_key: dict[tuple, list[Fact]] = {}
    for fact in facts:
        if fact.fs_div == fs_div:
            by_key.setdefault((fact.account, fact.period_type), []).append(fact)
    current = {key: max(group, key=lambda f: f.end_date) for key, group in by_key.items()}

    compared, different = 0, []
    for row in json.loads(body).get("list", []):
        account = BY_XBRL_ID.get(row["account_id"])
        if not account or row["sj_div"] not in ("BS", "IS", "CIS"):
            continue
        if account.is_balance:
            pairs = [("기준일", row["thstrm_amount"])]
        elif row["reprt_code"] == "11011":
            pairs = [("누적", row["thstrm_amount"])]
        else:
            pairs = [("3개월", row["thstrm_amount"]), ("누적", row.get("thstrm_add_amount"))]
        for period_type, text in pairs:
            fact = current.get((account.code, period_type))
            if not text or not fact:
                continue
            compared += 1
            if int(text) != fact.value:
                different.append(
                    f"{fact.rcept_no}: {fs_div} {account.name} {period_type}"
                    f" XBRL {fact.value:,} / API {int(text):,}"
                )
    return compared, different


def _instance(xbrl_zip: bytes):
    with zipfile.ZipFile(io.BytesIO(xbrl_zip)) as archive:
        name = next(n for n in archive.namelist() if n.lower().endswith(".xbrl"))
        # 회사가 만든 파일이라 네임스페이스 주소가 잘못된 것이 있다.
        parser = etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False)
        return etree.fromstring(archive.read(name), parser)


def _contexts(root) -> dict[str, Context]:
    """연결과 별도 구분만 붙은 기간을 고른다. 부문별, 자본 항목별 값은 뺀다."""
    contexts = {}
    for node in root.iter(f"{_XBRLI}context"):
        members = [e for e in node.iter() if str(e.tag).endswith("Member")]
        if len(members) != 1:
            continue
        fs_div = _FS_DIV.get((members[0].text or "").strip().split(":")[-1])
        if not fs_div:
            continue
        dates = {
            etree.QName(e).localname: e.text.strip()[:10]
            for e in node.iter(
                f"{_XBRLI}startDate", f"{_XBRLI}endDate", f"{_XBRLI}instant"
            )
        }
        end = dates.get("instant") or dates.get("endDate")
        if end:
            contexts[node.get("id")] = Context(fs_div, dates.get("startDate"), end)
    return contexts


def _index_cells(document: ParsedDocument):
    tagged: dict[tuple, list[Cell]] = {}
    statement: dict[tuple, list[Cell]] = {}
    for block in document.blocks:
        heading = next((t for t in block.toc if _STATEMENT.match(t)), None)
        for cell in block.cells:
            if cell.acode and cell.acontext:
                tagged.setdefault((cell.acode, cell.acontext), []).append(cell)
            if heading and not cell.is_header and cell.text:
                account = find_account(cell.row_header)
                if account:
                    fs_div = "CFS" if "연결" in heading else "OFS"
                    statement.setdefault((fs_div, account.code), []).append(cell)
    return tagged, statement


def _tagged_cell(cells: list[Cell], value: int) -> Cell | None:
    return next((c for c in cells if _same(c, value)), None)


def _matching_cell(cells: list[Cell], value: int, period_type: str) -> Cell | None:
    same = [c for c in cells if _same(c, value)]
    # 1분기처럼 3개월과 누적이 같은 값이면 머리글이 맞는 칸을 고른다.
    return next((c for c in same if period_type in c.col_header), same[0] if same else None)


def _same(cell: Cell, value: int) -> bool:
    amount = parse_amount(cell.text, cell.unit)
    if amount is None:
        return False
    if cell.negated:
        amount = -amount if abs(amount) == abs(value) and amount != value else amount
    scale = {"천원": 10**3, "백만원": 10**6}.get(cell.unit or "", 1)
    return abs(amount - value) < scale
