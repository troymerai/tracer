"""작성일까지 나온 공시에서 근거 구간을 찾는다 (BM25)."""

import re
from dataclasses import dataclass
from datetime import date

from rank_bm25 import BM25Okapi

from tracer.dart_core.versions import select_filing
from tracer.drafts.sentences import shared_kiwi
from tracer.store.repo import Repo

MAX_CHARS = 600
MIN_CHARS = 20  # "라. 회사채 미상환 잔액" 같은 소제목은 근거가 되지 못한다
AGE_WEIGHT = 0.8  # 1년 오래될 때마다 점수에 곱한다
SAME_CONTENT = 0.6  # 낱말이 이만큼 겹치면 같은 내용으로 본다
_KEEP = ("N", "SL", "SN", "SH", "XR", "VV", "VA", "MAG")
_CORRECTION = "정정신고"

# 초안과 공시가 다르게 부르는 말. 첫 검색에서 못 찾았을 때만 쓴다.
SYNONYMS = {
    "전환사채": "CB 사채",
    "CB": "전환사채",
    "자사주": "자기주식",
    "자기주식": "자사주",
    "공장": "생산시설 토지 건물",
    "토지": "유형자산 양수",
    "계약": "수주 공급계약",
    "공급계약": "수주",
    "수주잔고": "수주총액 기납품액",
    "공장부지": "용지 산업단지 유형자산",
    "고객사": "매출처 거래처",
    "상환": "만기 차입 잔액",
}


@dataclass(frozen=True)
class Chunk:
    span_id: str
    rcept_no: str
    report_name: str
    rcept_date: str
    toc: str
    text: str
    unit: str | None


class Tokenizer:
    def __init__(self) -> None:
        self._kiwi = shared_kiwi()

    def many(self, texts: list[str]) -> list[list[str]]:
        return [self._pick(tokens) for tokens in self._kiwi.tokenize(texts)]

    def one(self, text: str) -> list[str]:
        return self._pick(self._kiwi.tokenize(text))

    @staticmethod
    def _pick(tokens) -> list[str]:
        return [t.form.lower() for t in tokens if t.tag.startswith(_KEEP) and t.tag != "NNB"]


class Searcher:
    def __init__(self, chunks: list[Chunk], tokenizer: Tokenizer | None = None):
        self.chunks = chunks
        self._tokenizer = tokenizer or Tokenizer()
        tokens = self._tokenizer.many([f"{c.toc} {c.text}" for c in chunks])
        self._vocabulary = {t for row in tokens for t in row}
        self._words = [frozenset(row) for row in tokens]
        self._bm25 = BM25Okapi(tokens) if any(tokens) else None
        newest = max((_day(c.rcept_date) for c in chunks), default=0)
        self._weights = [AGE_WEIGHT ** ((newest - _day(c.rcept_date)) / 365) for c in chunks]

    def search(self, query: str, top: int = 5) -> list[Chunk]:
        """최근 공시를 조금 앞세운다.

        분기마다 되풀이되는 문단과 표는 가장 최근 것 하나만 남긴다.
        """
        tokens = self._tokenizer.one(query)
        if not self._bm25 or not self._vocabulary.intersection(tokens):
            return []
        scores = self._bm25.get_scores(tokens)
        ranked = sorted(
            (i for i in range(len(self.chunks)) if scores[i] > 0),
            key=lambda i: (scores[i] * self._weights[i], self.chunks[i].rcept_no),
            reverse=True,
        )
        picked: list[int] = []
        for i in ranked[: top * 10]:
            twin = next((k for k, j in enumerate(picked) if self._same(i, j)), None)
            if twin is None:
                if len(picked) < top:
                    picked.append(i)
            elif self.chunks[i].rcept_no > self.chunks[picked[twin]].rcept_no:
                picked[twin] = i
        return [self.chunks[i] for i in picked]

    def _same(self, i: int, j: int) -> bool:
        if self.chunks[i].rcept_no == self.chunks[j].rcept_no:
            return False
        a, b = self._words[i], self._words[j]
        return len(a & b) >= SAME_CONTENT * len(a | b)


def _day(text: str) -> int:
    return date(int(text[:4]), int(text[4:6]), int(text[6:])).toordinal()


def expand_query(query: str) -> str:
    extra = [words for key, words in SYNONYMS.items() if key in query]
    return " ".join([query, *extra])


def load_chunks(repo: Repo, stock_code: str, as_of: str) -> list[Chunk]:
    """묶음마다 작성일 기준 최신본만 쓴다. 같은 글이 여러 보고서에 있으면 최근 것만 남긴다."""
    chosen = []
    for filings in repo.filing_groups(stock_code):
        selected = select_filing(filings, as_of).filing
        if selected:
            chosen.append(selected)
    chosen.sort(key=lambda f: f.rcept_no, reverse=True)

    seen: set[str] = set()
    chunks: list[Chunk] = []
    for filing in chosen:
        for span_id, kind, text, toc, unit in repo.blocks(filing.rcept_no):
            # 정정신고 부분에는 고치기 전 내용이 실려 있어 근거로 쓰지 않는다.
            if _CORRECTION in re.sub(r"\s", "", toc):
                continue
            for piece in split_table(text) if kind == "표" else split_text(text):
                key = re.sub(r"\s", "", piece)
                if len(key) < MIN_CHARS or key in seen:
                    continue
                seen.add(key)
                chunks.append(
                    Chunk(
                        span_id, filing.rcept_no, filing.report_name, filing.rcept_date,
                        toc, piece, unit,
                    )
                )
    return chunks


def split_text(text: str) -> list[str]:
    """긴 문단은 문장 끝에서 자른다."""
    pieces, current = [], ""
    for part in re.split(r"(?<=[.。다])\s+", text):
        while len(part) > MAX_CHARS:
            pieces += [current] if current else []
            current, part = "", part
            pieces.append(part[:MAX_CHARS])
            part = part[MAX_CHARS:]
        if current and len(current) + len(part) + 1 > MAX_CHARS:
            pieces.append(current)
            current = part
        else:
            current = f"{current} {part}".strip()
    return [*pieces, current] if current else pieces


def split_table(text: str) -> list[str]:
    """긴 표는 줄 단위로 자르고, 잘린 조각마다 첫 줄(머리글)을 다시 붙인다."""
    if len(text) <= MAX_CHARS:
        return [text]
    head, *rows = text.split("\n")
    if len(head) > MAX_CHARS // 2 or not rows:
        return split_text(text)
    pieces, current = [], head
    for row in rows:
        if current != head and len(current) + len(row) + 1 > MAX_CHARS:
            pieces.append(current)
            current = head
        current = f"{current}\n{row[:MAX_CHARS]}"
    return [*pieces, current]
