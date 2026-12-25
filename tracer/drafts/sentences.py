"""초안을 문장으로 나누고 원래 위치를 남긴다."""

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


def split_sentences(text: str) -> list[Sentence]:
    kiwi = shared_kiwi()
    found: list[Sentence] = []
    position = 0
    for line in text.split("\n"):
        # 줄이 바뀌면 문장도 끝난 것으로 본다. 제목이 다음 문장에 붙지 않는다.
        for piece in kiwi.split_into_sents(line) if line.strip() else ():
            start, end = position + piece.start, position + piece.end
            found.append(Sentence(len(found) + 1, start, end, text[start:end]))
        position += len(line) + 1
    return found
