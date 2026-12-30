"""PDF 한 쪽을 본문, 옆 칸, 표, 그래프로 나눈다.

PDF에는 문단도 표도 없고, 글자와 선이 어디에 찍혔는지만 있다. 증권사 보고서처럼 본문 옆에
주가 표가 붙은 쪽을 위에서 아래로 읽으면 두 글이 섞인다. 그래서 자리로 먼저 나누고 읽는다.
"""

import re
import statistics
from collections import Counter
from dataclasses import dataclass, field

# 숫자 칸. "(1,234)", "△12.5%", "5,173.41pt", "898십억원", "-"
NUMBER = re.compile(
    r"[(\[]?[-−–△▲▼+]?\s?[$₩]?\d[\d,]*(?:\.\d+)?[)\]]?"
    r"(?:%p?|배|x|X|원|천원|만원|억원|십억원|백만원|조원|천주|만주|주|백만주|pt|p|bp|달러|USD)?[)\]]?(?:\((?:상향|하향|유지)\))?"
)
_DASH = re.compile(r"[-−–]|N/?A|n/?a|NM|nm|na")
STATUS = re.compile(r"(?:적자|흑자)\s?(?:전환|지속|축소|확대)|[적흑][전지축확]|[▲▼△▽]|-")
CAPTION = re.compile(
    r"^[\[<【(]?\s*(표|도표|그림|도|차트|그래프|Table|Figure|Fig|Chart|Exhibit)\s*\.?\s*(\d+(?:-\d+)?)\s*[.:)\]>】]?\s*(?![에의은는을를과와로])\S"
)
SOURCE = re.compile(r"^\(?(?:자료|출처|Source|주\s*\d?\s*[):：]|주\s*:|\*\s*주)", re.I)
# 여기부터 끝까지는 투자 유의사항이라 대조하지 않는다
NOTICE = re.compile(
    r"^(?:Compliance\s*Notice|컴플라이언스|투자\s?의견\s?(?:안내|및\s?(?:적용|투자\s?등급|위험))|본\s?조사\s?분석\s?자료|"
    r"당\s?(?:보고서|자료)\s?(?:공표일|는|은)|동\s?자료|이\s?(?:보고서|자료|조사자료)[는은]\s?(?:당사|투자))", re.I
)
_PAGE = re.compile(r"[^\w]*(?:p\.?|page)?\s*\d{1,4}(?:\s*/\s*\d{1,4})?[^\w%]*", re.I)


@dataclass(slots=True)
class Word:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    size: float
    space_after: bool = False  # 바로 뒤에 빈칸이 찍혀 있다

    @property
    def middle(self) -> float:
        return (self.top + self.bottom) / 2


@dataclass(slots=True)
class Line:
    """같은 높이에 붙어 있는 낱말들."""

    words: list[Word]

    @property
    def x0(self) -> float:
        return self.words[0].x0

    @property
    def x1(self) -> float:
        return self.words[-1].x1

    @property
    def top(self) -> float:
        return min(w.top for w in self.words)

    @property
    def bottom(self) -> float:
        return max(w.bottom for w in self.words)

    @property
    def middle(self) -> float:
        return statistics.median(w.middle for w in self.words)

    @property
    def size(self) -> float:
        return statistics.median(w.size for w in self.words)

    @property
    def text(self) -> str:
        return joined_words(self.words)


def joined_words(words: list[Word]) -> str:
    """빈칸이 찍힌 곳만 띄운다. Word는 숫자와 한글 사이나 양쪽 맞춤한 줄을 빈칸 없이 벌려 찍는다."""
    out = words[0].text
    for before, word in zip(words, words[1:]):
        out += (" " if before.space_after or word.x0 - before.x1 > 0.8 * word.size else "") + word.text
    return out


@dataclass(frozen=True, slots=True)
class Box:
    x0: float
    top: float
    x1: float
    bottom: float

    def holds(self, item) -> bool:
        return (
            self.x0 - 1 <= (item.x0 + item.x1) / 2 <= self.x1 + 1
            and self.top - 1 <= (item.top + item.bottom) / 2 <= self.bottom + 1
        )

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.bottom - self.top


