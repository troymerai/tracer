"""문제와 정답의 지문을 남긴다. 고정한 뒤에 바뀌면 재지도 채점하지도 않는다.

uv run python -m eval.random20.freeze            처음 고정하기. 이미 고정했으면 거절한다
uv run python -m eval.random20.freeze --check    그대로인지 보기
"""

import json
import sys
from datetime import datetime

from eval.labels.freeze import fingerprint
from eval.random20.draw import HERE
from tracer.config import DATA_DIR

GOLD = DATA_DIR / "labels" / "random20_ai.json"
FILES = {
    "규칙": HERE / "README.md", "뽑은 차례": HERE / "order.json", "회사": HERE / "companies.csv",
    "뽑은 자리": HERE / "slots.json", "초안": HERE / "drafts.json", "질문": HERE / "questions.json", "정답": GOLD,
    "사람이 확인할 문장": HERE / "check30.json",
}
FROZEN = HERE / "frozen.json"


def changed() -> list[str]:
    saved = json.loads(FROZEN.read_text(encoding="utf-8"))["sha256"] if FROZEN.exists() else {}
    return [what for what, path in FILES.items() if not path.exists() or saved.get(what) != fingerprint(path)]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if "--check" in sys.argv:
        found = changed()
        print("바뀐 것: " + ", ".join(found) if found else "고정한 그대로입니다")
        sys.exit(bool(found))
    with FROZEN.open("x", encoding="utf-8", newline="\n") as file:
        when = datetime.now().astimezone().isoformat(timespec="seconds")
        prints = {what: fingerprint(path) for what, path in FILES.items()}
        json.dump({"frozen_at": when, "sha256": prints}, file, ensure_ascii=False, indent=1)
    print(f"{when}에 고정했습니다")
