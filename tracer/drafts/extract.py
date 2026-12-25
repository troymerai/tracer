"""초안 파일에서 글을 꺼낸다. 파일은 저장하지 않는다."""

import io
import zipfile

import docx
from docx.table import Table

MAX_BYTES = 10 * 1024 * 1024
MAX_UNPACKED = 100 * 1024 * 1024


class DraftError(Exception):
    """사용자에게 그대로 보여 줄 이유."""


def extract_text(name: str, body: bytes) -> str:
    if len(body) > MAX_BYTES:
        raise DraftError("파일이 10MB를 넘습니다.")
    suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if suffix == "txt":
        text = _plain(body)
    elif suffix == "docx":
        text = _docx(body)
    else:
        raise DraftError("지금은 txt와 docx만 읽을 수 있습니다.")
    if not text.strip():
        raise DraftError("파일에 글이 없습니다.")
    return text


def _plain(body: bytes) -> str:
    if b"\x00" in body:
        raise DraftError("글 파일이 아닙니다.")
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return body.decode(encoding).replace("\r\n", "\n")
        except UnicodeDecodeError:
            continue
    raise DraftError("글자 형식을 알 수 없습니다. UTF-8로 저장해 주세요.")


def _docx(body: bytes) -> str:
    if body[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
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
    return "\n".join(lines)
