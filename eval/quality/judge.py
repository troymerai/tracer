"""AI 채점관. 답이 물은 것에 맞는지, 빠진 것이 없는지, 적은 내용이 출처에 있는지 0, 1, 2점으로 매긴다.

판정이나 숫자처럼 정답이 정해진 것은 code_score.py가 채점한다. OpenAI로 보내는 것은 공개된 공시와
시험 문장, Tracer의 답뿐이다. 증권사 보고서에서 나온 글은 이 파일로 넘기지 않는다.
"""

import hashlib
import random
import re
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from tracer.llm.client import LLMClient, LLMError

PROMPT = "../../../../eval/quality/judge"  # client가 프롬프트 폴더를 기준으로 찾는다
REPEATS = 3
REPEATED_ITEMS = 60
CRITERIA = {"fit": "질문", "complete": "빠짐", "grounded": "출처"}
_RUBRIC = {
    "채팅": {
        "fit": (
            "질문: 물은 것에 답했나",
            "2점: 물은 것에 바로 답했다. 1점: 물은 것과 관련은 있지만 묻지 않은 것을 주로 말했거나, 기간이나 대상이 조금 다르다."
            " 0점: 다른 것을 답했다.",
        ),
        "complete": (
            "빠짐: 물은 것을 다 답했나",
            "2점: 물은 것에 모두 답했다. 묻지 않은 것은 없어도 된다. 1점: 물은 것 가운데 일부가 빠졌거나, 출처에 있는 중요한 조건이"
            " 빠져 오해할 수 있다. 0점: 가장 중요한 내용이 빠졌다.",
        ),
        "grounded": (
            "출처: 답의 내용이 출처에 있나",
            "2점: 답에 적은 내용이 모두 출처에 있다. 1점: 중요한 내용은 있지만 출처에 없는 말이 섞였다. 0점: 중요한 내용이 출처에"
            " 없거나 출처와 다르다.",
        ),
    },
    "문장": {
        "fit": (
            "질문: 설명이 이 문장이 말한 것을 다루나",
            "2점: 문장이 말한 바로 그 내용을 확인했다. 1점: 비슷하지만 대상, 기간, 기준이 조금 다른 것을 확인했다. 0점: 다른 것을 확인했다.",
        ),
        "complete": (
            "빠짐: 문장이 말한 것을 다 확인했나",
            "2점: 확인할 내용을 모두 다뤘다. 1점: 일부를 확인하지 않고 지나갔다. 0점: 가장 중요한 내용을 확인하지 않았다.",
        ),
        "grounded": (
            "출처: 판정과 설명이 출처와 맞나",
            "2점: 판정과 설명이 모두 출처와 맞는다. 1점: 판정은 맞지만 설명에 출처에 없는 말이 있다. 0점: 판정이나 설명이 출처와 다르다.",
        ),
    },
}


class Score(BaseModel):
    model_config = ConfigDict(extra="forbid")
    why: str
    quote: str
    score: Literal[0, 1, 2]


