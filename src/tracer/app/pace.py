"""대조가 얼마나 남았는지 어림한다.

이 PC에서 잰 시간(docs/speed.md)에서 시작해, 켜 둔 동안 실제로 걸린 시간에 맞춰 간다. 초안의 글은 보지 않고 문장 수와 시간만 쓴다.
"""

from statistics import median

# 로컬 모델이 읽을 문장이 n개면 START + EACH * n초쯤 걸린다. 10~60문장 초안을 71번 잰 값에 맞췄다
START, EACH = 5, 3.7
READ = 0.65  # 문장 가운데 모델이 읽는 몫. 나머지는 코드가 바로 끝낸다
QUICK = 1  # 이 초 안에 끝난 문장은 모델이 읽지 않은 것으로 본다
# 마지막 두 문장은 길게 생각하느라 오래 끌 수 있어 초를 세지 않는다. 열에 아홉은 25초 안에 끝났다
LAST, LAST_SECONDS = 2, 30
LEAST = 20  # 세 문장이 넘게 남았으면 이보다 일찍 끝나지 않는다
# 이보다 짧은 초안은 길게 생각하는 문장이 하나라도 있느냐에 따라 걸리는 시간이 두세 배 달라진다.
# 한 숫자로 말하면 어느 한쪽은 틀리므로, 없을 때와 하나 있을 때의 시간을 함께 말한다
FEW = 15
FEW_START, FEW_EACH, THINKING = 2, 3, 25


class Pace:
    def __init__(self):
        self._slower: dict[str, list[float]] = {}  # 모델마다, 어림한 것의 몇 배가 걸렸는지

    def usual(self, model: str, local: bool) -> float | None:
        """어림한 시간에 곱할 배수. 재 본 적이 없는 모델이면 None."""
        known = [1.0] * local + self._slower.get(model, [])[-5:]  # 한 번 잰 것에 다 맡기지 않는다
        return median(known) if known else None

    def learn(self, model: str, ends: list[float], took: float) -> None:
        read = sum(e > QUICK for e in ends)
        if read >= 5:  # 몇 문장뿐이면 우연에 크게 흔들린다
            self._slower.setdefault(model, []).append(took / (START + EACH * read))

    def before(self, model: str, local: bool, total: int) -> str:
        """대조를 누르기 전에 보여 줄 말."""
        usual = self.usual(model, local)
        if not usual:
            return ""
        if total < FEW:
            soonest = FEW_START + FEW_EACH * READ * total
            return f"{total}문장이면 보통 {between(usual * soonest, usual * (soonest + THINKING))} 걸립니다."
        return f"{total}문장이면 보통 {spoken(usual * (START + EACH * READ * total))}쯤 걸립니다."


def left(total: int, ends: list[float], now: float, usual: float | None) -> str:
    """대조하는 동안 보여 줄 말. ends는 끝난 문장마다 시작하고 몇 초 뒤에 끝났는지."""
    waiting = total - len(ends)
    if waiting <= 0:
        return "마무리하는 중"
    if waiting <= LAST and now > QUICK:
        since = now - (sorted(ends)[total - LAST - 1] if total > LAST else 0)
        if usual and since < LAST_SECONDS * usual:
            return f"마지막 {waiting}문장은 길면 {spoken(LAST_SECONDS * usual)}쯤 걸립니다"
        return f"마지막 {waiting}문장을 보고 있습니다"
    done = sum(e > QUICK for e in ends)
    if usual is None:  # 지금까지의 빠르기로 어림한다
        return f"약 {spoken(max(LEAST, waiting * now / done))} 남음" if done >= 3 else ""
    to_read = waiting if now > QUICK else READ * total
    # 예상보다 늦어져도 남은 문장만큼은 더 걸린다고 본다. 남은 시간이 0이 된 채 기다리는 일이 없다
    rest = max(LEAST, EACH * to_read, START + EACH * (to_read + done) - now / usual)
    return f"약 {spoken(usual * rest)} 남음"


def between(soonest: float, latest: float) -> str:
    """"10~30초", "50초~1분 10초"."""
    a, b = spoken(soonest), spoken(latest)
    return f"{a.removesuffix('초')}~{b}" if "분" not in a + b else f"{a}~{b}"


def spoken(seconds: float) -> str:
    tens = max(1, round(seconds / 10)) * 10
    if tens < 60:
        return f"{tens}초"
    if tens >= 180:
        return f"{round(seconds / 60)}분"
    return f"{tens // 60}분" + (f" {tens % 60}초" if tens % 60 else "")