@dataclass
class Region:
    """쪽의 한 부분. kind는 글, 표, 그래프, 사진."""

    kind: str
    box: Box
    title: str = ""
    words: list[Word] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)  # 글일 때만
    note: str = ""  # 자료, 주
    names: list[Line] = field(default_factory=list)  # 번호 없는 표 바로 위에 적힌 이름들


@dataclass
class Page:
    number: int
    width: float
    height: float
    words: list[Word]
    rules: list[Box]  # 가로줄
    walls: list[Box]  # 세로줄
    shapes: list[dict]  # 그래프를 이루는 곡선, 꺾은선, 막대
    images: list[Box]
    scanned: bool = False  # 글자를 사진에서 읽었다


def read_page(page, number: int) -> Page:
    """pdfplumber의 쪽을 낱말, 줄, 그림으로 옮긴다."""
    for char in page.chars:
        a, b = char["matrix"][:2]
        char["upright"] = abs(b) < 0.02 * abs(a)  # 붙여 넣은 그래프의 글자는 아주 조금 기울어 있다
    page = page.dedupe_chars(tolerance=1)  # 굵은 글씨를 두 번 찍어 만든 PDF가 있다
    page = page.filter(lambda o: o["object_type"] != "char" or o["upright"])  # 세워 쓴 글자는 읽지 않는다
    chars = page.chars
    # 글자 사이를 벌려 찍은 숫자("7 2,98 3")가 쪼개지지 않게, 빈칸을 찍는 PDF에서는 넉넉히 붙인다.
    blanks = sum(c["text"] == " " for c in chars) > len(chars) * 0.04
    after = {id(c): chars[i + 1]["text"] == " " for i, c in enumerate(chars[:-1])}
    words = [
        Word(
            w["text"], w["x0"], w["x1"], w["top"], w["bottom"],
            statistics.median(c["size"] for c in w["chars"]), after.get(id(w["chars"][-1]), False),
        )
        for w in page.extract_words(x_tolerance_ratio=0.45 if blanks else 0.25, y_tolerance=2, return_chars=True)
    ]
    rules, walls, shapes = [], [], []
    for item in page.rects + page.lines + page.curves:
        box = Box(item["x0"], item["top"], item["x1"], item["bottom"])
        thin = min(box.width, box.height) < 1.6 and len(item.get("pts") or ()) <= 5
        if thin and box.width > 8 and box.height < 1.6:
            rules.append(box)
        if thin and box.height > 8 and box.width < 1.6:
            walls.append(box)
        shapes.append(item)
    words = _mended(words)
    if not blanks:
        for word in words:
            word.space_after = True
    images = [Box(i["x0"], i["top"], i["x1"], i["bottom"]) for i in page.images]
    if len(words) >= 15:  # 쪽 전체에 깐 바탕 그림
        images = [b for b in images if b.width * b.height < 0.8 * page.width * page.height]
    return Page(number, float(page.width), float(page.height), words, _joined(rules), walls, shapes, images)


_GROUPED = re.compile(r"[-(△]?\d{1,3}(?:,\d{3})+(?:\.\d+)?\)?")


def _mended(words: list[Word]) -> list[Word]:
    """글자 사이를 벌려 찍어 쪼개진 "30 5,8 12"를 "305,812"로 붙인다."""
    out, at = [], 0
    while at < len(words):
        best, text = at, words[at].text
        for end in range(at + 1, min(at + 7, len(words))):
            before, word = words[end - 1], words[end]
            gap = word.x0 - before.x1
            if abs(before.middle - word.middle) > 1 or not -1 < gap < 0.8 * word.size or not re.fullmatch(r"[\d,.()]+", word.text):
                break
            text += word.text
            if _GROUPED.fullmatch(text) and not all(_GROUPED.fullmatch(w.text) for w in words[at : end + 1]):
                best = end
        first, last = words[at], words[best]
        if best > at:
            first = Word("".join(w.text for w in words[at : best + 1]), first.x0, last.x1, first.top, first.bottom, first.size, last.space_after)
        out.append(first)
        at = best + 1
    return out


