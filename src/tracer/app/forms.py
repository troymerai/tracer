"""화면과 주고받는 초안의 모양.

읽은 표와 그래프는 서버에 남기지 않는다. 화면이 들고 있다가 대조를 시작할 때 글과 함께 돌려보낸다.
"""

from dataclasses import asdict
from typing import Annotated

from pydantic import BaseModel, Field

from tracer.drafts.charts import Chart, Series
from tracer.drafts.grid import Grid, Row
from tracer.drafts.report import Draft, mark_of

Text = Annotated[str, Field(max_length=300)]


class RowForm(BaseModel):
    label: Text
    group: Text = ""
    level: int = Field(0, ge=-1, le=20)
    cells: list[Text] = Field(max_length=80)


class TableForm(BaseModel):
    title: Text
    page: int
    unit: Text = ""
    head: list[Text] = Field(max_length=80)
    corner: Text = ""
    rows: list[RowForm] = Field(max_length=300)
    photo: str = Field("", max_length=3_000_000)  # 사진에서 읽은 표면 그 그림. 돌려보낼 때는 "사진"
    confirmed: bool = False  # 사람이 사진과 견주어 보았다

    def grid(self) -> Grid:
        rows = [Row(r.label, r.group, r.level, _fit(r.cells, len(self.head))) for r in self.rows]
        return Grid(self.title, self.page, self.unit, self.head, rows, self.corner)


class SeriesForm(BaseModel):
    name: Text
    values: list[float | None] = Field(max_length=300)


class ChartForm(BaseModel):
    title: Text
    page: int
    units: list[Text] = Field([], max_length=10)
    scales: list[Text] = Field([], max_length=4)
    ticks: list[Text] = Field([], max_length=300)
    legend: list[Text] = Field([], max_length=100)
    printed: list[Text] = Field([], max_length=500)
    series: list[SeriesForm] = Field([], max_length=20)

    def chart(self) -> Chart:
        fields = self.model_dump() | {"series": [Series(s.name, s.values) for s in self.series]}
        return Chart(**fields)


def _fit(cells: list[str], count: int) -> list[str]:
    return (cells + [""] * count)[:count]


def draft_form(draft: Draft) -> dict:
    return {
        "text": draft.text,
        "notes": draft.notes,
        "tables": [asdict(t) for t in draft.tables],
        "charts": [asdict(c) for c in draft.charts],
    }


def marked_lines(text: str, tables: list, charts: list) -> dict[str, object]:
    """글에 남아 있는 "[표 1] …" 줄이 가리키는 표와 그래프. 줄을 지우면 대조하지 않는다."""
    found = {}
    for line in text.split("\n"):
        kind, number = mark_of(line) or ("", 0)
        parts = {"표": tables, "그래프": charts}.get(kind, [])
        if 0 < number <= len(parts):
            found[line] = parts[number - 1]
    return found
