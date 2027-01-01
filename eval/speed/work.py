"""시간을 잴 일거리. 늘 같은 것을 재야 전과 후를 견줄 수 있다.

문장은 고칠 때 봐도 되는 연습 문장(tune60)과 채팅 연습 질문에서만 고른다.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from tracer.app.labels import LABELS
from tracer.config import DATA_DIR

QUESTIONS = Path(__file__).with_name("questions.json")  # 품질 채점의 연습 질문에서 골라 굳혀 둔 것
FETCHED = ["005180", "004310", "013580"]  # 새로 받아 볼 회사


# 시연 영상에 쓴 초안. 앞의 네 문장은 코드가 끝내고, 모델은 뒤의 두세 문장만 본다
SEVEN = """빙그레 3분기 실적 점검
빙그레의 2026년 3분기 연결 매출액은 4,563억 원이다. 같은 기간 영업이익률은 16.3%를 기록했다. 3분기 누적 매출액은 전년 같은 기간보다 감소했다.
2025년 연간 영업이익은 884억 원이었다. 회사는 미국과 중국, 베트남에 해외 법인을 두고 있다. 아이스크림 브랜드의 소비자 만족도는 국내 1위다. 내년에는 해외 매출이 실적을 이끌 것으로 본다."""


@dataclass(frozen=True)
class Draft:
    name: str
    stock_code: str
    as_of: str
    text: str


@dataclass(frozen=True)
class Question:
    kind: str  # "수치"는 코드가 바로 답하고, "글"은 모델이 공시를 읽고 답한다
    stock_code: str
    text: str


def drafts() -> list[Draft]:
    """빙그레 10문장(전에 24초로 잰 것)과 회사 세 곳의 20문장."""
    found = _twenty()
    return [_part(next(d for d in found if d.stock_code == "005180"), 0, 10), *found]


def short() -> list[Draft]:
    """7문장과, 20문장을 다섯씩 자른 것. 짧은 초안은 문장 하나가 끝나는 때를 정해 긴 초안과 따로 잰다."""
    found = _twenty()
    return [Draft("7문장 005180", "005180", found[0].as_of, SEVEN), *(_part(d, n, 5) for d in found for n in (0, 5))]


def _part(draft: Draft, start: int, count: int) -> Draft:
    lines = draft.text.split("\n")[start : start + count]
    return Draft(f"{count}문장 {draft.stock_code}", draft.stock_code, draft.as_of, "\n".join(lines))


def _twenty() -> list[Draft]:
    rows = json.loads((LABELS / "tune60.json").read_text(encoding="utf-8"))
    by: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        by.setdefault((row["stock_code"], row["as_of"]), []).append(row["sentence"])
    return [Draft(f"20문장 {code}", code, day, "\n".join(lines)) for (code, day), lines in by.items()]


def questions() -> list[tuple[Path, list[Question]]]:
    """(공시 폴더, 질문들). 폴더마다 서버를 따로 띄운다."""
    by: dict[str, list[Question]] = {}
    for q in json.loads(QUESTIONS.read_text(encoding="utf-8")):
        by.setdefault(q["folder"], []).append(Question(q["kind"], q["stock_code"], q["question"]))
    return [(DATA_DIR / folder, asked) for folder, asked in by.items()]
