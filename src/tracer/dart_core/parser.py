"""공시 원문을 문단과 표 칸으로 나누고 ID를 붙인다.

ID는 문서 안의 순서로 정한다. 같은 원문이면 다시 나눠도 바뀌지 않는다.
  접수번호#p-41            문단
  접수번호#tbl-3           표
  접수번호#tbl-3#r2c2      칸 (병합을 펼친 뒤의 행과 열, 1부터)
첨부 감사보고서는 파일 이름이 앞에 온다. 예: 20260316001088_00760#p-1
"""

import hashlib
import html
import io
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from lxml import etree

PARSER_VERSION = "2"

# DART 문서 양식에서 쓰는 태그. 본문에 "<당기말>"처럼 꺾쇠를 그냥 쓴 곳이 많아서
# 여기에 없는 이름은 태그가 아니라 글자로 읽는다.
TAGS = (
    "DOCUMENT DOCUMENT-NAME FORMULA-VERSION COMPANY-NAME SUMMARY EXTRACTION BODY COVER"
    " COVER-TITLE CORRECTION LIBRARY SECTION-1 SECTION-2 SECTION-3 SECTION-4 SECTION-5"
    " TITLE P SPAN A PGBRK IMAGE IMG IMG-CAPTION TABLE-GROUP TABLE COLGROUP COL THEAD"
    " TBODY TFOOT TR TH TD TE TU"
).split()
_NOT_TAG = re.compile(
    r"<(?!/?(?:%s)[\s/>]|!--|\?xml)" % "|".join(sorted(TAGS, key=len, reverse=True))
)
# 영문 이름은 쓰지 않는다. ENG=""Increase..."처럼 따옴표가 겹친 것이 있으면 거기서부터
# 문서 구조가 어긋나 뒤쪽 표를 잃으므로 미리 지운다.
_ENGLISH = re.compile(r"""\sENG="[^<>]*?"(?=\s+[A-Z][A-Z-]*="|\s*/?>)""")
_TABLE_TAG = re.compile(r"<TABLE[\s>]")
_NOT_ENTITY = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")

CELL_TAGS = {"TH", "TD", "TE", "TU"}
_NUMBER = re.compile(r"^[\s(\[△▲\-+]*\d[\d,]*(?:\.\d+)?\s*%?[\s)\]]*$")
_YEAR = re.compile(r"^(?:19|20)\d{2}$")
_DASH = {"-", "−", "―", "–"}
_UNIT = re.compile(r"[(\[]\s*단\s*위\s*[:：]\s*([^)\]]+?)\s*[)\]]")
_UNIT_ONLY = re.compile(r"^[(\[]?\s*단\s*위\s*[:：]\s*([^)\]]+?)\s*[)\]]?$")


@dataclass
class Cell:
    span_id: str
    row: int
    col: int
    rowspan: int
    colspan: int
    text: str
    is_header: bool = False
    row_header: str = ""
    col_header: str = ""
    unit: str | None = None
    acode: str | None = None  # XBRL 계정. 2025년 이후 재무제표 표에만 있다
    acontext: str | None = None
    negated: bool = False


@dataclass
class Block:
    span_id: str
    kind: str  # 제목, 문단, 표
    text: str
    toc: tuple[str, ...]
    cells: list[Cell] = field(default_factory=list)
    unit: str | None = None


@dataclass
class ParsedDocument:
    doc_id: str
    source_hash: str
    blocks: list[Block]
    warnings: list[str]


def parse_zip(rcept_no: str, body: bytes) -> list[ParsedDocument]:
    """압축 안의 문서를 모두 나눈다. 본문이 맨 앞에 온다."""
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        names = [n for n in archive.namelist() if n.lower().endswith(".xml")]
        names.sort(key=lambda n: (PurePosixPath(n).stem != rcept_no, n))
        return [parse_document(PurePosixPath(n).stem, archive.read(n)) for n in names]