def _joined(rules: list[Box]) -> list[Box]:
    """칸마다 따로 그은 가로줄을 하나로 잇는다."""
    out: list[Box] = []
    for rule in sorted(rules, key=lambda r: (round(r.top), r.x0)):
        last = out[-1] if out else None
        if last and abs(last.top - rule.top) < 1.6 and rule.x0 <= last.x1 + 3:
            out[-1] = Box(last.x0, min(last.top, rule.top), max(last.x1, rule.x1), max(last.bottom, rule.bottom))
        else:
            out.append(rule)
    return out


def rows_of(words: list[Word]) -> list[list[Word]]:
    """높이가 같은 낱말끼리 묶는다. 위에서 아래로, 왼쪽에서 오른쪽으로."""
    rows: list[list[Word]] = []
    for word in sorted(words, key=lambda w: w.middle):
        for row in rows[-3:]:
            if abs(statistics.median(w.middle for w in row) - word.middle) < 0.36 * min(word.size, row[0].size):
                row.append(word)
                break
        else:
            rows.append([word])
    rows.sort(key=lambda row: statistics.median(w.middle for w in row))
    return [sorted(row, key=lambda w: w.x0) for row in rows]


def lines_of(words: list[Word], gap: float = 1.6) -> list[Line]:
    """높이가 같아도 멀리 떨어져 있으면 다른 줄로 본다."""
    lines = []
    for row in rows_of(words):
        part = [row[0]]
        for word in row[1:]:
            listed = len(part) == 1 and re.fullmatch(r"\(?\d{1,2}[.)]|[①-⑳•▶■]", part[0].text) and word.x0 - part[0].x1 < 30
            if not listed and word.x0 - part[-1].x1 > gap * max(word.size, part[-1].size) * 0.75:
                lines.append(Line(part))
                part = []
            part.append(word)
        lines.append(Line(part))
    return lines


def is_number(text: str) -> bool:
    return bool(NUMBER.fullmatch(text) or _DASH.fullmatch(text))


def without_margins(pages: list[Page]) -> None:
    """쪽 번호와, 다른 쪽에도 되풀이되는 머리말과 꼬리말을 뺀다."""
    def shape(line: Line) -> str:
        return re.sub(r"\d+", "0", line.text)

    def edges(page: Page) -> list[Line]:
        return [
            x for x in lines_of(page.words)
            if x.bottom < page.height * 0.105 or x.top > page.height * 0.93
        ]

    found = [edges(page) for page in pages]
    seen = Counter(s for lines in found for s in {shape(x) for x in lines})
    for page, lines in zip(pages, found):
        drop = set()
        for line in lines:
            low = line.top > page.height * 0.93
            if (len(pages) > 2 and seen[shape(line)] >= 2) or (low and _PAGE.fullmatch(line.text)):
                drop |= {id(w) for w in line.words}
        page.words = [w for w in page.words if id(w) not in drop]


def split_page(page: Page) -> list[Region]:
    """쪽을 읽는 순서대로 나눈다."""
    regions = _captioned(page)
    left = [w for w in page.words if not any(r.box.holds(w) for r in regions)]
    inside = [r.box for r in regions]
    strips = _strips(left, Box(0, 0, page.width, page.height))
    parts: list[tuple[Box, list[Region]]] = []
    for box, words in strips:
        parts.append((box, _uncaptioned(page, words, inside)))
    out: list[Region] = []
    pending = sorted(regions, key=lambda r: (round(r.box.top / 12), r.box.x0))
    for box, found in _reading_order(parts):
        for region in found:
            while pending and pending[0].box.top < region.box.top and _shares(pending[0].box, box):
                out.append(pending.pop(0))
            out.append(region)
    return out + pending


