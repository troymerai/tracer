"""모델이 근거에서 뽑은 내용으로 지지, 모순, 불충분을 정한다. 숫자는 코드가 다시 견준다."""

import re
from collections.abc import Callable, Iterable
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations

from tracer.facts.compare import roughly
from tracer.llm.schemas import Finding, Judged, Judgement, NumberPair, Second

# 까닭에는 "내용이 없다"고 적고 답은 틀리다고 고르는 일이 있다
_NOT_THERE = re.compile(r"(?:내용|언급|기록|사실|정보)[은는이가도]?\s*(?:전혀\s*)?없")
_DIFFERS = re.compile(r"(?:(?:숫자|수치|금액|값)[이가은는]?(?:서로)?|(?:원|명|주|건|%)[과와])다[르릅름]")
_SCALE = {
    "조": 10**12, "천억": 10**11, "백억": 10**10, "십억": 10**9, "억": 10**8, "천만": 10**7,
    "백만": 10**6, "만": 10**4, "천": 10**3,
}
_PART = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(조|[천백십]?억|천만|백만|만|천)?")
_DIGIT_WORDS, _TENS = "일이삼사오육칠팔구", {"십": 10, "백": 100, "천": 1000}
_IN_WORDS = re.compile(r"(?<![\d가-힣])(?<!\d\s)금?\s*([일이삼사오육칠팔구십백천만억조]{2,})(?=\s*원)")
_MONEY = re.compile(r"원|달러|엔|위안|유로")
_DATE = re.compile(r"[\d\s년월일분기상하반말초.~∼-]*(?:년|월|일|분기|반기)[\s말초]*(?:누적)?")
_QUANTITY = re.compile(r"\s*(?:약|총|모두|[△▲+−-])?\s*\d")
_FRACTION = re.compile(r"(\d+)\s*분의\s*(\d+)")
_SUM = re.compile(r"합쳐|합치|합하|합한|더하|더한|모두|합계")
_DIGITS = re.compile(r"\d[\d,]*(?:\.\d+)?")
_DAY = re.compile(r"((20\d{2})\s*[년.\-/]\s*(\d{1,2})(?:\s*[월.\-/]\s*(\d{1,2})(?!\d)\s*일?|\s*월))")
_SAID_DAY = re.compile(r"((20\d{2})\s*년\s*(\d{1,2})\s*월(?!\s*말)(?:\s*(\d{1,2})\s*일)?)")
_UNITS = r"(?:kg|km|cm|mm|ml|[kmg]wh?|ton|won|krw|usd)(?![a-z])"
_NAME = re.compile(rf"(?<![a-z])(?!{_UNITS})[a-z][a-z0-9&-]+", re.I)


def _in_digits(words: re.Match) -> str:
    """"오십일억"을 "5100000000"으로. 계약 공시는 금액을 한글로 적기도 한다."""
    total = part = digit = 0
    for letter in words.group(1):
        if letter in _DIGIT_WORDS:
            digit = _DIGIT_WORDS.index(letter) + 1
        elif letter in _TENS:
            part, digit = part + (digit or 1) * _TENS[letter], 0
        else:
            total, part, digit = total + (part + digit or 1) * _SCALE[letter], 0, 0
    return str(total + part + digit)


def amount(text: str) -> tuple[Decimal, Decimal] | None:
    """(값, 적힌 가장 작은 자리). "243만 7,310주"는 (2437310, 1)이다."""
    text = _IN_WORDS.sub(_in_digits, text)
    total, step = Decimal(0), None
    for digits, scale in _PART.findall(text):
        digits = digits.replace(",", "")
        size = Decimal(_SCALE.get(scale, 1))
        total += Decimal(digits) * size
        own = size.scaleb(-len(digits.partition(".")[2]))
        step = own if step is None else min(step, own)
    if step is None:
        return None
    return total, step


