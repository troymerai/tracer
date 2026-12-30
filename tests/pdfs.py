"""시험용 PDF를 만든다. 글꼴은 넣지 않고 이름만 적는다. 글자마다 너비가 크기와 같다(로마자와 숫자는 절반)."""


def make_pdf(*pages: tuple[list, list], size=(595, 842)) -> bytes:
    """pages는 쪽마다 (글, 그림). 글은 (x, 위에서부터 y, 크기, 글자), 그림은 PDF 명령."""
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"",
        b"<</Type/Font/Subtype/Type0/BaseFont/HYSMyeongJo-Medium/Encoding/UniKS-UCS2-H/DescendantFonts[4 0 R]>>",
        b"<</Type/Font/Subtype/CIDFontType0/BaseFont/HYSMyeongJo-Medium/DW 1000/W[1 95 500]"
        b"/CIDSystemInfo<</Registry(Adobe)/Ordering(Korea1)/Supplement 1>>/FontDescriptor 5 0 R>>",
        b"<</Type/FontDescriptor/FontName/HYSMyeongJo-Medium/Flags 4/FontBBox[0 -120 1000 880]/ItalicAngle 0"
        b"/Ascent 880/Descent -120/CapHeight 880/StemV 80>>",
    ]
    kids = []
    for words, drawing in pages:
        lines = [d.encode() for d in drawing]
        for x, y, high, text in words:
            code = text.encode("utf-16-be").hex()
            lines.append(f"BT /F1 {high} Tf {x} {size[1] - y - high} Td <{code}> Tj ET".encode())
        stream = b"\n".join(lines)
        objects.append(b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream))
        objects.append(
            f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 {size[0]} {size[1]}]/Contents {len(objects)} 0 R"
            "/Resources<</Font<</F1 3 0 R>>>>>>".encode()
        )
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<</Type/Pages/Count {len(kids)}/Kids[{' '.join(kids)}]>>".encode()
    out, places = b"%PDF-1.7\n", []
    for number, body in enumerate(objects, 1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % p for p in places)
    head = b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    tail = b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, len(out))
    return out + head + table + tail


def row(y: float, label: str, *cells: str, x: float = 60, first: float = 230, step: float = 70, high: float = 9) -> list:
    """이름 하나와 오른쪽에 맞춘 숫자들."""
    return [(x, y, high, label), *((first + step * i - 0.5 * high * len(c), y, high, c) for i, c in enumerate(cells))]