def _shares(a: Box, b: Box) -> bool:
    return min(a.x1, b.x1) - max(a.x0, b.x0) > 0.3 * min(a.width, b.width)


# ---------- 제목이 달린 표와 그림 ----------


def _captioned(page: Page) -> list[Region]:
    lines = lines_of(page.words)
    captions = [x for x in lines if CAPTION.match(x.text)]
    regions = []
    for caption in captions:
        beside = [
            c.x0 for c in captions
            if c is not caption and abs(c.middle - caption.middle) < 8 and c.x0 > caption.x0 + 40
        ]
        right = min(beside) - 4 if beside else page.width
        under = [
            r for r in page.rules
            if caption.top - 6 < r.top < caption.bottom + 30 and r.x0 - 12 < caption.x0 and r.x1 > caption.x0 + 60
        ]
        x0, x1 = caption.x0 - 6, right
        if under:
            x0 = min(x0, min(r.x0 for r in under) - 1)
            x1 = min(right, max(max(r.x1 for r in under), caption.x1) + 2)
        below = [
            c.top for c in captions
            if c.top > caption.bottom + 4 and c.x0 < x1 and c.x1 > x0
        ]
        floor = min(below) - 1 if below else page.height
        mine = sorted(
            (x for x in lines if x.top > caption.bottom - 1 and x.bottom < floor + 1 and x0 <= x.x0 + 1 and x.x0 < x1),
            key=lambda x: x.top,
        )
        end, note, last = floor, [], caption.bottom
        for line in mine:
            if note and (line.top > last + 8 or not (SOURCE.match(line.text) or line.top - last < 2.5)):
                break
            if SOURCE.match(line.text) or note:
                note.append(line.text)
                last = line.bottom
                end = line.bottom
            elif not note and line.top - last > 60 and not _graphics_between(page, x0, x1, last, line.top):
                end = last
                break
            else:
                last = max(last, line.bottom)
        else:
            if not note:
                end = min(floor, last + 2)
        box = Box(x0, caption.top - 1, x1, end + 1)
        inner = Box(x0, caption.bottom, x1, end + 1)
        words = [w for w in page.words if inner.holds(w) and not _in_note(w, note, lines)]
        title = caption.text
        # 제목이 두 줄이거나 단위가 제목 옆에 적힌 표도 있다. 단위는 표를 읽을 때 찾는다.
        kind = _kind(page, inner, words)
        regions.append(Region(kind, box, title, words, note=" ".join(note)))
    return regions


def _in_note(word: Word, note: list[str], lines: list[Line]) -> bool:
    if not note:
        return False
    return any(x.text in note and any(word is w for w in x.words) for x in lines)


def _graphics_between(page: Page, x0: float, x1: float, top: float, bottom: float) -> bool:
    return any(
        s["top"] < bottom and s["bottom"] > top and s["x0"] < x1 and s["x1"] > x0
        and (s["bottom"] - s["top"] > 3 or s["x1"] - s["x0"] > 3)
        for s in page.shapes
    ) or any(i.top < bottom and i.bottom > top and i.x0 < x1 and i.x1 > x0 for i in page.images)


def _kind(page: Page, box: Box, words: list[Word]) -> str:
    """표인지 그래프인지. 그래프에서는 숫자(눈금)가 줄의 맨 앞에 오고, 표에서는 이름이 앞에 온다."""
    if axes(words):
        return "그래프"
    named = ticks = 0
    for row in rows_of(words):
        numbers = [is_number(w.text) for w in row]
        if not any(numbers):
            continue
        if numbers[0]:
            ticks += 1
        else:
            named += 1
    drawn = drawn_shapes(page, box)
    if any(b.width > 40 and b.height > 25 and box.holds(b) for b in page.images) and named < 2:
        return "사진"
    if drawn and named < max(3, ticks):
        return "그래프"
    return "표" if named + ticks >= 2 else ("그래프" if drawn else "글")


