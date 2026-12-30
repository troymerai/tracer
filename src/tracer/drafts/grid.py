"""표의 낱말을 줄과 칸으로 맞춘다. 칸마다 위의 머리글과 왼쪽 이름을 붙인다."""

import re
import statistics
from dataclasses import dataclass, field

from tracer.drafts.layout import (
    SOURCE,
    STATUS,
    Box,
    Page,
    Region,
    Word,
    is_number,
    joined_words,
    rows_of,
)

# 때를 적은 머리글. 1Q26, 4Q26E, 2Q27F, 2026E, 26E, 1Q, 4QE, 12MF, 2026.09, 2026년 3분기, FY25
PERIOD = re.compile(
    r"(?:FY)?['‘’]?(?:20)?\d\d(?:[.년/]\s?(?:1[0-2]|0?[1-9])월?)?\s?\(?[EFPA]?\)?"
    r"|(?:[1-4]Q|[1-4]분기|[12]H|상반기|하반기)\s?['‘’]?(?:20)?(?:\d\d)?\s?\(?[EFPA]?\)?(?:\(?[EFP]\)?)?"
    r"|(?:FY)?['‘’]?(?:20)?\d\d(?:년)?\s?(?:[1-4]Q|[1-4]분기|[12]H|상반기|하반기|누적)\s?\(?[EFPA]?\)?"
    r"|(?:FY)?\d\d[~∼-]\d\d[EF]?|\d\dMF"
)
UNIT = re.compile(r"단위\s*[:：]?\s*([^)\]]+)|^[(\[]\s*((?:십억|백만|천만|억|조|만|천)?\s?원[^)\]]*)[)\]]?")
_WORDS_IN_CELL = 0.75


@dataclass
class Row:
    label: str
    group: str = ""  # 왼쪽 칸에 묶어 적은 이름
    level: int = 0  # 들여 쓴 깊이
    cells: list[str] = field(default_factory=list)


@dataclass
class Grid:
    title: str
    page: int
    unit: str = ""
    head: list[str] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    corner: str = ""
    photo: str = ""  # 사진에서 읽은 표면 그 그림. 사람이 확인해야 대조한다


