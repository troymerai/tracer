"""초안이 회사를 부르는 말을 찾는다.

공시에는 "JYP Ent."로 적힌 회사를 초안에서는 "JYP엔터테인먼트"나 "제이와이피"라고 한다.
영문자를 한글 소리로 바꾸어 견준다.
"""

import re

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