@dataclass(frozen=True)
class Axis:
    """그래프의 세로 눈금. 위치에서 값을 구한다."""

    x: float
    at: tuple[tuple[float, float], ...]  # (높이, 값)
    log: bool = False

    def value(self, y: float) -> float:
        (y0, v0), (y1, v1) = self.at[0], self.at[-1]
        part = (y - y0) / (y1 - y0)
        return v0 * (v1 / v0) ** part if self.log else v0 + (v1 - v0) * part


def number_of(text: str) -> float | None:
    found = re.fullmatch(r"\(?([-−–△▲])?\s?[$₩]?(\d[\d,]*(?:\.\d+)?)\)?\s?(%?)[a-zA-Z가-힣/]*\)?", text)
    if not found:
        return None
    value = float(found[2].replace(",", ""))
    return -value if found[1] or re.fullmatch(r"\([\d,.]+%?\)", text) else value


def axes(words: list[Word]) -> list[Axis]:
    """같은 간격으로 찍힌 숫자가 같은 만큼씩 늘어나면 그래프의 눈금이다. 표에는 그런 열이 없다."""
    # 눈금이 있는 줄에는 양쪽 눈금 말고 다른 숫자가 거의 없다
    numbers = [
        (row[i], v) for row in rows_of(words) if sum(is_number(w.text) for w in row) <= 3
        for i in range(len(row)) if (v := number_of(row[i].text)) is not None
    ]
    runs = []
    for side in ("x1", "x0"):
        columns: dict[float, list[tuple[Word, float]]] = {}
        for word, value in numbers:
            x = getattr(word, side)
            key = next((k for k in columns if abs(k - x) < 2.5), x)
            columns.setdefault(key, []).append((word, value))
        for x, column in columns.items():
            column.sort(key=lambda p: p[0].middle)
            for start in range(len(column) - 3):
                run = _even_run(column[start:])
                if len(run) >= 4:
                    runs.append((x, run))
    found, used = [], set()
    for x, run in sorted(runs, key=lambda r: -len(r[1])):  # 왼쪽 맞춤과 오른쪽 맞춤 중 더 길게 이어지는 쪽
        if any(id(w) in used for w, _ in run):
            continue
        values = [v for _, v in run]
        steps = values[0] - values[1], values[1] - values[2]
        log = min(values) > 0 and abs(steps[0] - steps[1]) > 0.02 * abs(values[0] - values[-1])
        found.append(Axis(x, tuple((w.middle, v) for w, v in run), log))
        used |= {id(w) for w, _ in run}
    return sorted(found, key=lambda a: a.x)


def _even_run(column: list[tuple[Word, float]]) -> list[tuple[Word, float]]:
    (a, va), (b, vb) = column[:2]
    step, moved = b.middle - a.middle, vb - va
    if step < 6 or not moved:
        return []
    ratio = vb / va if va and vb and va * vb > 0 else 0
    run = [(a, va)]
    for word, value in column[1:]:
        last, before = run[-1]
        if abs(word.middle - last.middle - step) > max(1.2, step * 0.12):
            break
        steady = abs(value - before - moved) <= abs(moved) * 0.12 + 1e-9
        scaled = ratio and before and abs(value / before / ratio - 1) < 0.05
        if not (steady or scaled):
            break
        run.append((word, value))
    return run


def drawn_shapes(page: Page, box: Box) -> list[dict]:
    """꺾은선, 곡선, 비스듬한 선. 표의 칸과 줄에는 없는 것."""
    found = []
    for shape in page.shapes:
        if not box.holds(Box(shape["x0"], shape["top"], shape["x1"], shape["bottom"])):
            continue
        wide, high = shape["x1"] - shape["x0"], shape["bottom"] - shape["top"]
        points = len(shape.get("pts") or ())
        slanted = shape["object_type"] == "line" and wide > 1 and high > 1
        if slanted or (shape["object_type"] == "curve" and points > 5 and wide > 1.5 and high > 1.5):
            found.append(shape)
    return found


# ---------- 단 나누기 ----------


