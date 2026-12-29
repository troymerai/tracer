import json
import sqlite3

import pytest

from tracer.app.labels import agreement, load_ai_draft, load_items
from tracer.pipeline.verdict import AGREES, OPPOSITE
from tracer.store.repo import Repo


@pytest.fixture
def drafts(tmp_path):
    path = tmp_path / "ai.json"
    rows = [{"id": "P01", "verdict": AGREES}, {"id": "P02", "verdict": OPPOSITE}]
    path.write_text(json.dumps({"labels": rows}), encoding="utf-8")
    return path


def test_ai_draft_is_hidden_until_first_answer(tmp_path, drafts):
    repo = Repo(tmp_path / "t.db")
    assert load_ai_draft("P01", repo.labels("a"), drafts) is None
    repo.save_first_label("P01", "a", OPPOSITE, ["x#p-1"], 12.5, "")
    saved = repo.labels("a")
    assert load_ai_draft("P01", saved, drafts)["verdict"] == AGREES
    assert load_ai_draft("P02", saved, drafts) is None
    repo.close()


def test_first_answer_stays_after_confirming(tmp_path, drafts):
    repo = Repo(tmp_path / "t.db")
    repo.save_first_label("P01", "a", OPPOSITE, [], 1, "")
    repo.save_first_label("P02", "a", OPPOSITE, [], 1, "")
    repo.confirm_label("P01", "a", AGREES, ["x#p-1"], "표를 잘못 읽음")
    saved = repo.labels("a")
    assert (saved["P01"]["first"], saved["P01"]["verdict"]) == (OPPOSITE, AGREES)
    assert saved["P02"]["verdict"] is None
    assert agreement(saved, drafts) == (1, 2)
    with pytest.raises(sqlite3.IntegrityError):
        repo.save_first_label("P01", "a", AGREES, [], 1, "")
    repo.close()


def test_accepted_draft_is_not_counted_as_agreement(tmp_path, drafts):
    repo = Repo(tmp_path / "t.db")
    repo.accept_draft("P01", "a", AGREES, ["x#p-1"], "일괄 확정")
    saved = repo.labels("a")
    assert (saved["P01"]["first"], saved["P01"]["seconds"]) == (None, None)
    assert saved["P01"]["verdict"] == AGREES
    assert agreement(saved, drafts) == (0, 0)
    repo.close()


def test_practice_items_carry_no_answers():
    items = load_items()
    assert len({i.id for i in items}) == 30
