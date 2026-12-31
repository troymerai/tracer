"""적힌 금액이 회사 전체의 것인지, 제품이나 사업부 하나의 것인지 가린다.

"반도체소재 매출 300억 원 중 폴리머가 200억 원"을 회사 전체 매출과 견주면 맞는 말을 틀렸다고 하게 된다.
"""

import re

from tracer.drafts.names import name_places
from tracer.drafts.sentences import shared_kiwi
from tracer.pipeline.read import WORDS, scan

_NOUNS = ("NNG", "NNP", "SL", "SH", "XR", "XPN")
_SUBJECT = ("JKS", "JX")
_BREAKS = ("SP", "SF", "EC", "EF")
_NUMBER = re.compile(r"[+△▲\-−]?\d[\d,]*(?:\.\d+)?\s*(?:[조억만원%]|천|백)")
_PART_TOPIC = re.compile(r"(?:부문|사업부|본부|사업|제품|상품|소재|법인|자회사|계열사|지역|시장|용역|서비스|공사|임대|공장|매장|브랜드|노선)$")
_MANY_FIRMS = re.compile(r"(?:\d+|여러|각)\s*개?\s*사(?=[의는은가이\s])|합산|업계\s*(?:전체|평균)")
_BY_PART = re.compile(r"매출|영업이익|영업손실")  # 부문마다 적는 항목
_WHOLE = {"전사", "당사", "동사", "회사", "그룹"}
_PLAIN = WORDS | {
    "사상", "최대", "최고", "최저", "최소", "역대", "잠정", "실제", "연간", "연", "분기", "반기", "올해", "작년", "지난해", "당해",
    "이번", "해당", "실적", "전년", "동기", "동", "같", "기간", "전기", "당기", "대비", "주요", "합계", "약", "월", "금액", "누계", "손익", "흑자", "계",
    "OPM", "NPM", "GPM", "YoY", "QoQ", "yoy", "qoq", "연결", "별도",
}


def part_name(quote: str, text: str, names: tuple[str, ...]) -> str:
    """quote의 금액이 회사 전체가 아닌 것의 금액이면 그 이름. 회사 전체의 금액이면 빈 글."""
    if firms := _MANY_FIRMS.search(text):
        return firms.group().strip()
    start = max(text.find(quote), 0)
    number = _NUMBER.search(text, start, start + len(quote))
    end = number.start() if number else start + len(quote)
    known = scan(text)
    items = [t for t in known if t.kind == "항목" and t.start < end]
    spans = [(t.start, t.end) for t in known if t.end > t.start]
    ours = name_places(text, names)
    words = [w for w in shared_kiwi().tokenize(text) if w.start < end]

    def inside(word, places) -> bool:
        return any(a < word.start + word.len and word.start < b for a, b in places)

    def strange(word) -> bool:
        return word.tag in _NOUNS and word.form not in _PLAIN and word.form not in _WHOLE and not inside(word, spans) and not inside(word, ours)

    # "매출 300억 원 중 폴리머가 200억 원"의 폴리머
    last = max([t.end for t in known if t.kind in ("숫자", "항목") and t.end <= end], default=0)
    after = [w for w in words if w.start >= last]
    after = after[max([i + 1 for i, w in enumerate(after) if w.tag in _BREAKS], default=0) :]
    for i, word in enumerate(after):
        if strange(word):
            rest = [w for w in after[i + 1 :] if not strange(w)]
            if not rest or rest[0].tag in _SUBJECT and rest[0].start == _run_end(after, i, strange):
                return _run(text, after, i, strange)
    while items:
        name, at = _named(text, items, words, inside, strange, spans, ours)
        if at is None:
            return name
        # "반도체 부문 매출액은 80조 원, 영업이익은 30조 원"의 영업이익도 반도체 부문의 것이다
        label, items = items[-1], [t for t in items if t.end <= at]
        if items and any(t.kind == "숫자" and items[-1].end <= t.start < at for t in known) and not _BY_PART.search(text[label.start : label.end]):
            return ""
    return ""


def _named(text: str, items: list, words: list, inside, strange, spans: list, ours: list) -> tuple[str, int | None]:
    """마지막 항목의 앞에 붙은 이름. 이름 없이 말이 끊기면 끊긴 자리를 함께 준다."""
    # "반도체소재 부문의 3분기 누적 매출"의 부문
    before = [w for w in words if w.start + w.len <= items[-1].start]
    topic = False
    for i in range(len(before) - 1, -1, -1):
        word = before[i]
        if word.form in _WHOLE or inside(word, ours):
            return "", None
        if word.tag in _BREAKS:
            return "", word.start
        if inside(word, spans) or word.tag in ("JKG", "SSO", "SSC", "SO", "SW", "SN", "NNB", "NR") or word.form in _PLAIN:
            topic = False if inside(word, spans) else topic
            continue
        if word.tag in _SUBJECT:
            topic = True
            continue
        if strange(word):
            name = _run(text, before, i, strange, back=True)
            return (name if not topic or _PART_TOPIC.search(name) else ""), None
        return "", None
    return "", None


def in_brackets(quote: str, text: str) -> tuple[str, ...]:
    """quote가 괄호 안에 적힌 말이면 괄호 앞 문장 토막의 낱말들. "BW 잔여물량은 83억 원(지분율 5.4%)"의 BW, 잔여물량."""
    at = text.find(quote)
    opened = text.rfind("(", 0, max(at, 0))
    if at < 0 or opened < 0 or ")" in text[opened:at] or ")" not in text[at:]:
        return ()
    before = re.split(r"[,.]\s", text[:opened])[-1]
    return tuple(w.form for w in shared_kiwi().tokenize(before) if w.tag in _NOUNS and w.form not in _PLAIN and len(w.form) > 1)


def _run_end(words: list, i: int, strange) -> int:
    while i + 1 < len(words) and strange(words[i + 1]):
        i += 1
    return words[i].start + words[i].len


def _run(text: str, words: list, i: int, strange, back: bool = False) -> str:
    """이어진 이름 전체."""
    first = last = i
    if back:
        while first > 0:
            at = first - 1
            if words[at].tag == "SSC":  # "반도체(DS) 부문"
                at = next((k for k in range(at, -1, -1) if words[k].tag == "SSO"), 0) - 1
            if at < 0 or not strange(words[at]):
                break
            first = at
    else:
        while last + 1 < len(words) and strange(words[last + 1]):
            last += 1
    return text[words[first].start : words[last].start + words[last].len]