# 숫자 바로 뒤에 붙어 "꼭 그 값"이 아니라 범위를 뜻하게 하는 말
_LIMITS = (
    ("이상", re.compile(r"[을를이가도]?(?:훌쩍|크게|조금|약간|살짝|처음|모두)*(?:넘|웃|이상|초과|돌파|상회)")),
    ("이하", re.compile(r"[을를이가도에]?(?:훌쩍|크게|조금|약간|살짝)*(?:못미|미치지|미만|밑|이하|하회|안되|안된|안돼|안될|되지않|아래|채안|채되지않|채못되)")),
    ("대", re.compile(r"대(?!비|상|금|출|여)|여(?=[가-힣])")),
    ("약", re.compile(r"가량|정도|쯤|안팎|내외|남짓|가까이|에육박")),
)
_AFTER_NUMBER = re.compile(r"(?:조|[천백십]?억|천만|백만|만|천|백|십)?(?:원|명|주|건|개사?|곳|대(?=[를을가이])|%p?|배|달러|톤|회)?")


def limit_of(quote: str, claimed: str) -> str:
    """주장의 숫자가 "넘는다", "1만 원대"처럼 범위를 말하는지."""
    text, number = "".join(quote.split()), "".join(claimed.split())
    digits = re.match(r"\D*\d+분의\d+|\D*[\d,.]*\d(?:[조억만천백]*[\d,.]*\d)*", number)
    at = text.find(number)
    if at < 0 or not digits:
        return ""
    rest = text[at + digits.end() :]
    rest = rest[_AFTER_NUMBER.match(rest).end() :]
    found = next((name for name, words in _LIMITS if words.match(rest)), "")
    return found or ("약" if text[:at].endswith(("약", "대략")) else "")


def within(limit: str, value: Decimal, step: Decimal, actual: Decimal) -> bool:
    if limit == "이상":
        return actual >= value
    if limit == "이하":
        return actual <= value
    if limit == "대":  # 70%대는 70 이상 80 미만, 1만 원대는 1만 이상 2만 미만
        while value and value % (step * 10) == 0:
            step *= 10
        return value <= actual < value + step
    return roughly(value, actual)


def same_number(
    claimed: str, filed: str, unit: str, table_unit: str | None, limit: str = ""
) -> bool | None:
    """주장의 자릿수로 반올림해 견준다. 숫자로 읽을 수 없으면 None."""
    left, right = amount(claimed), amount(filed)
    if left is None or right is None:
        return None
    if part := _FRACTION.search(claimed):  # 4분의 3은 75%로 견준다
        share = _share(filed, unit)
        if share is None:
            return None
        whole = Decimal(part.group(2)) / Decimal(part.group(1)) * 100
        return within(limit if limit in ("이상", "이하") else "약", whole, Decimal(1), share)
    value, step = left
    scales = {Decimal(1)}
    if _MONEY.search(claimed) and not re.search(r"[조억만천]", filed):
        # 표에 단위가 있으면 그것을 따르고, 없으면 공시에서 쓰는 단위를 모두 맞춰 본다.
        known = re.match(r"\s*(조|억|천만|백만|만|천)?\s*원", table_unit or "")
        if known:
            scales = {Decimal(_SCALE.get(known.group(1), 1))}
        else:
            scales |= {Decimal(10**3), Decimal(10**6)}
        # "80(8,000만 원)"처럼 풀어 붙인 값을 옮기기도 한다.
        if words := re.match(r"\s*(조|억|천만|만)", unit):
            scales.add(Decimal(_SCALE[words.group(1)]))
    elif (words := re.match(r"\s*(만|천)", unit)) and not re.search(r"[조억만천]", filed):
        scales.add(Decimal(_SCALE[words.group(1)]))  # "330만 명"을 330과 "만 명"으로 나누어 옮긴다
    for scale in scales:
        actual = right[0] * scale
        if limit and within(limit, value, step, actual):
            return True
        if limit in ("이상", "이하", "대"):
            continue
        if (actual / step).quantize(Decimal(1), ROUND_HALF_UP) * step == value:
            return True
        # "8억 6,200만 원"은 862,433천 원을 백만 원까지만 적은 것이다.
        if _MONEY.search(claimed) and abs(actual - value) * 1000 <= abs(value):
            rough = step
            while value % (rough * 10) == 0:
                rough *= 10
            if (actual / rough).quantize(Decimal(1), ROUND_HALF_UP) * rough == value:
                return True
        # 근거가 더 거칠게 적혔으면 근거의 자릿수로 견준다.
        coarse = right[1] * scale
        if coarse > step and (value / coarse).quantize(Decimal(1), ROUND_HALF_UP) * coarse == actual:
            return True
    return False


