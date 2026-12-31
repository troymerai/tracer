"""품질 채점. 모델은 부르지 않는다."""

import json
import random
from collections import Counter

import pytest

from eval.quality import answers, code_score, human, judge, report, spoil
from eval.quality.reports import changed
from tests.test_verify import FakeBackend, chunk
from tracer.llm.client import LLMClient, LLMError

CHUNKS = {
    "a#t-1": [chunk("a#t-1", "직원 수 | 291명 | 평균 근속연수 | 6.4년")],
    "a#t-2": [chunk("a#t-2", "공장은 청주에 있다."), chunk("a#t-2", "공장의 면적은 45,900㎡이다.")],
}


def row(number=1, **fields):
    return {
        "id": f"A{number:02}", "type": "채팅", "kind": "글", "company": "엠플러스", "ask": "직원은 몇 명이야?",
        "answer": "직원은 291명이고 평균 6.4년 일했습니다.", "text": "직원은 291명이고 평균 6.4년 일했습니다.",
        "passages": False, "evidence": ["a#t-1"], "code": {"right": True, "declined": False, "found": True, "content": True},
        "sources": [{"span": "a#t-1", "place": "직원 현황", "text": CHUNKS["a#t-1"][0].text}], **fields,
    }


def score(quote="직원 수 | 291명", number=2):
    return {"why": "그렇다", "quote": quote, "score": number}


def grades(quote="직원 수 | 291명", *numbers):
    fit, complete, grounded = numbers or (2, 2, 2)
    return {"fit": score(quote, fit), "complete": score(quote, complete), "grounded": score(quote, grounded)}


def test_numbers_are_scored_with_the_period_and_the_basis():
    job = {"kind": "수치", "value": 35917170806, "unit": "원", "when": "3분기", "basis": "연결", "evidence": ["20261113001108#t-1"]}
    said = {"text": "2026년 3분기 연결 매출액은 359억 원입니다.", "answer": "", "passages": False, "evidence": ["20261113001108#t-9"]}
    assert code_score.question(job, said, CHUNKS)["right"]
    for text in ("2026년 3분기 연결 매출액은 395억 원입니다.", "2026년 2분기 연결 매출액은 359억 원입니다.", "2026년 3분기 매출액은 359억 원입니다."):
        assert not code_score.question(job, said | {"text": text}, CHUNKS)["right"]
    older = said | {"evidence": ["20250101000001#t-1"]}
    assert not code_score.question(job, older, CHUNKS)["found"]


def test_saying_nothing_was_found_is_right_only_when_nothing_is_there():
    said = row(text="공시에서 찾지 못했습니다.", answer="공시에서 찾지 못했습니다.")
    job = {"question": "직원은?", "want": ["291"], "evidence": ["a#t-1"]}
    assert code_score.question(job | {"kind": "없음"}, said, CHUNKS)["right"]
    assert code_score.question(job | {"kind": "글"}, said, CHUNKS) == {"declined": True, "right": False}


def test_right_answer_with_the_wrong_source_is_seen():
    job = {"question": "직원은 몇 명이야?", "kind": "글", "want": ["291"], "evidence": ["a#t-1"]}
    good = code_score.question(job, row(), CHUNKS)
    assert (good["right"], good["found"], good["content"], good["loose"]) == (True, True, True, [])
    other = row(evidence=["a#t-2"], sources=[{"span": "a#t-2", "place": "", "text": CHUNKS["a#t-2"][0].text}])
    bad = code_score.question(job, other, CHUNKS)
    assert (bad["right"], bad["found"], bad["content"]) == (True, False, False) and bad["loose"]


def test_the_piece_that_was_used_is_shown():
    [source] = answers.shown_sources(["a#t-2"], CHUNKS, "공장 면적은 45,900㎡입니다.")
    assert "45,900" in source["text"]
    job = {"question": "면적은?", "kind": "글", "want": ["45,?900"], "evidence": ["a#t-1"]}
    said = row(text="면적은 45,900㎡입니다.", evidence=["a#t-2"], sources=[source])
    assert code_score.question(job, said, CHUNKS)["content"]


