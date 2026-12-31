"""잰 시간을 p50과 p95로 간추린다."""

import math


def quantile(values: list[float], q: float) -> float:
    """순서대로 세워 q 자리의 값. 사이에 있으면 앞뒤를 나누어 어림한다."""
    ordered = sorted(values)
    place = (len(ordered) - 1) * q
    low = math.floor(place)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (place - low)


def summary(values: list[float]) -> dict:
    return {
        "n": len(values), "p50": round(quantile(values, 0.5), 3), "p95": round(quantile(values, 0.95), 3),
        "mean": round(sum(values) / len(values), 3),
    }


def from_buckets(buckets: dict[str, float], q: float) -> float | None:
    """"0.5초 안에 끝난 것이 몇 개" 꼴로 센 것에서 q 자리의 값을 어림한다."""
    edges = sorted((float(e.replace("+Inf", "inf")), n) for e, n in buckets.items())
    total = edges[-1][1] if edges else 0
    if not total:
        return None
    wanted, low, below = q * total, 0.0, 0.0
    for edge, count in edges:
        if count >= wanted:
            if math.isinf(edge):
                return low
            return low + (edge - low) * (wanted - below) / max(count - below, 1e-9)
        low, below = edge, count
    return low


def add(many: list[dict]) -> dict:
    """여러 번 잰 모델 계기판을 더한다."""
    total: dict = {}
    for one in many:
        for name, value in one.items():
            if isinstance(value, dict):
                box = total.setdefault(name, {})
                for edge, n in value.items():
                    box[edge] = box.get(edge, 0) + n
            else:
                total[name] = total.get(name, 0) + value
    return total


def covered(spans: list[tuple[float, float]]) -> float:
    """겹치는 것을 한 번만 센 시간. 여러 문장을 함께 돌려 더하기만 하면 전체보다 길어진다."""
    total, end = 0.0, -math.inf
    for a, b in sorted(spans):
        if b > end:
            total += b - max(a, end)
            end = b
    return total