def _share(filed: str, unit: str) -> Decimal | None:
    """모델이 옮긴 "31.5%"나 "107/310"을 퍼센트로. 비율이 아니면 None."""
    if parts := re.search(r"(\d[\d,]*)\s*/\s*(\d[\d,]*)", filed):
        some, whole = (Decimal(p.replace(",", "")) for p in parts.groups())
        return some / whole * 100 if whole else None
    found = amount(filed)
    return found[0] if found and "%" in f"{filed}{unit}" else None


def quantities(reading: Finding, quote: str) -> list[NumberPair]:
    """주장에 실제로 적힌 수량의 짝만 남긴다. 날짜나 이름을 넣는 일이 잦다."""
    squeezed = "".join(quote.split())
    return [
        p for p in reading.numbers
        if _QUANTITY.match(p.claimed) and re.search(r"\d", _DATE.sub("", p.claimed))
        and re.search(rf"(?<![\dA-Za-z.,-]){re.escape(''.join(p.claimed.split()))}(?!\d)", squeezed)
        and not _DATE.fullmatch(p.claimed.strip())
    ]


_OUT_OF = re.compile(r"(?<!\d)10\s*\S{1,2}\s*(?:중|가운데)(?:에)?\s*(?=\d)")


def is_rate(claimed: str, quote: str) -> bool:
    """"열 대 중 아홉 대"의 9대는 비율이라 공시의 대수와 견주지 않는다."""
    rate = _OUT_OF.search(quote)
    number = "".join(claimed.split())
    return bool(rate) and number in "".join(quote[rate.start() :].split())[:12]


def is_sum(filed: str, quote: str, lines: list[str]) -> bool:
    """"모두 합쳐 30건"처럼 더한 값을 말할 때, 옮긴 줄의 숫자 몇 개를 더해 나온 값인지."""
    wanted = amount(filed)
    if wanted is None or not _SUM.search(quote):
        return False
    numbers = {n for line in lines for t in _DIGITS.findall(line) if (n := Decimal(t.replace(",", "")))}
    if wanted[0] in numbers:
        return False  # 이미 적혀 있는 값이면 더해서 나온 것이 아니다
    return len(numbers) <= 15 and any(
        sum(some) == wanted[0] for count in (2, 3, 4) for some in combinations(numbers, count)
    )


# 날짜와, 프로그램이 억 원으로 풀어 붙인 값
_ASIDE = re.compile(r"20\d\d\s*년(?:\s*\d+\s*월)?(?:\s*\d+\s*일)?|\(-?[\d.,]+\s*[조억]\s*원\)")


def in_lines(claimed: str, lines: list[str], unit: str | None) -> bool:
    """모델이 엉뚱한 숫자와 짝지었어도, 옮긴 줄에 주장한 숫자가 그대로 있거나 한 줄 안에서 더해 나오는지."""
    wanted = amount(claimed)
    if wanted is None:
        return False
    said = Decimal(_DIGITS.search(claimed).group().replace(",", ""))
    long = len(str(said).replace(".", "").strip("0")) >= 3
    for line in lines:
        line = _ASIDE.sub(" ", line)
        numbers = [Decimal(t.replace(",", "")) for t in _DIGITS.findall(line)]
        if long and said in numbers:
            return True
        if _MONEY.search(claimed) and 2 <= len(numbers) <= 8:
            written = re.search(r"\d\s*(천|백만|억)?\s*원", line)
            scale = _SCALE.get(written.group(1), 1) if written else _money_scale(unit)
            big = [n for n in dict.fromkeys(numbers) if n >= 100]
            if any(sum(some) * scale == wanted[0] for k in (2, 3) for some in combinations(big, k)):
                return True
    return False