def test_quote_must_be_in_the_source():
    backend = FakeBackend(grades("직원은 500명"), grades())
    assert judge.grade(LLMClient(backend), row())["fit"]["score"] == 2
    assert "출처에 그대로 있지 않다" in backend.asked[1]
    with pytest.raises(LLMError):
        judge.grade(LLMClient(FakeBackend(grades("없는 말"), grades("없는 말"))), row())


def test_only_the_quote_for_a_right_source_is_checked():
    asked = grades() | {"fit": score("직원은 몇 명이야?")}
    assert judge.grade(LLMClient(FakeBackend(asked)), row())["fit"]["score"] == 2
    asked = grades() | {"grounded": score("출처에 없는 말", 0)}
    assert judge.grade(LLMClient(FakeBackend(asked)), row())["grounded"]["score"] == 0


TABLE = "[관리직 > 남] 직원 수 = 94; 평균 근속연수 = 8.5; 비고 = -\n[관리직 > 여] 직원 수 = 20; 평균 근속연수 = 7.2; 비고 = -\n공장은 청주에 있다."


@pytest.mark.parametrize(
    ("quote", "there"),
    [
        ("[관리직 > 남] 직원 수 = 94; 평균 근속연수 = 8.5", True),
        ("[관리직 > 남] ... 평균 근속연수 = 8.5", True),
        ("[관리직 > 남] 평균 근속연수 = 8.5; [관리직 > 여] 평균 근속연수 = 7.2", True),
        ("[관리직 > 여] 평균 근속연수 = 7.2\n공장은 청주에 있다", True),
        ("직원 수 = 94; 비고 = -", True),
        ("[관리직 > 남] 평균 근속연수 = 7.2", False),
        ("직원 수 = 94; 평균 근속연수 = 7.2", False),
        ("[관리직 > 남] 직원 수 = 94; 공장은 부산에 있다", False),
    ],
)
def test_cells_may_be_picked_from_one_line_of_a_table(quote, there):
    assert judge.quoted(quote, TABLE) == there


def test_order_is_turned_around():
    first, second = judge.question_for(row()), judge.question_for(row(), backwards=True)
    assert first.index("## 출처") < first.index("## 답") and second.index("## 출처") > second.index("## 답")
    assert first.index("- fit") < first.index("- grounded") and second.index("- fit") > second.index("- grounded")


def test_only_answers_in_words_go_to_the_judge():
    assert judge.can_judge(row())
    assert not judge.can_judge(row(kind="수치"))
    assert not judge.can_judge(row(sources=[]))
    assert not judge.can_judge(row(code={"right": False, "declined": True}))


def test_spoiled_answers_differ_from_the_original(monkeypatch, tmp_path):
    monkeypatch.setattr(spoil, "DROPPED", tmp_path / "none.json")
    rows = [row(n, evidence=[f"a#t-{n}"], answer=f"직원은 {n + 100}명입니다.") for n in range(1, 60)]
    found = spoil.spoil(rows)
    assert Counter(r["spoiled"] for r in found) == {"숫자 바꿈": 15, "없는 말 덧붙임": 15, "다른 질문의 답": 15}
    before = {r["id"]: r["answer"] for r in rows}
    assert all(r["answer"] != before[r["id"].partition("~")[0]] for r in found)
    assert len({r["id"].partition("~")[0] for r in found}) == 45


def test_spoiled_answers_stay_when_another_answer_changes(monkeypatch, tmp_path):
    monkeypatch.setattr(spoil, "DROPPED", tmp_path / "none.json")
    monkeypatch.setattr(spoil, "KEPT", tmp_path / "spoiled.json")
    rows = [row(n, evidence=[f"a#t-{n}"], answer=f"직원은 {n + 100}명입니다.") for n in range(1, 60)]
    first = spoil.with_spoiled(rows)
    spoil.keep(first)
    made = {r["id"]: r["answer"] for r in first if r.get("spoiled")}
    gone = next(iter(made)).partition("~")[0]
    wrong = next(r["id"] for r in rows if not any(i.startswith(r["id"] + "~") for i in made))
    later = [r | {"answer": "직원은 7명입니다."} if r["id"] == gone else r | {"code": {"right": False}} if r["id"] == wrong else r for r in rows]
    again = {r["id"]: r["answer"] for r in spoil.with_spoiled(later) if r.get("spoiled")}
    assert len(again) == len(made) and {i for i in made if again.get(i) != made[i]} == {i for i in made if i.partition("~")[0] == gone}


