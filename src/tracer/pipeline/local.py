"""로컬 모델에게 주장과 근거를 견주게 한다.

작은 모델은 판정을 바로 물으면 자주 틀려서, 근거의 줄을 먼저 옮기고 견준 다음에 고르게 한다.
숫자가 같은지는 코드가 정한다 (settle). 같은 물음에도 답이 흔들려 여러 번 묻고,
답이 갈릴 때만 길게 생각하고 다시 답하게 한다.
"""

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

from tracer.llm.client import LLMClient, LLMError
from tracer.llm.schemas import Finding, Judgement, Opinion, Same, Second
from tracer.pipeline.hints import kind_hints
from tracer.pipeline.settle import is_sum, only_digits_differ, settle_finding
from tracer.retrieval.search import Chunk
from tracer.retrieval.tables import RANK

JUDGE_PROMPT = "judge_local_v2"
RECHECK_PROMPT = "recheck_local_v2"
FOCUS_PROMPT = "focus_local_v1"
OPINION_PROMPT = "opinion_local_v1"
VOTES = 3
_CHINESE = re.compile(r"[\u4e00-\u9fff]+")
THINK = True
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_COUNTS = {
    "한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10,
    "열한": 11, "열두": 12, "스무": 20,
}
_COUNTED = re.compile(
    rf"(?<![가-힣])({'|'.join(sorted(_COUNTS, key=len, reverse=True))})\s*"
    r"(?=(?:주|곳|군데|명|건|개|척|종|종류|차례|번|가지|대|채)(?:[을를이가은는의로에뿐만도씩째]|으로|까지|[\s,.]|$))"
)
_BASIS = (
    "제목에 '별도 기준'이라고 적힌 근거는 이 회사만의 값, '연결 기준'은 종속회사까지 더한 값이다. "
    "주장에 '별도'라는 말이 없으면 연결 기준을 따르고, 있으면 별도 기준을 따른다."
)


def is_opinion(llm: LLMClient, text: str, sample: int = 0) -> bool:
    """주장을 나누면서 의견이라고 한 문장을 다시 본다. 매출이 어디에서 나오는지도 의견이라고 하는 일이 있다."""
    ask = f"<문장>\n{text}\n</문장>"
    return llm.ask(OPINION_PROMPT, ask, Opinion, sample=sample).kind == "의견"


def stray_chinese(text: str, evidence: str) -> list[str]:
    """근거에 없는데 모델이 섞어 쓴 한자. Qwen은 가끔 "화성而不是에"처럼 중국어로 샌다."""
    return [word for word in _CHINESE.findall(text) if word not in evidence]


# 모델이 "2026 년 3 월", "( 주)"처럼 띄어 쓰는 버릇
_GAP = re.compile(
    r"(?<=\d) (?=(?:년|월|일|분기|반기|개월|명|건|개|주|원|조|억|천|만|백만|배|톤|장|대|곳|위|심|상(?!장)|차|호|기|회|세|시간|%))"
)
# "84% 를", "(주) 입니다", "3S 의"
_LOOSE = re.compile(
    r"(?<=[\d%)A-Za-z]) (?=(?:입니다|이며|이고|으로|에서|에게|부터|까지|[은는이가을를의에로와과도])(?:[\s.,]|$))"
)


def close_gaps(text: str) -> str:
    """모델이 벌려 쓴 띄어쓰기를 붙인다."""
    return _LOOSE.sub("", _GAP.sub("", text.strip()).replace("( ", "(").replace(" )", ")"))


def in_digits(text: str) -> str:
    """"열 주를 한 주로"를 "10주를 1주로"로. 숫자로 적어야 공시의 15주와 다르다는 것을 알아본다."""
    return _COUNTED.sub(lambda m: str(_COUNTS[m.group(1)]), text)