def _strips(words: list[Word], box: Box, depth: int = 0) -> list[tuple[Box, list[Word]]]:
    """본문과 옆 칸 사이의 빈 세로 띠를 찾아 나눈다."""
    if not words:
        return []
    cut = _gutter(words) if depth < 4 else None
    if not cut:
        return [(_around(words), words)]
    x, top, bottom = cut
    above = [w for w in words if w.bottom <= top]
    below = [w for w in words if w.top >= bottom]
    middle = [w for w in words if w.bottom > top and w.top < bottom]
    left = [w for w in middle if (w.x0 + w.x1) / 2 < x]
    right = [w for w in middle if (w.x0 + w.x1) / 2 >= x]
    return [part for group in (above, left, right, below) for part in _strips(group, box, depth + 1)]


def _around(words: list[Word]) -> Box:
    return Box(
        min(w.x0 for w in words), min(w.top for w in words), max(w.x1 for w in words), max(w.bottom for w in words)
    )


def _gutter(words: list[Word]) -> tuple[float, float, float] | None:
    """(띠의 가운데, 위, 아래). 표의 칸 사이도 비어 있으니, 양쪽 줄의 높이가 서로 맞으면 표로 본다."""
    lines = lines_of(words)
    if len(lines) < 8:
        return None
    around = _around(words)
    best = None
    x = around.x0 + 50
    while x < around.x1 - 50:
        crossing = sorted((x_.top, x_.bottom) for x_ in lines if x_.x0 - 1.5 < x < x_.x1 + 1.5)
        spans, start = [], around.top - 1
        for top, bottom in crossing + [(around.bottom + 1, 0)]:
            if top - start > 130:
                spans.append((start, top))
            start = max(start, bottom)
        for top, bottom in spans:
            left = [a for a in lines if a.x1 < x and top <= a.middle <= bottom]
            right = [a for a in lines if a.x0 > x and top <= a.middle <= bottom]
            if min(len(left), len(right)) < 2 or max(len(left), len(right)) < 4:
                continue
            fewer, more = sorted((left, right), key=len)
            even = sum(any(abs(a.middle - b.middle) < 1.2 for b in more) for a in fewer) / len(fewer)
            prose = max(_prose(left), _prose(right))
            if even > 0.75 and prose < 0.3:
                continue
            near = max(a.x1 for a in left), min(a.x0 for a in right)
            if near[1] - near[0] < (7 if len(fewer) >= 4 else 20) or prose < 0.12:
                continue
            score = (bottom - top) * (0.4 + prose) + (near[1] - near[0])
            if not best or score > best[0]:
                best = (score, (near[0] + near[1]) / 2, top, bottom)
        x += 4
    return best[1:] if best else None


def _prose(lines: list[Line]) -> float:
    """이어 쓴 글로 보이는 줄의 비율."""
    return sum(len(x.words) >= 5 and sum(not is_number(w.text) for w in x.words) > len(x.words) * 0.7 for x in lines) / len(lines)


def _reading_order(parts: list[tuple[Box, list[Region]]]) -> list[tuple[Box, list[Region]]]:
    """나란한 두 단이면 본문을 먼저 읽는다. 문단 옆에 붙인 짧은 말은 그 문단 앞에 넣는다."""
    out: list[tuple[Box, list[Region]]] = []
    for box, regions in parts:
        before = out[-1] if out else None
        if not before or not (before[0].top < box.bottom and box.top < before[0].bottom):
            out.append((box, regions))
            continue
        wide = sorted((box.x1 - box.x0, before[0].x1 - before[0].x0))
        if wide[0] > wide[1] * 0.75:  # 너비가 비슷한 두 단은 왼쪽부터 읽는다
            out.append((box, regions))
            continue
        chars = [sum(len(x.text) for r in part for x in r.lines) for part in (before[1], regions)]
        only_text = [all(r.kind == "글" for r in part) for part in (before[1], regions)]
        side, main = (before, (box, regions)) if chars[0] < chars[1] else ((box, regions), before)
        small = 0 if chars[0] < chars[1] else 1
        if only_text[small] and all(only_text) and chars[small]:
            out[-1] = (main[0], _beside(main[1], side[1]))
        elif main is before:
            out.append(side)
        else:
            out[-1] = main
            out.append(side)
    return out


