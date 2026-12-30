"""공시로 맞고 틀림을 가릴 수 없는 문장을 가려낸다. 글쓴이의 전망, 주가, 목표주가, 투자의견이다.

"틀림"이나 "근거 없음"이 아니라 "확인 대상 아님"으로 따로 적는다. 회사가 공시에 밝힌 계획은 견줄 수
있으므로 여기에 넣지 않는다.
"""

import re

from tracer.facts.calc import Period

FORECAST = "앞날에 대한 전망이라 공시와 견줄 수 없습니다"
PRICE = "주가와 투자의견은 공시로 확인할 수 없습니다"
VALUE = "주가로 계산하는 값이라 공시로 확인할 수 없습니다"

# 글쓴이의 전망
_FORECAST = re.compile(
    r"(?:전망|예상|추정|예측|기대)(?:(?:한다|합니다|된다|됩니다|하며|되며|하고|되고|하는데|되는데|하기|되기|이다|입니다|이며|되는\s|된\s)|\s*\.?\s*$)"
    r"|전망치|추정치|컨센서스|가정(?:하면|하더라도|해도|했을|한\s|을\s*유지|은\s)"
    r"|(?:전망|추정|가정)[가-힣]*\s(?:[^.]|\.\d){0,60}(?:하향|상향)|전제(?:이다|한다|로\s|하고|했다|\s*$)|가정(?:한다|했다|하고|이다)"
)
# 글쓴이가 제 전망을 고친 것. "적자 전망을 1조원에서 2조원으로 확대했다", "이전 전망 대비 감소한 규모다"
_REVISED = re.compile(
    r"(?:전망|추정|가정|예상)치?[을를]\s(?:[^.]|\.\d){0,60}(?:하향|상향|확대|축소|조정|변경|수정|유지|낮[추췄]|높[이였]|올[리렸]|내[리렸])"
    r"|(?:이전|기존|종전|당초)\s*(?:전망|추정|예상|가정)|(?:전망|추정|예상|가정)치?\s*(?:대비|보다)"
    r"|(?:하향|상향)\s*(?:조정|했|한다|하였|합니다)"
)
_RATED = re.compile(r"등급|전환가|행사가|발행가|한도|금리|요율|신용|이사회|정관|비율을")
# 앞 문장의 전망을 풀이하는 말. "가격이 내려 매출이 줄어들 것을 반영한 결과이다"
_EXPLAINS = re.compile(r"(?:영향|결과|규모|수준|전제|가정|의미)(?:이다|다|입니다)\s*\.?\s*$")
_FUTURE = re.compile(r"([가-힣])\s?(?:것(?:으로|이다|입니다|이며|이고|이라|이기)|전망)")
# 회사가 밝힌 일은 공시에 있을 수 있다
_COMPANY = re.compile(r"계획|목표(?!\s*(?:주가|가격|치|배수|멀티플))|예정|기로\s*(?:했|결정|한)|밝혔|발표했|공시했|가이던스")
_RESULT = re.compile(r"매출|영업\s?이익|순이익|이익률|실적|출하|점유율|비중|ASP|판가|FCF|EPS|BPS")
_PRICE = re.compile(
    r"(?<![가-힣\d])(?:목표\s?|현\s?|현재\s?)?주가(?=[\s,.:(를는가의도와로에]|$)(?!\s*안정|를\s*안정)"
    r"|(?<![가-힣])(?:투자\s?의견|[상하][승락]\s?여력|시가\s?총액|목표\s?가격|적정\s?(?:주가|가치))|저평가|고평가"
)
_VALUE = re.compile(r"(?<![A-Za-z])(?:PER|PBR|P/E|P/B|EV/EBITDA|RIM)(?![A-Za-z])|밸류에이션|멀티플|주주환원\s*수익률", re.I)
# 앞 문장의 주가를 이어받는 말. "가격 조정 이후 악재를 소화하는 모습이다"
_MOVES = re.compile(r"(?:가격|기간)\s?조정|악재|호재|반등|급등|급락|변동성|투자\s?심리|저점|고점|신고가|신저가")
_STOCK_DEAL = re.compile(r"자기\s?주식|자사주|소각|신탁|증자|전환\s?(?:사채|가)|스톡옵션|주식매수")
_PAST_END = re.compile(r"(?:[했였었았됐렸졌갔났섰겼썼컸]|있)(?:다|습니다)\s*[.\"'”]*\s*$")


def out_of_scope(text: str, periods: list[Period], last: Period | None, before: str = "") -> str:
    """견줄 수 없는 까닭. 견줄 수 있으면 빈 글.

    periods는 이 문장에 나온 때, last는 마지막 공시의 때다. before는 바로 앞 문장을 견줄 수 없던 까닭이다.
    """
    if not _STOCK_DEAL.search(text):
        if _VALUE.search(text):
            return VALUE
        if _PRICE.search(text):
            return PRICE
        if before in (PRICE, VALUE) and _MOVES.search(text) and not _RESULT.search(text):
            return PRICE
    if _COMPANY.search(text):
        return ""
    if _REVISED.search(text) and not _RATED.search(text):
        return FORECAST
    if before == FORECAST and not periods and _EXPLAINS.search(text):
        return FORECAST
    later = [last is not None and _begins(p) > (last.year, last.quarter) for p in periods]
    # 지난 때를 말하거나 "~했다"로 끝나면 견줄 것이 있을 수 있다
    past = _PAST_END.search(text)
    if later and all(later) and _RESULT.search(text) and not past:
        return FORECAST
    if not _FORECAST.search(text) and not _will(text):
        return ""
    # 3분기까지 나온 해의 "연간 매출은 2조 원으로 전망된다"
    unfinished = last is not None and any((p.year, p.quarter) > (last.year, last.quarter) for p in periods)
    if any(later) or unfinished or (_will(text) and not past):
        return FORECAST
    return "" if periods or past else FORECAST


def looks_ahead(text: str) -> bool:
    """앞날을 짚는 문장인지. "예상했다"처럼 지난 일로 말하면 아니다."""
    return bool(_FORECAST.search(text) or _will(text)) and not _PAST_END.search(text)


def _will(text: str) -> bool:
    """"늘어날 것으로 보인다"는 앞날이고 "늘어난 것으로 보인다"는 지난 일이다. ㄹ 받침으로 가린다."""
    return any((ord(m[1]) - 0xAC00) % 28 == 8 for m in _FUTURE.finditer(text))


def _begins(period: Period) -> tuple[int, int]:
    return period.year, 1 if period.cumulative else period.quarter
