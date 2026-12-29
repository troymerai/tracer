"""평가 문항 100개의 설계표를 뽑는다. 회사 공시를 읽기 전에 정했고 규칙은 eval100.md에 있다.

uv run python -m eval.labels.plan
"""

import csv
import random
import sys
from collections import Counter
from pathlib import Path

from eval.companies.choose import save

HERE = Path(__file__).parent
SEED = 20261229
FIELDS = ("id", "stock_code", "name", "want", "topic", "mistake")

NUMBER_TOPICS = (
    "분기 3개월 금액", "누적 금액", "연간 금액", "전년 대비 증감률", "직전 분기 대비 증감률",
    "이익률이나 부채비율", "흑자나 적자", "자산, 부채, 자본", "별도 기준 금액", "원가나 판관비",
)
FACT_TOPICS = (
    "제품과 사업 내용", "매출 비중이나 수출", "생산능력과 가동률", "원재료", "주주와 지분율",
    "직원", "임원과 이사회", "종속회사와 계열사", "차입금과 사채, 증자", "배당과 자기주식",
    "소송, 보증, 담보", "수주, 계약, 고객", "연구개발과 특허", "그 밖의 재무 항목",
    "최근에 있었던 일",
)
MISTAKES = (
    "누적과 분기를 바꿔 씀", "전년이나 다른 분기 값을 씀", "연결과 별도를 바꿔 씀",
    "단위를 잘못 씀", "숫자를 잘못 옮김", "늘고 준 방향이 반대", "다른 항목의 값을 씀",
    "비교 대상이 틀림",
)
WANT = (  # 바라는 판정, 주제, 문항 수. 실제 라벨은 원문을 보고 단다.
    ("공시와 일치", NUMBER_TOPICS, 18),
    ("공시와 일치", FACT_TOPICS, 20),
    ("숫자가 다름", NUMBER_TOPICS, 18),
    ("공시와 반대", FACT_TOPICS, 18),
    ("공시에 근거 없음", FACT_TOPICS, 12),
    ("공시로 확인할 수 없음", ("오래된 기간", "오래된 기간", "대상이나 기간을 알 수 없음"), 7),
    ("의견", ("전망", "평가"), 7),
)


def cycle(rng: random.Random, values: tuple, count: int) -> list:
    """고루 섞이도록 한 바퀴씩 섞어 이어 붙인다."""
    found = []
    while len(found) < count:
        found += rng.sample(values, len(values))
    return found[:count]


def make_slots(rng: random.Random) -> list[dict]:
    slots = []
    for want, topics, count in WANT:
        mistakes = cycle(rng, MISTAKES, count) if want == "숫자가 다름" else [""] * count
        for topic, mistake in zip(cycle(rng, topics, count), mistakes, strict=True):
            slots.append({"want": want, "topic": topic, "mistake": mistake})
    return slots


def balanced(slots: list[dict]) -> bool:
    """한 회사 안에서 주제가 겹치지 않고, 맞는 문장과 그렇지 않은 문장이 하나 이상 있다."""
    right = sum(s["want"] == "공시와 일치" for s in slots)
    return len({s["topic"] for s in slots}) == len(slots) and 0 < right < len(slots)


def make_plan(companies: list[dict], seed: int = SEED) -> list[dict]:
    rng = random.Random(seed)
    slots = make_slots(rng)
    four = set(rng.sample(range(len(companies)), len(slots) - 3 * len(companies)))
    sizes = [4 if i in four else 3 for i in range(len(companies))]
    rng.shuffle(slots)
    ends = [sum(sizes[: i + 1]) for i in range(len(sizes))]

    def broken() -> list[int]:
        return [i for i, end in enumerate(ends) if not balanced(slots[end - sizes[i] : end])]

    while bad := broken():  # 어긋난 회사의 문항 하나를 아무 문항과 바꾸고, 나빠지면 되돌린다
        i = rng.randrange(ends[bad[0]] - sizes[bad[0]], ends[bad[0]])
        j = rng.randrange(len(slots))
        slots[i], slots[j] = slots[j], slots[i]
        if len(broken()) > len(bad):
            slots[i], slots[j] = slots[j], slots[i]
    owners = [company for company, size in zip(companies, sizes, strict=True) for _ in range(size)]
    return [
        {"id": f"E{n:03d}", "stock_code": c["stock_code"], "name": c["name"], **slot}
        for n, (c, slot) in enumerate(zip(owners, slots, strict=True), 1)
    ]


def main() -> int:
    source = HERE.parent / "companies" / "candidates.csv"
    with source.open(encoding="utf-8-sig", newline="") as file:
        companies = [r for r in csv.DictReader(file) if not r["use"].startswith("예비")]
    rows = make_plan(companies)
    save(HERE / "eval100_plan.csv", rows, FIELDS)
    print(Counter(r["want"] for r in rows))
    for row in rows:
        print(*row.values())
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
