"""초안이 어느 회사의 이야기인지 찾는다. 모델을 부르지 않고 상장사 이름과 종목코드로만 본다.

증권사 보고서에는 고객사와 경쟁사, 보고서를 쓴 증권사의 이름도 나온다. 제목과 문장의 임자에 큰 점수를 주고,
한 회사가 뚜렷이 앞설 때만 그 회사로 정한다. 그렇지 않으면 후보를 주어 사람이 고르게 한다.
"""

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from tracer.dart_core.companies import Company
from tracer.drafts.names import spoken

# 공시에 적힌 이름과 많이 다르게 부르는 회사. 왼쪽이 초안에 나오는 말이다.
ALIASES = {
    "네이버": "NAVER", "현대차": "현대자동차", "기아차": "기아", "기아자동차": "기아",
    "한전": "한국전력공사", "한국전력": "한국전력공사", "포스코홀딩스": "POSCO홀딩스",
    "에쓰오일": "S-Oil", "에스오일": "S-Oil", "LG엔솔": "LG에너지솔루션", "하이닉스": "SK하이닉스",
    "SKT": "SK텔레콤", "SK이노": "SK이노베이션", "삼바": "삼성바이오로직스",
    "LS일렉트릭": "LS ELECTRIC", "SM엔터테인먼트": "에스엠", "SM엔터": "에스엠", "JYP": "JYP Ent.",
    "YG엔터": "와이지엔터테인먼트", "한화에어로": "한화에어로스페이스", "포스코인터": "포스코인터내셔널",
    "KB금융지주": "KB금융", "신한금융지주": "신한지주", "신한금융": "신한지주", "하나금융": "하나금융지주",
    "우리금융": "우리금융지주", "엔씨소프트": "NC", "카뱅": "카카오뱅크", "아모레": "아모레퍼시픽",
    "CJ제당": "CJ제일제당",
}
# 회사 이름이면서 흔히 쓰는 말. 제목이나 문장의 첫머리에 임자로 나올 때만 회사로 본다.
ORDINARY = frozenset(
    "대상 태양 전방 노을 기린 레몬 진도 서산 동방 영광 핑거 카스 레이 리드 라임 대교 선진 보령 서남 캐리 배럴 퓨전 "
    "신흥 대창 씨앗 성원 남성 서한 야스 코디 테스 아하 나노 유신 오공 모다 국보 신원 채비 동양 대원 힘스 동서 제논 무학 "
    "건영 한창 상보 대동 원준 성우 한진 대현 우성 우진 신한 고제 하스 디오 포톤 흥국 광무 화신 광림 백산 영풍 세방 "
    "우리로 모비스 하우리 정다운 사람인 이루다 머큐리 제우스 오로라 유니크 유니온 비비안 엘리스 바이온 손오공 삼천리 "
    "네이블 이글루 스피어 타이드 아크릴 그래피 쇼박스 파라다이스 디바이스 미래산업".split()
)
# 보고서를 쓴 곳이나 돈을 빌려준 곳으로 자주 나온다.
_BROKER = re.compile(r"(?:증권|자산운용|신탁|인베스트먼트|은행|보험|평가|평가정보)$")
# "주요 고객사인 현대제철은"의 현대제철은 이 초안의 회사가 아니다.
_OTHER = re.compile(r"^(?:종속|자회사|계열|관계|고객|경쟁|협력|매출처|거래처|최대주주|모회사|지배)")
_EARNED = re.compile(r"매출|이익|손실|실적|\d분기|주가|주주|직원|공장|회사")
_WE = re.compile(r"당사|우리 회사|폐사")
_SUBJECT = ("은", "는", "이", "가", "의", "도")
_AFTER = (
    "", *_SUBJECT, "을", "를", "과", "와", "에", "로", "으로", "에서", "에서는", "에는", "에게", "에도", "까지", "부터",
    "보다", "만", "측", "측은", "향", "이다", "처럼", "이나", "나", "랑", "과의", "와의", "에의", "라는", "이라는",
)
_SOURCE = re.compile(r"^\s*(?:\[표|\[그래프|자료|출처|주\)|주:|\*|Source)", re.I)
_FORM = re.compile(r"\(\s*주\s*\)|㈜|주식회사")
_WORD = re.compile(r"[가-힣A-Za-z0-9&.\-]+")
_CODE = re.compile(
    r"\(\s*A?([0-9][0-9A-Z]{5})(?:\.?\s?K[SQ])?\s*\)|\bA([0-9][0-9A-Z]{5})\b|\b([0-9][0-9A-Z]{5})\.?\s?K[SQ]\b"
    r"|(?:종목\s?코드|단축\s?코드)\s*[:：]?\s*A?([0-9][0-9A-Z]{5})\b"
)
_SENTENCE = re.compile(r"(?<=[다요음임함됨]\.)\s+|\n")
_ENDED = re.compile(r"[다요]\.?\s*$")
_TOP = 10  # 이 줄까지를 머리글로 본다
_LETTERS = re.compile(r"[A-Z0-9&]{1,3}")  # KT, LG는 회사지만 DB, CS는 다른 말일 때가 많다
LEAD = 4  # 문장의 첫머리에 임자로 나왔을 때의 점수
SURE, AHEAD = 4, 2  # 정하려면 넘어야 하는 점수와, 다음 회사의 몇 배여야 하는지
MOST = 5


