"""초안이 회사를 부르는 말을 찾는다.

공시에는 "JYP Ent."로 적힌 회사를 초안에서는 "JYP엔터테인먼트"나 "제이와이피"라고 한다.
영문자를 한글 소리로 바꾸어 견준다.
"""

import re
from collections.abc import Collection

from tracer.drafts.sentences import shared_kiwi
from tracer.retrieval.sounds import index, same_sound

_LETTERS = dict(zip(
    "abcdefghijklmnopqrstuvwxyz",
    "에이 비 씨 디 이 에프 지 에이치 아이 제이 케이 엘 엠 엔 오 피 큐 알 에스 티 유 브이 더블유 엑스 와이 제트".split(),
    strict=True,
))
_WORDS = {
    "entertainment": "엔터테인먼트", "ent": "엔터테인먼트", "holdings": "홀딩스", "bio": "바이오",
    "tech": "테크", "ipark": "아이파크", "studio": "스튜디오", "games": "게임즈", "soft": "소프트",
}
_FORM = re.compile(r"\(주\)|㈜|주식회사|\(유\)")
_PARTICLE = re.compile(r"(?:에서는|에서|에는|에게|으로|은|는|이|가|의|을|를|과|와|도|에|로)$")
SHORTEST = 3  # "한국"처럼 짧은 앞부분은 다른 말일 때가 많다


def spoken(name: str) -> str:
    """"JYP Ent."를 "제이와이피엔터테인먼트"로."""
    def read(match: re.Match) -> str:
        word = match.group().lower()
        return _WORDS.get(word) or "".join(_LETTERS[c] for c in word)

    text = re.sub(r"[A-Za-z]+", read, _FORM.sub("", name).replace("&", "앤"))
    return re.sub(r"[^가-힣\d]", "", text)


def spelled(text: str) -> list[tuple[str, str, str]]:
    """"KG모빌리티가"에서 (KG, 케이지, 모빌리티가). 대문자로 줄인 이름은 한글로도 적는다."""
    found = re.findall(r"(?<![A-Za-z])([A-Z]{2,5})(?![A-Za-z])([가-힣]*)", text)
    return [(big, "".join(_LETTERS[c] for c in big.lower()), rest) for big, rest in found]


def written_as(text: str, evidence: str) -> str:
    """근거의 "케이지모빌리티"를 문장에 적힌 "KG모빌리티"로 바꾼다. 작은 모델은 둘을 다른 회사로 본다."""
    for big, sound, rest in spelled(text):
        for size in range(len(rest), 1, -1):
            if big + rest[:size] in evidence:
                break
            if sound + rest[:size] in evidence:
                evidence = evidence.replace(sound + rest[:size], big + rest[:size])
                break
        else:
            if big not in evidence:
                evidence = re.sub(rf"(?<![가-힣]){sound}(?=\s*(?:\(주\)|㈜|주식회사)|[^가-힣]|$)", big, evidence)
    return _heard(text, evidence)


def _heard(text: str, evidence: str) -> str:
    """문장의 "실간"이 근거에는 "Silgan Holdings"로만 적혀 있으면 옆에 "(실간)"을 붙인다."""
    names = {t.form for t in shared_kiwi().tokenize(text) if t.tag in ("NNP", "NNG") and len(t.form) > 1}
    names = {n for n in names if n not in evidence}
    if not names:
        return evidence
    english = index({w.lower() for w in re.findall(r"[A-Z][a-z]{3,}", evidence)})
    for name in sorted(names):
        for word in same_sound(name, english):
            evidence = re.sub(rf"(?<![A-Za-z]){word.capitalize()}(?![a-z])", rf"\g<0>({name})", evidence)
    return evidence


def called(text: str, names: tuple[str, ...]) -> tuple[str, ...]:
    """names의 회사를 문장에서 부르는 말. 앞부분만 줄여 부른 것도 찾는다."""
    known = {spoken(n) for n in names} - {""}
    words = text.split()
    full, short = [], []
    for i, word in enumerate(words):
        for said in dict.fromkeys((word, " ".join(words[i : i + 2]))):
            form = said if spoken(said) in known else _PARTICLE.sub("", said)
            sound = spoken(form)
            if sound in known:
                full.append(form)
            elif len(sound) >= SHORTEST and any(
                k.startswith(sound) and len(sound) * 5 >= len(k) * 2 for k in known
            ):
                short.append(form)
    return tuple(dict.fromkeys(full or short))


def name_places(text: str, names: tuple[str, ...]) -> list[tuple[int, int]]:
    """회사 이름이 적힌 자리. "심텍홀딩스"의 "심텍"은 다른 회사 이름의 앞부분이라 뺀다."""
    ends = r"(?=(?:에서는|에서|에는|에게|으로|부터|까지|보다|이다|은|는|이|가|의|을|를|과|와|도|에|로|만|측|社)?(?![가-힣A-Za-z\d]))"
    return [
        m.span() for name in names if name
        for m in re.finditer(rf"(?<![가-힣A-Za-z]){re.escape(name)}{ends}", text)
    ]


def subject_firm(text: str, names: tuple[str, ...], firms: Collection[str]) -> str:
    """문장의 임자로 나온 다른 상장회사(firms)의 이름. 이 회사(names)를 말하는 문장이면 빈 글."""
    if name_places(text, names):
        return ""
    name = other_name(text, len(text), names)
    return name if name in firms else ""


def other_name(text: str, at: int, names: tuple[str, ...]) -> str:
    """at보다 앞에서 임자로 나온, names가 아닌 이름. "SK하이닉스의 매출액"에서 SK하이닉스."""
    known = name_places(text, names)
    tokens = [t for t in shared_kiwi().tokenize(text) if t.start < at]
    for i, token in enumerate(tokens):
        if token.tag not in ("NNP", "SL") or any(a <= token.start < b for a, b in known):
            continue
        end = i
        while end + 1 < len(tokens) and tokens[end + 1].start == tokens[end].start + tokens[end].len and (
            tokens[end + 1].tag in ("NNP", "SL", "NNG", "SN")
        ):
            end += 1
        after = tokens[end + 1] if end + 1 < len(tokens) else None
        if after and after.tag in ("JX", "JKS", "JKG") and after.form in ("은", "는", "이", "가", "의", "도"):
            return text[token.start : tokens[end].start + tokens[end].len]
    return ""
