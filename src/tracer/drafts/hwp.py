"""hwp(한글 5.0 형식)에서 본문과 표의 글을 꺼낸다.

한컴이 공개한 "한글 문서 파일 형식 5.0"(revision 1.3)을 따른다. 본문은
레코드가 이어진 것이고, 레코드의 레벨로 누가 누구 안에 있는지 알 수 있다.
"""

import io
import struct
import zlib
from collections import Counter
from dataclasses import dataclass, field
from itertools import islice

import olefile

from tracer.drafts.common import MAX_UNPACKED, DraftError

# 레코드 종류 (HWPTAG_BEGIN = 16)
PARAGRAPH, TEXT, CONTROL, LIST, TABLE = 66, 67, 71, 72, 77
_UNREAD = {84: "그래프", 85: "사진", 95: "그래프"}  # OLE 개체는 거의 그래프다

_COMPRESSED = 1
_LOCKED = 1 << 1 | 1 << 4 | 1 << 8 | 1 << 10  # 암호, DRM, 인증서 암호화, 인증서 DRM
_DISTRIBUTED = 1 << 2

# 32보다 작은 글자는 제어 문자다. 아래는 한 글자를 차지하고 나머지는 여덟 글자를 차지한다.
_ONE = {0: "", 10: "\n", 13: "", 24: "-", 30: " ", 31: " "} | {c: "" for c in range(25, 30)}
_TAB = 9


@dataclass
class Record:
    tag: int
    data: bytes
    children: list["Record"] = field(default_factory=list)


def read_hwp(body: bytes) -> tuple[str, Counter]:
    """글과, 읽지 못한 사진과 그래프의 수."""
    try:
        with olefile.OleFileIO(io.BytesIO(body)) as ole:
            if not ole.exists("FileHeader"):
                raise DraftError("한글 문서가 아닙니다.")
            header = ole.openstream("FileHeader").read()
            if not header.startswith(b"HWP Document File"):
                raise DraftError("한글 문서가 아닙니다.")
            [flags] = struct.unpack_from("<I", header, 36)
            if flags & _LOCKED:
                raise DraftError("암호나 보안이 걸린 파일입니다.")
            if flags & _DISTRIBUTED:
                raise DraftError("배포용으로 저장한 한글 문서입니다. 일반 문서로 저장해 주세요.")
            sections, left = [], MAX_UNPACKED
            while ole.exists(name := f"BodyText/Section{len(sections)}"):
                data = ole.openstream(name).read()
                if flags & _COMPRESSED:
                    data = _unpack(data, left)
                left -= len(data)
                sections.append(data)
        records = [r for data in sections for r in read_records(data)]
    except (OSError, struct.error, zlib.error):
        raise DraftError("한글 문서를 열 수 없습니다.") from None
    return "\n".join(_lines(records)), Counter(_unread(records))


def _unread(records: list[Record]):
    for record in records:
        if record.tag in _UNREAD:
            yield _UNREAD[record.tag]
        yield from _unread(record.children)


def _unpack(data: bytes, limit: int) -> bytes:
    unpacker = zlib.decompressobj(-15)
    out = unpacker.decompress(data, limit)
    if unpacker.unconsumed_tail:
        raise DraftError("압축을 풀면 너무 큰 파일입니다.")
    return out


def read_records(data: bytes) -> list[Record]:
    """레코드를 레벨에 맞춰 나무 모양으로 쌓는다."""
    top: list[Record] = []
    path: list[tuple[int, Record]] = []
    at = 0
    while at < len(data):
        [head] = struct.unpack_from("<I", data, at)
        at += 4
        tag, level, size = head & 0x3FF, head >> 10 & 0x3FF, head >> 20
        if size == 0xFFF:
            [size] = struct.unpack_from("<I", data, at)
            at += 4
        if at + size > len(data):
            raise DraftError("한글 문서가 중간에 잘려 있습니다.")
        record = Record(tag, data[at : at + size])
        at += size
        while path and path[-1][0] >= level:
            path.pop()
        (path[-1][1].children if path else top).append(record)
        path.append((level, record))
    return top


def _lines(records: list[Record]) -> list[str]:
    """문단은 한 줄로, 표는 행마다 한 줄로. 문단 안에 든 표는 그 문단 다음에 놓는다."""
    lines = []
    for paragraph in (r for r in records if r.tag == PARAGRAPH):
        text = "".join(_text(r.data) for r in paragraph.children if r.tag == TEXT)
        lines += text.split("\n")
        # 표와 글상자만 읽는다. 머리말, 쪽 번호, 각주, 숨은 설명은 문장 사이에 끼면 안 된다.
        for control in (r for r in paragraph.children if r.tag == CONTROL):
            name = control.data[3::-1]
            if name == b"tbl ":
                lines += _table(control.children)
            elif name == b"gso ":
                lines += _box(control.children)
    return lines


def _box(records: list[Record]) -> list[str]:
    inside = [line for r in records if r.tag != PARAGRAPH for line in _box(r.children)]
    return _lines(records) + inside


def _table(records: list[Record]) -> list[str]:
    at = next((i for i, r in enumerate(records) if r.tag == TABLE), None)
    if at is None:
        return []
    shape = records[at].data
    [rows] = struct.unpack_from("<H", shape, 4)
    cells_in_row = struct.unpack_from(f"<{rows}H", shape, 18)
    # 칸은 목록 머리로 시작하고, 다음 머리가 나올 때까지가 그 칸의 문단이다.
    cells: list[list[Record]] = []
    for record in records[at + 1 :]:
        if record.tag == LIST:
            cells.append([])
        elif cells:
            cells[-1].append(record)
    texts = iter(" ".join(line.strip() for line in _lines(c) if line.strip()) for c in cells)
    lines = []
    for count in cells_in_row:
        row = list(islice(texts, count))
        lines.append(" | ".join(text for text in row if text))
    return [line for line in lines if line]


def _text(data: bytes) -> str:
    units = struct.unpack(f"<{len(data) // 2}H", data[: len(data) // 2 * 2])
    out, start, at = [], 0, 0

    def plain(end: int) -> str:
        return data[start * 2 : end * 2].decode("utf-16-le", errors="replace")

    while at < len(units):
        code = units[at]
        if code >= 32:
            at += 1
            continue
        out.append(plain(at))
        out.append(" " if code == _TAB else _ONE.get(code, ""))
        at += 1 if code in _ONE else 8
        start = at
    out.append(plain(len(units)))
    return "".join(out)
