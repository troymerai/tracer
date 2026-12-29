"""평가 문항, 라벨, 공시 묶음의 지문을 남겨 채점한 뒤에 바뀌지 않았는지 본다.

uv run python -m eval.labels.freeze eval100            처음 고정하기. 이미 고정했으면 거절한다
uv run python -m eval.labels.freeze confirm102 --check    그대로인지 보기
"""

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

from tracer.config import DATA_DIR

HERE = Path(__file__).parent
FILES = {
    "eval100": {
        "설계표": HERE / "eval100_plan.csv",
        "문장": HERE / "eval100.json",
        "Claude 라벨": DATA_DIR / "labels" / "eval100_ai.json",
        "공시 묶음": HERE.parent / "companies" / "bundle_filings.csv",
        "라벨 기준": HERE / "criteria.md",
    },
    "confirm102": {
        "문장": HERE / "confirm102.json",
        "Claude 라벨": DATA_DIR / "labels" / "confirm102_ai.json",
        "회사 목록": HERE.parent / "companies" / "more25.csv",
        "라벨 기준": HERE / "criteria.md",
    },
}


def frozen(name: str) -> Path:
    return HERE / f"{name}_frozen.json"


def fingerprint(path: Path) -> str:
    """줄바꿈은 git이 바꿀 수 있어 하나로 맞춘 뒤에 센다."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def prints(name: str) -> dict[str, str]:
    return {what: fingerprint(path) for what, path in FILES[name].items()}


def changed(name: str) -> list[str]:
    """고정한 뒤에 바뀐 것. 고정하지 않았으면 모두 바뀐 것으로 본다."""
    path = frozen(name)
    saved = json.loads(path.read_text(encoding="utf-8"))["sha256"] if path.exists() else {}
    return [what for what, value in prints(name).items() if saved.get(what) != value]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("name", choices=FILES)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        found = changed(args.name)
        print("바뀐 것: " + ", ".join(found) if found else "고정한 그대로입니다")
        return 1 if found else 0
    with frozen(args.name).open("x", encoding="utf-8", newline="\n") as file:
        when = datetime.now().astimezone().isoformat(timespec="seconds")
        json.dump({"frozen_at": when, "sha256": prints(args.name)}, file, ensure_ascii=False, indent=1)
    print(f"{when}에 고정했습니다")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
