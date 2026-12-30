"""화면이 돌려보낸 표와 그래프, 사진으로 붙은 표의 확인, 문장 수 제한."""

import pytest

from tests.test_app import site, wait  # noqa: F401
from tests.test_facts import repo  # noqa: F401
from tests.test_verify import searcher  # noqa: F401
from tracer.app import server
from tracer.app.forms import TableForm, marked_lines
from tracer.pipeline.tables import DIFFERENT, FORECAST, SAME


def table(**more):
    return {
        "title": "표 1. 실적", "page": 1, "unit": "%", "head": ["3Q26", "4Q26E"],
        "rows": [{"label": "영업이익률", "cells": ["8.2", "9.0"]}, {"label": "영업이익률", "cells": ["-12.5", "9.0"]}],
        **more,
    }


def test_short_and_long_rows_are_fitted_to_the_head():
    rows = [{"label": "매출액", "cells": ["1"]}, {"label": "영업이익", "cells": ["1", "2", "3"]}]
    grid = TableForm(**table(rows=rows)).grid()
    assert [r.cells for r in grid.rows] == [["1", ""], ["1", "2"]]


def test_a_deleted_line_is_not_compared():
    text = "실적이 좋다.\n[표 2] 실적\n[그래프 1] 매출\n[표 9] 없는 표"
    assert marked_lines(text, ["가", "나"], ["다"]) == {"[표 2] 실적": "나", "[그래프 1] 매출": "다"}


def order(code, text, **more):
    return {"company": code, "as_of": "2026-12-25", "model": "gpt-6-luna", "text": text, **more}


def test_table_is_compared_without_the_model(site):  # noqa: F811
    client, backend, code = site
    job = client.post("/api/verifications", json=order(code, "[표 1] 표 1. 실적", tables=[table()])).json()["id"]
    [piece] = [p for p in wait(client, job)["result"]["pieces"] if p.get("kind") == "table"]
    assert [[c["status"] for c in r["cells"]] for r in piece["rows"]] == [[DIFFERENT, FORECAST], [SAME, FORECAST]]
    assert piece["claims"][0]["verdict"] == "숫자가 다름" and piece["claims"][0]["sources"]
    assert backend.asked == []


@pytest.mark.parametrize("confirmed", [False, True])
def test_photo_table_waits_for_a_person(site, confirmed):  # noqa: F811
    client, _, code = site
    form = table(photo="사진", confirmed=confirmed)
    job = client.post("/api/verifications", json=order(code, "[표 1] 표 1. 실적", tables=[form])).json()["id"]
    [piece] = [p for p in wait(client, job)["result"]["pieces"] if p.get("kind") == "table"]
    assert bool(piece["claims"]) == confirmed
    assert any("확인하지 않아" in n for n in piece["notes"]) != confirmed


def test_too_many_sentences_are_refused_before_anything_is_sent(site, monkeypatch):  # noqa: F811
    client, backend, code = site
    monkeypatch.setattr(server, "MAX_SENTENCES", 2)
    answer = client.post("/api/verifications", json=order(code, "가는 늘었다. 나는 줄었다. 다는 같다."))
    assert answer.status_code == 400 and "2문장까지" in answer.json()["detail"]
    assert backend.asked == []
