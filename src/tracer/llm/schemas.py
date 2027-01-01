"""모델이 돌려줄 답의 모양."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Item = Literal[
    "매출액", "매출원가", "매출총이익", "판매비와관리비", "영업이익", "당기순이익",
    "자산총계", "부채총계", "자본총계", "영업이익률", "순이익률", "부채비율",
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Claim(Strict):
    quote: str  # 문장에서 그대로 옮긴 부분
    kind: Literal["재무수치", "사실", "의견"]
    item: Item | None
    metric: Literal["금액", "증가율", "비율", "손익 전환"] | None
    value: str | None  # 문장에 적힌 숫자와 단위
    compared_with: Literal["전년 동기", "직전 분기", "그 밖"] | None
    period: str | None  # 2026Q3, 2026Q3누적, 2025
    basis: Literal["연결", "별도"] | None


class ClaimList(Strict):
    claims: list[Claim]


class Figure(Claim):
    kind: Literal["재무수치"]


class Told(Claim):
    """사실과 의견. 지시문에 적은 대로 나머지 칸은 비워 둔다."""

    kind: Literal["사실", "의견"]
    item: None
    metric: None
    value: None
    compared_with: None
    period: None
    basis: None


class LocalClaims(ClaimList):
    """작은 모델은 사실에도 item을 채우려 하고, 목록의 항목을 하나씩 넣어 가며 같은 주장을 되풀이해 적는다."""

    claims: list[Figure | Told]


class Judgement(Strict):
    label: Literal["지지", "모순", "불충분"]
    evidence: list[str]  # E1, E2
    reason: str


class Judged(Judgement):
    """로컬 모델의 답을 코드가 다시 본 것. 모델에게 받는 모양이 아니다."""

    lines: list[str] = []  # 모델이 근거에서 옮긴 줄


class NumberPair(Strict):
    claimed: str
    filed: str
    unit: str


class Finding(Strict):
    """근거에서 관련된 줄을 먼저 옮기고, 견준 다음에 고르게 한다."""

    lines: list[str] = Field(max_length=4)
    evidence: list[str]
    compare: str
    answer: Literal["맞다", "틀리다", "모른다"]
    numbers: list[NumberPair]
    reason: str


class Second(Strict):
    compare: str
    claim: Literal["틀림", "나오지 않음", "맞음"]


class Same(Strict):
    compare: str
    same: Literal["같음", "다름"]


class Opinion(Strict):
    why: str
    kind: Literal["자료로 가림", "의견"]


class Written(Strict):
    """채팅의 답. 근거의 줄을 먼저 옮기고 쓰게 한다."""

    lines: list[str] = Field(max_length=6)
    evidence: list[str]
    found: Literal["있음", "없음"]
    answer: str


class Fits(Strict):
    """채팅의 답이 물은 것에 맞는지 다시 본 것."""

    asked: str
    quote: str
    fits: Literal["맞음", "모자람", "다름"]


class Question(Strict):
    kind: Literal["수치", "서술", "투자 의견", "다른 회사", "불분명"]
    item: Item | None
    metric: Literal["금액", "증가율", "비율"] | None
    period: str | None
    basis: Literal["연결", "별도"] | None
    search: str | None
