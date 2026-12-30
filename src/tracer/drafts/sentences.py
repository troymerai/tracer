"""초안을 문장으로 나누고 원래 위치를 남긴다."""

import re
from collections.abc import Collection
from dataclasses import dataclass
from functools import cache

from kiwipiepy import Kiwi


@dataclass(frozen=True)
class Sentence:
    number: int  # 1부터
    start: int
    end: int
    text: str


@cache
def shared_kiwi() -> Kiwi:
    """불러오는 데 1초쯤 걸려 검색과 함께 하나만 쓴다."""
    return Kiwi()


# 금액, 비율, 건수처럼 견줄 수 있는 숫자
_AMOUNT = re.compile(r"\d[\d,.]*\s*(?:%|퍼센트|[조억만천백]|원|배|건|명|개|주(?![가-힣])|달러)")
_SENTENCE_END = re.compile(
    r"(?:[다까음함됨임죠]|[세에예어아해네지데나가군여워려]요)\s*[\"'”’)\]]*\s*[.!?…]*\s*$|\?\s*$|[라자]\.\s*$|[고며나]\s*,?\s*$"
)
# "하향한다. '27년 BPS에"는 따옴표 때문에 한 문장으로 묶인다
_NEXT = re.compile(r"(?<=[다요]\.)\s+(?=['‘’]\d\d년)")


def is_heading(line: str) -> bool:
    """제목이나 "자료: ○○증권"처럼 견줄 말이 없는 줄."""
    line = line.strip()
    return len(line) <= 60 and not _AMOUNT.search(line) and not _SENTENCE_END.search(line)


def is_table_row(line: str) -> bool:
    """Word와 한글의 표는 "매출액 | 412 | 380"처럼 한 줄로 읽힌다. 숫자 칸이 절반을 넘으면 문장이 아니다."""
    cells = line.split(" | ")
    numbers = sum(bool(re.fullmatch(r"[-△▲(]?[\d,.]+\s*[)%원배주명]?", c.strip())) for c in cells)
    return len(cells) > 1 and numbers * 2 >= len(cells)


def split_sentences(text: str, marks: Collection[str] = ()) -> list[Sentence]:
    """marks는 표나 그래프가 있던 자리를 적은 줄. 문장이 아니라 뺀다."""
    kiwi = shared_kiwi()
    found: list[Sentence] = []
    position = 0
    for line in text.split("\n"):
        # 줄이 바뀌면 문장도 끝난 것으로 본다. 제목이 다음 문장에 붙지 않는다.
        for piece in kiwi.split_into_sents(line) if line.strip() and line not in marks and not is_table_row(line) else ():
            start, stop = position + piece.start, position + piece.end
            for gap in [*_NEXT.finditer(text, start, stop), None]:
                end = gap.start() if gap else stop
                found.append(Sentence(len(found) + 1, start, end, text[start:end]))
                start = gap.end() if gap else stop
        position += len(line) + 1
    return found