@dataclass
class _Cell:
    words: list[Word]

    @property
    def text(self) -> str:
        return joined_words(self.words)

    @property
    def x0(self) -> float:
        return self.words[0].x0

    @property
    def x1(self) -> float:
        return self.words[-1].x1

    @property
    def x(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def y(self) -> float:
        return statistics.median(w.middle for w in self.words)

    @property
    def is_value(self) -> bool:
        return is_number(self.text) or bool(STATUS.fullmatch(self.text))


def grids_of(page: Page, region: Region) -> list[Grid]:
    """표 하나. 표 둘이 나란히 붙어 있으면 둘로 나눈다."""
    rows = [_cells(row) for row in rows_of(region.words)]
    return _split_beside(page, region, rows)


def _cells(row: list[Word]) -> list[_Cell]:
    cells = [_Cell([row[0]])]
    for word in row[1:]:
        last = cells[-1]
        gap = word.x0 - last.x1
        both = is_number(word.text) and is_number(last.text) and not re.fullmatch(r"\d", last.text)
        suffix = re.fullmatch(r"%p?|배|원|십억원|주", word.text) and gap < 0.6 * word.size and is_number(last.text)
        # 나란한 두 표가 바짝 붙어 있으면 숫자 바로 뒤에 옆 표의 이름이 온다
        beside = gap > 0.5 * word.size and (
            re.search(r"\d[,.]\d", last.text) and is_number(last.text) and re.match(r"[가-힣]{2}", word.text)
            or is_period(last.text) and word.text.startswith("(")
        ) or _shape(last.text) == _shape(word.text) != ""
        if suffix or (not both and not beside and gap <= _WORDS_IN_CELL * word.size):
            last.words.append(word)
        else:
            cells.append(_Cell([word]))
    return cells


def _shape(text: str) -> str:
    """때를 적은 꼴. "3Q26"과 "4Q26E"는 같은 꼴이라, 바짝 붙어 있어도 서로 다른 칸이다."""
    return re.sub(r"\d", "0", text.rstrip("EFPA")) if len(text) > 2 and is_period(text) else ""


def is_period(text: str) -> bool:
    return bool(PERIOD.fullmatch(text.strip()))


def _periods(row: list[_Cell]) -> int:
    return sum(is_period(c.text) for c in row)


def _is_head(row: list[_Cell]) -> bool:
    """때가 두 개 넘게 적힌 줄. "2,024"나 "24.5" 같은 값과 헷갈리지 않게 모양을 본다."""
    count = _periods(row)
    values = sum(c.is_value and not is_period(c.text) for c in row)
    if count < 2 or values:
        return False
    marked = any(re.search(r"[EFQH분반년]|20\d\d", c.text) for c in row if is_period(c.text))
    return marked


def _split_beside(page: Page, region: Region, rows: list[list[_Cell]]) -> list[Grid]:
    """머리글에 때가 두 번 되풀이되고 그 사이에 이름이 있으면 나란한 두 표다."""
    cut = None
    for row in rows:
        if not _is_head(row):
            continue
        flags = [is_period(c.text) for c in row]
        for i in range(2, len(row) - 1):
            if not flags[i] and flags[i - 1] and flags[i - 2] and flags[i + 1]:
                texts = [c.text for c in row]
                if texts[i + 1] in texts[:i]:
                    cut = row[i].x0 - 2
                    break
        if cut is None and sum(flags) >= 6:
            texts = [c.text for c in row if is_period(c.text)]
            half = len(texts) // 2
            if texts[:half] == texts[half:]:  # 둘째 표의 머리글에 이름이 없는 때
                second = [c for c in row if is_period(c.text)][half]
                before = [c for c in row if is_period(c.text)][half - 1]
                labels = [c.x0 for r in rows for c in r if not c.is_value and before.x1 < c.x0 < second.x0]
                cut = min(labels) - 2 if labels else None
        if cut is not None:
            break
    if cut is None:
        return _blocks(page, region, rows, region.title)
    out = []
    for side in (0, 1):
        part = []
        for row in rows:
            words = [[w for w in c.words if (w.x0 >= cut - 3) == bool(side)] for c in row]
            cells = [_Cell(w) for w in words if w]
            if cells:
                part.append(cells)
        names = [x.text for x in region.names if (x.x0 >= cut - 4) == bool(side)]
        out += _blocks(page, region, part, " ".join(names) if region.names else "" if side else region.title)
    return out


def _blocks(page: Page, region: Region, rows: list[list[_Cell]], title: str) -> list[Grid]:
    """위아래로 이어 붙인 표를 머리글에서 나눈다."""
    starts = [
        i for i, row in enumerate(rows)
        if _is_head(row) and i > 1 and any(c.is_value and not is_period(c.text) for r in rows[:i] for c in r)
        and not (i and _is_head(rows[i - 1]))
    ]
    pieces, at, names = [], 0, [title]
    for start in starts:
        top = start
        name = ""
        # 머리글 바로 위의 이름 한 줄은 다음 표의 제목이다
        if top - 1 > at and all(not c.is_value for c in rows[top - 1]) and len(rows[top - 1]) == 1:
            top -= 1
            name = rows[top][0].text
        pieces.append(rows[at:top])
        names.append(name)
        at = start
    pieces.append(rows[at:])
    grids = [g for piece, name in zip(pieces, names) if piece and (g := _grid(page, region, piece, name))]
    return grids


def _grid(page: Page, region: Region, rows: list[list[_Cell]], title: str) -> Grid | None:
    grid = Grid(title, page.number)
    # 표의 윗부분에 끼인 제목 줄과 단위
    while rows and len(rows[0]) == 1 and not rows[0][0].is_value and not is_period(rows[0][0].text) and len(rows) > 2:
        text = rows[0][0].text
        if unit := UNIT.search(text):
            grid.unit = _unit(unit)
        elif not grid.title:
            grid.title = text
        else:
            break
        rows = rows[1:]
    head_end = _head_end(rows)
    body = rows[head_end:]
    bands = _bands(body, rows[:head_end])
    if not bands:
        return None
    first = bands[0][0]
    # 이름은 첫 숫자 열의 왼쪽에 있다
    head_cells = [c for row in rows[:head_end] for c in row]
    units = [c for c in head_cells if UNIT.search(c.text)]
    if units and not grid.unit:
        grid.unit = _unit(UNIT.search(units[0].text))
    corner = [c for c in head_cells if c.x1 < first + 2 and not is_period(c.text)]
    grid.corner = " ".join(c.text for c in corner if c not in units)
    corner += units
    for text in [grid.corner, grid.title, region.note]:
        if not grid.unit and (unit := UNIT.search(text)):
            grid.unit = _unit(unit)
    grid.head = _head(rows[:head_end], bands, {id(c) for c in corner})
    _fill(grid, page, region, body, bands)
    return grid if grid.rows else None


def _unit(match: re.Match) -> str:
    return next(g for g in match.groups() if g).strip()


def _head_end(rows: list[list[_Cell]]) -> int:
    """머리글이 끝나는 줄."""
    for i, row in enumerate(rows[:5]):
        if _is_head(row):
            # 큰 머리글(2025, 2026) 아래에 작은 머리글(1Q, 2Q)이 또 있으면 거기까지다
            more = [j for j in range(i + 1, min(i + 4, len(rows))) if _is_head(rows[j])]
            return (more[-1] if more else i) + 1
    for i, row in enumerate(rows[:5]):
        values = [c for c in row if c.is_value]
        if values:
            return i
    return 0


def _bands(body: list[list[_Cell]], head: list[list[_Cell]]) -> list[tuple[float, float]]:
    """숫자 열의 자리. 서로 겹치는 숫자를 한 열로 본다."""
    cells = [c for row in body for c in row[1:] if c.is_value]
    cells += [c for row in body for c in row[:1] if c.is_value and len(row) > 1]
    if not cells:
        return []
    usual = statistics.median(c.x1 - c.x0 for c in cells)
    bands: list[list[float]] = []
    for cell in sorted(cells, key=lambda c: c.x0):
        if cell.x1 - cell.x0 > 2.6 * usual + 8:
            continue
        for band in bands:
            shared = min(band[1], cell.x1) - max(band[0], cell.x0)
            if shared > 0.35 * min(band[1] - band[0], cell.x1 - cell.x0):
                band[0], band[1] = min(band[0], cell.x0), max(band[1], cell.x1)
                break
        else:
            bands.append([cell.x0, cell.x1])
    bands.sort()
    # 비어 있는 열도 머리글이 있으면 살린다
    for row in [head[_main_head(head)]] if head else []:
        for cell in row:
            if is_period(cell.text) and not any(b[0] - 4 < cell.x < b[1] + 4 for b in bands) and bands and cell.x > bands[0][0]:
                bands.append([cell.x0, cell.x1])
    return [tuple(b) for b in sorted(bands)]


def _near_band(cell: _Cell, bands: list[tuple[float, float]]) -> int:
    """칸이 놓인 열. 오른쪽 끝, 가운데가 가까운 쪽."""
    def far(band):
        shared = min(band[1], cell.x1) - max(band[0], cell.x0)
        return (-max(shared, 0), min(abs(cell.x1 - band[1]), abs(cell.x - (band[0] + band[1]) / 2)))

    return min(range(len(bands)), key=lambda i: far(bands[i]))


def _head(rows: list[list[_Cell]], bands: list[tuple[float, float]], skip: set[int]) -> list[str]:
    names = [""] * len(bands)
    rows = [[c for c in row if id(c) not in skip] for row in rows]
    rows = [row for row in rows if row]
    if not rows:
        return names
    main = _main_head(rows)
    centers = [(a + b) / 2 for a, b in bands]
    for cell in rows[main]:
        at = _near_band(cell, bands)
        names[at] = f"{names[at]} {cell.text}".strip()
    alone: set[int] = set()  # 두 줄을 합친 칸에 혼자 적힌 머리글이 있는 열
    for i in sorted((i for i in range(len(rows)) if i != main), key=lambda i: abs(i - main)):
        left = []
        for cell in rows[i]:
            at = _near_band(cell, bands)
            if not names[at] and min(bands[at][1], cell.x1) - max(bands[at][0], cell.x0) > 0:
                names[at] = cell.text
                alone.add(at)
            else:
                left.append(cell)
        open_ = [at for at in range(len(bands)) if at not in alone]
        if not left or not open_:
            continue
        for k, cell in _parents(left, [centers[at] for at in open_], [names[at] for at in open_]):
            at = open_[k]
            names[at] = f"{cell.text} {names[at]}".strip() if i < main else f"{names[at]} {cell.text}".strip()
    return names


def _main_head(rows: list[list[_Cell]]) -> int:
    """칸이 가장 많은 줄이 숫자 바로 위의 머리글이다."""
    return max(range(len(rows)), key=lambda i: (len(rows[i]), _periods(rows[i]), i))


def _parents(cells: list[_Cell], centers: list[float], names: list[str]) -> list[tuple[int, _Cell]]:
    """여러 열 위에 걸친 큰 머리글. 열을 잇달아 묶어 가운데가 머리글의 가운데와 가장 잘 맞게 한다."""
    count, size = len(centers), len(cells)
    if size > count:
        return [(min(range(count), key=lambda i: abs(centers[i] - c.x)), c) for c in cells]
    best: dict[tuple[int, int], tuple[float, list[int]]] = {(0, 0): (0.0, [])}
    # best[열, 머리글]: 여기까지 나눈 것 중 가장 잘 맞는 것. -1은 큰 머리글이 없는 열
    for i in range(count):
        for j in range(size + 1):
            if (i, j) not in best:
                continue
            cost, plan = best[i, j]
            full = bool(re.search(r"20\d\d|\d[QH]\s?\d\d", names[i]))
            alone = cost + (3 if full else 25)
            if best.get((i + 1, j), (float("inf"),))[0] > alone:
                best[i + 1, j] = (alone, plan + [-1])
            if j == size:
                continue
            for end in range(i + 1, count + 1):
                center = (centers[i] + centers[end - 1]) / 2
                now = cost + abs(center - cells[j].x)
                if best.get((end, j + 1), (float("inf"),))[0] > now:
                    best[end, j + 1] = (now, plan + [j] * (end - i))
    if (count, size) not in best:
        return []
    return [(i, cells[j]) for i, j in enumerate(best[count, size][1]) if j >= 0]


def _fill(grid: Grid, page: Page, region: Region, body: list[list[_Cell]], bands) -> None:
    first = bands[0][0]
    rows: list[tuple[float, list[_Cell], list[_Cell]]] = []
    for row in body:
        labels = [c for c in row if c.x1 < first + 1 or (c is row[0] and not c.is_value)]
        values = [c for c in row if c not in labels]
        rows.append((statistics.median(c.y for c in row), labels, values))
    items = [labels[-1] for _, labels, values in rows if labels and values]
    if not items:
        return
    groups: list[tuple[float, _Cell]] = []
    for y, labels, values in rows:
        # 이름이 둘이면 왼쪽 것이 묶음의 이름이다. 숫자 없이 왼쪽 칸에만 적힌 것도 그렇다
        extra = labels[:-1] if values else labels
        groups += [(y, c) for c in extra if values or c.x1 < _item_left(items, y) + 2]
    named = _group_ranges(page, region, groups, [y for y, _, v in rows if v])
    level_at = _levels(items)
    section = ""
    for y, labels, values in rows:
        if not values:
            loose = [c for c in labels if not any(c is g for _, g in groups)]
            if loose:
                section = " ".join(c.text for c in loose)
                grid.rows.append(Row(section, level=-1, cells=[""] * len(bands)))
            continue
        cells = [""] * len(bands)
        for cell in values:
            at = _near_band(cell, bands)
            cells[at] = f"{cells[at]} {cell.text}".strip()
        label = labels[-1] if labels else None
        group = next((text for top, bottom, text in named if top <= y <= bottom), "")
        grid.rows.append(Row(label.text if label else "", group, level_at(label) if label else 0, cells))


def _item_left(items: list[_Cell], y: float) -> float:
    near = sorted(items, key=lambda c: abs(c.y - y))[:4]
    return min(c.x0 for c in near)


def _group_ranges(page: Page, region: Region, groups: list[tuple[float, _Cell]], ys: list[float]) -> list[tuple[float, float, str]]:
    """묶음의 이름이 걸친 줄. 가로줄이 있으면 그 사이, 없으면 다음 이름 앞까지."""
    if not groups or not ys:
        return []
    lines = sorted({
        round(r.top, 1) for r in page.rules
        if region.box.top - 2 < r.top < region.box.bottom + 2
        and any(r.x0 < c.x < r.x1 for _, c in groups) and r.width > 30
    })
    step = statistics.median(b - a for a, b in zip(ys, ys[1:])) if len(ys) > 1 else 12
    edges = [ys[0] - step] + [y for y in lines if ys[0] < y < ys[-1] + step] + [ys[-1] + step]
    # 모든 줄마다 가로줄이 있으면 묶음을 알려 주지 못한다
    useful = len(edges) - 1 < 0.6 * len(ys) and len(edges) > 2
    ranges: list[tuple[float, float, str]] = []
    if useful:
        for top, bottom in zip(edges, edges[1:]):
            inside = [c for y, c in groups if top <= y <= bottom]
            if inside:
                ranges.append((top, bottom, " ".join(c.text for c in inside)))
        if len(ranges) >= 0.5 * len(groups):
            return ranges
    starts = sorted(groups, key=lambda g: g[0])
    merged: list[list] = []
    for y, cell in starts:
        if merged and y - merged[-1][1] < 1.6 * step and re.match(r"^\s*\(", cell.text):
            merged[-1][1], merged[-1][2] = y, f"{merged[-1][2]} {cell.text}"
        else:
            merged.append([y, y, cell.text])
    return [
        (start - 0.45 * step, (merged[i + 1][0] - 0.45 * step) if i + 1 < len(merged) else ys[-1] + step, text)
        for i, (start, _, text) in enumerate(merged)
    ]


def _levels(items: list[_Cell]):
    """들여 쓴 깊이. 오른쪽으로 맞춘 이름이면 모두 0."""
    if statistics.pstdev([c.x1 for c in items]) < 1.5 < statistics.pstdev([c.x0 for c in items]):
        return lambda cell: 0
    starts: list[float] = []
    for x in sorted(c.x0 for c in items):
        if not starts or x - starts[-1] > 2.2:
            starts.append(x)
    return lambda cell: max(0, sum(cell.x0 > s - 1.1 for s in starts) - 1)


def is_source(text: str) -> bool:
    return bool(SOURCE.match(text))


__all__ = ["Box", "Grid", "Row", "grids_of", "is_period"]