@dataclass(frozen=True)
class Found:
    company: Company | None = None  # 틀림없어 보이는 회사
    maybe: list[Company] = field(default_factory=list)  # 정하지 못했을 때 고를 후보


@dataclass(frozen=True)
class _Hit:
    companies: list[Company]
    name: str
    first: bool  # 문장의 첫머리
    subject: bool
    earned: bool  # 문장에 실적이나 회사 이야기가 있다

    def points(self, title: bool, order: int) -> int:
        if title:
            return 6 if order == 0 else 2
        if self.first and self.subject:
            return 2 if self.name in ORDINARY and not self.earned else LEAD
        if self.name in ORDINARY or _LETTERS.fullmatch(self.name) or _BROKER.search(self.name):
            return 0
        return 3 if self.subject else 1


class CompanyFinder:
    def __init__(self, companies: Iterable[Company]):
        self._codes = {}
        self._names: dict[str, list[Company]] = defaultdict(list)
        exact = {}
        for company in companies:
            self._codes[company.stock_code] = company
            if company.is_old:
                continue
            exact[company.name] = company
            key = spoken(company.name)
            if len(key) > 1:
                self._names[key].append(company)
        for said, name in ALIASES.items():
            if name in exact and spoken(said) not in self._names:
                self._names[spoken(said)] = [exact[name]]

    def find(self, text: str) -> Found:
        text = text.strip()
        head = [line for line in text.split("\n")[:_TOP] if not _ENDED.search(line)]
        on_top = {code for line in head for code in self._codes_in(line)}
        if len(on_top) == 1:  # 보고서의 머리글에 적힌 종목코드
            return Found(self._codes[on_top.pop()])
        scores: dict[str, int] = defaultdict(int)
        leading = set(self._codes_in(text))  # 제목이나 문장의 임자로 나온 적이 있는 회사
        for code in leading:
            scores[code] = 3
        for i, part in enumerate(p for p in _SENTENCE.split(text) if p and p.strip()):
            if _SOURCE.match(part):
                continue
            title = i == 0 and not _ENDED.search(part)
            for order, hit in enumerate(self._names_in(part)):
                points = hit.points(title, order)
                for company in hit.companies:
                    scores[company.stock_code] += points
                    if points >= LEAD:
                        leading.add(company.stock_code)
        return self._decide(scores, leading, SURE * 2 if _WE.search(text) else SURE)

    def _decide(self, scores: dict[str, int], leading: set[str], enough: int) -> Found:
        ranked = sorted((c for c in scores if scores[c]), key=lambda c: -scores[c])
        if not ranked:
            return Found()
        best = scores[ranked[0]]
        far = len(ranked) == 1 or best >= AHEAD * scores[ranked[1]]
        if best >= enough and far and ranked[0] in leading:
            return Found(self._codes[ranked[0]])
        near = [c for c in ranked if scores[c] * 4 >= best][:MOST]
        return Found(maybe=[self._codes[c] for c in near])

    def _codes_in(self, text: str) -> list[str]:
        found = (next(g for g in m.groups() if g) for m in _CODE.finditer(text))
        return [code for code in found if code in self._codes]

    def _names_in(self, part: str) -> Iterable["_Hit"]:
        words = [m.group().strip(".-") for m in _WORD.finditer(_FORM.sub(" ", part))]
        words = [w for w in words if w]
        earned = bool(_EARNED.search(part))
        at = 0
        while at < len(words):
            for size in (3, 2, 1):
                said = " ".join(words[at : at + size])
                found = self._lookup(said) if at + size <= len(words) else None
                if found:
                    companies, name, after = found
                    other = any(_OTHER.match(w) for w in words[max(0, at - 1) : at])
                    yield _Hit(companies, name, at == 0, after in _SUBJECT and not other, earned)
                    at += size
                    break
            else:
                at += 1

    def _lookup(self, said: str) -> tuple[list[Company], str, str] | None:
        for after in sorted(_AFTER, key=len):
            if said.endswith(after):
                name = said[: len(said) - len(after)]
                key = spoken(name)
                if key in self._names and not name.islower():
                    return self._names[key], name, after
        return None
