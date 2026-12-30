"""그래프에서 제목, 축, 범례, 적힌 숫자를 읽는다.

막대와 점의 높이를 눈금에 견줘 구한 값은 어림값이다. 그래서 따로 담고, 그것만으로 맞고 틀림을
말하지 않는다.
"""

import re
import statistics
from dataclasses import dataclass, field

from tracer.drafts.layout import Axis, Box, Page, Region, Word, axes, joined_words, number_of, rows_of


@dataclass
class Series:
    name: str  # 범례의 색으로 알아낸 이름. 모르면 빈 글
    values: list[float | None]  # 가로 눈금마다 하나. 어림값이다


@dataclass
class Chart:
    title: str
    page: int
    units: list[str] = field(default_factory=list)  # 왼쪽 축, 오른쪽 축
    scales: list[str] = field(default_factory=list)  # "0~800"
    ticks: list[str] = field(default_factory=list)  # 가로 눈금
    legend: list[str] = field(default_factory=list)
    printed: list[str] = field(default_factory=list)  # 그래프 안에 적힌 숫자
    series: list[Series] = field(default_factory=list)


_UNIT = re.compile(r"\([^)]{1,12}\)")
_SIDE = re.compile(r"\(?(?:좌|우|좌축|우축|LHS|RHS)\)", re.I)


def chart_of(page: Page, region: Region) -> Chart:
    chart = Chart(region.title, page.number)
    words = region.words
    scales = axes(words)
    left = scales[0] if scales else None
    right = scales[-1] if len(scales) > 1 else None
    chart.scales = [f"{_plain(a.at[-1][1])}~{_plain(a.at[0][1])}" for a in (left, right) if a]
    top = min((a.at[0][0] for a in scales), default=region.box.top)
    bottom = max((a.at[-1][0] for a in scales), default=region.box.bottom - 20)
    used = _tick_words(words, scales)
    rest = [w for w in words if id(w) not in used]
    rows = rows_of(rest)

    below = [row for row in rows if row[0].middle > bottom - 14 and _labels(row)]
    ticks = max(below, key=len, default=[])
    chart.ticks = [w.text for w in ticks]
    names: dict[tuple, str] = {}  # 범례의 색 → 이름
    taken = {id(w) for w in ticks}
    for row in rows:
        for cell in _phrases([w for w in row if id(w) not in taken]):
            text = joined_words(cell)
            inside = top - 2 < cell[0].middle < bottom + 2
            if _UNIT.fullmatch(text) and not _SIDE.fullmatch(text):
                chart.units.append(text.strip("()"))
            elif number_of(text) is not None:
                if inside:
                    chart.printed.append(text)
            elif re.search(r"[가-힣A-Za-z]{2}", text) and cell[0].middle > region.box.top:
                chart.legend.append(text)
                if (color := _swatch(page, cell[0])) is not None:
                    names[color] = _SIDE.sub("", text).strip()
    if left and ticks:
        area = Box(left.x, top - 4, right.x if right else region.box.x1, bottom + 4)
        chart.series = _bars(page, area, left, ticks, names) + _lines(page, area, right or left, ticks)
    return chart


def _swatch(page: Page, word: Word) -> tuple | None:
    """범례 이름 바로 왼쪽의 작은 색 상자."""
    for shape in page.shapes:
        wide, high = shape["x1"] - shape["x0"], shape["bottom"] - shape["top"]
        middle = (shape["top"] + shape["bottom"]) / 2
        if shape.get("fill") and 1.5 < wide < 30 and 1.5 < high < 12 and abs(middle - word.middle) < 5:
            if 0 <= word.x0 - shape["x1"] < 12:
                return _color(shape.get("non_stroking_color"))
    return None


def _plain(value: float) -> str:
    return f"{value:,.10g}"


def _tick_words(words: list[Word], scales: list[Axis]) -> set[int]:
    used = set()
    for axis in scales:
        values = {round(y, 1): v for y, v in axis.at}
        for word in words:
            if values.get(round(word.middle, 1)) == number_of(word.text) is not None and min(
                abs(word.x0 - axis.x), abs(word.x1 - axis.x)
            ) < 4:
                used.add(id(word))
    return used


def _labels(row: list[Word]) -> bool:
    """가로 눈금 줄. 때나 이름이 고르게 놓여 있다."""
    if len(row) < 3:
        return False
    gaps = [b.x0 - a.x0 for a, b in zip(row, row[1:])]
    usual = statistics.median(gaps)
    return sum(abs(g - usual) < 0.35 * usual for g in gaps) >= 0.6 * len(gaps)


def _phrases(row: list[Word]) -> list[list[Word]]:
    out: list[list[Word]] = []
    for word in row:
        if out and word.x0 - out[-1][-1].x1 < 0.7 * word.size:
            out[-1].append(word)
        else:
            out.append([word])
    return out


def _color(value) -> tuple:
    parts = value if isinstance(value, (tuple, list)) else (value,)
    return tuple(round(float(p), 2) for p in parts if isinstance(p, (int, float)))


def _bars(page: Page, area: Box, axis: Axis, ticks: list[Word], names: dict[tuple, str]) -> list[Series]:
    if axis.log:
        return []
    groups: dict[tuple, list[Box]] = {}
    for shape in page.shapes:
        box = Box(shape["x0"], shape["top"], shape["x1"], shape["bottom"])
        square = shape["object_type"] == "rect" or len(shape.get("pts") or ()) == 5
        if not (square and shape.get("fill") and area.holds(box) and 1.5 < box.width < 45 and box.height > 0.5):
            continue
        color = _color(shape.get("non_stroking_color"))
        if color in ((1.0,), (1.0, 1.0, 1.0), ()):
            continue
        groups.setdefault(color, []).append(box)
    boxes = [b for group in groups.values() for b in group]
    if len(boxes) < 3:
        return []
    out = []
    for color, group in groups.items():
        values = _by_tick(ticks, [((b.x0 + b.x1) / 2, axis.value(b.top) - axis.value(b.bottom)) for b in group])
        if sum(v is not None for v in values) >= 2:
            out.append(Series(names.get(color, ""), values))
    return out if len(out) <= 6 else []


def _lines(page: Page, area: Box, axis: Axis, ticks: list[Word]) -> list[Series]:
    out = []
    for shape in page.shapes:
        points = shape.get("pts") or ()
        box = Box(shape["x0"], shape["top"], shape["x1"], shape["bottom"])
        if shape.get("fill") or not len(ticks) - 1 <= len(points) <= 3 * len(ticks) or not area.holds(box):
            continue
        if box.width < 0.5 * area.width or shape["object_type"] != "curve":
            continue
        values = _by_tick(ticks, [(x, axis.value(y)) for x, y in points])
        if sum(v is not None for v in values) >= 2:
            out.append(Series("", values))
    return out[:6]


def _by_tick(ticks: list[Word], points: list[tuple[float, float]]) -> list[float | None]:
    centers = [(w.x0 + w.x1) / 2 for w in ticks]
    reach = 0.5 * statistics.median(b - a for a, b in zip(centers, centers[1:]))
    out: list[float | None] = []
    for center in centers:
        near = [p for p in points if abs(p[0] - center) <= reach]
        best = min(near, key=lambda p: abs(p[0] - center), default=None)
        out.append(float(f"{best[1]:.2g}") if best else None)
    return out
