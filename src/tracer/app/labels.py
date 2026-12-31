"""라벨 문항과 AI 초안을 읽고, 사람의 답과 견준다."""

import json
from dataclasses import dataclass
from pathlib import Path

from tracer.config import DATA_DIR

LABELS = Path(__file__).parents[3] / "eval" / "labels"
ITEMS = LABELS / "practice30.json"
AI_DRAFTS = DATA_DIR / "labels" / "practice30_ai.json"


@dataclass(frozen=True)
class Item:
    id: str
    stock_code: str
    as_of: str
    sentence: str


@dataclass(frozen=True)
class ItemSet:
    """문항 묶음. 사람의 답은 어느 묶음이든 평소 쓰는 data/tracer.db에 저장한다."""

    title: str
    items: Path
    ai_drafts: Path
    data_dir: Path  # 근거로 볼 공시가 든 폴더
    first: Path | None = None  # 먼저 볼 문항과 이유 {문항: 이유}
    frozen: str = ""  # 문장과 라벨을 굳혀 둔 이름. 달라졌으면 채점하지 않는다

    def must_see(self) -> dict[str, str]:
        if self.first is None or not self.first.exists():
            return {}
        return json.loads(self.first.read_text(encoding="utf-8"))


SETS = {
    "practice30": ItemSet("연습 30문항", ITEMS, AI_DRAFTS, DATA_DIR),
    "tune60": ItemSet(
        "고칠 때 본 60문항", LABELS / "tune60.json", DATA_DIR / "labels" / "tune60_ai.json", DATA_DIR
    ),
    "hold40": ItemSet(
        "따로 떼어 둔 40문항", LABELS / "hold40.json", DATA_DIR / "labels" / "hold40_ai.json", DATA_DIR
    ),
    "dev64": ItemSet(
        "새 회사 10곳 64문항", LABELS / "dev64.json", DATA_DIR / "labels" / "dev64_ai.json",
        DATA_DIR / "more25",
    ),
    "dev70": ItemSet(
        "같은 회사 10곳 70문항", LABELS / "dev70.json", DATA_DIR / "labels" / "dev70_ai.json",
        DATA_DIR / "more25",
    ),
    "dev60": ItemSet(
        "같은 회사 10곳 60문항", LABELS / "dev60.json", DATA_DIR / "labels" / "dev60_ai.json",
        DATA_DIR / "more25",
    ),
    "dev79": ItemSet(
        "더 뽑은 회사 10곳 79문항", LABELS / "dev79.json", DATA_DIR / "labels" / "dev79_ai.json",
        DATA_DIR / "more10",
    ),
    "dev42": ItemSet(
        "같은 회사 10곳 42문항", LABELS / "dev42.json", DATA_DIR / "labels" / "dev42_ai.json",
        DATA_DIR / "more10",
    ),
    "dev40": ItemSet(
        "먼저 뽑은 회사 10곳 40문항", LABELS / "dev40.json", DATA_DIR / "labels" / "dev40_ai.json",
        DATA_DIR / "more25",
    ),
    "dev86": ItemSet(
        "세 번째로 뽑은 회사 10곳 86문항", LABELS / "dev86.json",
        DATA_DIR / "labels" / "dev86_ai.json", DATA_DIR / "more20",
    ),
    "dev85": ItemSet(
        "네 번째로 뽑은 회사 10곳 85문항", LABELS / "dev85.json",
        DATA_DIR / "labels" / "dev85_ai.json", DATA_DIR / "more30",
    ),
    "dev84": ItemSet(
        "다섯 번째로 뽑은 회사 10곳 84문항", LABELS / "dev84.json",
        DATA_DIR / "labels" / "dev84_ai.json", DATA_DIR / "more40",
    ),
    "dev109": ItemSet(
        "여섯 번째로 뽑은 회사 10곳 109문항", LABELS / "dev109.json",
        DATA_DIR / "labels" / "dev109_ai.json", DATA_DIR / "more50",
    ),
    "dev121": ItemSet(
        "일곱 번째로 뽑은 회사 10곳 121문항", LABELS / "dev121.json",
        DATA_DIR / "labels" / "dev121_ai.json", DATA_DIR / "more60",
    ),
    "dev125": ItemSet(
        "여덟 번째로 뽑은 회사 10곳 125문항", LABELS / "dev125.json",
        DATA_DIR / "labels" / "dev125_ai.json", DATA_DIR / "more70",
    ),
    "dev139": ItemSet(
        "아홉 번째로 뽑은 회사 10곳 139문항", LABELS / "dev139.json",
        DATA_DIR / "labels" / "dev139_ai.json", DATA_DIR / "more80",
    ),
    "dev128": ItemSet(
        "열 번째로 뽑은 회사 10곳 128문항", LABELS / "dev128.json",
        DATA_DIR / "labels" / "dev128_ai.json", DATA_DIR / "more90",
    ),
    "dev141": ItemSet(
        "열한 번째로 뽑은 회사 10곳 141문항", LABELS / "dev141.json",
        DATA_DIR / "labels" / "dev141_ai.json", DATA_DIR / "more100",
    ),
    "dev129": ItemSet(
        "열두 번째로 뽑은 회사 10곳 129문항", LABELS / "dev129.json",
        DATA_DIR / "labels" / "dev129_ai.json", DATA_DIR / "more110",
    ),
    "confirm102": ItemSet(
        "마지막 확인용 15곳 102문항", LABELS / "confirm102.json",
        DATA_DIR / "labels" / "confirm102_ai.json", DATA_DIR / "more25", frozen="confirm102",
    ),
    "eval100": ItemSet(
        "평가 100문항", LABELS / "eval100.json", DATA_DIR / "labels" / "eval100_ai.json",
        DATA_DIR / "eval30", DATA_DIR / "labels" / "eval100_first.json", frozen="eval100",
    ),
}


def load_items(path: Path = ITEMS) -> list[Item]:
    return [Item(**row) for row in json.loads(path.read_text(encoding="utf-8"))]


def load_ai_draft(item_id: str, saved: dict[str, dict], path: Path = AI_DRAFTS) -> dict | None:
    """사람이 첫 답을 저장한 문항만 AI 초안을 준다."""
    if item_id not in saved:
        return None
    rows = json.loads(path.read_text(encoding="utf-8"))["labels"]
    return next(row for row in rows if row["id"] == item_id)


def agreement(saved: dict[str, dict], path: Path = AI_DRAFTS) -> tuple[int, int]:
    """(AI 답을 보기 전 판정이 AI와 같은 문항 수, 가리고 푼 문항 수)"""
    drafts = [load_ai_draft(item, saved, path) for item in saved if saved[item]["first"]]
    same = sum(d["verdict"] == saved[d["id"]]["first"] for d in drafts)
    return same, len(drafts)
