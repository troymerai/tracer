"""평가 문항 100개가 설계표를 따르고, 채점할 때 어떤 라벨을 쓰는지 본다."""

import csv
import json
from collections import Counter

import pytest

from eval import score
from eval.labels import freeze
from eval.labels.first import ALL_DIFFER, CHECK, CONFLICT, DOUBT, UNSURE, pick
from eval.labels.plan import HERE, make_plan
from tracer.app.labels import SETS, ItemSet, load_items
from tracer.pipeline.verdict import AGREES, DIFFERENT, NO_EVIDENCE, OPPOSITE, UNKNOWN
from tracer.store.repo import Repo


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def test_plan_repeats_and_items_follow_it():
    companies = [
        r for r in read(HERE.parent / "companies" / "candidates.csv")
        if not r["use"].startswith("예비")
    ]
    plan = read(HERE / "eval100_plan.csv")
    assert make_plan(companies) == plan
    assert Counter(r["want"] for r in plan) == {
        "공시와 일치": 38, "숫자가 다름": 18, "공시와 반대": 18, "공시에 근거 없음": 12,
        "공시로 확인할 수 없음": 7, "의견": 7,
    }
    items = load_items(SETS["eval100"].items)
    assert [(i.id, i.stock_code) for i in items] == [(r["id"], r["stock_code"]) for r in plan]
    assert all(r["name"] in i.sentence for i, r in zip(items, plan, strict=True))
    assert len({i.sentence for i in items}) == 100


def test_items_did_not_change_after_freezing():
    for name, files in freeze.FILES.items():
        saved = json.loads(freeze.frozen(name).read_text(encoding="utf-8"))["sha256"]
        assert saved.keys() == files.keys()
        for what, path in files.items():
            if what != "Claude 라벨":  # data에 있어 없을 수 있다
                assert freeze.fingerprint(path) == saved[what]


@pytest.fixture
def small_set(tmp_path, monkeypatch):
    items = tmp_path / "items.json"
    rows = [{"id": i, "stock_code": "1", "as_of": "20261229", "sentence": i} for i in ("E001", "E002")]
    items.write_text(json.dumps(rows), encoding="utf-8")
    drafts = tmp_path / "ai.json"
    labels = [{"id": r["id"], "verdict": AGREES, "evidence": []} for r in rows]
    drafts.write_text(json.dumps({"labels": labels}), encoding="utf-8")
    monkeypatch.setattr(score, "DATA_DIR", tmp_path)
    monkeypatch.setattr(score, "changed", lambda name: [])
    return ItemSet("시험", items, drafts, tmp_path, frozen="시험")


def test_confirmed_answer_wins_over_claude_label(tmp_path, small_set):
    repo = Repo(tmp_path / "tracer.db")
    repo.accept_draft("E002", score.LABELER, OPPOSITE, [], "")
    repo.close()
    gold, note = score.gold_labels(small_set, load_items(small_set.items))
    assert (gold["E001"]["verdict"], gold["E002"]["verdict"]) == (AGREES, OPPOSITE)
    assert "임시 점수" in note and "확정한 문항 1개" in note


def test_changed_labels_are_not_scored(small_set, monkeypatch):
    monkeypatch.setattr(score, "changed", lambda name: ["Claude 라벨"])
    with pytest.raises(SystemExit, match="Claude 라벨"):
        score.gold_labels(small_set, load_items(small_set.items))


def test_must_see_items_are_the_ones_that_question_the_label():
    def label(item, verdict, confidence="높음"):
        return {"id": item, "verdict": verdict, "confidence": confidence}

    labels = [
        label("a", AGREES), label("b", AGREES), label("c", DIFFERENT), label("d", UNKNOWN, "보통"),
        label("e", AGREES), label("f", AGREES),
    ]
    answers = {"a": OPPOSITE, "b": NO_EVIDENCE, "c": OPPOSITE, "d": UNKNOWN, "e": AGREES, "f": AGREES}
    found = pick(labels, [answers], {"f"})
    assert found == {"a": CONFLICT, "d": UNSURE, "e": CHECK, "f": DOUBT}
    # 모델 둘이 모두 놓친 문항은 라벨도 다시 본다
    assert pick(labels, [answers, answers], set())["b"] == ALL_DIFFER