def _money_scale(unit: str | None) -> int:
    known = re.match(r"\s*(조|억|천만|백만|만|천)?\s*원", unit or "")
    return _SCALE.get(known.group(1), 1) if known else 1


def only_digits_differ(compare: str, numbers: list[NumberPair]) -> bool:
    """코드가 같다고 한 "5억 500만 원"과 "505백만원"을 두고 숫자가 다르다고만 하는지."""
    text = "".join(compare.split()).replace(",", "")
    return bool(_DIFFERS.search(text)) and any(
        "".join(p.claimed.split()).replace(",", "") in text
        and all(d.replace(",", "") in text for d in _DIGITS.findall(p.filed)[:1])
        for p in numbers if re.search(r"\d", p.filed)
    )


_MORE = re.compile(
    r"보다\s*(?:(?:[가-힣]+\s+){0,2}[가-힣]{1,10}[이가은는]\s+)?"
    r"(?:모두\s*|각각\s*|항상\s*|늘\s*|계속\s*|(?:두\s*해|둘)\s*다\s*|더\s*|훨씬\s*|크게\s*|약간\s*|조금\s*|\d[\d.,]*\S*\s*){0,3}"
    r"(?P<side>많|크|높|길|컸|적|작|낮|짧|앞|뒤)"
)
# "국내보다 해외에 더 많이"처럼 임자가 "보다" 뒤에 오는 말
_MORE_LATER = re.compile(
    r"(?:(?P<first>[^\s,]+)\s+)?(?P<than>\S+)보다\s+(?P<who>(?:[^\s,]+\s+)?[^\s,]+?)(?:에서|에|이|가|을|를|은|는|로)\s+"
    r"(?:[가-힣]{1,8}[을를이가]\s+)?(?:더|훨씬|약간)\s+(?P<side>많|크|높|길|적|작|낮|짧)"  # "인체 분야에서 매출을 더 많이"
)
# "롯데렌탈이 AJ네트웍스를 앞선다"
_AHEAD = re.compile(r"(?P<who>[^\s,]+)[이가은는]\s+(?P<than>[^\s,]+)[을를에]\s+(?:크게\s+|훨씬\s+)?(?P<side>앞[서선섰지]|제[치쳤]|뒤[지처졌])")
_PARTICLE = re.compile(r"(?<=[가-힣]{2})(?:에서|으로|은|는|이|가|을|를|에|의|로|와|과|도)$")
# "2024년보다"처럼 앞선 때와 견준 말은 두 가지를 견준 것이 아니다
_THAN_TIME = re.compile(r"(?:20\d\d\s*년|전년|작년|지난해|1년\s*전|예년)\s*(?:말|도|한\s*해)?[\s\d,.]*(?:[조억만천백]*\s*[원명주개건%톤]*)$")
_SIDE = {"앞": 1, "뒤": -1, "많": 1, "크": 1, "높": 1, "길": 1, "컸": 1, "적": -1, "작": -1, "낮": -1, "짧": -1}


def _compared(text: str) -> tuple[str, str, int] | None:
    """"여성이 남성보다 길다"에서 (앞쪽 말, 견준 상대, 방향)"""
    text = re.sub(r"\([^)]*\)", " ", text)
    if later := _MORE_LATER.search(text):
        who, than, first = later["who"], later["than"], later["first"] or ""
        if " " in who and not re.search(r"[은는이가을를에의서월]$", first):  # "테크니컬 가방보다 캐주얼 가방을"
            than = f"{first} {than}"
        return who, than, _SIDE[later["side"]]
    if ahead := _AHEAD.search(text):
        return ahead["who"], ahead["than"], -1 if ahead["side"].startswith("뒤") else 1
    if not (more := _MORE.search(text)) or _THAN_TIME.search(text[: more.start()].rstrip()):
        return None
    # "남성 12년이 여성 10년보다"에서 숫자를 지워도 "이"가 있던 자리는 남겨 두 쪽을 가린다
    words = re.sub(
        r"-?\d[\d,.]*\s*(?:[조억만]\s*\d*\s*)*[가-힣%]*",
        lambda m: " , " if m.group()[-1] in "이가은는" else " ", text[: more.start()],
    ).split()
    count = 1
    while count < min(3, len(words)) and not re.search(r"[은는이가,]$", words[-count - 1]):
        count += 1
    return " ".join(words[:-count]), " ".join(words[-count:]), _SIDE[more["side"]]


