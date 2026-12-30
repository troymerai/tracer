"""초안 파일에서 글을 꺼낸다. 파일은 저장하지 않는다."""

import io
import re
import zipfile
from collections import Counter

import docx
from docx.table import Table
from lxml import etree

from tracer.drafts.common import MAX_UNPACKED, OLE, DraftError
from tracer.drafts.hwp import read_hwp
from tracer.drafts.report import Draft, read_report
from tracer.drafts.sentences import is_table_row

MAX_BYTES = 10 * 1024 * 1024


AS_PDF = "PDF로 저장해서 올리면 표의 숫자까지 대조합니다"


def extract_text(name: str, body: bytes) -> str:
    return read_draft(name, body).text


def read_draft(name: str, body: bytes) -> Draft:
    if len(body) > MAX_BYTES:
        raise DraftError("파일이 10MB를 넘습니다.")
    suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if suffix == "txt":
        draft = Draft(_plain(body))
    elif suffix == "docx":
        draft = _with_notes(*_docx(body))
    elif suffix in ("hwp", "hwpx"):  # 확장자를 바꿔 저장한 파일이 있어 내용으로 가린다
        draft = _with_notes(*_hangul(body))
    elif suffix == "pdf":
        draft = read_report(body)
    else:
        raise DraftError("docx, hwp, hwpx, pdf, txt만 읽을 수 있습니다.")
    if not draft.text.strip():
        raise DraftError("파일에 글이 없습니다.")
    return draft


def _with_notes(text: str, unread: Counter) -> Draft:
    """Word와 한글은 글만 읽는다. 무엇이 빠졌는지 알려 준다."""
    draft = Draft(text)
    missed = [f"{name} {unread[name]}개" for name in ("사진", "그래프", "글상자") if unread[name]]
    if missed:
        draft.notes.append(f"{', '.join(missed)}는 읽지 못했습니다")
    if any(map(is_table_row, text.split("\n"))):
        draft.notes.append("표 안의 숫자는 대조하지 않습니다")
    if draft.notes:
        draft.notes.append(AS_PDF)
    return draft


def _plain(body: bytes) -> str:
    if b"\x00" in body:
        raise DraftError("글 파일이 아닙니다.")
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return body.decode(encoding).replace("\r\n", "\n")
        except UnicodeDecodeError:
            continue
    raise DraftError("글자 형식을 알 수 없습니다. UTF-8로 저장해 주세요.")


def _docx(body: bytes) -> tuple[str, Counter]:
    if body.startswith(OLE):
        raise DraftError("암호가 걸렸거나 예전 형식(doc)인 파일입니다.")
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            if "word/document.xml" not in archive.namelist():
                raise DraftError("Word 문서가 아닙니다.")
            if sum(i.file_size for i in archive.infolist()) > MAX_UNPACKED:
                raise DraftError("압축을 풀면 너무 큰 파일입니다.")
        document = docx.Document(io.BytesIO(body))
    except (zipfile.BadZipFile, KeyError, ValueError):
        raise DraftError("Word 문서를 열 수 없습니다.") from None
    lines = []
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                # 병합된 칸은 같은 칸이 여러 번 나온다.
                cells = {id(cell._tc): cell.text.strip() for cell in row.cells}
                lines.append(" | ".join(text for text in cells.values() if text))
        else:
            lines.append(block.text)
    # 글상자는 옛 Word를 위해 두 번 적혀 있어 새 형식만 센다
    kinds = {"pic": "사진", "imagedata": "사진", "chart": "그래프", "txbx": "글상자"}
    names = (_name(e) for e in document.element.body.iter())
    return "\n".join(lines), Counter(kinds[n] for n in names if n in kinds)


def _hangul(body: bytes) -> tuple[str, Counter]:
    if body.startswith(OLE):
        return read_hwp(body)
    if body.startswith(b"HWP Document File V3"):
        raise DraftError("한글 97 이전 형식입니다. 한글에서 hwpx로 저장해 주세요.")
    return _hwpx(body)


def _hwpx(body: bytes) -> tuple[str, Counter]:
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            if sum(i.file_size for i in archive.infolist()) > MAX_UNPACKED:
                raise DraftError("압축을 풀면 너무 큰 파일입니다.")
            names = archive.namelist()
            if "META-INF/manifest.xml" in names and b"encryption-data" in archive.read(
                "META-INF/manifest.xml"
            ):
                raise DraftError("암호가 걸린 파일입니다.")
            found = [(int(m.group(1)), m.group(0)) for n in names if (m := _SECTION.fullmatch(n))]
            if not found:
                raise DraftError("한글 문서가 아닙니다.")
            parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
            roots = [etree.fromstring(archive.read(name), parser) for _, name in sorted(found)]
    except (zipfile.BadZipFile, etree.XMLSyntaxError, RuntimeError):
        raise DraftError("한글 문서를 열 수 없습니다.") from None
    kinds = {"pic": "사진", "chart": "그래프", "ole": "그래프"}
    names = (_name(e) for root in roots for e in root.iter())
    text = "\n".join(line for root in roots for line in _hwpx_lines(root))
    return text, Counter(kinds[n] for n in names if n in kinds)


_SECTION = re.compile(r"Contents/section(\d+)\.xml")
# 본문 글이 아닌 것. 머리말과 쪽 번호는 문장 사이에 끼어들면 안 된다.
_NOT_BODY = {"header", "footer", "secPr", "hiddenComment", "footNote", "endNote", "shapeComment"}


def _hwpx_lines(node) -> list[str]:
    """문단은 한 줄로, 표는 행마다 한 줄로. 문단 안에 든 표는 그 문단 다음에 놓는다."""
    lines = []
    for paragraph in (c for c in node if _name(c) == "p"):
        text, tables = [], []
        _hwpx_paragraph(paragraph, text, tables)
        lines += "".join(text).split("\n")
        for table in tables:
            for row in (r for r in table if _name(r) == "tr"):
                cells = [
                    " ".join(line for sub in c if _name(sub) == "subList" for line in _hwpx_lines(sub))
                    for c in row
                    if _name(c) == "tc"
                ]
                lines.append(" | ".join(c.strip() for c in cells if c.strip()))
    return lines


def _hwpx_paragraph(node, text: list[str], tables: list) -> None:
    for child in node:
        name = _name(child)
        if name in _NOT_BODY:
            continue
        if name == "tbl":
            tables.append(child)
        elif name == "subList":  # 글상자
            text.append("\n" + "\n".join(_hwpx_lines(child)) + "\n")
        elif name == "t":
            text.append(child.text or "")
            for mark in child:
                # 바꾸기 표시(insertBegin 등)는 글이 아니고, 줄바꿈과 탭만 글이다.
                text.append({"lineBreak": "\n", "tab": " ", "nbSpace": " ", "fwSpace": " "}.get(_name(mark), ""))
                text.append(mark.tail or "")
        else:
            _hwpx_paragraph(child, text, tables)


def _name(node) -> str:
    return etree.QName(node).localname if isinstance(node.tag, str) else ""
