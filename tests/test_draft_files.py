"""hwp와 PDF 읽기. 한글과 Word 없이 돌도록 파일을 직접 만든다."""

import io
import struct
import zlib

import pypdf
import pytest

from tracer.drafts.extract import DraftError, extract_text
from tracer.drafts.hwp import CONTROL, LIST, PARAGRAPH, TABLE, TEXT, read_records
from tracer.drafts.pdf import join_lines


def record(tag, level, data=b""):
    if len(data) >= 0xFFF:
        return struct.pack("<II", tag | level << 10 | 0xFFF << 20, len(data)) + data
    return struct.pack("<I", tag | level << 10 | len(data) << 20) + data


def control_char(code):
    return struct.pack("<8H", code, 7, 7, 7, 7, 7, 7, code)


def paragraph(level, *parts):
    text = b"".join(p if isinstance(p, bytes) else p.encode("utf-16-le") for p in parts)
    return record(PARAGRAPH, level, bytes(22)) + record(TEXT, level + 1, text + b"\r\0")


def control(level, name):
    return record(CONTROL, level, name.encode()[::-1])


def table(level, rows):
    """칸은 목록 머리와 같은 레벨의 문단으로 이어진다."""
    counts = [len(row) for row in rows]
    shape = struct.pack("<IHHH8x", 0, len(rows), max(counts), 0) + struct.pack(
        f"<{len(rows)}H", *counts
    )
    cells = b"".join(
        record(LIST, level + 1, bytes(34)) + paragraph(level + 1, cell) for row in rows for cell in row
    )
    return control(level, "tbl ") + record(TABLE, level + 1, shape) + cells