# 까닭에서는 견준 상대를 앞에 적고 "보안분야가 더 많다"로 끝내기도 한다
_ONE_SIDE = re.compile(r"(?P<who>[^\s,()]+)[이가]\s+(?:더|훨씬)\s+(?P<side>많|크|높|길|적|작|낮|짧)")


def same_order(quote: str, reason: str) -> bool | None:
    """까닭이 주장과 같은 순서를 말하는지. "여성이 남성보다 길다"와 "남성이 여성보다 길다"는 다르다."""
    said, found = _compared(_one_word(quote)), _compared(_one_word(reason))
    if not found and (one := _ONE_SIDE.search(_one_word(reason))):
        found = one["who"], "", _SIDE[one["side"]]
    if not said or not found:
        return None
    # 주장에서 견준 상대를 까닭에서는 어느 쪽에 두었는지 본다. "직원"처럼 양쪽에 다 있는 말은 뺀다.
    others = [w for w in _nouns(said[1]) if w not in said[0]]
    ahead, behind = (any(w in "".join(side.split()) for w in others) for side in found[:2])
    if ahead == behind:
        return None
    return ahead != (said[2] == found[2])


# 초안과 공시가 다르게 부르는 말
_SAME_WORDS = (
    (re.compile(r"수출|해외|외국"), "해외"), (re.compile(r"내수|국내"), "국내"),
    (re.compile(r"남직원|남자|남성"), "남성"), (re.compile(r"여직원|여자|여성"), "여성"),
)
_HOW_MUCH = re.compile(r"보다[^,.]*(?:\d|배|절반|훨씬|크게|조금|약간|비슷)")


def _one_word(text: str) -> str:
    for words, one in _SAME_WORDS:
        text = words.sub(one, text)
    return text


def _nouns(text: str) -> list[str]:
    return [w for w in (_PARTICLE.sub("", x) for x in re.findall(r"[가-힣A-Za-z]+", text)) if len(w) > 1]


_TOGETHER = re.compile(
    r"(?:특수\s*관계[인자]|친인척|계열사)[^,.]{0,12}(?:합산|합한|합친|합계|더한|포함)"
    r"|(?:및|과|와)\s*(?:그\s*)?특수\s*관계[인자]"
)
_JOINED = re.compile(r"특수\s*관계|친인척|일가|가족|합[쳐치하한]|더[하한해]|모두|함께|등[이은의]?\s|[과와]\s|측")


def mixes_holders(quote: str, reason: str) -> bool:
    """한 사람의 지분이라는 말에 특수관계인까지 더한 값을 갖다 댔는지."""
    if re.search(r"포함하지|제외|빼고|본인|단독|개인", reason):
        return False
    return bool(re.search(r"지분|주식", quote) and _TOGETHER.search(reason) and not _JOINED.search(quote))


_TOP_HOLDER = re.compile(r"([^\s,.]{2,})의\s*최대\s*주주")
_THE_COMPANY = re.compile(r"당사|동사|회사|기업|법인")


def other_company(quote: str, reason: str, names: tuple[str, ...]) -> bool:
    """공시에는 최대주주인 회사의 최대주주도 적혀 있다. 그 사람을 이 회사의 최대주주로 읽었는지."""
    if not re.search(r"최대\s*주주", quote):
        return False
    known = "".join(f"{quote} {' '.join(names)}".split())
    whose = [re.sub(r"\(주\)|㈜|주식회사", "", x) for x in _TOP_HOLDER.findall(reason)]
    return bool(whose) and not any(x in known or _THE_COMPANY.search(x) for x in whose)


