"""대조 결과와 공시 원문을 화면이 쓰는 모양으로 바꾼다."""

import re
from functools import lru_cache
from pathlib import Path

from lxml import etree
from lxml import html as lxml_html

from tracer.app.forms import ChartForm, TableForm
from tracer.chat.answer import with_topic
from tracer.drafts.sentences import Sentence
from tracer.facts.calc import Answer
from tracer.facts.compare import won
from tracer.pipeline.charts import Doubt
from tracer.pipeline.tables import (
    CHECKED,
    FORECAST,
    SAME,
    UNSURE,
    Cell,
    TableChecker,
    TableResult,
    in_table,
)
from tracer.pipeline.verdict import (
    AGREES,
    DIFFERENT,
    NO_EVIDENCE,
    OPINION,
    OPPOSITE,
    OUT_OF_SCOPE,
    UNKNOWN,
)
from tracer.pipeline.verify import ClaimResult, SentenceResult
from tracer.retrieval.search import Tokenizer
from tracer.store.repo import Repo

TO_CHECK = (DIFFERENT, OPPOSITE, NO_EVIDENCE, UNKNOWN)
_DOC_ID = re.compile(r"\d{14}(?:_\d+)?")


def draft_pieces(
    text: str, sentences: list[Sentence], parts: dict[str, dict] | None = None
) -> tuple[list[dict], list[int]]:
    """초안을 문장, 표, 그래프와 그 사이의 글로 나눈다. 이어 붙이면 원래 초안이 된다.

    문장은 아직 대조하지 않은 것으로 두고, 문장마다 몇 번째 조각인지 함께 준다.
    """
    def between(piece: str):
        """parts는 표나 그래프가 있던 줄 → 화면에 보일 것."""
        for i, line in enumerate(piece.split("\n")):
            if i:
                yield {"text": "\n"}
            if line:
                yield {"text": line, **(parts or {}).get(line, {})}

    pieces, places = [], []
    position = 0
    for sentence in sentences:
        if sentence.start > position:
            pieces += between(text[position : sentence.start])
        places.append(len(pieces))
        pieces.append(waiting_view(sentence))
        position = sentence.end
    if position < len(text):
        pieces += between(text[position:])
    return pieces, places


def waiting_view(sentence: Sentence) -> dict:
    """아직 대조하지 않은 문장."""
    return {
        "number": sentence.number, "text": sentence.text, "parts": _marked(sentence.text, []), "check": False,
        "problem": "", "unchecked": [], "fixed": "", "claims": [], "waiting": True,
    }


def table_view(repo: Repo, form: TableForm, checker: TableChecker) -> dict:
    """표 하나. 칸마다 공시와 견준 결과를 붙인다."""
    grid = form.grid()
    if form.photo and not form.confirmed:
        result = TableResult(grid, skipped="사진과 같은지 확인하지 않아 대조하지 않았습니다")
    else:
        result = checker.check(grid)
    marks = {(c.row, c.column): c for c in result.cells}
    wrong = [c for c in result.cells if c.status in CHECKED and c.status != SAME]
    wrong.sort(key=lambda c: c.status == UNSURE)
    counts = [(s, result.count(s)) for s in (*CHECKED, FORECAST)]
    left = len(result.cells) - sum(n for _, n in counts)
    return {
        "kind": "table",
        "title": grid.title,
        "page": grid.page,
        "unit": result.unit or grid.unit,
        "head": grid.head,
        "rows": [
            {
                "label": row.label, "group": row.group, "level": row.level,
                "cells": [
                    {
                        "text": text,
                        "status": marks[r, c].status if (r, c) in marks else "",
                        "about": marks[r, c].note if (r, c) in marks else "",
                        "claim": wrong.index(marks[r, c]) if marks.get((r, c)) in wrong else None,
                    }
                    for c, text in enumerate(row.cells)
                ],
            }
            for r, row in enumerate(grid.rows)
        ],
        "counts": [{"name": s, "count": n} for s, n in [*counts, ("대조하지 않음", left)] if n],
        "notes": [*result.notes, *([result.skipped] if result.skipped else [])],
        "check": bool(wrong),
        "claims": [_cell_view(repo, c, result) for c in wrong],
    }


