"""매출이나 이익처럼 공시 값으로 계산할 수 있는 문장을 모델 없이 읽는다.

아는 말로만 된 문장만 읽는다. "해외 매출", "늘어날 전망"처럼 모르는 말이 하나라도
있으면 None을 돌려주고 모델에 맡긴다. 잘못 읽는 것보다 맡기는 편이 낫다.
"""

import re
from dataclasses import dataclass, replace
from decimal import Decimal

from tracer.dart_core.versions import fiscal_end, fiscal_quarter
from tracer.drafts.names import name_places
from tracer.drafts.sentences import shared_kiwi
from tracer.facts.accounts import ACCOUNTS, find_account
from tracer.facts.calc import RATIOS, Period
from tracer.facts.compare import Quantity, parse_quantity

ABOUT = Decimal("0.14")  # "절반 수준"은 43%에서 57%까지, "두 배"는 1.72배에서 2.28배까지 맞다고 본다
_COUNT = {"두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10}
YEAR_AGO = "전년 동기"
QUARTER_AGO = "직전 분기"


@dataclass(frozen=True)
class NumberClaim:
    quote: str
    item: str
    kind: str  # 금액, 비율, 범위, 증가율, 배수, 손실 배수, 몇 배쯤, 증감액, 증감, 크기, 손익, 두 항목
    value: str  # 문장에 적힌 숫자. 숫자가 없으면 "늘었다", "흑자 지속" 같은 말
    quantity: Quantity | None = None
    period: Period | None = None
    basis: str | None = None
    against: Period | str | None = None  # 비교하는 때
    up: bool = True  # 늘었다거나 넘었다는 말이면 참
    loss: bool = False  # "영업손실"처럼 손실의 크기를 말함
    other: str = ""  # "부채가 자본보다 많다"의 자본


@dataclass(frozen=True)
class _Token:
    kind: str
    start: int
    end: int
    match: re.Match


LABELS = sorted(
    {
        label
        for account in ACCOUNTS.values()
        for label in account.labels
        if label not in ("수익", "수익(매출액)")
    }
    | set(RATIOS) | {"매출영업이익률", "당기순이익률", "총이익률"},
    key=len,
    reverse=True,
)
# "매출 총이익"처럼 띄어 써도 한 이름으로 읽는다. 읽지 못하면 앞의 "매출"만 보고 다른 값을 준다.
# "영업 적자"는 이름이 아니라 적자라는 말로 따로 읽는다
_WORD_IN_LABEL = re.compile(r"매출액|매출|영업|당기|총계|총|순|부채|자산|자본|자기|원가율|원가|판매비|판매|관리비|일반|이익률|이익|손실|손익|수익|비율|와|및")


def _spaced(label: str) -> str:
    words = _WORD_IN_LABEL.findall(label)
    return r"\s*".join(words) if "".join(words) == label else re.escape(label)


_YEAR = r"(?:19|20)\d{2}\s*년도?"
_SPAN = r"\d{1,2}\s*월?\s*[~∼-]\s*(?:(?:19|20)\d{2}\s*년\s*)?\d{1,2}\s*월"
PERIOD = (
    rf"(?:(?P<year>(?:19|20)\d{{2}})\s*년도?(?:\s*(?:사업|회계)\s*연도)?(?:\s*(?:한\s*해|연간))?\s*)?"
    rf"(?:(?P<quarter>[1-4])\s*분기|(?P<half>[상하])\s*반기|(?P<first>\d{{1,2}})\s*월?\s*[~∼-]\s*(?P<last>\d{{1,2}})\s*월"
    rf"|(?P<month>\d{{1,2}})\s*월(?=\s*말)|(?P<none>))"
    rf"(?:\s*\(\s*(?:{_YEAR}\s*)?(?P<span>{_SPAN})\s*\))?(?:\s*말)?"
)
_AGO = (
    r"(?:전년도?|작년|지난해|1년\s*전)(?:\s*(?:의\s*)?(?:같은\s*(?:기간|분기|때)|동기|동분기|말))?"
    r"|같은\s*기간\s*전년"
)
_NUMBER = (
    r"(?:약\s*)?[△▲\-−]?\s*\d[\d,]*(?:\.\d+)?\s*(?:조|[천백십]?억|천만|백만|만|천)?"
    r"(?:\s*\d[\d,]*(?:\.\d+)?\s*(?:[천백십]?억|천만|백만|만|천))*\s*여?\s*(?:원|%)(?!\s*[pP포])"
    r"(?:\s*(?:가량|쯤|정도|안팎|내외|남짓)|(?P<band>대)(?=[를을가의로에이은는다였,.\s]|$))?"
)
_PATTERNS = [
    ("항목", rf"(?<![가-힣])(?:연결|별도|누적|총)?\s?(?P<item>{'|'.join(map(_spaced, LABELS))})"
             r"(?!\s*총\s*(?:이익|손[실익])|\s*이익률|채권|처|원가|총|할인|구조|금|잉여|조정|시장|적정|유동화|운용|가치|률|율|액|총계)"
             r"|(?<![가-힣])(?:연결|별도)?\s?(?P<short>영업|당기순|순)(?=\s?(?:흑자|적자))"),
    ("숫자", _NUMBER),
    ("배수", r"(?P<times>두|세|네|다섯|여섯|일곱|여덟|아홉|열|\d+(?:\.\d+)?)\s*배(?=[를가로에다였쯤 ]|\s*(?:넘|이상|수준|늘))(?!\s*(?:당|출))"),
    ("몇분의일", r"(?P<of>\d+)\s*분의\s*(?P<part>\d+)(?=[로에이다은밖\s])"),
    ("절반", r"절반(?!씩)"),
    ("때", PERIOD),
    ("전분기", r"(?:직전|전)\s*분기"),
    ("전년", _AGO),
    ("증가율", r"(?P<word>증가|성장|상승|감소|하락)율"),
    ("손익", r"(?P<state>흑자|적자)(?:\s*(?P<turn>전환)|(?:로|에서)\s*(?P<turn2>돌아|바뀌|전환|벗어)"
             r"|(?:를|을)?\s*(?P<keep>지속|이어|유지|계속)|\s*기조를\s*(?P<keep2>이어|유지))?"),
    ("넘음", r"(?:(?:조금|살짝|약간|훌쩍)\s*)?(?:넘(?=었|어|긴|은|는|겼|게|기|을)|웃[돌돈도]|상회|돌파|이상(?![가-힣])|초과)"),
    ("못미침", r"(?:(?:조금|살짝|약간|훌쩍|채)\s*)?(?:밑[돌돈도]|못\s*미(?:치|쳤|친|쳐|칠)?|하회|이하(?![가-힣])|아래(?=로|[다인이]|\s*$)|미만|안\s*[되된돼될]|되지\s*않)"),
    ("늘", r"늘|증가|많(?=았|다|은|아)|높|커(?=졌|지|진)|성장|상승|올랐|올라|확대|불어|급증"
           r"|더\s*(?=냈|내[며고]|벌|번|거[뒀두둔]|남[겼기긴]|올[렸리린])"),
    ("줄", r"줄|감소|낮|작아|하락|축소|급감|내려|내렸|뒷걸음|떨어|(?<![누실업])적(?=었|다|은|어|고)"
           r"|덜\s*(?=냈|내[며고]|벌|번|거[뒀두둔]|남[겼기긴]|올[렸리린])"),
    ("기준", r"연결|별도"),
    ("누적", r"누적"),
]
_SCAN = [(kind, re.compile(pattern)) for kind, pattern in _PATTERNS]
LOSS = re.compile(r"손실|적자")
_EARNED = re.compile(r"\s*을\s*(?:냈|내[고며]|거[뒀두둔]|올[렸리린]|남[겼기긴]|기록|달성)")  # "영업이익을 냈다"
_THAN = re.compile(r"\s*(?:보다|대비|에\s*비해|[와과]\s*비교해|에\s*견줘)")
_FROM = re.compile(r"\s*에서")
WORDS = {
    "기록", "달성", "올리", "거두", "내", "나타나", "나타내", "집계", "되", "하", "달하", "그치",
    "머무르", "이르", "기준", "전체", "총", "모두", "한", "해", "동안", "규모", "수준", "당사",
    "회사", "동사", "말", "현재", "시점", "보", "지", "나", "서", "연결", "별도", "누적", "까지",
    "돌아서", "이어가", "가", "들", "오", "이", "같", "기간", "이익", "손실", "적자",
    "다만", "특히", "반면", "한편", "실제로", "떼", "떼어", "놓", "따로", "보면",
    "가량", "정도", "가까이", "쯤", "조금", "약간", "소폭", "다소", "크게", "크", "많이", "대폭", "훨씬",
}
FREE_TAGS = ("J", "E", "S", "X", "VC", "NNB", "NP", "MAJ")
_JOINTS = {"고", "며", "으며", "이고", "이며", "지만", "으나", "나", "는데", "은데", "면서"}
STOP = re.compile(r"(?<!되지)(?<!되지\s)않|못(?!\s*미)|아니|것으로|전망|예상|기대|계획|목표|만약|각각|배(?:나|\s(?!넘|이상|수준|가량|정도|쯤))|포인트|%\s*p", re.I)


def read_numbers(text: str, names: tuple[str, ...], fiscal_month: int) -> list[NumberClaim] | None:
    """문장 전체를 읽었을 때만 주장을 준다."""
    if STOP.search(text):
        return None
    tokens = scan(text)
    if not any(t.kind == "항목" for t in tokens):
        return None
    known = [(t.start, t.end) for t in tokens] + name_places(text, names)
    morphemes = [
        m for m in shared_kiwi().tokenize(text)
        if not any(start < m.start + m.len and m.start < end for start, end in known)
    ]
    if any(m.form not in WORDS and not m.tag.startswith(FREE_TAGS) for m in morphemes):
        return None
    if two := _two_items(text, tokens, fiscal_month):
        return [two]

    claims: list[NumberClaim] = []
    period = basis = None
    for start, end in _clauses(text, tokens, morphemes):
        found = _clause(
            text, start, end, [t for t in tokens if start <= t.start < end], fiscal_month,
            period, basis,
        )
        if not found:
            return None
        claims += found
        period, basis = found[0].period, found[0].basis
    return claims


_MORE_THAN = re.compile(r"(?:더\s*|훨씬\s*)?(?:(?P<more>많|크[다고며지]|큰|컸|높)|(?P<less>적[다고었은]|작[다고았은]|낮))")


def _two_items(text: str, tokens: list[_Token], fiscal_month: int) -> NumberClaim | None:
    """"부채가 자본보다 많다", "부채는 자본의 세 배가 넘는다"처럼 한 때의 두 금액을 견주는 말."""
    items = [t for t in tokens if t.kind == "항목"]
    names = [item_name(t.match.group("item") or "") for t in items]
    accounts = [find_account(n) if n else None for n in names]
    if len(items) != 2 or not all(accounts) or names[0] == names[1] or LOSS.search(text):
        return None
    if any(t.kind not in ("항목", "때", "늘", "줄", "넘음", "못미침", "배수", "기준", "누적") for t in tokens):
        return None
    times = [t for t in tokens if t.kind == "때"]
    if len(times) > 1 or any(_THAN.match(text, t.end) for t in times):
        return None
    period = period_of(times[0].match, fiscal_month, accounts[0].is_balance) if times else None
    if times and period is None:
        return None
    if period and "누적" in text and not accounts[0].is_balance:
        period = replace(period, cumulative=True)
    limits = [t for t in tokens if t.kind in ("넘음", "못미침")]
    many = [t for t in tokens if t.kind == "배수"]
    first, second, times_of, up = names[0], names[1], Decimal(1), True
    if many:  # "부채는 자본의 세 배가 넘는다"
        if len(many) > 1 or len(limits) != 1 or not re.match(r"\s*의\s*$", text[items[1].end : many[0].start]):
            return None
        word = many[0].match.group("times")
        times_of, up = Decimal(_COUNT.get(word) or word), limits[0].kind == "넘음"
    elif limits:  # "부채가 자본을 넘는다"
        if len(limits) > 1 or not re.match(r"\s*[을를에]", text[items[1].end :]):
            return None
        up = limits[0].kind == "넘음"
    else:
        than = [bool(_THAN.match(text, t.end)) for t in items]
        size = _MORE_THAN.search(text, items[1].end)
        if sum(than) != 1 or not size or any(t.kind in ("늘", "줄") and t.start < size.start() for t in tokens):
            return None
        first, second = names if than[1] else names[::-1]
        up = bool(size["more"])
    basis = re.search(r"연결|별도", text)
    return NumberClaim(
        quote=text.strip().rstrip(".").strip(), item=first, kind="두 항목", value=f"{times_of}배" if many else "많다" if up else "적다",
        quantity=Quantity(times_of * 100, "%", Decimal(1)), period=period, basis=basis.group() if basis else None, up=up, other=second,
    )


def split_clauses(text: str) -> list[tuple[int, int]]:
    """이음말과 쉼표에서 나눈 마디의 위치. 숫자 안의 쉼표에서는 나누지 않는다."""
    cuts = [
        m.start + m.len for m in shared_kiwi().tokenize(text)
        if (m.tag == "EC" and m.form in _JOINTS) or (m.tag == "SP" and m.form == ",")
    ]
    edges = [0, *dict.fromkeys(cuts), len(text)]
    return [(a, b) for a, b in zip(edges, edges[1:]) if text[a:b].strip(" ,.")]


def scan(text: str) -> list[_Token]:
    tokens, at = [], 0
    while at < len(text):
        for kind, pattern in _SCAN:
            match = pattern.match(text, at)
            if match and match.group().strip():
                tokens.append(_Token(kind, at, match.end(), match))
                at = match.end()
                break
        else:
            at += 1
    return tokens


def _clauses(text: str, tokens: list[_Token], morphemes) -> list[tuple[int, int]]:
    """항목마다 하나씩 나눈다. 항목이 없는 마디는 앞에 붙인다."""
    cuts = [
        m.start + m.len for m in morphemes
        if (m.tag == "EC" and m.form in _JOINTS) or m.tag == "SP"
    ]
    items = [t.start for t in tokens if t.kind == "항목"]
    edges = [0]
    for cut in cuts:
        later = [c for c in cuts if c > cut] + [len(text)]
        if any(edges[-1] <= i < cut for i in items) and any(cut <= i < later[0] for i in items):
            edges.append(cut)
    return list(zip(edges, [*edges[1:], len(text)], strict=True))


def _clause(
    text: str, start: int, end: int, tokens: list[_Token], fiscal_month: int,
    period: Period | None, basis: str | None,
) -> list[NumberClaim]:
    items = [t for t in tokens if t.kind == "항목"]
    if len(items) != 1:
        return []
    short = items[0].match.group("short")
    label = {"영업": "영업이익"}.get(short, "당기순이익") if short else items[0].match.group("item")
    item = item_name(label)
    account = find_account(item)
    balance = bool(account and account.is_balance) or item == "부채비율"
    words = text[start:end]
    if stated := re.search(r"연결|별도", words):
        basis = stated.group()

    # 숫자 뒤의 "보다"와 "에서"는 비교하는 쪽이라는 표시다.
    def than(token: _Token) -> bool:
        return bool(_THAN.match(text, token.end))

    def before(token: _Token) -> bool:
        return than(token) or bool(_FROM.match(text, token.end))

    numbers = [t for t in tokens if t.kind == "숫자"]
    times = [t for t in tokens if t.kind in ("때", "전년", "전분기")]
    now, past = [], []
    for time in times:
        following = next((n for n in numbers if n.start >= time.end), None)
        gap = text[time.end : following.start].strip() if following else "없음"
        multiple = any(t.kind in ("배수", "절반", "몇분의일") and text[time.end : t.start].strip() == "의" for t in tokens)
        is_past = than(time) or multiple or (following is not None and gap in ("", "의") and before(following))
        (past if is_past else now).append(time)
    if len(now) > 1 or len(past) > 1 or any(t.kind != "때" for t in now):
        return []
    cumulative = "누적" in words
    if now:
        period = period_of(now[0].match, fiscal_month, balance, None)
        if period is None:
            return []
        if cumulative and not balance:
            period = replace(period, cumulative=True)
    against: Period | str | None = None
    if past:
        kind = past[0].kind
        against = {"전년": YEAR_AGO, "전분기": QUARTER_AGO}.get(kind)
        if kind == "때":
            against = period_of(past[0].match, fiscal_month, balance, period)
            if against is None:
                return []
            if period and not balance and against.quarter == period.quarter:
                against = replace(against, cumulative=period.cumulative)
        elif kind == "전년" and balance and past[0].match.group().endswith("말") and period:
            against = Period(period.year - 1, 4, True)

    ups = {t.kind for t in tokens if t.kind in ("늘", "줄")}
    limits = [t for t in tokens if t.kind in ("넘음", "못미침")]
    states = [t for t in tokens if t.kind == "손익"]
    rates = [t for t in tokens if t.kind == "증가율"]
    if any("되" in t.match.group() or "안" in t.match.group() for t in limits) and not numbers:
        return []  # "흑자가 되지 않았다"는 숫자에 못 미친다는 말이 아니다
    if len(ups) > 1 or len(limits) > 1 or len(states) > 1 or len(rates) > 1:
        return []
    if short and (ups or limits or numbers):
        return []  # "영업적자가 줄었다"는 손실의 크기를 말한다
    up = ups != {"줄"}
    quote = words.strip().rstrip(".").strip()
    common = {"quote": quote, "item": item, "basis": basis, "loss": bool(LOSS.search(label))}

    old = [n for n in numbers if before(n)]
    new = [n for n in numbers if n not in old]
    if len(old) > 1 or (old and limits):
        return []
    claims = []
    times = [t for t in tokens if t.kind == "배수"]
    if times:  # "1년 전의 세 배가 넘는다"는 200% 넘게 늘었다는 말이다
        if len(times) > 1 or not isinstance(against, str) or old or ups == {"줄"}:
            return []
        word = times[0].match.group("times")
        size = Decimal(_COUNT.get(word) or word)
        if not limits:  # "1년 전의 세 배다", "세 배로 늘었다"
            if new or ups and not text.startswith("로", times[0].end):
                return []  # "두 배 늘었다"는 두 배가 됐는지 세 배가 됐는지 알 수 없다
            step = Decimal(50).scaleb(-len(word.partition(".")[2])) if "." in word else size * 100 * ABOUT
            return [NumberClaim(
                kind="몇 배쯤", value=times[0].match.group().strip(), period=period, against=against,
                quantity=Quantity(size * 100, "%", min(step, Decimal(50))), **common,
            )]
        if common["loss"]:
            return [NumberClaim(
                kind="손실 배수", value=times[0].match.group().strip(), period=period, against=against,
                quantity=Quantity(size * 100, "%", Decimal(1)), up=limits[0].kind == "넘음", **common,
            )] if not new else []
        claims.append(NumberClaim(
            kind="배수", value=times[0].match.group().strip(), period=period, against=against,
            quantity=Quantity((size - 1) * 100, "%", Decimal(1)), up=limits[0].kind == "넘음", **common,
        ))
        limits, ups = [], set()
    if half := [t for t in tokens if t.kind == "절반"]:
        if len(half) > 1 or not isinstance(against, str) or old or new or ups == {"늘"}:
            return []
        fields = {"value": "절반", "period": period, "against": against, **common}
        if common["loss"] and limits:
            over = limits[0].kind == "넘음" and not ups
            return [NumberClaim(kind="손실 배수", quantity=Quantity(Decimal(50), "%", Decimal(1)), **{**fields, "up": over})]
        quantity = Quantity(Decimal(-50), "%", Decimal(1))
        if not limits:  # "1년 전의 절반 수준이다"
            return [NumberClaim(kind="몇 배쯤", quantity=Quantity(Decimal(50), "%", 50 * ABOUT), **fields)]
        # "절반 넘게 줄었다"와 "절반에 못 미친다"는 50%보다 많이 줄었다는 말이다
        return [NumberClaim(kind="배수", quantity=quantity, **{**fields, "up": limits[0].kind == "넘음" and not ups})]
    if part := [t for t in tokens if t.kind == "몇분의일"]:  # "1년 전의 4분의 1 수준이다"
        whole, piece = int(part[0].match.group("of")), int(part[0].match.group("part"))
        share = Decimal(100 * piece) / whole if whole > piece else None
        direct = re.match(r"\s*(?:넘게\s*)?(?:줄|감소|늘|증가)", text[part[0].end:])
        if len(part) > 1 or not isinstance(against, str) or old or new or share is None or ups == {"늘"} or direct:
            return []
        fields = {"value": part[0].match.group().strip(), "period": period, "against": against, **common}
        if not limits:
            return [NumberClaim(kind="몇 배쯤", quantity=Quantity(share, "%", share * ABOUT), **fields)]
        if common["loss"]:
            over = limits[0].kind == "넘음"
            return [NumberClaim(kind="손실 배수", quantity=Quantity(share, "%", Decimal(1)), **{**fields, "up": over})]
        quantity = Quantity(share - 100, "%", Decimal(1))
        return [NumberClaim(kind="배수", quantity=quantity, **{**fields, "up": limits[0].kind == "넘음"})]
    if old and not past and than(old[0]):  # "1조 원보다 많다"
        limits, ups, old_limit = [old[0]], set(), up
        value = old[0].match.group().strip()
        claims.append(NumberClaim(
            kind="크기", value=value, quantity=parse_quantity(value), period=period,
            up=old_limit, **common,
        ))
        old = []
    # "4.7억 원으로 80% 넘게 줄었다"의 "넘게"는 바로 앞 숫자에만 걸린다.
    bounded = next((n for n in reversed(new) if limits and n.end <= limits[0].start), None)
    if limits and not bounded and new and limits[0].kind != "숫자":
        return []
    for number in new:
        value = number.match.group().strip()
        quantity = parse_quantity(value)
        if quantity is None:
            return []
        percent = quantity.unit == "%"
        fields = {"value": value, "quantity": quantity, "period": period, **common}
        over = bool(limits) and limits[0].kind == "넘음"
        if number.match.group("band"):
            if number is bounded or percent and item not in RATIOS:
                return []
            claims.append(NumberClaim(kind="범위", **fields))
            continue
        if number is bounded and percent and item not in RATIOS:
            if not ups or common["loss"]:
                return []
            size = quantity if up else replace(quantity, value=-quantity.value)
            fields["quantity"] = size
            claims.append(NumberClaim(kind="배수", against=against or YEAR_AGO, up=over == up, **fields))
            ups = set()
        elif number is bounded:
            claims.append(NumberClaim(kind="크기", up=over, **fields))
        elif item in RATIOS:
            if not percent:
                return []
            claims.append(NumberClaim(kind="비율", **fields))
        elif percent:
            if not (ups or rates):
                return []
            if rates:
                up = rates[0].match.group("word") not in ("감소", "하락")
            claims.append(NumberClaim(kind="증가율", against=against or YEAR_AGO, up=up, **fields))
            ups = set()
        elif ups and past and re.match(r"\s*(?:이나\s*)?(?:늘|줄|증가|감소|많|적)", text[number.end:]):
            claims.append(NumberClaim(kind="증감액", against=against, up=up, **fields))
            ups = set()
        else:
            claims.append(NumberClaim(kind="금액", **fields))
    if len({c.kind for c in claims}) != len(claims):
        return []
    if old:
        value = old[0].match.group().strip()
        quantity = parse_quantity(value)
        if quantity is None or (quantity.unit == "%") != (item in RATIOS):
            return []
        claims.append(NumberClaim(
            kind="비율" if item in RATIOS else "금액", value=value, quantity=quantity,
            period=_resolve(against or YEAR_AGO, period), **common,
        ))
    if ups:
        word = "늘었다" if up else "줄었다"
        claims.append(NumberClaim(
            kind="증감", value=word, period=period, against=against or YEAR_AGO, up=up, **common
        ))
    if states:
        groups = states[0].match.groupdict()
        state = groups["state"]
        if groups["turn"] or groups["turn2"]:
            if re.match(r"에서", text[states[0].match.end("state"):]):  # "적자에서 벗어나"
                state = "적자" if state == "흑자" else "흑자"
            state += " 전환"
        elif groups["keep"] or groups["keep2"]:
            state += " 지속"
        claims.append(NumberClaim(
            kind="손익", value=state, period=period, against=against or YEAR_AGO, **common
        ))
    if not claims and common["loss"]:  # "영업손실을 냈다"
        claims.append(NumberClaim(kind="손익", value="적자", period=period, **common))
    if not claims and item in ("영업이익", "당기순이익") and _EARNED.match(text, items[0].end):
        claims.append(NumberClaim(kind="손익", value="흑자", period=period, **common))
    return claims


@dataclass(frozen=True)
class Said:
    """글에 해와 함께 적힌 때 하나."""

    words: str
    year: int
    kind: str  # 해, 분기, 누적, 말, 일("2026년 4월에 합병했다"처럼 어떤 일이 있던 때)
    period: Period | None


# "2025년 한 해의 세 배", "2025년보다"의 2025년은 견주려고 꺼낸 때다
_COMPARED = re.compile(
    r"(?:\s*(?:한\s*해|연간|전체))?(?:\s*(?:매출|실적|이익|규모|수준))?"
    r"(?:보다|\s*대비|에\s*비해|의\s*(?:절반|\d|[가-힣]+\s*배)|[을를]\s*(?:이미\s*)?(?:넘|웃|앞))"
)


def find_periods(text: str, fiscal_month: int) -> list[Said]:
    """이 글이 말하는 때. 견주려고 꺼낸 때는 뺀다."""
    found = []
    for match in re.finditer(rf"(?<!\d)(?:{PERIOD})(?:\s*누적)?", text):
        if not match.group("year") or _COMPARED.match(text, match.end()):
            continue
        words, after = match.group().strip(), text[match.end():]
        year, period = int(match.group("year")), None
        if match.group("month"):
            kind = "말"
        elif match.group("none") is not None:
            kind = "일" if re.match(r"\s*(?:\d{1,2}\s*월|들어|초|중)", after) else "해"
            period = Period(year, 4, True) if kind == "해" else None
        else:
            period = period_of(match, fiscal_month, False, None)
            if period and words.endswith("누적"):
                period = replace(period, cumulative=True)
            kind = "누적" if not period or period.cumulative else "분기"
        found.append(Said(words, year, kind, period))
    return found


def item_name(label: str) -> str:
    label = re.sub(r"\s", "", label)
    if label == "총이익률":
        return "매출총이익률"
    if label in ("매출영업이익률", "당기순이익률"):
        return "영업이익률" if "영업" in label else "순이익률"
    account = find_account(label)
    return account.name if account else label


def _resolve(against: Period | str, period: Period | None) -> Period | None:
    if period is None or isinstance(against, Period):
        return against if isinstance(against, Period) else None
    if against == YEAR_AGO:
        return replace(period, year=period.year - 1)
    return period.quarter_before()


def period_of(
    match: re.Match, fiscal_month: int, balance: bool = False, main: Period | None = None
) -> Period | None:
    """때를 사업연도의 분기로 바꾼다. 분기로 나눌 수 없는 때면 None."""
    found = match.groupdict()
    year = int(found["year"]) if found["year"] else None
    if found["half"] == "하":
        return None
    if found["quarter"] or found["half"] or found["none"] is not None:
        if year is None:
            if main is None or found["none"] is not None:
                return None
            year = main.year
        quarter = int(found["quarter"] or (2 if found["half"] else 4))
        period = Period(year, quarter, not found["quarter"])
        if main and not found["year"] and (period.quarter > main.quarter):
            period = replace(period, year=year - 1)
        if found["span"]:  # 괄호에 적힌 달이 사업연도의 분기와 맞는지 본다
            last = int(re.findall(r"(\d{1,2})\s*월", found["span"])[-1])
            if last != fiscal_end(period.year, period.quarter, fiscal_month)[1]:
                return None
        return period
    last = int(found["month"] or found["last"])
    if found["month"] and not balance:
        return None
    if year is None:
        if main is None:
            return None
        end_year, end_month = fiscal_end(main.year, main.quarter, fiscal_month)
        year = end_year if last <= end_month else end_year - 1
    try:
        fiscal_year, quarter = fiscal_quarter(year, last, fiscal_month)
    except ValueError:
        return None
    if found["month"]:
        return Period(fiscal_year, quarter, quarter == 4)
    first = int(found["first"])
    if first == fiscal_month % 12 + 1:
        return Period(fiscal_year, quarter, quarter != 1)
    return Period(fiscal_year, quarter, False) if last - first == 2 else None
