"""읽지 못한 표를 모은다.

공시를 나눌 때 남긴 기록과 수치 연결 결과만 보고, 원문은 다시 읽지 않는다.
"""

import re
from dataclasses import dataclass

from tracer.store.repo import Repo

PICTURE = "내용이 그림임"
UNIT = "단위를 정하지 못함"
LOST = "원문이 깨져 빠진 표"
BROKEN = "원문 문법 오류"
NOT_LINKED = "XBRL 값을 원문 표에서 못 찾음"

# parser.py가 남기는 문구와 짝을 이룬다.
_REASONS = (
    (re.compile(r"^(\S+): 표 안에 그림이 있어"), PICTURE),
    (re.compile(r"^(\S+): 단위가 여럿이라"), UNIT),
    (re.compile(r"^(\S+): 표 \d+개를 읽지 못함"), LOST),
    (re.compile(r"^(\S+): 원문 \d+줄"), BROKEN),
)


@dataclass(frozen=True)
class Unread:
    reason: str
    report_name: str
    rcept_date: str
    toc: str
    place: str  # 구간 ID. 표를 알 수 없으면 문서 ID나 접수번호
    detail: str


def unread_tables(repo: Repo, stock_code: str) -> list[Unread]:
    found = []
    for name, day, text in repo.parse_warnings(stock_code):
        for pattern, reason in _REASONS:
            match = pattern.match(text)
            if match:
                place = match.group(1)
                row = repo.span_place(place)
                detail = text.removeprefix(f"{place}: ")
                found.append(Unread(reason, name, day, row[3] if row else "", place, detail))
                break
    for name, day, rcept_no, label, period_type, end_date, fs_div in repo.unlinked_facts(stock_code):
        basis = "연결" if fs_div == "CFS" else "별도"
        detail = f"{basis} {label} {period_type} {end_date}"
        found.append(Unread(NOT_LINKED, name, day, "", rcept_no, detail))
    return found
