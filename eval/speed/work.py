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
    rows = json.loads((LABELS / "tune60.json").read_text(encoding="utf-8"))
    by: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        by.setdefault((row["stock_code"], row["as_of"]), []).append(row["sentence"])
    found = [Draft(f"20문장 {code}", code, day, "\n".join(lines)) for (code, day), lines in by.items()]
    ten = next(d for d in found if d.stock_code == "005180")
    return [Draft("10문장 005180", ten.stock_code, ten.as_of, "\n".join(ten.text.split("\n")[:10])), *found]


def questions() -> list[tuple[Path, list[Question]]]:
    """(공시 폴더, 질문들). 폴더마다 서버를 따로 띄운다."""
    by: dict[str, list[Question]] = {}
    for q in json.loads(QUESTIONS.read_text(encoding="utf-8")):
        by.setdefault(q["folder"], []).append(Question(q["kind"], q["stock_code"], q["question"]))
    return [(DATA_DIR / folder, asked) for folder, asked in by.items()]