class LocalJudge:
    """주장 하나와 근거 묶음 하나."""

    def __init__(
        self, llm: LLMClient, quote: str, user: str, evidence: str, chunks: list[Chunk],
        names: tuple[str, ...], sample: int = 0,
    ):
        self.llm, self.quote, self.evidence, self.names = llm, quote, evidence, names
        self.first = sample + 1  # 0번은 늘 같은 답이라 1번부터 묻는다
        self.votes: tuple[str, ...] = ()  # 처음 세 번의 답
        self.units = {f"E{i}": c.unit for i, c in enumerate(chunks, 1)}
        tips = kind_hints(quote)
        if any(c.basis == "별도" for c in chunks):
            tips.append(_BASIS)
        lines = "\n".join(f"- {t}" for t in tips)
        self.user = f"<도움말>\n{lines}\n</도움말>\n{user}" if tips else user

    def run(self) -> Judgement:
        thought = None
        with ThreadPoolExecutor(VOTES + 1) as pool:
            waiting = [pool.submit(self._try, i) for i in range(self.first, self.first + VOTES)]
            labels = set()
            for future in as_completed(waiting):
                labels |= {a.label for a in [future.result()] if isinstance(a, Judgement)}
                if len(labels) > 1 and thought is None:
                    # 이미 갈렸으니 남은 답을 기다리지 않고 길게 생각하기를 시작한다
                    thought = pool.submit(self._think)
            answers = [future.result() for future in waiting]
        usable = [a for a in answers if isinstance(a, Judgement)]
        counts = Counter(a.label for a in usable)
        self.votes = tuple(a.label for a in usable)
        top = max(counts.values(), default=0)
        most = next((a for a in usable if counts[a.label] == top), None)
        if len(counts) == 1:
            answer = most
        else:
            answer = (thought.result() if thought else self._think()) or most
        if answer is None:
            raise answers[0]
        return answer

    def _think(self) -> Judgement | None:
        try:
            return self._ask(0, think=True) if THINK else None
        except LLMError:
            return None

    def _try(self, sample: int) -> Judgement | LLMError:
        try:
            return self._ask(sample)
        except LLMError as error:
            return error

    def _ask(self, sample: int, think: bool = False) -> Judgement:
        found = self.llm.ask(JUDGE_PROMPT, self.user, Finding, self._check, sample, think)
        found.lines = copied(found.lines, self.evidence, self.quote)
        written = {n.replace(",", "") for n in _NUMBER.findall(self.evidence)}
        # 31,000,000천원을 31000000000으로 풀어 옮기기도 한다.
        written |= {n + zeros for n in written for zeros in ("000", "000000") if len(n) > 3}
        # 모델이 스스로 계산해 적은 숫자는 근거가 아니다.
        found.numbers = [
            p if all(n.replace(",", "") in written for n in _NUMBER.findall(p.filed))
            or is_sum(p.filed, self.quote, found.lines)
            else p.model_copy(update={"filed": "없음"})
            for p in found.numbers
        ]

        def second(numbers: str) -> Second:
            ask = (
                f"<주장>\n{self.quote}\n</주장>\n<공시>\n{chr(10).join(found.lines)}\n</공시>\n"
                f"<첫 판단>\n{found.compare}\n</첫 판단>\n<숫자>\n{numbers}\n</숫자>"
            )
            answer = self.llm.ask(RECHECK_PROMPT, ask, Second, sample=sample)
            matched = "같은 숫자가 있음" in numbers and "숫자와 다름" not in numbers
            if matched and answer.claim == "틀림" and only_digits_differ(answer.compare, found.numbers):
                return answer.model_copy(update={"claim": "맞음"})
            return answer

        def focus(filed: list[str]) -> str:
            # 길게 생각한 답은 그대로 믿는다. "가장 많다"는 숫자가 맞아도 순서가 틀릴 수 있다.
            lines = "" if think or RANK.search(self.quote) else lines_with(filed, self.evidence)
            if not lines:
                return ""
            ask = f"<주장>\n{self.quote}\n</주장>\n<줄>\n{lines}\n</줄>"
            answer = self.llm.ask(FOCUS_PROMPT, ask, Same, sample=sample)
            return answer.compare if answer.same == "같음" else ""

        return settle_finding(found, self.quote, self.units, self.evidence, second, focus, self.names)

    def _check(self, answer: Finding) -> str:
        if not set(answer.evidence) <= self.units.keys():
            return "주지 않은 근거 번호를 씀"
        if answer.answer != "모른다" and not answer.evidence:
            return "근거 번호가 없음"
        return ""


def copied(lines: list[str], evidence: str, quote: str) -> list[str]:
    """모델이 지어낸 "(계산)" 줄을 뺀다. 뺀 자리에는 주장에 나온 이름의 줄을 근거에서 찾아 넣는다."""
    written = _squeeze(evidence)
    kept = [x for x in lines if not x.strip().startswith("(계산)") or _squeeze(x) in written]
    if len(kept) == len(lines):
        return lines
    said, more = _squeeze(quote), []
    for line in evidence.split("\n"):
        name = re.match(r"\[(?!E\d+\])(.+?)\] ", line)
        named = name and any(
            len(_squeeze(p)) > 1 and _squeeze(p) in said for p in name.group(1).split(" > ")
        )
        calculated = line.startswith("(계산)") and any(
            len(w) > 1 and w in said for w in line[4:].split(":")[0].split()
        )
        if (named or calculated) and line not in kept:
            more.append(line[:700])
    return kept + more[:4]


def lines_with(filed: list[str], evidence: str, most: int = 8) -> str:
    """그 숫자가 적힌 줄을 어느 보고서의 것인지와 함께 모은다."""
    def bare(text: str) -> set[str]:  # 천원 표의 값을 원으로 풀어 옮겨도 같은 줄을 찾게 끝의 0을 뗀다
        return {n.replace(",", "").rstrip("0") for n in _NUMBER.findall(text)}

    wanted = set().union(*map(bare, filed)) - {""}
    found = []
    for part in re.split(r"\n\n(?=\[E\d+\] )", evidence):
        head, *lines = part.split("\n")
        hits = [x for x in lines if wanted & bare(x)]
        if hits:
            found += [re.sub(r"^\[E\d+\] ", "", head), *(x[:700] for x in hits)]
    return "\n".join(found[:most])


def _squeeze(text: str) -> str:
    return re.sub(r"\s", "", text)
