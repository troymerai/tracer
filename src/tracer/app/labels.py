"""라벨 문항과 AI 초안을 읽고, 사람의 답과 견준다."""

import json
from dataclasses import dataclass
from pathlib import Path

from tracer.config import DATA_DIR

ITEMS = Path(__file__).parents[3] / "eval" / "labels" / "practice30.json"
AI_DRAFTS = DATA_DIR / "labels" / "practice30_ai.json"


@dataclass(frozen=True)
class Item:
    id: str
    stock_code: str
    as_of: str
    sentence: str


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