_ROW = re.compile(r"(?m)^\[(?!E\d+\])(.+?)\] (.+)$")
_LEGAL_FORM = re.compile(r"\(주\)|㈜|주식회사|\s")


def anothers_number(quote: str, claimed: Iterable[str], evidence: str, names: tuple[str, ...]) -> bool:
    """주장한 숫자가 이름이 다른 줄에만 있는지. 갑의 지분율을 물었는데 바로 위 을의 지분율과 같은 경우다."""
    said = _LEGAL_FORM.sub("", quote)
    for name in names:
        said = said.replace(_LEGAL_FORM.sub("", name), " ")
    wanted = {n for c in claimed if len(n := "".join(_DIGITS.findall(c)).replace(",", "")) > 3}
    borrowed = False
    for part in re.split(r"\n\n(?=\[E\d+\] )", evidence):
        rows = []
        for title, cells in _ROW.findall(part):
            parts = (_LEGAL_FORM.sub("", x) for x in title.split(" > "))
            values = dict(cell.rsplit(" = ", 1) for cell in cells.split("; ") if " = " in cell)
            rows.append((any(len(x) > 1 and x in said for x in parts), values))
        for named, values in rows:
            for label, value in values.items():
                if value.replace(",", "").rstrip("%") not in wanted:
                    continue
                if named:
                    return False
                borrowed = borrowed or any(
                    n and re.search(r"\d", v.get(label, "")) and v[label] != value for n, v in rows
                )
    return borrowed


_ONLY = re.compile(r"(해외|국내)(?:에|에서|로|으로|에만|에서만)?\s*만|(?:모두|전부|전량)\s*(해외|국내)|(해외|국내)\S*\s+(?:모두|전부|전량)")


def other_side_only(quote: str, reason: str) -> bool:
    """"국내에서만 팔렸다"에 "모두 수출"이라고 답해 놓고 맞다고 하는지."""
    said, found = _ONLY.search(_one_word(quote)), _ONLY.search(_one_word(reason))
    side = next(filter(None, said.groups()), "") if said else ""
    return bool(side and found) and side not in found.groups()


_CHANGED = re.compile(
    r"(?:에서\s+)(?P<to>[^\s,]+(?:\s+외\s*\d+\s*인)?)\s*(?:으로|로)\s*(?:바뀌|바뀐|바꾸|바꾼|바꿨|변경|변동|교체|옮)"
)
_CHANGED_TO = re.compile(r"(?P<to>[^\s,]+?)(?:으로|로)\s*(?:바뀌|바뀐|바꾸|바꾼|바꿨|변경|교체|옮)")


def changed_to(quote: str, reason: str) -> bool:
    """까닭이 "A에서 B로 바뀌었다"이고 주장도 B로 바뀌었다고 하는가. 앞의 이름이 없다고 틀렸다고 하는 일이 있다."""
    said, filed = _CHANGED_TO.search(quote), _CHANGED.search(reason)
    if not said or not filed or set(re.findall(r"20\d\d", quote)) - set(re.findall(r"20\d\d", reason)):
        return False
    name = _LEGAL_FORM.sub("", said["to"])
    return len(name) > 1 and _LEGAL_FORM.sub("", filed["to"]).startswith(name)


_MOVED = re.compile(r"올랐|올라|내렸|떨어졌|높아졌|낮아졌|바뀌었|바꿨|늘었|줄었|늘렸|줄였|상향|하향")
_STAYED = re.compile(r"유지|그대로|변동이?\s*없|변화가?\s*없|바뀌지\s*않")


def stayed(quote: str, reason: str) -> bool:
    """바뀌었다는 주장에 그대로라고 답했는가. 다시 물으면 "올랐다는 내용은 나오지 않는다"고 하는 일이 있다."""
    return bool(_MOVED.search(quote) and _STAYED.search(reason)) and not re.search(r"않|없|그대로|유지", quote)


_PART_YEAR = re.compile(r"(20\d\d)\s*년\s*(?:1\s*~\s*\d+\s*월|\d\s*분기|상반기)")