def clean_source(raw: bytes) -> str:
    """태그가 아닌 꺾쇠와 홀로 쓴 &를 글자로 바꾼다."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp949", errors="replace")
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text)
    text = text.replace("&cr;", "\n").replace("&nbsp;", " ")
    return _ENGLISH.sub("", _NOT_ENTITY.sub("&amp;", _NOT_TAG.sub("&lt;", text)))


def parse_document(doc_id: str, raw: bytes) -> ParsedDocument:
    parser = etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False)
    source = clean_source(raw)
    try:
        root = etree.fromstring(source.encode("utf-8"), parser)
    except etree.XMLSyntaxError:  # 빈 파일
        root = None
    warnings = [f"{doc_id}: 원문 {e.line}줄 {e.message}" for e in parser.error_log]
    walker = _Walker(doc_id, warnings)
    if root is not None:
        walker.walk(root, ())
    lost = len(_TABLE_TAG.findall(source)) - walker.tables
    if lost:
        warnings.append(f"{doc_id}: 표 {lost}개를 읽지 못함")
    return ParsedDocument(doc_id, hashlib.sha256(raw).hexdigest(), walker.blocks, warnings)


class _Walker:
    def __init__(self, doc_id: str, warnings: list[str]):
        self.doc_id = doc_id
        self.warnings = warnings
        self.blocks: list[Block] = []
        self.paragraphs = 0
        self.tables = 0

    def walk(self, node, outer: tuple[str, ...]) -> None:
        toc = outer
        for child in node:
            tag = child.tag
            if not isinstance(tag, str) or tag in ("SUMMARY", "IMAGE", "COLGROUP"):
                continue
            if tag in ("TITLE", "COVER-TITLE"):
                title = _text(child)
                if title:
                    # 제목은 자기가 든 구역 전체의 목차가 된다.
                    if title.replace(" ", "") != "목차":
                        toc = (*outer, title)
                    self._add("제목", title, toc)
            elif tag == "P":
                text = _text(child)
                if text:
                    self._add("문단", text, toc)
                self._nested_tables(child, toc)
            elif tag == "TABLE":
                self._table(child, toc)
            else:
                self.walk(child, toc)

    def _add(self, kind: str, text: str, toc: tuple[str, ...]) -> None:
        self.paragraphs += 1
        self.blocks.append(Block(f"{self.doc_id}#p-{self.paragraphs}", kind, text, toc))

    def _nested_tables(self, node, toc: tuple[str, ...]) -> None:
        for child in node:
            if child.tag == "TABLE":
                self._table(child, toc)
            elif isinstance(child.tag, str):
                self._nested_tables(child, toc)

    def _table(self, node, toc: tuple[str, ...]) -> None:
        self.tables += 1
        table_id = f"{self.doc_id}#tbl-{self.tables}"
        cells, head_rows, nested = _read_cells(node, table_id)
        block = Block(table_id, "표", _table_text(cells), toc, cells)
        if cells:
            _mark_headers(cells, head_rows)
            block.unit = self._unit(block)
            _apply_unit(block)
        self.blocks.append(block)
        if any(_holds_picture(cell, node) for cell in node.iter(*CELL_TAGS)):
            self.warnings.append(f"{table_id}: 표 안에 그림이 있어 그림 속 글자는 읽지 못함")
        for inner in nested:
            self._table(inner, toc)

    def _unit(self, block: Block) -> str | None:
        """표 안의 "(단위: 원)" 칸을 먼저 보고, 없으면 바로 위 문구를 본다."""
        found = _units(c.text for c in block.cells if _UNIT_ONLY.match(c.text))
        if not found:
            for above in reversed(self.blocks[-3:]):
                if above.kind == "표" and any(_is_value(c.text) for c in above.cells):
                    break
                if above.kind == "제목":
                    break
                texts = [c.text for c in above.cells] if above.kind == "표" else [above.text]
                found = _units(m.group(0) for t in texts for m in _UNIT.finditer(t))
                if found:
                    break
        if len(found) > 1:
            self.warnings.append(f"{block.span_id}: 단위가 여럿이라 비워 둠 ({', '.join(found)})")
        return found[0] if len(found) == 1 else None


def _units(texts) -> list[str]:
    found: list[str] = []
    for text in texts:
        match = _UNIT_ONLY.match(text)
        for unit in re.split(r"[,/、]", match.group(1)) if match else ():
            unit = re.sub(r"\s", "", unit)
            if unit and unit not in found:
                found.append(unit)
    return found


def _apply_unit(block: Block) -> None:
    """머리글에 "주당금액(단위: 원)"처럼 따로 적힌 단위가 있으면 그 칸에는 그것을 쓴다."""
    for cell in block.cells:
        own = _units(
            m.group(0)
            for header in (cell.row_header, cell.col_header)
            for m in _UNIT.finditer(header)
        )
        if own:
            cell.unit = own[0] if len(own) == 1 else None
        else:
            cell.unit = block.unit


def _text(node) -> str:
    """안에 든 표를 뺀 글자. 문단 사이는 한 칸 띄운다."""

    def pieces(element) -> Iterator[str]:
        yield element.text or ""
        for child in element:
            if isinstance(child.tag, str) and child.tag not in ("TABLE", "IMAGE"):
                yield " " if child.tag == "P" else ""
                yield from pieces(child)
                yield " " if child.tag == "P" else ""
            yield child.tail or ""

    return " ".join("".join(pieces(node)).split())


def _holds_picture(cell, table) -> bool:
    """글자 없이 그림만 든 칸. 안쪽 표의 칸은 그 표에서 따로 본다."""
    if next(a for a in cell.iterancestors() if a.tag == "TABLE") is not table:
        return False
    return next(cell.iter("IMAGE", "IMG"), None) is not None and not _text(cell)


def _span(cell, name: str) -> int:
    value = cell.get(name) or "1"
    return max(1, int(value)) if value.isdigit() else 1


def _read_cells(node, table_id: str) -> tuple[list[Cell], int, list]:
    rows = []
    head_rows = 0
    for part in node:
        if part.tag == "TR":
            rows.append(part)
        elif part.tag in ("THEAD", "TBODY", "TFOOT"):
            inside = [r for r in part if r.tag == "TR"]
            if part.tag == "THEAD":
                head_rows += len(inside)
            rows.extend(inside)

    cells: list[Cell] = []
    nested = []
    taken: set[tuple[int, int]] = set()
    for r, row in enumerate(rows):
        c = 0
        for node_cell in row:
            if node_cell.tag not in CELL_TAGS:
                continue
            while (r, c) in taken:
                c += 1
            height = min(_span(node_cell, "ROWSPAN"), len(rows) - r)
            width = _span(node_cell, "COLSPAN")
            taken.update((r + i, c + j) for i in range(height) for j in range(width))
            cells.append(
                Cell(
                    span_id=f"{table_id}#r{r + 1}c{c + 1}",
                    row=r,
                    col=c,
                    rowspan=height,
                    colspan=width,
                    text=_text(node_cell),
                    acode=node_cell.get("ACODE"),
                    acontext=node_cell.get("ACONTEXT"),
                    negated=node_cell.get("ANEGATED") == "Y",
                )
            )
            nested.extend(
                t
                for t in node_cell.iter("TABLE")
                if next(a for a in t.iterancestors() if a.tag == "TABLE") is node
            )
            c += width
    return cells, head_rows, nested


def _is_value(text: str) -> bool:
    text = text.strip()
    return text in _DASH or bool(_NUMBER.match(text) and not _YEAR.match(text))


def _mark_headers(cells: list[Cell], head_rows: int) -> None:
    n_rows = max(c.row + c.rowspan for c in cells)
    if n_rows == 1:
        return
    if not head_rows:
        # THEAD가 없으면 첫 숫자가 나오기 전까지를 머리글로 본다.
        value_rows = [c.row for c in cells if _is_value(c.text)]
        head_rows = min(value_rows) if value_rows else 1
    head_rows = min(head_rows, n_rows - 1)

    numbers: dict[int, list[bool]] = {}
    for cell in cells:
        if cell.row >= head_rows and cell.text:
            numbers.setdefault(cell.col, []).append(_is_value(cell.text))
    value_cols = [col for col, flags in numbers.items() if sum(flags) * 2 >= len(flags)]
    label_cols = max(1, min(value_cols, default=1))

    top: dict[int, list[str]] = {}
    left: dict[int, list[str]] = {}
    for cell in cells:
        cell.is_header = cell.row < head_rows or cell.col < label_cols
        if not cell.text:
            continue
        if cell.row < head_rows:
            for col in range(cell.col, cell.col + cell.colspan):
                _append_new(top.setdefault(col, []), cell.text)
        elif cell.col < label_cols:
            for row in range(cell.row, cell.row + cell.rowspan):
                _append_new(left.setdefault(row, []), cell.text)
    for cell in cells:
        if not cell.is_header:
            cell.row_header = " > ".join(left.get(cell.row, []))
            cell.col_header = " > ".join(top.get(cell.col, []))


def _append_new(items: list[str], text: str) -> None:
    if text not in items:
        items.append(text)


def _table_text(cells: list[Cell]) -> str:
    lines: dict[int, list[str]] = {}
    for cell in cells:
        if cell.text:
            lines.setdefault(cell.row, []).append(cell.text)
    return "\n".join(" | ".join(lines[r]) for r in sorted(lines))


def parse_amount(text: str, unit: str | None) -> int | None:
    """칸의 글자를 원 단위 정수로 바꾼다. 단위를 모르면 추측하지 않는다."""
    scale = {"원": 1, "천원": 10**3, "백만원": 10**6, "억원": 10**8}.get(unit or "")
    if scale is None:
        return None
    text = text.strip()
    if text in _DASH:
        return 0
    if not _NUMBER.match(text) or "%" in text or "." in text:
        return None
    sign = -1 if re.match(r"^\s*[(△▲\-]", text) else 1
    return sign * int(re.sub(r"\D", "", text)) * scale


def render_html(document: ParsedDocument) -> str:
    """화면에 띄울 HTML. 글자만 골라 새로 만들므로 원문의 태그나 링크는 섞이지 않는다."""
    out = ['<article class="filing">']
    toc: tuple[str, ...] | None = None
    section = 0
    for block in document.blocks:
        if block.toc != toc:
            if toc is not None:
                out.append("</section>")
            section += 1
            toc = block.toc
            path = html.escape(" > ".join(toc))
            out.append(f'<section id="{document.doc_id}#s-{section}" data-toc="{path}">')
        if block.kind == "표":
            out.append(_table_html(block))
        elif block.kind == "제목":
            level = min(len(block.toc) + 1, 6)
            out.append(
                f'<h{level} id="{block.span_id}">{html.escape(block.text)}</h{level}>'
            )
        else:
            out.append(f'<p id="{block.span_id}">{html.escape(block.text)}</p>')
    if toc is not None:
        out.append("</section>")
    out.append("</article>")
    return "\n".join(out)


def _table_html(block: Block) -> str:
    out = [f'<table id="{block.span_id}">']
    row = None
    for cell in block.cells:
        if cell.row != row:
            if row is not None:
                out.append("</tr>")
            out.append("<tr>")
            row = cell.row
        tag = "th" if cell.is_header else "td"
        spans = "".join(
            f' {name}="{size}"'
            for name, size in (("rowspan", cell.rowspan), ("colspan", cell.colspan))
            if size > 1
        )
        out.append(f'<{tag} id="{cell.span_id}"{spans}>{html.escape(cell.text)}</{tag}>')
    if row is not None:
        out.append("</tr>")
    out.append("</table>")
    return "".join(out)