def _cell_view(repo: Repo, cell: Cell, result: TableResult) -> dict:
    row = result.grid.rows[cell.row].label
    column = result.grid.head[cell.column]
    return {
        "verdict": DIFFERENT if cell.status != UNSURE else UNSURE,
        "headline": _answer_line(cell.answer) if cell.answer else f"{column} {row}",
        "draft": f"{cell.text} ({column}, {row})",
        "filing": in_table(cell),
        "reason": cell.note,
        "formula": cell.answer.formula if cell.answer and cell.answer.unit == "%" else "",
        "notes": [],
        "places": [],
        "sources": sources(repo, cell.answer.evidence, cell.item) if cell.answer else [],
    }


def chart_view(repo: Repo, form: ChartForm, doubts: list[Doubt], seen: int) -> dict:
    """그래프 하나. 값은 어림한 것이라 틀렸다고 하지 않는다."""
    notes = ["막대와 선의 값은 눈금에 견주어 어림한 것입니다"] if form.series else []
    if seen and not doubts:
        notes.append(f"공시에 있는 값 {seen}개와 크게 다르지 않습니다")
    elif not seen:
        notes.append("공시와 견줄 수 있는 값을 찾지 못했습니다")
    return {
        "kind": "chart",
        **form.model_dump(include={"title", "page", "units", "scales", "ticks", "legend", "printed", "series"}),
        "notes": notes,
        "check": bool(doubts),
        "claims": [
            {
                "verdict": UNSURE,
                "headline": _answer_line(d.answer),
                "draft": f"약 {won(d.about)}",
                "filing": won(d.answer.value),
                "reason": "그래프에서 어림한 값이 공시와 달라 보입니다. 그래프를 직접 확인해 보세요.",
                "formula": "", "notes": [], "places": [],
                "sources": sources(repo, d.answer.evidence, d.item),
            }
            for d in doubts
        ],
    }


def sentence_view(repo: Repo, result: SentenceResult) -> dict:
    text = result.sentence.text
    fixed = text
    for claim in result.claims:
        if claim.fixed:
            fixed = replace_value(fixed, claim.quote, claim.value, claim.fixed)
    wrong = [
        span
        for c in result.claims
        if c.verdict in TO_CHECK and (span := _find(text, c.value or c.quote, c.quote))
    ]
    return {
        "number": result.sentence.number,
        "text": text,
        "parts": _marked(text, wrong),
        "check": bool(result.problem) or any(c.verdict in TO_CHECK for c in result.claims),
        "problem": result.problem,
        "unchecked": result.unchecked_numbers,
        "fixed": fixed if fixed != text else "",
        "claims": [claim_view(repo, c) for c in result.claims],
    }


def claim_view(repo: Repo, claim: ClaimResult) -> dict:
    return {
        "quote": claim.quote,
        "verdict": UNSURE if claim.unsure else claim.verdict,
        "headline": _headline(claim),
        "draft": claim.value,
        "filing": claim.found,
        "reason": _reason(claim),
        "formula": claim.formula if claim.answer and claim.answer.unit == "%" else "",
        "notes": list(claim.notes),
        "sources": sources(repo, claim.evidence, f"{claim.quote} {claim.reason}"),
        # 근거를 찾지 못했을 때 직접 볼 만한 곳
        "places": [] if claim.evidence else sources(repo, claim.places, claim.quote),
    }


def _headline(claim: ClaimResult) -> str:
    answer = claim.answer
    if answer and (answer.value is not None or answer.status):
        return _answer_line(answer)
    if claim.unsure:
        what = "공시와 다를 수 있습니다" if claim.verdict == OPPOSITE else "공시에서 분명한 근거를 찾지 못했습니다"
        return f"{what}. 원문을 직접 확인해 주세요"
    return {
        AGREES: "공시와 같은 내용입니다",
        OPPOSITE: "공시에는 다르게 적혀 있습니다",
        NO_EVIDENCE: "공시에서 근거를 찾지 못했습니다",
        UNKNOWN: "공시만으로는 확인할 수 없습니다",
        OPINION: "의견이라 대조하지 않았습니다",
        OUT_OF_SCOPE: "공시와 견줄 수 있는 내용이 아닙니다",
    }.get(claim.verdict, claim.verdict)


