"""수치 하나. DB의 fact 표와 필드가 같다."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Fact:
    account: str  # accounts.py의 코드
    label: str  # 원문 표에 적힌 이름
    value: int  # 원
    start_date: str | None  # 재무상태표는 None
    end_date: str  # YYYY-MM-DD
    period_type: str  # 3개월, 누적, 기준일
    fs_div: str  # CFS 연결, OFS 별도
    rcept_no: str
    span_id: str | None  # 원문 표의 칸
    source: str
