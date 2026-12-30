"""대조 결과와 공시 원문을 화면이 쓰는 모양으로 바꾼다."""

import re
from functools import lru_cache
from pathlib import Path

from lxml import etree
from lxml import html as lxml_html

from tracer.chat.answer import with_topic
from tracer.facts.compare import won
from tracer.pipeline.verdict import (
    AGREES,
    DIFFERENT,
    NO_EVIDENCE,
    OPINION,
    OPPOSITE,
    UNKNOWN,
)
from tracer.pipeline.verify import ClaimResult, SentenceResult
from tracer.retrieval.search import Tokenizer
from tracer.store.repo import Repo

TO_CHECK = (DIFFERENT, OPPOSITE, NO_EVIDENCE, UNKNOWN)
_DOC_ID = re.compile(r"\d{14}(?:_\d+)?")


def draft_view(repo: Repo, text: str, results: list[SentenceResult]) -> list[dict]:
    """초안을 문장과 그 사이의 글로 나눈다. 이어 붙이면 원래 초안이 된다."""
    pieces = []
    position = 0
    for result in results:
        sentence = result.sentence
        if sentence.start > position:
            pieces.append({"text": text[position : sentence.start]})
        pieces.append(sentence_view(repo, result))
        position = sentence.end
    if position < len(text):
        pieces.append({"text": text[position:]})
    return pieces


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
        "verdict": claim.verdict,
        "headline": _headline(claim),
        "draft": claim.value,
        "filing": claim.found,
        "reason": _reason(claim),
        "formula": claim.formula if claim.answer and claim.answer.unit == "%" else "",
        "notes": list(claim.notes),
        "sources": sources(repo, claim.evidence, f"{claim.quote} {claim.reason}"),
    }


def _headline(claim: ClaimResult) -> str:
    answer = claim.answer
    if answer and (answer.value is not None or answer.status):
        basis = "연결" if answer.fs_div == "CFS" else "별도"
        value = answer.display
        if answer.unit == "원" and answer.value is not None:
            value = won(answer.value)
        return f"{answer.period} {basis} {with_topic(answer.name)} {value}입니다"
    return {
        AGREES: "공시와 같은 내용입니다",
        OPPOSITE: "공시에는 다르게 적혀 있습니다",
        NO_EVIDENCE: "공시에서 근거를 찾지 못했습니다",
        UNKNOWN: "공시만으로는 확인할 수 없습니다",
        OPINION: "의견이라 대조하지 않았습니다",
    }.get(claim.verdict, claim.verdict)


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
