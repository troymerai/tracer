"""한글로 적은 영문 이름을 찾는다. 초안의 "누겔"이 공시에는 "NuGel"로 적혀 있기도 하다."""

import re
from difflib import SequenceMatcher

_FIRST = "k k n t t r m p p s s - j j j k t p h".split()
_MIDDLE = "a e ya e o e yo ye o wa we we yo u wo we wi yu u ui i".split()
_LAST = "- k k k n n n t r k m r r r r r m p p s s n j j k t p -".split()
_ENGLISH = (
    ("ph", "p"), ("sh", "s"), ("ch", "j"), ("ck", "k"), ("th", "s"), ("ce", "se"), ("ci", "si"), ("x", "ks"),
    ("q", "k"), ("c", "k"), ("g", "k"), ("d", "t"), ("b", "p"), ("v", "p"), ("f", "p"), ("l", "r"), ("z", "j"),
)
SHORTEST = 3  # 닿소리가 이보다 적으면 우연히 같은 말이 많다
ALIKE = 0.75


def sound(word: str) -> str:
    """소리를 거친 로마자로. 된소리와 거센소리, l과 r을 가리지 않는다."""
    if re.fullmatch(r"[가-힣]+", word):
        parts = [divmod(ord(c) - 0xAC00, 28) for c in word]
        text = "".join(_FIRST[a // 21] + _MIDDLE[a % 21] + _LAST[last] for a, last in parts).replace("-", "")
    else:
        text = re.sub(r"ng$", "n", word.lower())  # "피팅"과 "fitting"
        for old, new in _ENGLISH:
            text = text.replace(old, new)
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[^a-z]", "", text))


def bones(text: str) -> str:
    """닿소리만."""
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[aeiouwy]", "", text))


def index(words: set[str]) -> dict[str, list[tuple[str, str]]]:
    """영문 낱말을 닿소리로 모아 둔다."""
    found: dict[str, list[tuple[str, str]]] = {}
    for word in sorted(words):
        if re.fullmatch(r"[a-z]{4,}", word):
            heard = sound(word)
            found.setdefault(bones(heard), []).append((heard, word))
    return found


def same_sound(word: str, english: dict[str, list[tuple[str, str]]], alike: float = ALIKE) -> list[str]:
    if not re.fullmatch(r"[가-힣]{2,}", word):
        return []
    heard = sound(word)
    if len(bones(heard)) < SHORTEST:
        return []
    return [w for s, w in english.get(bones(heard), ()) if SequenceMatcher(None, heard, s).ratio() >= alike]