_SINCE = re.compile(r"부터|이후|이래|계속|줄곧|해마다|매년|20\d\d\s*년(?:\s*말)?(?:보다|에\s*비해|\s*대비)")


def later_time(quote: str, reason: str) -> bool:
    """까닭이 주장보다 뒤의 해로 답했는가. 2025년이 전년보다 줄었냐는 물음에 2026년 아홉 달을 견주는 일이 있다."""
    if _SINCE.search(quote):
        return False
    said = re.findall(r"20\d\d", quote)
    return bool(said) and any(year > max(said) for year in _PART_YEAR.findall(reason))


def same_days(quote: str, lines: list[str]) -> list[str]:
    """주장의 "2026년 9월"과 공시의 "2026년 9월 30일"을 다르다고 하는 일이 있어 코드가 견준다."""
    written = {
        (y, int(m), int(d) if d else 0): text.strip()
        for line in lines for text, y, m, d in _DAY.findall(line)
    }
    found = []
    for text, y, m, d in _SAID_DAY.findall(quote):
        for (year, month, day), filed in written.items():
            if (y, int(m)) == (year, month) and (not d or int(d) == day):
                found.append(f"{text.strip()}: 공시의 {filed}과 같은 때")
                break
    return found


_GAIN = re.compile(r"이익|흑자|수익을|벌었|남겼")
_LOSS = re.compile(r"손실|적자|줄|감소|하락|내렸|떨어|비용|차감|손상|마이너스")


def is_loss(filed: str, lines: list[str]) -> bool:
    """그 숫자가 옮긴 줄에 "(215)"나 "△215"처럼 음수로만 적혀 있는지."""
    digits = _DIGITS.search(filed)
    if not digits:
        return False
    number = rf"(?<![\d,.]){re.escape(digits.group())}(?![\d,.]*\d)"
    places = [(line, m) for line in lines for m in re.finditer(number, line)]
    return bool(places) and all(
        re.search(r"(?:= ?|\| ?)\($|[△▲\-−]\s?\(?$", line[: m.start()]) for line, m in places
    )


def _unit_of(
    filed: str, used: list[str], units: dict[str, str | None], parts: dict[str, str]
) -> str | None:
    """그 숫자가 적힌 근거의 단위. 백만원 표와 원으로 적은 공시를 함께 쓰면 서로 다르다."""
    digits = _DIGITS.search(filed)
    if digits and parts:
        for name in used:
            place = re.search(
                rf"(?<![\d,.]){re.escape(digits.group())}(?![\d,.]*\d)\s*((?:조|억|천만|백만|만|천)?\s*원)?",
                parts.get(name, ""),
            )
            if place:  # "양수가액은 131,871백만원"처럼 숫자에 단위가 붙어 있으면 표의 단위보다 앞선다
                return place.group(1) or units.get(name)
    return next((units[e] for e in used if units.get(e)), None)


