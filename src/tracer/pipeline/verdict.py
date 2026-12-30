"""최종 판정 규칙. 위에서부터 처음 맞는 줄을 쓴다."""

from dataclasses import dataclass

SOURCED = "다른 출처"
UNKNOWN = "공시로 확인할 수 없음"
DIFFERENT = "숫자가 다름"
OPPOSITE = "공시와 반대"
NO_EVIDENCE = "공시에 근거 없음"
AGREES = "공시와 일치"
OPINION = "의견"  # 대조하지 않는다
OUT_OF_SCOPE = "확인 대상 아님"  # 전망, 주가, 투자의견. 대조하지 않는다


@dataclass(frozen=True)
class Findings:
    source: str = ""  # 사용자가 지정한 공시 밖 출처
    unknown_reason: str = ""  # 범위 밖, 읽기 실패, 기간 불명
    number: str = ""  # 일치, 다름
    judgement: str = ""  # 지지, 모순, 불충분


def decide(found: Findings) -> str:
    if found.source:
        return SOURCED
    if found.unknown_reason:
        return UNKNOWN
    if found.number == "다름":
        return DIFFERENT
    if found.judgement == "모순":
        return OPPOSITE
    if found.number == "일치" or found.judgement == "지지":
        return AGREES
    return NO_EVIDENCE
