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
from tracer.facts.accounts import ACCOUNTS, BY_XBRL_ID, Account, find_account
from tracer.facts.model import Fact

_XBRLI = "{http://www.xbrl.org/2003/instance}"
_LINK = "{http://www.xbrl.org/2003/linkbase}"
_XLINK = "{http://www.w3.org/1999/xlink}"
_FS_DIV = {"ConsolidatedMember": "CFS", "SeparateMember": "OFS"}
# 매출액에서 빼는 항목이라 원문 표에 (223,409)처럼 괄호로 적는 회사가 있다.
_DEDUCTED = {"cost_of_sales", "sga"}
_STATEMENT = re.compile(r"^\d+(?:-\d+)?\.?\s*(?:연결\s*)?재무제표$")


@dataclass(frozen=True)
class Context:
    fs_div: str
    start: str | None
    end: str

    def period_types(self, fiscal_month: int) -> tuple[str, ...]:
        if self.start is None:
            return ("기준일",)
        start, end = date.fromisoformat(self.start), date.fromisoformat(self.end)
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        from_first_month = start.month == fiscal_month % 12 + 1
        if months == 3:
            return ("3개월", "누적") if from_first_month else ("3개월",)
        return ("누적",) if from_first_month else ()


def load_facts(
    rcept_no: str, document: ParsedDocument, xbrl_zip: bytes, fiscal_month: int = 12
) -> tuple[list[Fact], list[str]]:
    root = _instance(xbrl_zip)
    contexts = _contexts(root)
    tagged, statement_cells = _index_cells(document)
    facts: dict[tuple, Fact] = {}
    warnings: list[str] = []
    own_ids = _company_ids(xbrl_zip)

    # 표준 계정 ID를 먼저 읽는다. 회사가 만든 ID는 표준 ID로 못 찾은 항목에만 쓴다.
    standard, own = [], []
    for node in root:
        if not isinstance(node.tag, str) or not (node.text or "").strip():
            continue
        xbrl_id = f"{node.prefix}_{etree.QName(node).localname}"
        context = contexts.get(node.get("contextRef"))
        if context and xbrl_id in BY_XBRL_ID:
            standard.append((node, xbrl_id, BY_XBRL_ID[xbrl_id], context))
        elif context and xbrl_id in own_ids:
            own.append((node, xbrl_id, own_ids[xbrl_id], context))
    known = {(account.code, context.fs_div) for _, _, account, context in standard}
    own = [row for row in own if (row[2].code, row[3].fs_div) not in known]

    for node, xbrl_id, account, context in standard + own:
        is_own = xbrl_id in own_ids
        try:
            value = int(Decimal(node.text.strip()))
        except InvalidOperation:
            warnings.append(f"{rcept_no}: {account.name} 값을 읽을 수 없음")
            continue
        for period_type in context.period_types(fiscal_month):
            key = (account.code, context.fs_div, period_type, context.end)
            if key in facts:
                if facts[key].value != value:
                    warnings.append(f"{rcept_no}: {account.name} {key[1:]} 값이 둘")
                continue
            either_sign = account.code in _DEDUCTED
            cells = tagged.get((xbrl_id, node.get("contextRef")), []) + statement_cells.get(
                (context.fs_div, account.code), []
            )
            cell = _matching_cell(cells, value, period_type, either_sign)
            if not cell and is_own:
                continue  # 이름만 같은 다른 항목일 수 있어 원문 표에서 확인될 때만 쓴다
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
                source="xbrl_label" if is_own else "xbrl",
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


def _company_ids(xbrl_zip: bytes) -> dict[str, Account]:
    """회사가 따로 만든 계정 ID 중 한글 이름이 손익 계정과 같은 것. 예: 영업수익은 매출액이다."""
    with zipfile.ZipFile(io.BytesIO(xbrl_zip)) as archive:
        name = next((n for n in archive.namelist() if n.lower().endswith("_lab-ko.xml")), None)
        if not name:
            return {}
        parser = etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False)
        root = etree.fromstring(archive.read(name), parser)
    places, labels, arcs = {}, {}, []
    for node in root.iter(f"{_LINK}loc", f"{_LINK}label", f"{_LINK}labelArc"):
        kind = etree.QName(node).localname
        if kind == "loc":
            places[node.get(f"{_XLINK}label")] = node.get(f"{_XLINK}href", "").split("#")[-1]
        elif kind == "label":
            labels.setdefault(node.get(f"{_XLINK}label"), []).append(node.text or "")
        else:
            arcs.append((node.get(f"{_XLINK}from"), node.get(f"{_XLINK}to")))
    found = {}
    for place, label in arcs:
        xbrl_id = places.get(place, "")
        if not xbrl_id.startswith("entity"):
            continue
        accounts = {a for a in map(find_account, labels.get(label, [])) if a and not a.is_balance}
        if len(accounts) == 1:
            found[xbrl_id] = accounts.pop()
    return found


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


def _matching_cell(
    cells: list[Cell], value: int, period_type: str, either_sign: bool
) -> Cell | None:
    same = [c for c in cells if _same(c, value, either_sign)]
    # 1분기처럼 3개월과 누적이 같은 값이면 머리글이 맞는 칸을 고른다.
    return next((c for c in same if period_type in c.col_header), same[0] if same else None)


def _same(cell: Cell, value: int, either_sign: bool) -> bool:
    amount = parse_amount(cell.text, cell.unit)
    if amount is None:
        return False
    if either_sign:
        amount, value = abs(amount), abs(value)
    if cell.negated:
        amount = -amount if abs(amount) == abs(value) and amount != value else amount
    scale = {"천원": 10**3, "백만원": 10**6}.get(cell.unit or "", 1)
    return abs(amount - value) < scale
