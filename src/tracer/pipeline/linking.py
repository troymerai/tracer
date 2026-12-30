"""앞 문장이 말한 때를 이어받는 말을 푼다.

"같은 기간 영업이익은 줄었다"는 그 문장만으로는 언제인지 알 수 없다. 앞에서 마지막으로 말한 때를
찾아 "2026년 1~9월 영업이익은 줄었다"로 바꾸어 읽는다. "올해"와 "지난해"는 작성일의 해로 푼다.
초안의 글은 그대로 두고, 주장이 적힌 자리는 원래 문장으로 되돌린다.
"""

import re
from dataclasses import dataclass, replace

from tracer.facts.calc import Period
from tracer.pipeline.read import find_periods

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
# "올해 3분기", "지난해 매출은". "지난해보다"와 "지난해 같은 기간"은 견주는 말이라 그대로 둔다.
_THIS_YEAR = re.compile(r"(?<![가-힣])(?:올해|금년)(?=[\s에는도의,]|$)")
_LAST_YEAR = re.compile(
    r"(?<![가-힣])(?:지난해|작년)(?=[\s에는도,]|$)(?!에\s*비해|\s*(?:같은|동기|동\s?기간|말|대비|(?:\S+\s+){0,3}?\S*(?:보다|대비)))"
)


@dataclass(frozen=True)
class Cut:
    """원래 문장의 start부터 end까지를 new로 읽는다."""

    start: int
    end: int
    new: str
    words: str  # 초안에 적힌 말. "같은 기간", "3분기"
    when: str  # 그 말이 가리키는 때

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

    @property
    def notes(self) -> tuple[str, ...]:
        return tuple(cut.note for cut in self.cuts)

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
    flow_year: int | None = None  # 실적을 말한 해
    year: int | None = None  # 어떤 일이 있던 해까지 더해 마지막으로 말한 해

    def resolve(self, text: str) -> Linked:
        cuts = [
            _swap(text, m, f"{year}년")
            for words, year in ((_THIS_YEAR, self.this_year), (_LAST_YEAR, self.this_year - 1))
            for m in words.finditer(text)
        ]
        # 앞 문장을 이어받는 말은 처음 것만 푼다. 문장에 해가 적혀 있으면 그 뒤는 그 해를 따른다.
        stated = min([m.start() for m in _YEAR.finditer(text)] + [c.start for c in cuts], default=len(text))
        cuts += self._carried(text[:stated])
        return Linked(text, self.period, tuple(sorted(cuts, key=lambda c: c.start)))

    def _carried(self, text: str) -> list[Cut]:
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
                if said := self.flow_year if kind == "flow" else self.year:
                    return [Cut(match.start(), match.start(), f"{said}년 ", match.group(), f"{said}년 {match.group()}")]
            elif words[kind]:
                return [_swap(text, match, words[kind])]
        return []

    def listen(self, text: str, fiscal_month: int) -> None:
        """견주려고 꺼낸 지난해가 아니라 가장 늦은 때를 기억한다."""
        found = find_periods(text, fiscal_month)
        if not found:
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


def link(texts: list[str], fiscal_month: int, this_year: int) -> list[Linked]:
    """this_year는 초안을 쓴 해."""
    said, found = _Said(this_year), []
    for text in texts:
        linked = said.resolve(text)
        found.append(replace(linked, period=said.period))
        said.listen(linked.text, fiscal_month)
    return found
