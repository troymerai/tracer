"""PDF 초안을 글, 표, 그래프로 읽는다.

글은 문단마다 한 줄이고, 표와 그래프가 있던 자리에는 "[표 1] 제목 (2쪽)" 같은 줄을 둔다. 숫자는
그 줄이 가리키는 표에 칸으로 담는다. 증권사 보고서 끝의 투자 유의사항은 대조할 내용이 아니라 뺀다.
"""

import io
import logging
import re
from dataclasses import dataclass, field, replace

import pdfplumber

from tracer.drafts.charts import Chart, chart_of
from tracer.drafts.common import DraftError
from tracer.drafts.grid import Grid, grids_of
from tracer.drafts.layout import (
    Box,
    Line,
    Page,
    Region,
    axes,
    is_number,
    paragraphs,
    read_page,
    split_page,
    without_margins,
)
from tracer.drafts.photo import DPI, PhotoError, as_link, read_photo
from tracer.drafts.sentences import shared_kiwi

MAX_PAGES = 200
MAX_PHOTOS = 20  # 사진 하나를 읽는 데 2~8초 걸린다
MIN_LETTERS = 20  # 한 쪽 평균. 이보다 적으면 스캔본으로 본다
# 글꼴에 글자 정보가 없을 때 나오는 것
_BROKEN = re.compile(r"[\ufffd\ue000-\uf8ff\x00-\x08\x0e-\x1f]")
_NOTICE = re.compile(
    r"Compliance|컴플라이언스|조사\s?분석\s?자료|사전\s?(?:에\s?)?(?:제공|배포)|이해\s?관계|증빙\s?자료|법적\s?책임"
    r"|투자\s?등급|괴리율|보유\s?하고\s?있지|유가증권\s?발행|외부의\s?(?:부당한|압력)|무단|투자자?의?\s?(?:판단|책임)", re.I
)
_NOTICE_HEAD = re.compile(r"Compliance\s?Notice|컴플라이언스|투자\s?의견\s?(?:및|안내|변동)|^\W*(?:본|당|동)\s?(?:조사|분석|자료|보고서)", re.I)
_CONTACT = re.compile(r"[\w.]+@[\w.]+|(?<!\d)0\d{1,2}[)\-\s]\s?\d{3,4}-\d{4}|(?<!\d)\d{4}-\d{4}(?!\d)")
_MARK = re.compile(r"^\[(표|그래프) (\d+)\]")


@dataclass
class Draft:
    text: str
    tables: list[Grid] = field(default_factory=list)
    charts: list[Chart] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # 읽지 못했거나 뺀 것


def mark_of(line: str) -> tuple[str, int] | None:
    """표나 그래프가 있던 자리를 적은 줄이면 ("표", 1)."""
    found = _MARK.match(line)
    return (found[1], int(found[2])) if found else None


def read_report(body: bytes) -> Draft:
    logging.getLogger("pdfminer").setLevel(logging.CRITICAL)
    draft = Draft("")
    pages, pictures = _open(body, draft.notes)
    letters = "".join(w.text for page in pages for w in page.words)
    if len(letters) < MIN_LETTERS * len(pages):
        raise DraftError("글자가 거의 없는 PDF입니다. 스캔한 문서라면 글을 붙여넣어 주세요.")
    if len(_BROKEN.findall(letters)) > len(letters) * 0.1:
        raise DraftError("글자 정보가 깨진 PDF입니다. 글을 붙여넣어 주세요.")
    without_margins(pages)
    _Reader(pages, pictures, draft)
    draft.notes = _together(draft.notes)
    return draft


