"""초안에 적힌 숫자를 공시 값과 비교하고, 다르면 원인을 찾는다.

비교는 초안이 쓴 자릿수에 맞춘다. "412억 원"이면 공시 값을 억 원에서
반올림해 견준다.
"""

import re
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal

from tracer.facts.accounts import find_account
from tracer.facts.calc import RATIOS, Answer, Calculator, NotFound, Period

_SCALES = {
    "조": Decimal(10**12), "억": Decimal(10**8), "천만": Decimal(10**7),
    "백만": Decimal(10**6), "만": Decimal(10**4), "천": Decimal(10**3), "": Decimal(1),
}
_PART = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(조|억|천만|백만|만|천)?")
_APPROX = re.compile(r"약|대략|가량|안팎|내외|정도|[가-힣]*\s*여\s*원|\d여|억여|만여|조여")
_LOSS = re.compile(r"손실|적자")
_DOWN = re.compile(r"감소|줄|하락|축소|급감|내려|뒷걸음")

TURNS = ("흑자 전환", "적자 전환", "적자 지속")


@dataclass(frozen=True)
class Quantity:
    value: Decimal
    unit: str  # 원, %
    step: Decimal  # 초안이 쓴 가장 작은 자리
    approximate: bool = False


def parse_quantity(text: str) -> Quantity | None:
    """'1조 2,345억 원', '△12.5%'를 읽는다. 원과 % 말고는 다루지 않는다."""
    body = re.sub(r"\s+", " ", text.strip())
    percent = bool(re.search(r"%(?!\s*[pP포])|퍼센트(?!\s*포인트)", body))
    if not percent and not re.search(r"원", body):
        return None
    total, step, smallest = Decimal(0), Decimal(1), None
    for number, scale in _PART.findall(body):
        digits = number.replace(",", "")
        size = _SCALES[scale]
        total += Decimal(digits) * size
        decimals = len(digits.partition(".")[2])
        own = size.scaleb(-decimals)
        if smallest is None or own < smallest:
            smallest = step = own
    if smallest is None:
        return None
    if re.match(r"^[^\d]*[△▲\-−]", body):
        total = -total
    return Quantity(total, "%" if percent else "원", step, bool(_APPROX.search(body)))


def signed(quantity: Quantity, quote: str, is_growth: bool) -> Quantity:
    """'영업손실 45억 원'과 '15% 감소'처럼 말로 나타낸 부호를 붙인다."""
    if quantity.value <= 0:
        return quantity
    if (_DOWN if is_growth else _LOSS).search(quote):
        return replace(quantity, value=-quantity.value)
    return quantity


def rewrite(text: str, quantity: Quantity, actual: int | Decimal) -> str:
    """초안의 숫자를 공시 값으로 바꾼 글. 쓰던 단위와 자릿수를 지킨다.

    "15% 감소"인데 실제로는 늘었을 때처럼 숫자만 바꿔서는 맞지 않으면 빈 글을 준다.
    """
    parts = list(_PART.finditer(text))
    if not parts:
        return ""
    in_words = quantity.value < 0 and not re.match(r"^[^\d]*[△▲\-−]", text.strip())
    if in_words and actual > 0:
        return ""
    step = quantity.step
    left = (abs(Decimal(actual)) / step).quantize(Decimal(1), ROUND_HALF_UP) * step
    if actual and not left:  # 1,540만 원을 "0억 원"이라고 쓰게 되는 경우
        return ""
    body = ""
    for i, part in enumerate(parts):
        size = _SCALES[part.group(2) or ""]
        if part is parts[-1]:
            decimals = len(part.group(1).partition(".")[2])
            number = f"{left / size:,.{decimals}f}"
        else:
            count, left = divmod(left, size)
            if not count and not body:
                continue
            number = f"{count:,.0f}"
        # 숫자 뒤의 단위와 띄어쓰기는 초안 그대로 둔다.
        end = parts[i + 1].start() if i + 1 < len(parts) else len(text)
        body += number + text[part.end(1) : end]
    head = re.sub(r"[△▲\-−]\s*$", "", text[: parts[0].start()])
    return head + ("-" if actual < 0 and not in_words else "") + body


def matches(quantity: Quantity, actual: int | Decimal) -> bool:
    steps = Decimal(actual) / quantity.step
    return steps.quantize(Decimal(1), ROUND_HALF_UP) * quantity.step == quantity.value


@dataclass(frozen=True)
class Target:
    """초안의 숫자가 가리키는 것."""

    item: str  # 매출액, 영업이익률 등
    metric: str  # 금액, 증가율, 비율, 손익 전환
    period: Period
    fs_div: str = "CFS"
    against: str = "전년 동기"  # 증가율과 손익 전환을 견줄 때. 직전 분기도 된다


