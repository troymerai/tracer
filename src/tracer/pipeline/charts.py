"""그래프의 막대에서 어림한 값을 공시와 견준다.

높이로 구한 값은 정확하지 않다. 그래서 틀렸다고 하지 않고, 크게 벌어질 때만 직접 확인해 보라고 한다.
"""

from dataclasses import dataclass
from decimal import Decimal

from tracer.drafts.charts import Chart
from tracer.facts.calc import Answer, NotFound
from tracer.facts.more import TableCalculator, find_table_account
from tracer.pipeline.tables import read_columns, unit_power

FAR = 0.08  # 축 길이의 8%. 세 보고서에서 어림한 값은 2% 안쪽으로 맞았다


@dataclass(frozen=True)
class Doubt:
    item: str
    period: str
    about: Decimal  # 그래프에서 어림한 값(원)
    answer: Answer


def check_chart(chart: Chart, values: TableCalculator) -> tuple[list[Doubt], int]:
    """크게 다른 것과, 견준 점의 수."""
    calc = values.calc
    power = unit_power(chart.units[0]) if chart.units else None
    if power is None or not chart.scales:
        return [], 0
    low, high = (float(v.replace(",", "")) for v in chart.scales[0].split("~"))
    columns = read_columns(chart.ticks)
    doubts, seen = [], 0
    for series in chart.series:
        account = find_table_account(series.name) if series.name else None
        if not account:
            continue
        for value, column in zip(series.values, columns):
            if value is None or column.forecast or column.reason or column.growth or not column.periods:
                continue
            period = column.periods[0]
            try:
                answer = values.amount(account, period, calc.basis(period)[0])
            except NotFound:
                continue
            seen += 1
            if abs(float(answer.value) / 10**power - value) > FAR * (high - low):
                doubts.append(Doubt(account.name, str(period), Decimal(value) * 10**power, answer))
    return doubts, seen