def _beside(main: list[Region], side: list[Region]) -> list[Region]:
    notes = [(paragraph[0].top, paragraph) for r in side for paragraph in paragraphs(r.lines, r.box)]
    regions = []
    for region in main:
        groups = paragraphs(region.lines, region.box)
        for i, group in enumerate(groups):
            until = groups[i + 1][0].top if i + 1 < len(groups) else float("inf")
            for note in [n for n in notes if n[0] < until - 4]:
                notes.remove(note)
                regions.append(Region("글", _around([w for x in note[1] for w in x.words]), "옆 칸", lines=note[1]))
            regions.append(Region("글", region.box, lines=group))
    return regions


# ---------- 제목이 없는 표와 그림 ----------


def _uncaptioned(page: Page, words: list[Word], taken: list[Box]) -> list[Region]:
    regions = _loose_charts(page, words, taken)
    words = [w for w in words if not any(r.box.holds(w) for r in regions)]
    rows = rows_of(words)
    kinds = [_row_kind(row) for row in rows]
    found: list[Region] = []
    at = 0
    text: list[Line] = []

    def close_text() -> None:
        if text:
            found.append(Region("글", _around([w for x in text for w in x.words]), lines=list(text)))
            text.clear()

    while at < len(rows):
        end = _table_end(rows, kinds, at)
        if end is None:
            text.extend(lines_of(rows[at]))
            at += 1
            continue
        block = rows[at:end]
        # 바로 위의 짧은 줄은 표의 제목이다
        names: list[Line] = []
        while text and block[0][0].top - text[-1].bottom < 14 and len(text[-1].text) < 40 and not text[-1].text.endswith("."):
            if names and abs(names[0].middle - text[-1].middle) > 2:
                break
            names.insert(0, text.pop())
        close_text()
        flat = [w for row in block for w in row]
        title = names[0].text if len(names) == 1 else ""
        found.append(Region("표", _around(flat), title, flat, names=names))
        at = end
    close_text()
    return sorted(found + regions, key=lambda r: r.box.top)


def _row_kind(row: list[Word]) -> str:
    """숫자 칸이 따로 떨어져 있으면 표의 줄이다."""
    cells = _cells(row)
    numbers = [c for c in cells if is_number(c.text) or STATUS.fullmatch(c.text)]
    if len(cells) >= 2 and numbers and (len(numbers) >= 2 or len(cells) == 2 or len(numbers) * 2 >= len(cells)):
        return "표"
    long = sum(len(c.text) >= 14 for c in cells)  # "12월 결산, IFRS 연결 | 2024A | 2025A | …"
    if len(cells) >= 3 and max(len(c.text) for c in cells) < 24 and long * 5 <= len(cells):
        return "머리"
    return "글"


def _cells(row: list[Word]) -> list[Line]:
    cells = [Line([row[0]])]
    for word in row[1:]:
        last = cells[-1].words[-1]
        gap = word.x0 - last.x1
        apart = is_number(word.text) and is_number(last.text) or gap > 0.9 * word.size
        if apart:
            cells.append(Line([word]))
        else:
            cells[-1].words.append(word)
    return cells


def _table_end(rows, kinds, at: int) -> int | None:
    """at에서 표가 시작하면 표가 끝나는 줄."""
    if kinds[at] == "글":
        return None
    end, data = at, 0
    height = statistics.median(w.size for w in rows[at])
    while end < len(rows):
        if end > at and rows[end][0].top - max(w.bottom for w in rows[end - 1]) > 2.6 * height:
            break
        if kinds[end] == "글":
            # 이름만 있는 줄("주당지표(원)")은 뒤에 숫자 줄이 이어지면 표 안이다
            following = kinds[end + 1 : end + 3]
            short = sum(len(w.text) for w in rows[end]) < 24
            if not (short and "표" in following and data):
                break
        data += kinds[end] == "표"
        end += 1
    return end if data >= 2 else None