def settle_finding(
    found: Finding, quote: str, units: dict[str, str | None], evidence: str,
    second: Callable[[str], Second], focus: Callable[[list[str]], str], names: tuple[str, ...] = (),
) -> Judgement:
    """모델의 답을 숫자로 한 번 더 본다. 숫자가 다르면 맞다고 하지 않는다.

    모델은 적혀 있지 않은 일이나 덧붙은 내용을 보고도 틀리다고 하는 일이 잦다.
    그래서 틀리다고 하면 다시 묻는다. 숫자가 모두 같으면 그 숫자가 적힌 줄만 두고 묻고(focus),
    아니면 옮긴 줄과 숫자를 견준 결과를 함께 준다(second). focus는 같은 값이면 그 까닭을, 아니면 빈 글을 준다.
    names는 어느 근거에나 나올 회사 이름이라 근거에 없어도 되는 말이다.
    """
    nothing = Judgement(label="불충분", evidence=[], reason=found.reason)
    if found.answer == "모른다" or not found.evidence:
        return nothing
    parts = dict(re.findall(r"(?ms)^\[(E\d+)\] (.*?)(?=^\[E\d+\] |\Z)", evidence))
    matched: dict[str, bool | None] = {}
    same_as = []
    for p in quantities(found, quote):
        table_unit = _unit_of(p.filed, found.evidence, units, parts)
        same = same_number(p.claimed, p.filed, p.unit, table_unit, limit_of(quote, p.claimed))
        if same is None and _FRACTION.search(p.claimed) or not same and is_rate(p.claimed, quote):
            continue  # "3분의 1"을 사람 수와 짝지으면 견줄 수 없다. 모델의 답을 따른다.
        if same is False and not limit_of(quote, p.claimed):
            same = in_lines(p.claimed, found.lines, table_unit)
        if same and is_loss(p.filed, found.lines) and _GAIN.search(quote) and not _LOSS.search(quote):
            same = False  # 공시의 (215)는 215원 이익이 아니라 손실이다
        # 여러 줄을 옮기면 같은 숫자에 짝이 여럿 붙는다. 하나라도 맞으면 맞은 것이다.
        if same:
            same_as.append(p.filed)
        matched[p.claimed] = matched.get(p.claimed) or same
    results = list(matched.values())
    # 상대방이나 제품의 영문 이름이 근거 어디에도 없으면 같은 일이 아니다.
    known = f"{evidence} {' '.join(names)}".lower()
    unseen = any(w.lower() not in known for w in _NAME.findall(quote))
    if unseen and found.answer == "맞다":
        return nothing  # "SK텔레콤과 맺었다"를 두고 KT와 맺었다고 적혀 있으면 틀린 말이라, 틀리다는 답은 남긴다
    answer = found.answer
    # 까닭은 바로 적고 답만 반대로 고르는 일이 있다
    order = same_order(quote, found.reason)
    borrowed = anothers_number(quote, matched, evidence, names)
    slipped = (
        mixes_holders(quote, found.reason) or other_company(quote, found.reason, names)
        or order is False or borrowed or other_side_only(quote, found.reason)
    )
    if answer == "맞다" and slipped:
        return Judged(label="모순", evidence=found.evidence, reason=found.reason, lines=found.lines)
    if answer == "틀리다" and order and False not in results:
        if not _HOW_MUCH.search(quote) and not _NOT_THERE.search(found.reason):
            answer = "맞다"
    if answer == "틀리다" and False not in results and changed_to(quote, found.reason):
        answer = "맞다"
    if answer == "틀리다" and same_as and all(results) and is_sum(same_as[0], quote, found.lines):
        answer = "맞다"  # 옮긴 줄을 더해 주장한 값이 나왔는데도 틀리다고 하는 일이 있다
    if answer == "틀리다" and results and all(results):
        # 주장한 숫자가 공시에 다 있는데 틀리다고 한다. 그 숫자가 적힌 줄만 두고 묻는다.
        if not slipped and (why := focus(same_as)):
            return Judged(label="지지", evidence=found.evidence, reason=why, lines=found.lines)
    reason = found.reason
    if answer == "틀리다" and (order is False or stayed(quote, reason)):
        return Judged(label="모순", evidence=found.evidence, reason=reason, lines=found.lines)
    if answer == "틀리다":
        checked = [f"{claimed}: 공시{'에 같은 숫자가 있음' if same else '의 숫자와 다름'}"
                   for claimed, same in matched.items() if same is not None]
        checked += same_days(quote, found.lines)
        again = second(", ".join(checked) or "견줄 숫자 없음")
        if again.claim == "나오지 않음" or again.claim == "틀림" and _NOT_THERE.search(found.reason):
            return nothing
        turned = same_order(quote, again.compare) is False or later_time(quote, again.compare)
        if again.claim == "맞음" and not turned and not borrowed:
            answer, reason = "맞다", again.compare  # 처음 까닭은 틀리다는 것이라 다시 본 까닭을 보여 준다
    if answer == "틀리다" or False in results:
        return Judged(label="모순", evidence=found.evidence, reason=found.reason, lines=found.lines)
    if None in results:
        return nothing
    return Judged(label="지지", evidence=found.evidence, reason=reason, lines=found.lines)
