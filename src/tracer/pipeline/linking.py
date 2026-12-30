"""앞 문장이 말한 때를 이어받는 말을 푼다.

"같은 기간 영업이익은 줄었다"는 그 문장만으로는 언제인지 알 수 없다. 앞에서 마지막으로 말한 때를
찾아 "2026년 1~9월 영업이익은 줄었다"로 바꾸어 읽는다. "올해"와 "지난해"는 작성일의 해로 푼다.
초안의 글은 그대로 두고, 주장이 적힌 자리는 원래 문장으로 되돌린다.
"""

import re
from dataclasses import dataclass, replace

from tracer.facts.calc import Period
from tracer.pipeline.read import find_periods
from tracer.pipeline.scope import looks_ahead

_LINKS = re.compile(
    r"(?<![가-힣])(?:(?P<span>(?:같은|이|해당)\s*(?:기간|시기)|동\s?기간)|(?P<quarter>(?:같은|이|해당)\s*분기)"
    r"|(?P<point>(?:같은|이)\s*시점)|(?P<year>같은\s*해|그\s?해)|(?P<after>이듬해|그\s*다음\s*해))"
    r"(?=[에의은는이가도만까,.\s]|$)(?!\s*전년)"
)
# 해를 적지 않은 때. "8월에는"처럼 달만 적은 것은 어떤 일이 있던 때라 따로 본다.
_NO_YEAR = re.compile(
    r"(?<![\d~∼.,-])(?:(?P<flow>\d{1,2}\s*월?\s*[~∼-]\s*\d{1,2}\s*월|[1-4]\s*분기(?!\s*(?:연속|만에|째))|상\s*반기|\d{1,2}\s*월\s*말)"
    r"|(?P<month>\d{1,2}\s*월(?!\s*(?:결산|[~∼-]))))"
)
_OTHER_YEAR = re.compile(r"(?:전년도?|작년|지난해|올해|금년|내년|매년|해마다|전|년도?)(?:의)?\s*$")
_YEAR = re.compile(r"(?:19|20)\d{2}\s*년")
_QUARTER = re.compile(r"[1-4]\s*분기|[상하]\s*반기")
# "올해 3분기", "지난해 매출은". "지난해보다"와 "지난해 같은 기간"은 견주는 말이라 그대로 둔다.
_THIS_YEAR = re.compile(r"(?<![가-힣])(?:올해|금년)(?=[\s에는도의,]|$)")
_LAST_YEAR = re.compile(
    r"(?<![가-힣])(?:지난해|작년)(?=[\s에는도,]|$)(?!에\s*비해|\s*(?:같은|동기|동\s?기간|말|대비|(?:\S+\s+){0,3}?\S*(?:보다|대비)))"
)

# "'27년", "26년 4분기". "26년 만에"처럼 햇수를 세는 말은 뺀다
_SHORT = re.compile(
    r"(?<![\d.,~∼/-])(?P<mark>['‘’`]\s?)?(?P<yy>[12]\d|3[0-5])\s?년"
    r"(?!\s?(?:만|간|째|동안|이상|이내|이하|넘|연속|된|차|치|짜리|남짓|가까|정도|여|전|후|뒤|이\s?(?:넘|지)))"
)
_SURE_SHORT = re.compile(r"\s*(?:[1-4]\s*분기|[상하]\s*반기|\d{1,2}\s*월|연간|말)")
_YEAR_CODE = re.compile(r"(?<![A-Za-z\d.,])['‘’]?(?:20)?(?P<yy>[23]\d)[EF](?![A-Za-z\d])")  # "2026F", "27E"
# "3Q26", "4Q26E", "2H27", "FY26"
_CODE = re.compile(r"(?<![A-Za-z\d])(?:(?P<q>[1-4])Q|(?P<h>[12])H|(?P<fy>FY))\s?['‘’]?(?:20)?(?P<yy>\d{2})(?:[EFPA](?![A-Za-z]))?(?![\d.,])")


@dataclass(frozen=True)
class Cut:
    """원래 문장의 start부터 end까지를 new로 읽는다."""

    start: int
    end: int
    new: str
    words: str  # 초안에 적힌 말. "같은 기간", "3분기"
    when: str  # 그 말이 가리키는 때. 줄여 쓴 해를 푼 것이면 비워 둔다

    @property
    def note(self) -> str:
        return f"'{self.words}'{_ending(self.words, '을', '를')} {self.when}{_ending(self.when, '으로', '로')} 보았습니다"