def _answer_line(answer: Answer) -> str:
    basis = "연결" if answer.fs_div == "CFS" else "별도"
    value = won(answer.value) if answer.unit == "원" and answer.value is not None else answer.display
    if value.startswith(f"{answer.name} "):  # 두 항목을 견준 답은 이름까지 들어 있다
        return f"{answer.period} {basis} {value}입니다"
    return f"{answer.period} {basis} {with_topic(answer.name)} {value}입니다"


def _reason(claim: ClaimResult) -> str:
    if not claim.cause:
        return claim.reason
    unit = re.fullmatch(r"단위 착오 \((.+) 씀\)", claim.cause)
    if unit:
        return f"초안은 단위를 {unit.group(1)} 쓴 것으로 보입니다."
    return f"초안은 {claim.cause.removesuffix('씀')}쓴 것으로 보입니다."


def sources(repo: Repo, span_ids, about: str) -> list[dict]:
    """근거를 보고서와 목차 단위로 묶는다. 하나가 원문 링크 하나가 된다.

    근거가 큰 표일 때 관련된 줄만 칠할 수 있도록 about에 나온 낱말도 함께 준다.
    """
    words = [w.lstrip("0") for w in Tokenizer().one(about) if len(w) > 1]
    groups: dict[tuple[str, str], dict] = {}
    for span_id in span_ids:
        place = repo.span_place(span_id)
        if not place:
            continue
        _, report, day, toc = place
        group = groups.setdefault(
            (span_id.partition("#")[0], toc),
            {
                "label": f"{report}, {(toc or '표지').split(' > ')[-1]}",
                "date": f"{day[:4]}.{day[4:6]}.{day[6:]}",
                "spans": [],
                "words": list(dict.fromkeys(words)),
            },
        )
        group["spans"].append(span_id)
    return list(groups.values())


def replace_value(text: str, quote: str, old: str, new: str) -> str:
    span = _find(text, old, quote)
    return text[: span[0]] + new + text[span[1] :] if span else text


def _find(text: str, words: str, inside: str) -> tuple[int, int] | None:
    """모델이 옮긴 글은 띄어쓰기가 다를 수 있어 빈칸을 무시하고 찾는다."""
    outer = _loose(inside).search(text) if inside.strip() else None
    if not outer or not words.strip():
        return None
    found = _loose(words).search(text, outer.start(), outer.end())
    return found.span() if found else outer.span()


def _loose(words: str) -> re.Pattern:
    return re.compile(r"\s*".join(re.escape(c) for c in re.sub(r"\s", "", words)))


def _marked(text: str, spans: list[tuple[int, int]]) -> list[dict]:
    parts, position = [], 0
    for start, end in sorted(spans):
        start = max(start, position)
        if start >= end:
            continue
        if start > position:
            parts.append({"text": text[position:start], "wrong": False})
        parts.append({"text": text[start:end], "wrong": True})
        position = end
    if position < len(text):
        parts.append({"text": text[position:], "wrong": False})
    return parts


class Section:
    """원문에서 목차 한 부분."""

    def __init__(self, path: Path, span_id: str = "", index: int | None = None):
        document = _read(str(path), path.stat().st_mtime_ns)
        self.count = len(document)
        if index is None:
            index = next((i for i, s in enumerate(document) if span_id in s[2]), None)
        if index is None or not 0 <= index < self.count:
            raise LookupError(span_id)
        self.index = index
        self.title, self.body, _ = document[index]


@lru_cache(maxsize=8)
def _read(path: str, changed: int) -> list[tuple[str, str, frozenset[str]]]:
    """저장해 둔 HTML을 목차 단위로 나눈다. (목차, HTML, 그 안의 구간 ID)"""
    root = lxml_html.fromstring(Path(path).read_text(encoding="utf-8"))
    return [
        (
            section.get("data-toc", ""),
            etree.tostring(section, encoding="unicode", method="html"),
            frozenset(section.xpath(".//@id")),
        )
        for section in root.iterfind(".//section")
    ]


def filing_path(data_dir: Path, doc_id: str) -> Path:
    if not _DOC_ID.fullmatch(doc_id):
        raise LookupError(doc_id)
    path = data_dir / "html" / doc_id[:14] / f"{doc_id}.html"
    if not path.exists():
        raise LookupError(doc_id)
    return path