def _open(body: bytes, notes: list[str]) -> tuple[list[Page], dict[int, list]]:
    """쪽과, 쪽마다 붙은 사진에서 읽은 것 [(자리, 낱말, 그림)]."""
    pictures: dict[int, list] = {}
    missed: list[int] = []
    problem = ""
    try:
        with pdfplumber.open(io.BytesIO(body)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise DraftError(f"PDF는 {MAX_PAGES}쪽까지 읽습니다.")
            pages = []
            for number, page in enumerate(pdf.pages, 1):
                read = read_page(page, number)
                pages.append(read)
                boxes = _photos(read)
                if boxes and (problem or sum(map(len, pictures.values())) >= MAX_PHOTOS):
                    missed.append(number)
                elif boxes:
                    whole = page.to_image(resolution=DPI).original
                    try:
                        found = [(box, *_look(whole, box)) for box in boxes]
                    except PhotoError as error:
                        problem = str(error)
                        missed.append(number)
                        found = []
                    if _is_scan(read) and found:
                        read.words, read.scanned = found[0][1], True
                    pictures[number] = found
                page.close()
    except DraftError:
        raise
    except Exception as error:  # 깨진 PDF에서는 온갖 오류가 난다
        text = f"{type(error).__name__} {error} {error.__cause__!r}"
        if "Password" in text or "Encrypt" in text:
            raise DraftError("암호나 보안이 걸린 PDF입니다.") from None
        raise DraftError("PDF를 열 수 없습니다.") from None
    if missed:
        why = problem or f"사진은 {MAX_PHOTOS}개까지 읽습니다"
        notes.append(f"{_page_list(missed)}쪽의 사진은 읽지 못했습니다. {why}")
    return pages, pictures


def _look(whole, box: Box):
    scale = DPI / 72
    image = whole.crop(tuple(round(v * scale) for v in (box.x0, box.top, box.x1, box.bottom)))
    return read_photo(image, box), image


def _photos(page: Page) -> list[Box]:
    """글자가 들어 있을 만한 크기의 사진. 로고나 사람 사진은 뺀다."""
    if _is_scan(page):
        return [Box(0, 0, page.width, page.height)]
    return [b for b in page.images if b.width > 0.25 * page.width and b.height > 45]


def _is_scan(page: Page) -> bool:
    size = page.width * page.height
    return len(page.words) < 15 and any(b.width * b.height > 0.4 * size for b in page.images)


class _Reader:
    def __init__(self, pages: list[Page], pictures: dict[int, list], draft: Draft):
        self.draft = draft
        self.pictures = pictures
        self.lines: list[str] = []
        self.notices: list[int] = []
        self.cut: tuple[int, int, list[Line]] | None = None  # 말이 끝나지 않은 문단 (줄 번호, 쪽, 줄들)
        for page in pages:
            self._page(page, last=len(pages) > 2 and page.number > len(pages) / 2)
        if self.notices:
            self.draft.notes.append(f"{_page_list(self.notices)}쪽의 투자 유의사항은 대조할 내용이 아니라 뺐습니다")
        text = "\n".join(self.lines).strip()
        # Word는 숫자와 한글 사이를 벌려 찍어서 "2026 년"으로 읽힌다. 모두 그럴 때만 붙인다
        if not re.search(r"\d[가-힣]", text):
            text = re.sub(r"(?<=\d) (?=[가-힣])", "", text)
        self.draft.text = text

    def _page(self, page: Page, last: bool) -> None:
        regions = split_page(page)
        text = "\n".join(line.text for r in regions for line in r.lines)
        if last and len({m.group().replace(" ", "") for m in _NOTICE.finditer(text)}) >= 3 and _no_body(regions):
            self.notices.append(page.number)
            return
        photos = [] if page.scanned else list(self.pictures.get(page.number, []))
        for region in regions:
            while photos and photos[0][0].top < region.box.top:
                self._photo(page, photos.pop(0), "")
            if region.kind == "글":
                if self._text(page, region):
                    self.notices.append(page.number)
                    break
            elif region.kind in ("표", "그래프"):
                read = self._table if region.kind == "표" else self._chart
                try:
                    read(page, region)
                except Exception:  # 모양이 낯선 표 하나 때문에 초안 전체를 못 읽지는 않게 한다
                    logging.getLogger(__name__).exception("%s쪽 %s", page.number, region.kind)
                    self.draft.notes.append(f"{page.number}쪽의 {region.kind} 하나를 읽지 못했습니다")
            else:
                for photo in [p for p in photos if region.box.holds(p[0])]:
                    photos.remove(photo)
                    self._photo(page, photo, region.title)
        for photo in photos:
            self._photo(page, photo, "")

    def _text(self, page: Page, region: Region) -> bool:
        """투자 유의사항이 시작되면 참."""
        for group in paragraphs(region.lines, region.box):
            text = _paragraph(group)
            if page.number > 1 and _NOTICE_HEAD.search(text) and _NOTICE.search(text):
                return True
            if _CONTACT.search(text) or not re.search(r"[가-힣A-Za-z]{2}", text):
                continue
            if self.cut and _goes_on(self.cut[2], group) and page.number <= self.cut[1] + 1:
                # 그래프나 쪽이 바뀌는 데서 끊긴 문장을 잇는다
                at, _, before = self.cut
                group = before + group
                text = self.lines[at] = _paragraph(group)
            else:
                at = len(self.lines)
                self.lines.append(text)
                if self.cut and (_same_style(self.cut[2], group) or group[0].size > self.cut[2][-1].size + 1):
                    self.cut = None  # 같은 자리의 새 문단이나 큰 제목이 나오면 이어질 말이 없다
            if _is_cut(text, group, region.box):
                self.cut = at, page.number, group
            elif self.cut and self.cut[0] == at:
                self.cut = None
        return False

    def _table(self, page: Page, region: Region, photo: str = "") -> None:
        if page.scanned:
            whole = self.pictures[page.number][0][2]
            scale = DPI / 72
            box = region.box
            photo = as_link(whole.crop((
                round(max(0, box.x0 - 8) * scale), round(max(0, box.top - 8) * scale),
                round(min(page.width, box.x1 + 8) * scale), round(min(page.height, box.bottom + 8) * scale),
            )))
        for grid in grids_of(page, region):
            grid.photo = photo
            if not grid.title:
                grid.title = grid.corner or "제목 없는 표"
            self.draft.tables.append(grid)
            self.lines.append(f"[표 {len(self.draft.tables)}] {grid.title} ({page.number}쪽)")

    def _chart(self, page: Page, region: Region) -> None:
        chart = chart_of(page, region)
        chart.title = chart.title or "제목 없는 그래프"
        self.draft.charts.append(chart)
        self.lines.append(f"[그래프 {len(self.draft.charts)}] {chart.title} ({page.number}쪽)")

    def _photo(self, page: Page, photo: tuple, title: str) -> None:
        """사진 속의 표. 숫자가 거의 없으면 그림이나 로고라 넘어간다."""
        box, words, image = photo
        numbers = sum(is_number(w.text) for w in words)
        if numbers < 4:
            if len(words) >= 8:
                self.draft.notes.append(f"{page.number}쪽의 사진에 적힌 글은 대조하지 않습니다")
            return
        inside = replace(page, words=words, rules=[], walls=[], shapes=[], images=[])
        if axes(words):
            self.draft.notes.append(f"{page.number}쪽의 사진은 그래프로 보여 숫자를 읽지 않았습니다")
            return
        before = len(self.draft.tables)
        self._table(inside, Region("표", box, title, words), as_link(image))
        if len(self.draft.tables) == before:
            self.draft.notes.append(f"{page.number}쪽의 사진에서 표를 알아보지 못했습니다")


def _is_cut(text: str, lines: list[Line], box: Box) -> bool:
    """줄 끝까지 글이 차 있는데 말이 끝나지 않은 문단인지."""
    # 앞에 끝난 문장이 하나도 없으면 제목이나 연혁이다
    if not re.search(r"[가-힣]\. ", text) or re.search(r"(?:다|요|음|임|함|됨|중|세|망)\s*[\"'”’)]*$|[.!?:;][\"'”’)]*$", text):
        return False
    return lines[-1].x1 > box.x1 - 1.5 * lines[-1].size


def _same_style(before: list[Line], after: list[Line]) -> bool:
    return abs(before[-1].size - after[0].size) < 0.3 and abs(before[-1].x0 - after[0].x0) < 4


def _goes_on(before: list[Line], after: list[Line]) -> bool:
    starts = after[0].text
    return _same_style(before, after) and not re.match(r"[^\w(\"'“‘△▲+-]|\d+[.)]\s", starts)


def _no_body(regions: list[Region]) -> bool:
    return not any(re.match(r"[\[<【(]?\s*(?:표|도표|그림|차트)\s*\d", r.title) for r in regions)


def _paragraph(lines: list[Line]) -> str:
    """줄을 잇는다. Word는 낱말 사이에서 줄을 바꾸면 줄 끝에 빈칸을 남긴다."""
    text = lines[0].text
    spaced = any(line.words[-1].space_after for line in lines[:-1])
    for before, line in zip(lines, lines[1:]):
        if before.words[-1].space_after or re.search(r"[.!?][\"'”’)]*$", text):
            text += " " + line.text
        elif spaced:
            text += line.text
        else:  # 줄 끝에 빈칸을 남기지 않는 PDF. 앞뒤 낱말만 보고 띄어 쓸지 정한다
            left, right = text.rsplit(" ", 1)[-1], line.text.split(" ", 1)[0]
            _, [space] = shared_kiwi().glue([left, right], return_space_insertions=True)
            text += (" " if space else "") + line.text
    return re.sub(r"\s+", " ", text).strip()


def _together(notes: list[str]) -> list[str]:
    """쪽만 다르고 말이 같은 알림을 하나로 묶는다."""
    pages: dict[str, list] = {}
    for note in notes:
        found = re.fullmatch(r"([\d, ]+)(쪽의 .+)", note)
        pages.setdefault(found[2] if found else note, []).extend([found[1]] if found else [])
    return [_page_list(numbers) + rest for rest, numbers in pages.items()]


def _page_list(numbers: list[int]) -> str:
    return ", ".join(str(n) for n in dict.fromkeys(numbers))
