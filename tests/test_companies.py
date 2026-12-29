"""평가 기업 뽑기. 지어낸 모집단으로 규칙을 지키는지 본다."""

import random
from collections import Counter

from eval.companies.choose import (
    ALL_MINIMUM,
    FIRST_MINIMUM,
    GROUP_OF,
    INDUSTRIES,
    SIZES,
    draw,
    enough,
    steady_filers,
)


def make_frame():
    rng = random.Random(1)
    return [
        {
            "corp_code": f"{i:08d}",
            "industry": rng.choice(list(INDUSTRIES)),
            "size": rng.choice(SIZES),
            "market": rng.choice(("코스피", "코스닥", "코스닥")),
            "fiscal_month": rng.choice(("12",) * 15 + ("3",)),
            "statements": rng.choice(("연결", "연결", "연결", "별도만")),
            "corrections": rng.choice(("0", "1")),
        }
        for i in range(1500)
    ]


def test_draw_follows_the_rules_and_repeats():
    frame = make_frame()
    rows, *_ = draw(frame, seed=7)
    chosen = [r for r in rows if not r["use"].startswith("예비")]
    first = [r for r in chosen if r["use"] == "6월"]
    assert len(chosen) == 30 and len({(r["industry"], r["size"]) for r in chosen}) == 30
    assert enough(chosen, ALL_MINIMUM)
    assert Counter(r["industry"] for r in first) == dict.fromkeys(INDUSTRIES, 1)
    assert enough(first, FIRST_MINIMUM)
    assert len({r["corp_code"] for r in rows}) == len(rows)
    assert draw(list(reversed(frame)), seed=7)[0] == rows
    assert draw(frame, seed=8)[0] != rows


def test_no_industry_code_in_two_groups():
    assert len(GROUP_OF) == sum(len(list(codes)) for codes in INDUSTRIES.values())
    assert not {"64", "65", "66"} & set(GROUP_OF)


def report(corp, name):
    return {"corp_code": corp, "stock_code": "000001", "report_nm": name}


def test_only_steady_yearly_filers_are_kept():
    rows = [report("A", f"사업보고서 ({y}.12)") for y in (2023, 2024, 2025)]
    rows += [report("A", "[기재정정]분기보고서 (2025.03)"), report("A", "[첨부정정]사업보고서 (2025.12)")]
    rows += [report("새로상장", f"사업보고서 ({y}.12)") for y in (2024, 2025)]
    rows += [report("결산월변경", n) for n in ("사업보고서 (2023.12)", "사업보고서 (2024.12)", "사업보고서 (2025.06)")]
    rows += [report("리츠", f"사업보고서 (2025.{m})") for m in ("06", "12")]
    rows += [report("거름", f"사업보고서 ({y}.12)") for y in (2022, 2023, 2025)]
    rows += [report("옛정정", f"사업보고서 ({y}.12)") for y in (2023, 2024, 2025)]
    rows += [report("옛정정", "[기재정정]사업보고서 (2020.12)")]
    found = steady_filers(rows)
    assert list(found) == ["A", "옛정정"]
    assert (found["A"]["fiscal_month"], found["A"]["corrections"]) == (12, 1)