@dataclass(frozen=True)
class Comparison:
    result: str  # 일치, 다름, 확인 불가
    answer: Answer | None
    cause: str = ""
    reason: str = ""


def look_up(calc: Calculator, target: Target) -> Answer:
    if target.metric == "비율":
        if target.item not in RATIOS:
            raise NotFound(f"아직 계산하지 않는 비율입니다: {target.item}")
        return calc.ratio(target.item, target.period, target.fs_div)
    account = find_account(target.item)
    if not account:
        raise NotFound(f"계정 사전에 없는 항목입니다: {target.item}")
    if target.metric == "금액":
        return calc.amount(account.code, target.period, target.fs_div)
    if target.against == "직전 분기":
        return calc.quarter_growth(account.code, target.period, target.fs_div)
    return calc.growth(account.code, target.period, target.fs_div)


def compare_quantity(calc: Calculator, target: Target, quantity: Quantity) -> Comparison:
    wanted = "원" if target.metric == "금액" else "%"
    if quantity.unit != wanted:
        return Comparison("확인 불가", None, reason=f"{target.metric}인데 단위가 {quantity.unit}입니다")
    try:
        answer = look_up(calc, target)
    except NotFound as error:
        return Comparison("확인 불가", None, reason=str(error))
    if answer.value is None:
        return Comparison("확인 불가", answer, reason=answer.status)
    if matches(quantity, answer.value):
        return Comparison("일치", answer)
    if quantity.approximate:
        # "약"의 허용 폭은 파일럿에서 정한다. 그전에는 다르다고 단정하지 않는다.
        return Comparison("확인 불가", answer, reason="'약'이 붙은 숫자라 사람이 확인해야 합니다")
    return Comparison("다름", answer, cause=find_cause(calc, target, quantity))


def compare_turn(calc: Calculator, target: Target, claimed: str) -> Comparison:
    """'흑자 전환했다' 같은 말을 비교하는 기간의 값으로 확인한다."""
    try:
        answer = look_up(calc, target)
    except NotFound as error:
        return Comparison("확인 불가", None, reason=str(error))
    return Comparison("일치" if answer.status == claimed else "다름", answer)


def find_cause(calc: Calculator, target: Target, quantity: Quantity) -> str:
    """기준을 하나씩 바꿔 다시 견준다. 정확히 하나만 맞을 때만 원인으로 말한다."""
    period = target.period
    tries: list[tuple[str, Target, Quantity]] = []
    account = find_account(target.item)
    if not (account and account.is_balance) and target.item != "부채비율":
        other = replace(period, cumulative=not period.cumulative)
        name = "누적 값을 씀" if other.cumulative else "해당 분기 3개월 값을 씀"
        tries.append((name, replace(target, period=other), quantity))
    other_fs = "OFS" if target.fs_div == "CFS" else "CFS"
    name = "별도 값을 씀" if other_fs == "OFS" else "연결 값을 씀"
    tries.append((name, replace(target, fs_div=other_fs), quantity))
    if target.metric == "증가율":
        other_against = "전년 동기" if target.against == "직전 분기" else "직전 분기"
        tries.append((f"{other_against} 대비 값을 씀", replace(target, against=other_against), quantity))
    if quantity.unit == "원":
        for factor, word in ((10, "10배"), (100, "100배"), (1000, "1,000배")):
            for scale, side in ((Decimal(factor), "작게"), (1 / Decimal(factor), "크게")):
                changed = replace(
                    quantity, value=quantity.value * scale, step=quantity.step * scale
                )
                tries.append((f"단위 착오 ({word} {side} 씀)", target, changed))
    found = []
    if _is_last_year(calc, target, quantity):
        found.append("전년 값을 씀")
    for name, changed_target, changed_quantity in tries:
        try:
            answer = look_up(calc, changed_target)
        except NotFound:
            continue
        if answer.value is not None and matches(changed_quantity, answer.value):
            found.append(name)
    return found[0] if len(found) == 1 else ""


def _is_last_year(calc: Calculator, target: Target, quantity: Quantity) -> bool:
    before = replace(target, period=replace(target.period, year=target.period.year - 1))
    try:
        if target.metric == "금액":
            period = target.period
            answer = calc.year_before(find_account(target.item).code, period, target.fs_div)
        else:
            answer = look_up(calc, before)
    except NotFound:
        return False
    return answer.value is not None and matches(quantity, answer.value)