@dataclass(frozen=True)
class Linked:
    """때를 풀어 쓴 문장."""

    original: str
    period: Period | None = None  # 앞에서 마지막으로 말한 기간
    cuts: tuple[Cut, ...] = ()

    @property
    def text(self) -> str:
        out, at = "", 0
        for cut in self.cuts:
            out += self.original[at : cut.start] + cut.new
            at = cut.end
        return out + self.original[at:]

    def notes_for(self, quote: str) -> tuple[str, ...]:
        """원래 문장의 한 부분에 붙일 말. "1분기 174억, 2분기 239억"의 뒷부분에 1분기 이야기를 붙이지 않는다."""
        own = _QUARTER.search(quote)
        return tuple(cut.note for cut in self.cuts if cut.when and (cut.words in quote or not own))

    def back(self, quote: str) -> str:
        """푼 문장의 한 부분을 원래 문장에 적힌 대로 돌린다."""
        at = self.text.find(quote)
        if not self.cuts or at < 0:
            return quote
        return self.original[self._place(at, False) : self._place(at + len(quote), True)].strip()

    def _place(self, x: int, last: bool) -> int:
        longer = 0  # 앞의 바꾼 자리에서 늘어난 글자 수
        for cut in self.cuts:
            start = cut.start + longer
            if x <= start:
                break
            if x < start + len(cut.new):
                return cut.end if last else cut.start
            longer += len(cut.new) - (cut.end - cut.start)
        return x - longer


@dataclass
class _Said:
    """앞에서 마지막으로 말한 때."""

    this_year: int
    span: str = ""  # "2026년 1~9월", "2025년"
    period: Period | None = None
    quarter: str = ""  # "2026년 3분기"
    point: str = ""  # "2026년 9월 말"
    short: bool = False  # 이 초안은 해를 "26년"처럼 두 자리로 적는다
    flow_year: int | None = None  # 실적을 말한 해
    year: int | None = None  # 어떤 일이 있던 해까지 더해 마지막으로 말한 해
    filed: Period | None = None  # 마지막 공시의 때

    def resolve(self, text: str) -> Linked:
        cuts = [
            _swap(text, m, f"{year}년")
            for words, year in ((_THIS_YEAR, self.this_year), (_LAST_YEAR, self.this_year - 1))
            for m in words.finditer(text)
        ]
        cuts += _spelled_out(text, self.short)
        # 앞 문장을 이어받는 말은 처음 것만 푼다. 문장에 해가 적혀 있으면 그 뒤는 그 해를 따른다.
        stated = min([m.start() for m in _YEAR.finditer(text)] + [c.start for c in cuts], default=len(text))
        cuts += self._carried(text[:stated], looks_ahead(text))
        return Linked(text, self.period, tuple(sorted(cuts, key=lambda c: c.start)))

    def _carried(self, text: str, ahead: bool) -> list[Cut]:
        words = {
            "span": self.span, "quarter": self.quarter, "point": self.point,
            "year": f"{self.year}년" if self.year else "",
            "after": f"{self.year + 1}년" if self.year else "",
        }
        for match in sorted([*_LINKS.finditer(text), *_NO_YEAR.finditer(text)], key=re.Match.start):
            if _OTHER_YEAR.search(text[: match.start()]):
                continue  # "전년 같은 기간", "전년 3분기"
            kind = match.lastgroup
            if kind in ("flow", "month"):
                said = (self.flow_year or self._filed_year(match.group())) if kind == "flow" else self.year
                if ahead and kind == "flow":
                    said = self._coming_year(match.group()) or said
                if said:
                    said = min(said, self.this_year)  # 2028년 전망을 말한 뒤의 "12월 들어"는 올해 12월이다
                    return [Cut(match.start(), match.start(), f"{said}년 ", match.group(), f"{said}년 {match.group()}")]
            elif words[kind]:
                return [_swap(text, match, words[kind])]
        return []

    def _filed_year(self, words: str) -> int | None:
        """초안이 아직 해를 말하지 않았으면 "상반기"와 "3분기"는 마지막 공시의 해로 본다. 그 뒤의 분기는 알 수 없다."""
        quarter = _quarter_of(words)
        return self.filed.year if self.filed and quarter and quarter <= self.filed.quarter else None

    def _coming_year(self, words: str) -> int | None:
        """"4분기 매출은 3,000억 원으로 예상된다"의 4분기는 앞에서 지난해를 말했어도 아직 공시되지 않은 4분기다."""
        quarter = _quarter_of(words)
        if not self.filed or not quarter:
            return None
        if quarter > self.filed.quarter:
            return self.filed.year
        return self.filed.year + 1 if self.filed.quarter == 4 and quarter < 4 else None

    def listen(self, text: str, fiscal_month: int) -> None:
        """견주려고 꺼낸 지난해가 아니라 가장 늦은 때를 기억한다."""
        found = find_periods(text, fiscal_month)
        if not found or self.flow_year and max(f.year for f in found) < self.flow_year and _LOOKS_BACK.search(text):
            return
        self.year = max(f.year for f in found)
        flows = [f for f in found if f.kind != "일"]
        if points := [f for f in flows if f.kind == "말"]:
            self.point = max(points, key=lambda f: f.year).words
        spans = [f for f in flows if f.period and not (f.kind == "해" and f.year == self.flow_year)]
        if spans:
            last = max(spans, key=lambda f: (f.period.year, f.period.quarter))
            self.span, self.period = last.words, last.period
            if last.kind == "분기":
                self.quarter = last.words
        if flows:
            self.flow_year = max(f.year for f in flows)