class Grade(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fit: Score
    complete: Score
    grounded: Score


class GradeBackwards(BaseModel):
    """항목 순서를 바꿔 물을 때 쓴다."""

    model_config = ConfigDict(extra="forbid")
    grounded: Score
    complete: Score
    fit: Score


def mark(row: dict) -> str:
    """무엇을 어떤 기준으로 채점했는지. 답이나 기준이 바뀌면 달라져, 예전 점수를 새 답의 점수로 쓰지 않게 한다."""
    rules = Path(__file__).with_name("judge.md").read_text(encoding="utf-8")
    return hashlib.sha256(f"{rules}\n{question_for(row)}".encode()).hexdigest()[:16]


def can_judge(row: dict) -> bool:
    """AI가 채점할 답인지. 계산으로 나온 답과 모른다고 한 답은 코드가 채점한다."""
    if row.get("by_people"):
        return True
    if not row["sources"] or row["code"].get("declined"):
        return False
    if row["type"] == "채팅":
        return row["kind"] == "글"
    return row["got"] in ("공시와 일치", "공시와 반대", "숫자가 다름")


def question_for(row: dict, backwards: bool = False) -> str:
    rubric = [f"- {key}. {title}\n  {points}" for key, (title, points) in _RUBRIC[row["type"]].items()]
    sources = "\n\n".join(f"({i}) {s['place']}\n{s['text']}" for i, s in enumerate(row["sources"], 1))
    asked, told = ("질문", "답") if row["type"] == "채팅" else ("사용자의 초안에 있던 문장", "프로그램의 판정과 설명")
    parts = [f"## {asked}\n{row['ask']}", f"## {told}\n{row['answer']}"]
    # 회사 이름을 적어 주지 않으면 출처가 그 회사의 것인지 모르겠다고 점수를 깎는다
    source = f"## 출처 (모두 {row['company']}의 공시)\n{sources}"
    blocks = [source, *parts] if not backwards else [*parts, source]
    order = rubric if not backwards else rubric[::-1]
    return "\n\n".join([*blocks, "## 채점 항목\n" + "\n".join(order)])


def grade(llm: LLMClient, row: dict, sample: int = 0, backwards: bool = False) -> dict:
    """{항목: {score, why, quote}}. 출처가 맞다고 하면 옮긴 구절이 정말 있는지 확인하고, 없으면 한 번 다시 묻는다."""
    source = "\n".join(f"{s['place']} {s['text']}" for s in row["sources"])

    def check(answer: BaseModel) -> str:
        # 나머지 두 항목의 quote는 까닭을 읽을 때만 쓴다. 질문이나 답의 말을 섞어 적는 일이 많다
        said = answer.grounded
        if said.score < 2:
            return ""
        if not said.quote.strip():
            return "grounded가 2점이면 quote에 출처의 구절을 옮겨야 한다"
        if not quoted(said.quote, source):
            return "grounded의 quote가 출처에 그대로 있지 않다"
        return ""

    kind = GradeBackwards if backwards else Grade
    return llm.ask(PROMPT, question_for(row, backwards), kind, check, sample).model_dump()


def grade_all(llm: LLMClient, rows: list[dict], together: int = 6, report: Callable[[str], None] = print) -> list[dict]:
    """답마다 한 번, 그중 일부는 세 번 더 묻고 순서를 바꿔서도 묻는다."""
    rows = [r for r in rows if can_judge(r)]
    now = [r for r in rows if not r.get("by_people")]
    again = random.Random(0).sample(now, min(REPEATED_ITEMS, len(now)))
    jobs = [(r, 0, False) for r in rows]
    jobs += [(r, n, False) for r in again for n in range(1, REPEATS + 1)]
    jobs += [(r, 0, True) for r in again]

    def one(job):
        row, sample, backwards = job
        try:
            return grade(llm, row, sample, backwards)
        except LLMError as error:
            return {"problem": str(error)}

    found = defaultdict(dict)
    with ThreadPoolExecutor(together) as pool:
        for done, ((row, sample, backwards), got) in enumerate(zip(jobs, pool.map(one, jobs), strict=True), 1):
            found[mark(row)]["순서 바꿈" if backwards else f"{sample}"] = got
            if done % 50 == 0:
                report(f"{done}/{len(jobs)}번 채점함")
    return [{"id": r["id"], "of": mark(r), "spoiled": r.get("spoiled", ""), "grades": found[mark(r)]} for r in rows]


def scores(graded: dict) -> dict[str, int] | None:
    first = graded["grades"]["0"]
    return None if "problem" in first else {key: first[key]["score"] for key in CRITERIA}


def steadiness(graded: list[dict]) -> dict:
    """같은 것을 다시 물었을 때와 순서를 바꿨을 때 점수가 그대로인 비율."""
    same = defaultdict(lambda: [0, 0])
    for item in graded:
        first = item["grades"]["0"]
        for name, other in item["grades"].items():
            if name == "0" or "problem" in first or "problem" in other:
                continue
            kind = "순서 바꿈" if name == "순서 바꿈" else "다시 물음"
            for key in CRITERIA:
                same[kind, key][0] += first[key]["score"] == other[key]["score"]
                same[kind, key][1] += 1
    return {f"{kind} {CRITERIA[key]}": tuple(v) for (kind, key), v in same.items()}


def quoted(quote: str, source: str) -> bool:
    """옮긴 구절이 출처에 있는지. 표의 한 줄에서 필요한 칸만 옮기거나 여러 줄을 이어 적은 것도 받는다.

    출처의 표는 "[직원 > 남] 합계 = 94; 평균근속연수 = 8.5"처럼 한 줄에 한 행이다. 칸을 골라 옮겼으면
    줄 이름과 칸이 모두 같은 행에 있어야 한다.
    """
    lines = [_bare(line) for line in source.split("\n")]
    whole = "".join(lines)
    for part in re.split(r"…|\.\.\.(?!\s*[^\[\];]*=)|\n|\s/\s|(?=\[[^\]]*\])", quote):
        cells = [bare for cell in re.split(r"\.\.\.|;|(?<=\])", part) if (bare := _bare(cell))]
        if _bare(part) not in whole and not any(all(cell in line for cell in cells) for line in lines):
            return False
    return True


def _bare(text: str) -> str:
    return re.sub(r"[^가-힣A-Za-z0-9]", "", text)