def _loose_charts(page: Page, words: list[Word], taken: list[Box]) -> list[Region]:
    """제목 번호가 없는 그래프. 곡선이 모인 곳과 그 둘레의 눈금을 묶는다."""
    if not words:
        return []
    around = _around(words)
    inside = [
        s for s in drawn_shapes(page, around)
        if s["x1"] - s["x0"] > 12 or s["object_type"] == "line"
    ]
    inside = [s for s in inside if not any(t.holds(Box(s["x0"], s["top"], s["x1"], s["bottom"])) for t in taken)]
    regions = []
    for group in _near(inside):
        box = Box(min(s["x0"] for s in group), min(s["top"] for s in group), max(s["x1"] for s in group), max(s["bottom"] for s in group))
        if box.width < 50 or box.height < 25:
            continue
        reach = Box(box.x0 - 45, box.top - 26, box.x1 + 45, box.bottom + 24)
        mine = [
            w for w in words
            if reach.holds(w) and w.size < 9.5 and (not is_number(w.text) or box.top - 14 < w.middle < box.bottom + 22)
        ]
        if not mine:
            continue
        whole = _around(mine)
        whole = Box(min(whole.x0, box.x0), min(whole.top, box.top), max(whole.x1, box.x1), max(whole.bottom, box.bottom))
        above = [x for x in lines_of(words) if 0 <= whole.top - x.bottom < 24 and _shares(Box(x.x0, 0, x.x1, 1), whole)]
        regions.append(Region("그래프", whole, above[-1].text if above else "", mine))
    return regions


def _near(shapes: list[dict]) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for shape in sorted(shapes, key=lambda s: s["x0"]):
        for group in groups:
            if any(
                shape["x0"] < o["x1"] + 12 and shape["x1"] > o["x0"] - 12
                and shape["top"] < o["bottom"] + 12 and shape["bottom"] > o["top"] - 12
                for o in group[-40:]
            ):
                group.append(shape)
                break
        else:
            groups.append([shape])
    return groups


# ---------- 문단 ----------

_END = re.compile(r"[.!?。:][\"'”’)\]]*$")
_BULLET = re.compile(r"\s*(?:-(?!\d)|[*•·ㆍ▶▷■□●○◆◇※☞✓]|[①-⑳]|\(?(?:\d{1,2}|[가-하])[.)]\s)")


def paragraphs(lines: list[Line], box: Box) -> list[list[Line]]:
    """줄을 문단으로 묶는다. 오른쪽 끝까지 찬 줄만 다음 줄로 이어진다."""
    if not lines:
        return []
    gaps = [b.top - a.top for a, b in zip(lines, lines[1:]) if 0 < b.top - a.top < 40]
    usual = statistics.median(gaps) if gaps else 14
    groups = [[lines[0]]]
    for before, line in zip(lines, lines[1:]):
        same_row = abs(before.middle - line.middle) < 2
        right = max(x.x1 for x in lines if abs(x.x0 - before.x0) < 40 or x.x1 > before.x1)
        # 낱말 사이에서만 줄을 바꾸는 글은 다음 줄의 첫 낱말이 들어갈 자리가 없어서 바꾼 것이다
        word = line.words[0].x1 - line.words[0].x0 if not _END.search(before.text) else 0
        full = before.x1 > right - max(3.2 * before.size, word + 0.2 * before.size)
        close = line.top - before.top < usual * 1.35
        alike = abs(before.size - line.size) < 0.7
        # "예상한 / 다. 이전"처럼 끊긴 "다."는 "가. 나. 다."가 아니다
        listed = _BULLET.match(line.text) and not (line.text.startswith("다.") and not _END.search(before.text))
        if not same_row and full and close and alike and not listed:
            groups[-1].append(line)
        else:
            groups.append([line])
    return groups
