"""작성일까지 나온 공시에서 근거 구간을 찾는다 (BM25)."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from rank_bm25 import BM25Okapi

from tracer.dart_core.versions import Filing, parse_report_name, select_filing
from tracer.drafts.sentences import shared_kiwi
from tracer.retrieval.periods import ReportPeriod, no_quarters
from tracer.retrieval.sounds import index, same_sound
from tracer.retrieval.tables import Row, describe, read_rows
from tracer.retrieval.terms import abroad, find_industries, widen
from tracer.store.repo import Repo

# (문장, 글 목록)을 받아 글마다 점수를 준다. 쓸 수 없으면 None이고, 그때는 낱말 검색의 순서를 그대로 쓴다.
Rerank = Callable[[str, list[str]], list[float] | None]

MAX_CHARS = 600
LEAD_CHARS = 120
MIN_CHARS = 20  # "라. 회사채 미상환 잔액" 같은 소제목은 근거가 되지 못한다
AGE_WEIGHT = 0.8  # 1년 오래될 때마다 점수에 곱한다
SAME_CONTENT = 0.6  # 낱말이 이만큼 겹치면 같은 내용으로 본다
INSIDE = 0.85  # 짧은 쪽의 낱말이 이만큼 긴 쪽에 있어도 같은 내용이다. 문단이 잘리는 자리는 보고서마다 다르다
_KEEP = ("N", "SL", "SN", "SH", "XR", "VV", "VA", "MAG")
_CORRECTION = "정정신고"
NUMBER_WEIGHT = 0.6  # 틀린 숫자가 적힌 문장도 있어 숫자는 낱말보다 약하게 본다
WIDEN_WEIGHT = 0.5  # 공시의 말로 바꿔 더한 낱말
SECTION = 1.3  # 문장이 말한 일을 적는 목차에 곱한다
TABLE = 1.2  # 문장에 수량이 있으면 숫자가 든 표에 곱한다
CANDIDATES = 60  # 순위 모델이 있으면 이만큼을 다시 줄 세운다
OTHER_BASIS = 0.7  # "별도"라는 말이 없는 문장에 별도 주석이 걸리면 곱한다
YEAR_WEIGHT = 0.5  # 해는 어느 구간에나 나와 숫자처럼 약하게 본다
BOTH_YEARS = 1.2  # 두 해를 견주는 문장이면 그 두 해가 다 있는 표에 곱한다
# "1~9월에 1년 전보다 줄었다", "대부분"은 무엇의 표인지 알려 주지 않는데, 드물게 나와 점수를 크게 받는다.
_PERIOD = re.compile(
    r"\d+\s*[~∼-]\s*\d+\s*월|\d+\s*년\s*전(?=보다|에|과|의|[\s,.]|$)|(?<!\d)\d{1,2}\s*(?:월\s*말?|분기|년\s*(?:사이|동안|새))"
)
_COMMON = frozenset(
    "늘 줄 오르 내리 떨어지 높 낮 많 적 크 작 길 짧 커지 나오 나 있 없 않 넘 밑돌 웃돌 대부분 가장 절반 모두 전부 "
    "계속 전 말 들 갖 가지 보다 약 만 뿐 되 하 이상 이하 새로 처음 아직 이미 따르 늘어나 줄어들".split()
)
_NOTES = re.compile(r"(연결\s*)?재무제표(?:\s*주석)?(?: >|$)")
LENGTH = 0.3  # 긴 표가 짧은 구간에 밀리지 않게 BM25 기본값(0.75)보다 적게 깎는다

# 공시 서식은 회사가 달라도 같아서, 무엇을 말하는지 알면 어느 목차에 적히는지도 안다.
_SECTIONS = [
    (re.compile(say), re.compile(toc))
    for say, toc in (
        (r"직원|급여|근속", r"직원 등의 현황"),
        (r"최대\s*주주|지분율|소액\s*주주|주주", r"주주에 관한 사항"),
        (r"배당", r"배당에 관한 사항"),
        (r"사내이사|독립이사|사외이사|이사회|감사위원", r"이사회에 관한 사항|감사제도|임원 및 직원 등의 현황"),
        (r"보수", r"임원의 보수"),
        (r"차입금|사채|대출", r"차입|사채|재무상태표|자금조달"),
        (r"재고자산|유형자산|무형자산|현금", r"재고자산|유형자산|무형자산|재무상태표|현금흐름표"),
        (r"가동률|생산\s*능력|생산\s*실적|원재료|원자재|매입처|가격", r"원재료 및 생산설비|주요 제품"),
        (r"수주|수출|내수|매출처|거래처|고객사", r"매출 및 수주상황"),
        (r"비중|차지|품목|부문", r"주요 제품|매출 및 수주상황|회사의 개요"),
        (r"연구|특허|라이선스|개발", r"연구개발|주요계약|기타 참고사항"),
        (r"소송|피고|원고|보증|담보|제재", r"우발|담보|약정|투자자 보호"),
        (r"자회사|종속|계열사", r"회사의 개요|계열회사|종속회사"),
        (r"자기\s*주식|자사주|소각|발행주식", r"주식의 총수|자기주식|자본금 변동"),
    )
]
# 서식에 늘 있는 표. 이것을 묻는 문장이면 가장 최근 보고서의 그 표를 반드시 함께 준다.
# (문장의 말, 목차, 표에 모두 있어야 하는 말, 그런 표가 없을 때 대신 볼 말)
_FORMS = [
    (re.compile(say), re.compile(toc), [[re.compile(w) for w in words] for words in choices])
    for say, toc, *choices in (
        (r"직원|근속|평균\s*(?:급여|연봉)", r"직원 등의 현황", (r"근속연수", r"급여")),
        (r"최대\s*주주|대주주|지분", r"주주에 관한 사항", (r"소유주식수", r"지분율")),
        (r"매출.{0,30}(?:비중|차지|대부분|절반|주로|가장|%|나온|나왔|나옵)|주력|(?:가장|제일)\s*(?:많|큰|높)[^.]{0,10}매출",
         r"주요 제품|매출 및 수주상황", (r"매출", r"비율|비중|구성비|%")),
        (r"매출\s*총\s*이익", r"매출 및 수주상황", (r"매출총이익|매출이익",)),
        (r"빌려\s*[주준줬]", r"주요 제품|매출 및 수주상황", (r"임대", r"매출|금액")),
        (r"(?:사업|부문)[^.]{0,30}(?:가장|적자|흑자|이익|손실|벌|번다)|가장\s*[큰작많적][^.]{0,6}(?:사업|부문)", r"사업의 내용",
         (r"부문|사업", r"매출", r"영업(?:이익|손익)", r"자산")),
        (r"배당", r"배당에 관한 사항", (r"주당", r"현금배당")),
        (r"주식[^.]{0,12}(?:합[쳐쳤친]|병합|쪼[갰개]|분할)|액면|[한두세네다섯열\d]\s*주[를로][^.]{0,14}(?:합[쳐쳤친]|나[눴누]|쪼[갰개])",
         r"자본금 변동", (r"병합|분할",)),
        (r"보수\s*한도", r"임원의 보수", (r"주주총회승인금액",)),
        (r"(?:국내|내수)[^.]{0,12}(?:해외|수출|외국)|(?:해외|수출|외국)[^.]{0,12}(?:국내|내수)"
         r"|(?:수출|해외)[^.]{0,20}(?:매출|비중|팔|벌|번다|늘|줄)"
         r"|(?:국내|내수)[^.]{0,8}(?:매출|올[리린렸]|팔|벌|번다)", r"매출 및 수주상황", (r"수출", r"내수"),
         (r"국내|한국|대한민국|내수", r"해외|수출|미국|중국|일본|아시아|유럽|미주", r"매출")),
        (r"(?:종속|자)\s*회사[^.]{0,20}(?:곳|개|늘|줄|청산|새로|빠[졌진]|편입|제외|세[웠운])", r"1\. 회사의 개요",
         (r"신규연결", r"연결제외")),
        (r"가동률|돌[리렸린]", r"원재료 및 생산설비", (r"가동률",)),
        (r"연구\s*개발비|연구\s*개발에|R&D", r"연구개발", (r"연구개발비", r"비율|매출액")),
        (r"수주\s*잔|일감|수주\s*총액", r"매출 및 수주상황", (r"잔고|잔액",)),
        (r"신용\s*등급|신용\s*평가", r"1\. 회사의 개요", (r"평가일|평가대상", r"등급")),
        (r"본사|본점", r"1\. 회사의 개요", (r"본사|본점", r"주소|소재지")),
    )
]
_WITH_OTHERS = re.compile(r"연결\s*(?:재무제표|기준)|종속회사")
_EVENT_MONTH = re.compile(r"(20\d\d)\s*년\s*(1[0-2]|[1-9])\s*월(?!\s*(?:말|[~∼\-]))")
# 주요사항보고서의 이름은 서식에 정해져 있다. (문장의 말, 공시 이름)
_EVENTS = [
    (re.compile(say), re.compile(name))
    for say, name in (
        (r"(?:자기\s*주식|자사주)[^.]*(?:사기로|사들|취득|매입)", r"자기주식\s*취득"),
        (r"(?:자기\s*주식|자사주)[^.]*(?:팔|처분|넘기|주기로)", r"자기주식\s*처분"),
        (r"(?:자기\s*주식|자사주)[^.]*(?:없애|소각)", r"소각"),
        (r"유상\s*증자", r"유상증자"), (r"무상\s*증자", r"무상증자"), (r"감자", r"감자"),
        (r"전환\s*사채|CB", r"전환사채"), (r"교환\s*사채|EB", r"교환사채"), (r"신주\s*인수권\s*부?\s*사채|BW", r"신주인수권부사채"),
        (r"합병", r"합병"), (r"분할", r"분할"), (r"합[쳐쳤친쳐]|병합", r"병합"),
        (r"공급\s*계약|수주|따[냈낸]", r"공급계약"),
    )
]
_WHEN_WORD = re.compile(r"(?:당|전|전전)[분반]?기[초말]?|제|기|년|월|일|말|현재|분기|반기|개월|누적")
# "당분기가동가능시간", "연간가동가능시간", "3분가동가능시간"
_WHEN_HEAD = re.compile(r"^(?:(?:당|전|전전)[분반]?기(?=[가-힣]{2})|(?:연간|[분반]기?)(?=[가-힣]{4}))")
_WORDS = re.compile(r"[가-힣A-Za-z]+")
SAME_FORM = 0.75  # 숫자를 뺀 낱말이 이만큼 겹치면 다른 때의 같은 표로 본다
_CHANGE = re.compile(
    r"늘|줄|증가|감소|올[랐라]|오르|내[렸려]|떨어|바뀌|바뀐|새로|처음|이전|예전|지난|전년|작년|년\s*전|들어|동안|사이|이후|부터"
)
_MONTH = re.compile(
    r"(20\d\d)\s*년\s*(?:\d{1,2}\s*월?\s*[~∼-]\s*(\d{1,2})\s*월|(\d{1,2})\s*월\s*말|([1-4])\s*분기|(상)\s*반기)"
)
_YEAR = re.compile(r"20\d\d")
_YEAR_AGO = re.compile(r"1년\s*전|전년|작년|지난해")
_NOW = re.compile(r"현재|지금|아직")
_REPORT = re.compile(r"보고서 \((20\d\d)\.(\d\d)\)")
_CELL = re.compile(r"\| *\(?-?\d")
_AMOUNT = re.compile(r"\d[\d,.]*\s*(?:조|억|천만|백만|만|천)?\s*(?:원|명|주|건|개|대|%|배)")

_MONEY_UNIT = re.compile(r"단위[^)]*?((?:천|백만|억)?\s*원)(?!/)")
_TIME_WORD = re.compile(r"(?<![가-힣])((?:당|전|전전)\s*(?:분기|반기|기)\s*말?)\s*[>)\]]?\s*$")
_HEADING = re.compile(r"기준일|단위|대상기간")
_APART = re.compile(r"(?<![가-힣])(?:[가-힣] ){1,}[가-힣](?![가-힣])")


_FIRM = r"(?:\(주\)|㈜|주식회사|Inc\b\.?|Ltd\b\.?|Corp\b\.?|GmbH|LLC|S\.A\.)"
# "[나투라페이퍼(주)] (1) 매출실적", "○ Aju Steel USA, Inc. (1) 영업개황"
_WHOSE = re.compile(
    rf"[\[【<]\s*([^\[\]【】<>|]{{0,40}}?{_FIRM}[^\[\]【】<>|]{{0,25}})\s*[\]】>](?!\s*[은는이가을를의에와과])"
    rf"|(?:^|\s)[○●◎■□▶◆]\s*([^.|○●◎■□▶◆]{{0,40}}?{_FIRM})\s*(?=$|[(\d가-하]{{1,2}}[.)]|\()"
)


def join_letters(text: str) -> str:
    """표 머리글의 "합 계", "직 원 수"를 "합계", "직원수"로 붙인다."""
    return _APART.sub(lambda m: m.group().replace(" ", ""), text)


# 초안과 공시가 다르게 부르는 말. 첫 검색에서 못 찾았을 때만 쓴다.
SYNONYMS = {
    "전환사채": "CB 사채",
    "CB": "전환사채",
    "자사주": "자기주식",
    "자기주식": "자사주",
    "공장": "생산시설 토지 건물",
    "토지": "유형자산 양수",
    "계약": "수주 공급계약",
    "공급계약": "수주",
    "수주잔고": "수주총액 기납품액",
    "공장부지": "용지 산업단지 유형자산",
    "고객사": "매출처 거래처",
    "상환": "만기 차입 잔액",
}


@dataclass(frozen=True)
class Chunk:
    span_id: str
    rcept_no: str
    report_name: str
    rcept_date: str
    toc: str
    text: str
    unit: str | None
    lead: str = ""  # 바로 앞의 소제목. 표만 보아서는 무엇의 표인지 알 수 없는 때가 많다
    rows: tuple[Row, ...] = ()  # 이 조각에 든 줄
    table: tuple[Row, ...] = ()  # 표 전체
    basis: str = ""  # 연결과 별도 주석이 다 있는 회사면 "연결"이나 "별도"

    @property
    def place(self) -> str:
        """직접 찾아볼 공시와 위치."""
        return f"{self.report_name}, {self.toc.rsplit(' > ', 1)[-1]}"

    @property
    def words(self) -> str:
        """색인할 글. 칸을 합친 행 이름은 원문의 첫 줄에만 있어 따로 붙인다."""
        names = dict.fromkeys(n for r in self.rows for n in r.name)
        return " ".join([self.toc, self.lead, self.text, *(n for n in names if n not in self.text)])


class Tokenizer:
    def __init__(self) -> None:
        self._kiwi = shared_kiwi()

    def many(self, texts: list[str]) -> list[list[str]]:
        return [self._pick(tokens) for tokens in self._kiwi.tokenize(texts)]

    def one(self, text: str) -> list[str]:
        return self._pick(self._kiwi.tokenize(text))

    @staticmethod
    def _pick(tokens) -> list[str]:
        words = [t.form.lower() for t in tokens if t.tag.startswith(_KEEP) and t.tag != "NNB"]
        return ["매출" if w == "매출액" else w for w in words]


class Searcher:
    def __init__(
        self, chunks: list[Chunk], tokenizer: Tokenizer | None = None, rerank: Rerank | None = None
    ):
        self.chunks = chunks
        self.rerank = rerank
        self._tokenizer = tokenizer or Tokenizer()
        tokens = self._tokenizer.many([join_letters(c.words) for c in chunks])
        self._vocabulary = {t for row in tokens for t in row}
        self._english = index(self._vocabulary)
        self._words = [frozenset(row) for row in tokens]
        self._tables = [c.text.count("\n") >= 1 and len(_CELL.findall(c.text)) >= 2 for c in chunks]
        self._years = [_full_years(c) for c in chunks]
        self._forms_of: dict[str, list[int]] = {}
        self._texts_of: dict[str, list[int]] = {}
        for i, c in enumerate(chunks):
            if _REPORT.search(c.report_name):
                (self._forms_of if c.table else self._texts_of).setdefault(_section(c), []).append(i)
        self._bm25 = BM25Okapi(tokens, b=LENGTH) if any(tokens) else None
        reports = [c.rcept_no for c in chunks if "보고서 (" in c.report_name]
        self.industries = find_industries(
            " ".join(c.text for c in chunks if reports and c.rcept_no == max(reports) and "사업의 내용" in c.toc)
        )
        newest = max((_day(c.rcept_date) for c in chunks), default=0)
        self._all_text: str | None = None
        self._weights = [AGE_WEIGHT ** ((newest - _day(c.rcept_date)) / 365) for c in chunks]

    def search(self, query: str, top: int = 5, skip: tuple[str, ...] = ()) -> list[Chunk]:
        """최근 공시를 조금 앞세운다.

        분기마다 되풀이되는 문단과 표는 가장 최근 것 하나만 남긴다.
        skip은 어느 구간에나 있어 도움이 되지 않는 말(회사 이름)이다.
        """
        for word in skip:
            query = query.replace(word, " ")
        tokens = self._tokenizer.one(_PERIOD.sub(" ", query))
        joined = self._joined(tokens)
        tokens = [t for t in tokens if t not in _COMMON] or tokens
        tokens += joined
        years = [t for t in tokens if re.fullmatch(r"20\d\d", t)]
        tokens += [w for t in dict.fromkeys(tokens) for w in same_sound(t, self._english)]
        added = self._tokenizer.one(widen(query, self.industries))
        if not self._bm25 or not self._vocabulary.intersection([*tokens, *added]):
            return []
        numbers = [t for t in tokens if t[0].isdigit() and t not in years]
        scores = self._bm25.get_scores([t for t in tokens if not t[0].isdigit()])
        if added:
            scores = scores + WIDEN_WEIGHT * self._bm25.get_scores(added)
        if years:
            scores = scores + YEAR_WEIGHT * self._bm25.get_scores(years)
        if numbers:
            scores = scores + NUMBER_WEIGHT * self._bm25.get_scores(numbers)
        sections = [toc for say, toc in _SECTIONS if say.search(query)]
        counted = bool(_AMOUNT.search(query))
        wanted = "별도" if "별도" in query else "연결"
        both = _years_compared(query)
        weights = [
            weight
            * (SECTION if any(toc.search(c.toc) for toc in sections) else 1)
            * (TABLE if counted and table else 1)
            * (OTHER_BASIS if c.basis and c.basis != wanted else 1)
            * (BOTH_YEARS if both and both <= there else 1)
            for weight, c, table, there in zip(self._weights, self.chunks, self._tables, self._years, strict=True)
        ]
        ranked = sorted(
            (i for i in range(len(self.chunks)) if scores[i] > 0),
            key=lambda i: (scores[i] * weights[i], self.chunks[i].rcept_no),
            reverse=True,
        )
        wanted_count, top = top, max(top, CANDIDATES) if self.rerank else top
        picked: list[int] = []
        for i in ranked[: top * 10]:
            # 긴 표의 조각이 여러 자리를 차지하지 않게 한다. 보여 줄 줄은 표 전체에서 고른다.
            if self.chunks[i].table and any(self.chunks[i].span_id == self.chunks[j].span_id for j in picked):
                continue
            twin = next((k for k, j in enumerate(picked) if self._same(i, j)), None)
            if twin is None:
                if len(picked) < top:
                    picked.append(i)
            elif self.chunks[i].rcept_no > self.chunks[picked[twin]].rcept_no:
                picked[twin] = i
        picked = self._right_time(query, picked)
        better = {self.chunks[i].span_id for i in picked if both and both <= self._years[i]}
        found = self._reorder(query, [self.chunks[i] for i in picked], better)
        if _NOW.search(query) and (reports := [c.rcept_no for c in found if _REPORT.search(c.report_name)]):
            # "현재 진행 중인 소송"을 물으면 지난 보고서의 소송은 답이 아니다
            found.sort(key=lambda c: bool(_REPORT.search(c.report_name)) and c.rcept_no < max(reports))
        first = found[:wanted_count]
        forms = [c for c in self._forms(query, scores, years) if c.span_id not in {f.span_id for f in first}]
        if len(forms) < 2 and (event := self._event(query, scores, first)):
            forms.append(event)
        return [*first[: wanted_count - len(forms)], *forms] if forms else first

    def unseen(self, text: str) -> list[str]:
        """글에 나온 이름 가운데 공시 어디에도 없는 것."""
        names = [m.form for m in shared_kiwi().tokenize(text) if m.tag in ("NNP", "SL") and len(m.form) > 1]
        return [
            name for name in dict.fromkeys(names)
            if not same_sound(name.lower(), self._english)
            and not any(self._alone(name).search(c.text) for c in self.chunks)
        ]

    def absent(self, text: str) -> list[str]:
        """글에 나온 이름씨 가운데 공시 어디에도 없는 것. "인수했다"의 인수처럼 움직임을 나타내는 말은 뺀다."""
        words = shared_kiwi().tokenize(text)
        nouns = [
            w.form for w, after in zip(words, [*words[1:], None])
            if w.tag in ("NNG", "NNP", "SL") and len(w.form) > 1 and not (after and after.tag == "XSV")
        ]
        if self._all_text is None:
            self._all_text = re.sub(r"\s", "", "\n".join(c.words for c in self.chunks)).lower()
        return [
            n for n in dict.fromkeys(nouns)
            if n.lower() not in self._all_text and n.lower() not in self._vocabulary
            and not same_sound(n.lower(), self._english) and not widen(n, self.industries)
        ]

    @staticmethod
    def _alone(name: str) -> re.Pattern:
        """"애플리케이션"에 든 "애플"은 다른 말이다. 뒤에 토씨 한두 글자가 붙은 것까지는 같은 말로 본다."""
        return re.compile(rf"{re.escape(name)}(?![가-힣]{{3}})", re.I)

    def _joined(self, tokens: list[str]) -> list[str]:
        """형태소 분석기는 "신용등급"을 글에 따라 한 낱말로도, 두 낱말로도 나눈다. 공시에 적힌 쪽을 더한다."""
        words = [a + b for a, b in zip(tokens, tokens[1:]) if a + b in self._vocabulary]
        for token in tokens:
            if len(token) > 3 and token not in self._vocabulary and re.fullmatch(r"[가-힣]+", token):
                cuts = ((token[:i], token[i:]) for i in range(2, len(token) - 1))
                words += next((list(c) for c in cuts if self._vocabulary.issuperset(c)), [])
        return words

    def _right_time(self, query: str, picked: list[int]) -> list[int]:
        """같은 서식의 표나 숫자만 다른 문단이 보고서마다 있으면 문장이 말한 때의 것으로 바꾼다.

        때를 말하지 않았으면 가장 최근 것으로 본다. 앞뒤를 견주는 문장에는 옛 표도 필요해 그대로 둔다.
        """
        if _CHANGE.search(query):
            return picked
        have = {m.groups() for c in self.chunks if (m := _REPORT.search(c.report_name))}
        said = {
            (year, f"{int(last or month or (3 * int(quarter) if quarter else 6)):02}")
            for year, last, month, quarter, _ in _MONTH.findall(query)
        }
        if not said and not re.search(r"20\d\d", query) and have:
            said = {max(have)}
        if not said or not said <= have:
            return picked

        def timely(i: int) -> bool:
            found = _REPORT.search(self.chunks[i].report_name)
            return bool(found) and found.groups() in said

        def next_year(i: int) -> bool:  # 이듬해 보고서에는 1년 전 값이 함께 실린다
            year, month = _REPORT.search(self.chunks[i].report_name).groups()
            return (str(int(year) - 1), month) in said

        kept: list[int] = []
        for i in picked:
            if _REPORT.search(self.chunks[i].report_name) and not (timely(i) or next_year(i)):
                if self.chunks[i].table:
                    same = [
                        (alike, j) for j in self._forms_of[_section(self.chunks[i])]
                        if timely(j) and (alike := self._alike(i, j)) >= SAME_FORM
                    ]
                else:
                    same = [
                        (len(self._words[i] & self._words[j]), j)
                        for j in self._texts_of[_section(self.chunks[i])] if timely(j) and self._same(i, j)
                    ]
                i = max(same)[1] if same else i
                if i in kept:
                    continue
            if not self.chunks[i].table or all(self.chunks[i].span_id != self.chunks[k].span_id for k in kept):
                kept.append(i)
        return kept

    def newest(self, found: list[Chunk]) -> list[Chunk]:
        """지난 보고서의 표를 가장 최근 보고서에 있는 같은 표로 바꾼다.

        2026년부터 주석의 차례가 "29. 영업부문"처럼 나뉘어, 차례가 같은 표만 보는 _right_time은 이것을 놓친다.
        """
        reports = [c.rcept_no for c in self.chunks if _REPORT.search(c.report_name)]
        latest = [i for i, c in enumerate(self.chunks) if c.table and c.rcept_no == max(reports)] if reports else []
        place = {id(c): i for i, c in enumerate(self.chunks)}
        kept: dict[str, Chunk] = {}
        for c in found:
            if c.table and latest and _REPORT.search(c.report_name) and c.rcept_no < max(reports):
                alike, j = max(
                    ((self._alike(place[id(c)], j), j) for j in latest if self.chunks[j].basis == c.basis), default=(0, 0)
                )
                c = self.chunks[j] if alike >= SAME_FORM else c
            kept.setdefault(c.span_id, c)
        # 담보처럼 줄이 바뀐 표는 같은 표로 보이지 않는다. 같은 주석의 최근 표를 찾았으면 지난 표는 뺀다.
        now = {t for c in kept.values() if c.rcept_no == max(reports, default="") and (t := _note(c))}
        return [c for c in kept.values() if c.rcept_no == max(reports, default="") or _note(c) not in now]

    def _alike(self, i: int, j: int) -> float:
        # "당반기"와 "당분기"는 같은 서식의 다른 때다. 표 앞의 문장은 보고서마다 바뀌어 견주지 않는다.
        same = 0
        if self._heading(i) and self._heading(i) == self._heading(j):
            same = 1
        a, b = (
            {_WHEN_HEAD.sub("", w) for w in _WORDS.findall(self.chunks[k].text) if not _WHEN_WORD.fullmatch(w)}
            for k in (i, j)
        )
        return same + len(a & b) / max(1, len(a | b))

    def _heading(self, i: int) -> tuple[str, frozenset[str]] | None:
        """표의 소제목과 머리글. 수주 현황처럼 내용이 분기마다 바뀌는 표도 이것은 그대로다."""
        chunk = self.chunks[i]
        words = [w for w in _WORDS.findall(chunk.text.split("\n")[0]) if not _WHEN_WORD.fullmatch(w)]
        lead = "".join(w for w in _WORDS.findall(chunk.lead[-40:]) if not _WHEN_WORD.fullmatch(w))
        return (lead, frozenset(_WHEN_HEAD.sub("", w) for w in words)) if len(lead) > 3 and len(words) > 1 else None

    def _forms(self, query: str, scores, years: list[str]) -> list[Chunk]:
        found = []
        for say, toc, choices in _FORMS:
            if not say.search(query):
                continue
            numbered = not re.search("회사의 개요|자본금", toc.pattern)  # 주소와 신용등급에는 숫자 칸이 없다
            there = [
                i for i, c in enumerate(self.chunks)
                if "보고서 (" in c.report_name and toc.search(c.toc) and (self._tables[i] or not numbered)
            ]
            fit = [i for i in there if all(w.search(_bare(self.chunks[i].text)) for w in choices[0])]
            for words in choices[1:]:  # 표에는 나라 이름만 있고 매출이라는 말은 소제목에 있기도 하다
                fit = fit or [i for i in there if all(w.search(_bare(self.chunks[i].lead + self.chunks[i].text)) for w in words)]
            if "별도" in query:  # 종속회사까지 더한 표가 아니라 이 회사만의 표를 본다
                fit = [i for i in fit if not _WITH_OTHERS.search(self.chunks[i].lead)] or fit
            if years:  # 지난해 일을 말하면 그해의 보고서를 본다
                fit = [i for i in fit if f"({max(years)}." in self.chunks[i].report_name] or fit
            if fit:
                newest = max(self.chunks[i].rcept_no for i in fit)
                best = max((i for i in fit if self.chunks[i].rcept_no == newest), key=lambda i: scores[i])
                found.append(self.chunks[best])
        return found[:2]

    def _event(self, query: str, scores, first: list[Chunk]) -> Chunk | None:
        """"2026년 10월 자기주식을 사기로 했다"처럼 어느 달의 일을 말하면, 그달에 낸 그 일의 공시. first에 이미 있으면 None."""
        if not (said := _EVENT_MONTH.search(query)):
            return None
        month = f"{said[1]}{int(said[2]):02}"
        for say, name in _EVENTS:
            fit = [
                i for i, c in enumerate(self.chunks)
                if c.rcept_date.startswith(month) and "보고서 (" not in c.report_name and name.search(c.report_name)
            ] if say.search(query) else []
            if fit and not any(self.chunks[i].span_id == c.span_id for i in fit for c in first):
                return self.chunks[max(fit, key=lambda i: scores[i])]
        return None

    def _reorder(self, query: str, found: list[Chunk], better: set[str]) -> list[Chunk]:
        """낱말 검색의 순위와 순위 모델의 순위를 반씩 섞는다. better는 견주는 두 해가 다 있는 표다."""
        if not self.rerank or len(found) < 2:
            return found
        scores = self.rerank(" ".join([*query.split(), *abroad(query).split()]), [passage(c) for c in found])
        if not scores:
            return found
        place = {k: n for n, k in enumerate(sorted(range(len(found)), key=lambda k: -scores[k]))}
        weight = [BOTH_YEARS if c.span_id in better else 1 for c in found]
        best = sorted(range(len(found)), key=lambda k: -weight[k] * (1 / (10 + place[k]) + 1 / (10 + k)))
        return [found[k] for k in best]

    def _same(self, i: int, j: int) -> bool:
        if self.chunks[i].rcept_no == self.chunks[j].rcept_no:
            return False
        a, b = self._words[i], self._words[j]
        if len(a & b) >= SAME_CONTENT * len(a | b):
            return True
        texts = not self.chunks[i].table and not self.chunks[j].table
        return texts and min(len(a), len(b)) >= 25 and len(a & b) >= INSIDE * min(len(a), len(b))


def _bare(text: str) -> str:
    return re.sub(r"\s", "", text)


def _full_years(chunk: Chunk) -> frozenset[int]:
    """표에 한 해의 값이나 연말의 값이 있는 해."""
    whens = [c.when for r in chunk.table for c in r.cells if c.when]
    return frozenset((w.order - 1) // 12 for w in whens if w.length == 12 or not w.length and w.order % 12 == 0)


def _years_compared(query: str) -> set[int]:
    """"2025년에 전년보다"나 "2024년보다 2025년에"처럼 두 해를 견주면 그 해들. 몇 월까지인지 말하면 빈 묶음."""
    if _MONTH.search(query) or re.search(r"분기|반기|\d\s*월", query):
        return set()
    said = {int(y) for y in _YEAR.findall(query)}
    if said and _YEAR_AGO.search(query):
        said.add(min(said) - 1)
    return said if len(said) > 1 else set()


def _note(chunk: Chunk) -> str:
    """주석 표의 제목. "14. 담보제공자산 (연결)"에서 번호를 뺀다. 주석 전체가 한 덩이면 빈 글."""
    title = _section(chunk)
    if not chunk.table or "재무제표 주석" not in chunk.toc or "재무제표 주석" in title:
        return ""
    return re.sub(r"^[\d.\s-]+", "", title)


def _section(chunk: Chunk) -> str:
    return chunk.toc.split(" > ")[-1]


def passage(chunk: Chunk) -> str:
    """순위 모델에 줄 글. 표는 행 이름과 열 이름을 붙여 풀어 쓴다."""
    body = describe(chunk.table, chunk.rows, "") if chunk.table else ""
    return f"{chunk.report_name} {chunk.toc.split(' > ')[-1]}\n{chunk.lead}\n{body or chunk.text}"


def _day(text: str) -> int:
    return date(int(text[:4]), int(text[4:6]), int(text[6:])).toordinal()


def expand_query(query: str) -> str:
    extra = [words for key, words in SYNONYMS.items() if key in query]
    return " ".join([query, *extra])


def filings_at(repo: Repo, stock_code: str, as_of: str) -> list[Filing]:
    """그날까지 나온 공시. 묶음마다 최신본만, 새것부터 준다."""
    chosen = [select_filing(filings, as_of).filing for filings in repo.filing_groups(stock_code)]
    return sorted(filter(None, chosen), key=lambda f: f.rcept_no, reverse=True)


def load_chunks(repo: Repo, stock_code: str, as_of: str) -> list[Chunk]:
    """묶음마다 작성일 기준 최신본만 쓴다. 같은 글이 여러 보고서에 있으면 최근 것만 남긴다."""
    chosen = filings_at(repo, stock_code, as_of)
    month = repo.fiscal_month(repo.corp_code(stock_code))
    seen: set[tuple[str, str]] = set()
    chunks: list[Chunk] = []
    for filing in chosen:
        both = repo.has_statement(filing.rcept_no, "CFS")
        cells = repo.filing_cells(filing.rcept_no)
        headers = (col for table in cells.values() for row in table for _, _, col in row)
        report = ReportPeriod.of(parse_report_name(filing.report_name).period, month, headers)
        lead = above = caption = subject = place = whose = part = ""
        for span_id, kind, text, toc, unit in repo.blocks(filing.rcept_no):
            # "(단위 : 대, 천원)"처럼 수량과 섞어 적으면 표의 단위가 비어 있다.
            if kind == "표" and not unit and (written := _MONEY_UNIT.search(above)):
                unit = written.group(1)
            above = text if len(text) < 60 else ""
            title, caption = caption, caption_of(text) if kind == "표" else ""
            if caption:
                continue
            # 정정신고 부분에는 고치기 전 내용이 실려 있어 근거로 쓰지 않는다.
            if _CORRECTION in re.sub(r"\s", "", toc):
                continue
            rows: tuple[Row, ...] = ()
            if kind == "표":
                table = cells.get(span_id, [])
                whole = no_quarters({col for row in table for _, _, col in row})
                rows = read_rows(
                    text, table,
                    lambda head, toc=toc, whole=whole: report.when(head, toc, whole) if report else None,
                )
                pieces = split_table(text)
            else:
                pieces = [(piece, 0, 0) for piece in split_text(text)]
            if title:
                subject = "" if toc != place else subject
                title, subject = dated_title(title, subject, report)
                place = toc
            if toc != part:
                whose, part = "", toc
            if kind == "문단" and "사업의 내용" in toc and (named := _WHOSE.findall(text)):
                whose = "".join(named[-1])  # 종속회사마다 같은 표를 되풀이하는 보고서가 있다
            heads = f"{lead} > {title}" if title and rows else lead
            if rows and not title:
                heads, _ = dated_title(lead, "", report)
            if whose and whose not in heads and whose not in text:
                heads = f"[{whose}] {heads}"
            for piece, first, last in pieces:
                key = re.sub(r"\s", "", piece)
                heading = len(key) < 60 and len(_HEADING.findall(key)) >= 2
                # 표가 같아도 앞의 소제목이 다르면 당기와 전기처럼 다른 표다.
                if len(key) < MIN_CHARS or (key, heads if rows else "") in seen or heading:
                    continue
                seen.add((key, heads if rows else ""))
                chunks.append(
                    Chunk(
                        span_id, filing.rcept_no, filing.report_name, filing.rcept_date,
                        toc, piece, unit, heads,
                        tuple(r for r in rows if first <= r.line < last), rows,
                        basis_of(toc) if both else "",
                    )
                )
            if kind == "문단":
                lead = text[-LEAD_CHARS:]
    return chunks


def caption_of(text: str) -> str:
    """표 앞에 한 칸짜리 표로 놓인 제목. 제목이 아니면 빈 글."""
    if len(text) > 90 or text.count("\n") > 1 or not re.search(r"단위\s*[:：]", text):
        return ""
    title = re.sub(r"[(\[<]?\s*단위[^)\]>|\n]*[)\]>]?", " ", text)
    title = " ".join(re.sub(r"[|\[\]<>]", " ", title).split())
    return title if re.search(r"[가-힣]{2}", title) else ""


def dated_title(title: str, subject: str, report: ReportPeriod | None) -> tuple[str, str]:
    """"기타비용 당분기"와 "전분기"가 잇달아 나오면 뒤의 것도 무엇의 표인지, 언제의 값인지 적는다."""
    found = _TIME_WORD.search(title)
    if not found:
        return title, title
    subject = title[: found.start()].strip(" <>[]()") or subject
    when = report.when(found.group(1)) if report else None
    label = f"({when.label})" if when and when.label else ""
    own = title if title[: found.start()].strip(" <>[]()") or not subject else f"{subject} {title}"
    return own + label, subject


def basis_of(toc: str) -> str:
    """재무제표와 그 주석이 연결인지 별도인지. 다른 목차면 빈 글."""
    if "재무에 관한 사항" not in toc or "요약" in toc:
        return ""
    found = _NOTES.search(toc)
    return "" if not found else "연결" if found.group(1) else "별도"


def split_text(text: str) -> list[str]:
    """긴 문단은 문장 끝에서 자른다."""
    pieces, current = [], ""
    for part in re.split(r"(?<=[.。다])\s+", text):
        while len(part) > MAX_CHARS:
            pieces += [current] if current else []
            current, part = "", part
            pieces.append(part[:MAX_CHARS])
            part = part[MAX_CHARS:]
        if current and len(current) + len(part) + 1 > MAX_CHARS:
            pieces.append(current)
            current = part
        else:
            current = f"{current} {part}".strip()
    return [*pieces, current] if current else pieces


def split_table(text: str) -> list[tuple[str, int, int]]:
    """긴 표는 줄 단위로 자르고, 잘린 조각마다 첫 줄(머리글)을 다시 붙인다. (글, 첫 줄, 끝 줄)"""
    head, *rows = text.split("\n")
    if len(text) <= MAX_CHARS:
        return [(text, 0, len(rows) + 1)]
    if len(head) > MAX_CHARS // 2 or not rows:
        return [(piece, 0, len(rows) + 1) for piece in split_text(text)]
    pieces, current, first = [], head, 0
    for i, row in enumerate(rows, 1):
        if current != head and len(current) + len(row) + 1 > MAX_CHARS:
            pieces.append((current, first, i))
            current, first = head, i
        current = f"{current}\n{row[:MAX_CHARS]}"
    return [*pieces, (current, first, len(rows) + 1)]