def _quarter_of(words: str) -> int | None:
    found = re.match(r"([1-4])\s*분기|상\s*반기", words)
    return int(found[1] or 2) if found else None


def _spelled_out(text: str, short: bool) -> list[Cut]:
    """"26년 4분기"를 "2026년 4분기"로, "3Q26"을 "2026년 3분기"로."""
    cuts = []
    for m in _SHORT.finditer(text):
        if short or m["mark"] or _SURE_SHORT.match(text, m.end()):
            cuts.append(Cut(m.start(), m.end(), f"20{m['yy']}년", m.group(), ""))
    for m in _CODE.finditer(text):
        part = f" {m['q']}분기" if m["q"] else f" {'상' if m['h'] == '1' else '하'}반기" if m["h"] else ""
        cuts.append(Cut(m.start(), m.end(), f"20{m['yy']}년{part}", m.group(), ""))
    cuts += [Cut(m.start(), m.end(), f"20{m['yy']}년", m.group(), "") for m in _YEAR_CODE.finditer(text)]
    return cuts


# "이는 2025년 연간 매출액을 넘는 수치다". 견주려고 꺼낸 해라 다음 문장이 이어받지 않는다
_LOOKS_BACK = re.compile(r"^\s*(?:이는|이것은)\s.*(?:상회|하회|웃[도돌]|밑[도돌]|넘|대비|보다)")
_PAIRS = (("은", "는"), ("이", "가"), ("을", "를"), ("과", "와"))


def _swap(text: str, match: re.Match, when: str) -> Cut:
    """"올해는"을 "2026년은"으로. 뒤에 붙은 토씨까지 바꾼다."""
    end, new = match.end(), when
    if found := re.match(r"([은는이가을를과와])(?=[\s,])", text[end:]):
        pair = next(p for p in _PAIRS if found.group(1) in p)
        end, new = end + 1, when + _ending(when, *pair)
    return Cut(match.start(), end, new, match.group(), when)


def _ending(word: str, closed: str, opened: str) -> str:
    """받침에 맞는 토씨. "월"과 "말" 뒤에는 "로"가 온다."""
    final = (ord(word[-1]) - 0xAC00) % 28
    return opened if final == 0 or (final == 8 and opened == "로") else closed


def link(texts: list[str], fiscal_month: int, this_year: int, filed: Period | None = None) -> list[Linked]:
    """this_year는 초안을 쓴 해, filed는 마지막 공시의 때."""
    short = any(m["mark"] or _SURE_SHORT.match(t, m.end()) for t in texts for m in _SHORT.finditer(t))
    said, found = _Said(this_year, short=short, filed=filed), []
    for text in texts:
        linked = said.resolve(text)
        found.append(replace(linked, period=said.period))
        said.listen(linked.text, fiscal_month)
    return found