def ole(streams):
    """{"FileHeader": ..., "Section0": ...}를 담은 복합 파일. Section은 BodyText 아래에 둔다."""
    # 4096바이트보다 작은 스트림은 따로 모아야 하므로 모두 그보다 크게 채운다.
    names = list(streams)
    bodies = [b.ljust(max(4096, -(-len(b) // 512) * 512), b"\0") for b in streams.values()]
    end, free, fat_sector, none = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF
    fat, starts, at = [fat_sector, 2, end], [], 3
    for body in bodies:
        count = len(body) // 512
        starts.append(at)
        fat += [*range(at + 1, at + count), end]
        at += count
    assert len(fat) <= 128

    def entry(name, kind, right=none, child=none, start=0, size=0):
        raw = name.encode("utf-16-le") + b"\0\0"
        links = struct.pack("<HBBIII", len(raw), kind, 1, none, right, child)
        return raw.ljust(64, b"\0") + links + bytes(36) + struct.pack("<IQ", start, size)

    sections = [i for i, n in enumerate(names) if n.startswith("Section")]
    header = names.index("FileHeader")
    entries = [
        entry("Root Entry", 5, child=1, start=end),
        entry("BodyText", 1, right=3 + header, child=3 + sections[0] if sections else none),
        bytes(128),
    ]
    for i, (name, start, body) in enumerate(zip(names, starts, bodies, strict=True)):
        right = 3 + i + 1 if i in sections and i + 1 in sections else none
        entries.append(entry(name, 2, right=right, start=start, size=len(body)))
    directory = b"".join(entries).ljust(1024, b"\0")
    head = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(16)
    head += struct.pack("<HHHHH6x", 0x3E, 3, 0xFFFE, 9, 6)
    head += struct.pack("<IIIIIIIIII", 0, 1, 1, 0, 4096, end, 0, end, 0, 0)
    head = head.ljust(512, b"\xff")
    return head + struct.pack("<128I", *fat, *[free] * (128 - len(fat))) + directory + b"".join(bodies)


def hwp(*sections, flags=1):
    header = b"HWP Document File".ljust(32, b"\0") + struct.pack("<II", 0x05000300, flags)
    streams = {"FileHeader": header.ljust(256, b"\0")}
    for i, section in enumerate(sections):
        pack = zlib.compressobj(wbits=-15)
        streams[f"Section{i}"] = pack.compress(section) + pack.flush() if flags & 1 else section
    return ole(streams)


FIRST = (
    paragraph(0, control_char(2), control_char(16), "매출은", control_char(9), "412억", b"\x1e\0", "원이다.")
    + control(1, "secd")
    + control(1, "head") + record(LIST, 2, bytes(8)) + paragraph(2, "머리말")
    + paragraph(0, "각주가", control_char(17), " 있다. 😀")
    + control(1, "fn  ") + record(LIST, 2, bytes(8)) + paragraph(2, "각주 글")
    + paragraph(0, control_char(11))
    + table(1, [["구분", "3분기"], ["매출액", "412"]])
    + paragraph(0, control_char(11))
    + control(1, "gso ") + record(76, 2) + record(LIST, 3, bytes(8)) + paragraph(3, "글상자")
)


def test_hwp_keeps_order_and_leaves_out_notes():
    text = extract_text("초안.hwp", hwp(FIRST, paragraph(0, "둘째 구역")))
    assert [line for line in text.split("\n") if line] == [
        "매출은 412억 원이다.", "각주가 있다. 😀", "구분 | 3분기", "매출액 | 412", "글상자", "둘째 구역",
    ]


def test_hwp_is_known_by_content_not_name():
    body = hwp(paragraph(0, "이름만 hwpx다."))
    assert extract_text("초안.hwpx", body) == "이름만 hwpx다."


def test_long_record():
    [made] = read_records(paragraph(0, "가" * 5000))
    assert len(made.children[0].data) == 10002


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (hwp(paragraph(0, "a"), flags=1 | 1 << 1), "암호"),
        (hwp(paragraph(0, "a"), flags=1 | 1 << 2), "배포용"),
        (hwp(paragraph(0, "a")[:-1] + b"", flags=1), "잘려"),
        (ole({"FileHeader": b"x"}), "한글 문서가 아닙니다"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "열 수 없습니다"),
        (b"HWP Document File V3.00", "한글 97"),
    ],
)
def test_unreadable_hwp(body, reason):
    with pytest.raises(DraftError, match=reason):
        extract_text("a.hwp", body)


def test_hwp_unpacked_size_is_limited(monkeypatch):
    monkeypatch.setattr("tracer.drafts.hwp.MAX_UNPACKED", 1000)
    with pytest.raises(DraftError, match="너무 큰"):
        extract_text("a.hwp", hwp(paragraph(0, "가" * 5000)))


LONG = "회사는 북미 고객사와 신규 공급계약을 체결했고 내년에는 차세대 배터리 장비가"


def test_broken_lines_are_joined():
    # 줄 끝 빈칸이 남는 PDF(Word)와 남지 않는 PDF(브라우저)
    assert join_lines(["제목 ", LONG + " ", "실적을 이끈다. ", "다음 제목 "]) == (
        f"제목\n{LONG} 실적을 이끈다.\n다음 제목"
    )
    assert join_lines([LONG, "실적을 이끈다."]) == f"{LONG} 실적을 이끈다."
    assert join_lines([LONG + " 2025", "년에 끝난다."]) == f"{LONG} 2025년에 끝난다."


def test_rows_and_bullets_stay_apart():
    row = "매출액 1,234 1,345 1,456 1,567 1,678 1,789"
    assert join_lines([row, row]) == f"{row}\n{row}"
    assert join_lines([LONG, "- 다음 항목"]) == f"{LONG}\n- 다음 항목"


def blank_pdf(password=""):
    writer = pypdf.PdfWriter()
    writer.add_blank_page(200, 200)
    if password:
        writer.encrypt(password, algorithm="RC4-128")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("body", "reason"),
    [(blank_pdf(), "스캔"), (blank_pdf("비밀"), "암호"), (b"%PDF", "열 수 없습니다"), (b"x", "열 수 없습니다")],
)
def test_unreadable_pdf(body, reason):
    with pytest.raises(DraftError, match=reason):
        extract_text("a.pdf", body)