def test_changed_number_is_far_from_the_old_one():
    dice = random.Random(0)
    for text in ("1,234", "-45", "12.5%", "7", "88"):
        new = changed(text, dice)
        assert new != text and len(new) == len(text)


def test_kappa_takes_away_chance():
    assert human.kappa([(2, 2), (0, 0), (1, 1)]) == 1
    assert human.kappa([(2, 0), (0, 2)]) == -1
    assert human.kappa([(2, 2), (2, 2)]) is None


def test_people_are_compared_with_the_judge(monkeypatch, tmp_path):
    monkeypatch.setattr(human, "SAVED", tmp_path / "human.json")
    monkeypatch.setattr(human, "ITEMS", tmp_path / "items.json")
    human.SAVED.write_text('{"A01": {"fit": 2, "complete": 1, "grounded": 0}}', encoding="utf-8")
    other = row(2, ask="평균 몇 년 일했어?")
    human.ITEMS.write_text(json.dumps([row(1), other]), encoding="utf-8")
    found = human.compare([
        {"id": "A01", "of": judge.mark(row(1)), "grades": {"0": grades("", 2, 1, 1)}},
        {"id": "A02", "of": judge.mark(other), "grades": {"0": grades()}},
    ])
    assert (found["질문"]["same"], found["빠짐"]["same"], found["출처"]["same"]) == (1, 1, 0)
    assert (found["출처"]["low"], found["출처"]["low_too"]) == (1, 1)


def test_scores_of_an_older_answer_are_not_used(monkeypatch, tmp_path):
    monkeypatch.setattr(human, "SAVED", tmp_path / "human.json")
    monkeypatch.setattr(human, "ITEMS", tmp_path / "items.json")
    human.SAVED.write_text('{"A01": {"fit": 2, "complete": 2, "grounded": 2}}', encoding="utf-8")
    human.ITEMS.write_text(json.dumps([row(1)]), encoding="utf-8")
    new = row(1, answer="직원은 600명입니다.")
    assert human.compare([{"id": "A01", "of": judge.mark(new), "grades": {"0": grades()}}]) == {}
    assert human.changed_since([row(1)]) == []
    [seen] = human.changed_since([new])  # 사람이 본 답을 AI에게도 그대로 준다
    assert seen["answer"] == row(1)["answer"] and judge.can_judge(seen)


def test_report_is_written_without_the_words_of_the_reports(monkeypatch, tmp_path):
    monkeypatch.setattr(report, "RESULT", tmp_path / "quality.md")
    monkeypatch.setattr(human, "SAVED", tmp_path / "none.json")
    monkeypatch.setattr(human, "ITEMS", tmp_path / "none.json")
    monkeypatch.setattr(spoil, "spoil", lambda rows: [])
    graded = [{"id": "A01", "of": judge.mark(row()), "spoiled": "", "grades": {"0": grades(), "1": grades(), "순서 바꿈": grades("", 1, 2, 2)}}]
    counts = {"표 같음": 2, "표 같음 맞음": 2}
    saved = {
        "answers": [row()], "gpt": graded, "gemma": None,
        "reports": {"made": {"counts": counts, "wrong": []}, "said_wrong": {},
                    "changed": {"a": {"changed": 2, "before": {"같음": 5}, "after": {"다름": 2}}}},
    }
    text = report.write(saved).read_text(encoding="utf-8")
    assert "| 만든 보고서: 표의 맞는 칸을 맞다고 함 | 2/2 (100%) |" in text
    assert "| GPT (gpt-6-luna) | 질문 | 1/1 (100%) | 0 | 0 | 1/1 (100%) | 0/1 (0%) |" in text
    assert "아직 사람이 채점하지 않았다" in text and "아직 다시 채점하지 않은" not in text
    saved["answers"] = [row(answer="직원은 600명입니다.")]
    text = report.write(saved).read_text(encoding="utf-8")
    assert "| GPT (gpt-6-luna) |" not in text and "아직 다시 채점하지 않은 답이 있어 그 점수는 뺐다: GPT" in text
