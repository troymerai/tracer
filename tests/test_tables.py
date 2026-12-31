"""표를 줄마다 풀어 쓰고, 견주는 계산을 붙이는 부분"""

import re

from tracer.retrieval.periods import ReportPeriod
from tracer.retrieval.tables import in_eok, describe, read_rows

Q3 = ReportPeriod(2026, 3, 12, 56)


def table(head, *lines, title="표"):
    """머리글과 "이름 | 값 | 값" 줄로 표를 만든다. 저장할 때처럼 칸마다 행과 열 이름을 붙인다."""
    cells = [
        [(value, name, f"{title} > {h}") for value, h in zip(values, head, strict=True)]
        for name, *values in lines
    ]
    text = "\n".join(["이름 | " + " | ".join(head), *(" | ".join(line) for line in lines)])
    return read_rows(text, cells, Q3.when)


def show(rows, sentence, unit=None, **more):
    return describe(rows, (), sentence, unit, **more)


STAFF = [
    [("249", "사무직 > 남", "직원 > 직 원 수 > 정규직"), ("253", "사무직 > 남", "직원 > 직 원 수 > 합 계")],
    [("381", "합 계", "직원 > 직 원 수 > 정규직"), ("-", "합 계", "직원 > 직 원 수 > 합 계")],
]
SALES = table(
    ("제56기 3분기", "제55기", "제54기"),
    ("사료", "300", "500", "200"), ("비료", "900", "400", "300"), ("합계", "1,200", "900", "500"),
    title="매출",
)


def test_each_value_is_written_with_its_row_and_column():
    rows = read_rows("머리글\n249 | 253\n381 | -", STAFF, Q3.when)
    assert show(rows, "직원이 많다") == (
        "표 제목: 직원 > 직원수\n[사무직 > 남] 정규직 = 249; 합계 = 253\n[합계] 정규직 = 381; 합계 = -"
    )


def test_text_without_columns_has_no_rows():
    assert read_rows("본문", [[("본문", "", "")]], Q3.when) == ()


def test_terms_are_written_as_years():
    assert "제56기 3분기(2026년 1~9월) = 300; 제55기(2025년) = 500" in show(SALES, "사료 매출")


def test_long_tables_keep_the_rows_the_sentence_names():
    rows = table(("금액",), *((f"품목{i:03}", str(i)) for i in range(300)), ("황산니켈", "77"))
    text = show(rows, "황산니켈을 판다")
    assert "[황산니켈] 금액 = 77" in text and len(text) < 1700


def test_rows_of_dashes_are_shown_only_when_asked_about():
    rows = table(("금액",), ("임대업", "-"), ("제조업", "10"))
    assert "[임대업] 금액 = -" in show(rows, "임대업 매출이 있다")
    assert "임대업" not in show(rows, "제조업 매출이 있다")


def test_money_is_also_written_in_eok():
    rows = table(("차입금액", "지분율", "주식수"), ("산업은행", "31,000,000", "12.5", "40,000,000"))
    text = show(rows, "310억 원을 빌렸다", "천원")
    assert "차입금액 = 31,000,000(310억 원)" in text
    assert text.count("억 원") == 1  # 비율과 주식 수에는 붙이지 않는다
    assert "억 원" not in show(rows, "산업은행에서 빌렸다", "천원")


def test_mistyped_decimal_point():
    assert "28.43%" in show(table(("비중",), ("서비스", "28,43%")), "서비스 비중")


def test_changes_compare_only_the_same_length():
    text = show(SALES, "사료 매출이 늘었다")
    assert "(계산) 사료" not in text  # 아홉 달과 한 해는 견주지 않는다
    prices = table(("제56기 3분기", "제55기", "제54기"), ("우유 가격", "40", "37", "42"))
    assert "2026년 1~9월(40)은 2025년(37)보다 크다, 2024년(42)보다 작다" in show(prices, "우유 가격이 올랐다")


def test_changes_follow_the_years_in_the_sentence():
    prices = table(("제56기 3분기", "제55기", "제54기"), ("우유 가격", "40", "37", "42"))
    assert "2024년(42)" not in calculated(show(prices, "우유 가격은 2025년부터 올랐다"))
    assert "2025년(37)" not in calculated(show(prices, "우유 가격은 2024년보다 2026년에 낮아졌다"))


def test_ranking_leaves_out_totals():
    note = calculated(show(SALES, "매출이 가장 큰 것은 비료다"))
    assert "제56기 3분기(2026년 1~9월) 순위: 1위 비료(900), 2위 사료(300)" in note
    # "2025년보다 많다"는 순위를 묻는 말이 아니다.
    assert "순위" not in show(SALES, "비료 매출은 2025년보다 많다")


def test_shares_and_multiples():
    assert "제56기 3분기(2026년 1~9월)에서 차지하는 비중: 비료 75.0%" in show(SALES, "비료의 비중은 75%다")
    price = table(("제56기 3분기", "제54기"), ("금선 가격", "203", "100"))
    assert "2024년(100)의 2.03배" in show(price, "금선 가격은 두 배를 넘는다")
    people = table(("직원수",), ("남", "193"), ("여", "100"))
    assert "남(193)은 여(100)의 1.93배" in show(people, "남성이 여성의 두 배다")


def test_home_and_abroad_inside_one_product():
    rows = table(
        ("제56기 3분기",), ("사료 > 내수", "10"), ("사료 > 수출", "190"), ("비료 > 내수", "700"), ("비료 > 수출", "100"),
        ("합계 > 내수", "710"), ("합계 > 수출", "290"), ("합계 > 합계", "1,000"),
    )
    assert "사료 안에서: 내수 5.0%, 수출 95.0%" in show(rows, "사료는 대부분 국내에서 팔린다")
    assert "합계 > 내수 71.0%" in show(rows, "매출의 대부분은 국내에서 나온다")


def grouped(text, *cells):
    """값이 든 칸만 저장하므로 "변동금리 차입금"처럼 한 칸뿐인 줄은 원문에만 있다."""
    return read_rows(text, [[(v, name, "당분기말") for v in values] for name, *values in cells], Q3.when)


def test_a_line_with_one_cell_names_the_rows_below():
    text = "구분 | 당분기말\n변동금리 차입금\n1년 미만 | 336\n고정금리 차입금\n1년 미만 | 240\n합계 | 576"
    shown = show(grouped(text, ("1년 미만", "336"), ("1년 미만", "240"), ("합계", "576")), "차입금")
    assert "[변동금리 차입금 > 1년 미만] 당분기말(2026년 9월 말) = 336" in shown
    assert "[고정금리 차입금 > 1년 미만]" in shown
    assert "[합계] " in shown  # 표 전체의 합계는 마지막 묶음에 들지 않는다


def test_a_row_without_values_is_kept_when_the_sentence_names_it():
    text = "인허가 | 당분기말\n사용업 허가 | 28조\n유해화학물질 제조업 허가"
    rows = grouped(text, ("사용업 허가", "28조"))
    assert "[유해화학물질 제조업 허가]" in show(rows, "유해화학물질 제조업 허가를 받았다")
    assert "제조업" not in show(rows, "직원이 늘었다")


def test_three_month_columns_are_not_the_whole_period():
    rows = read_rows(
        "전력비 | 849 | 1,640",
        [[("849", "전력비", "당분기 > 3개월"), ("1,640", "전력비", "당분기 > 누적")]], Q3.when,
    )
    assert "3개월(2026년 7~9월) = 849" in show(rows, "전력비")
    assert "누적(2026년 1~9월) = 1,640" in show(rows, "전력비")


def calculated(text):
    return "\n".join(re.findall(r"^\(계산\).*", text, re.M))


def test_two_rows_named_in_the_sentence_are_compared():
    rows = table(
        ("제56기 3분기", "제55기"),
        ("냉연", "4,517", "5,699"), ("열연", "2,084", "2,933"), ("후판", "1,867", "2,409"),
        title="생산",
    )
    shown = show(rows, "냉연을 열연보다 두 배 넘게 만들었다.")
    assert "제56기 3분기(2026년 1~9월): 냉연(4,517)은 열연(2,084)보다 크다 (열연의 2.17배)" in shown
    assert "열연의" not in show(rows, "냉연을 1년 전보다 두 배 넘게 만들었다.")


def test_total_rows_are_matched_by_their_short_name():
    rows = table(("제56기 3분기",), ("부채총계", "450"), ("자본총계", "100"), ("자본금", "20"))
    assert "부채(450)은 자본(100)보다 크다 (자본의 4.50배)" in show(rows, "부채는 자본의 네 배가 넘는다.")


def test_second_place_needs_the_ranking():
    rows = table(("지분율",), ("가나", "36.6"), ("다라", "8.3"), ("마바", "9.6"))
    assert "2위 마바(9.6)" in show(rows, "2대 주주는 다라다.")


def test_the_rest_is_not_ranked():
    rows = table(("제56기 3분기",), ("기타", "900"), ("사료", "300"), ("비료", "200"), ("합계", "1,400"))
    assert "1위 사료(300)" in show(rows, "매출이 가장 많은 것은 사료다.")


def test_lines_of_a_list_are_counted():
    rows = table(("업종",), ("비나", "봉제"), ("라오", "봉제"), ("필리핀", "가방"))
    assert "모두 3줄" in show(rows, "해외 법인은 3곳이다.")
    assert "줄 수" not in show(rows, "해외 법인이 있다.")
    # 숫자가 적힌 표는 합계를 따로 적으므로 세지 않는다.
    assert "줄 수" not in show(SALES, "품목은 3개다.")


def test_the_same_names_in_several_groups():
    heads = "제35기 3분기"
    rows = [
        (value, f"{group} > {name}", f"매출 > {heads}") for group, name, value in (
            ("상품", "내수", "900"), ("상품", "수출", "10"), ("제품", "내수", "60"), ("제품", "수출", "160"),
            ("합계", "내수", "960"), ("합계", "수출", "170"),
        )
    ]
    sales = read_rows("\n".join(["머리글", *(f"{n} | {v}" for v, n, _ in rows)]), [[r] for r in rows], Q3.when)
    assert "내수(60)은 수출(160)보다 작다" in show(sales, "제품은 내수가 수출보다 많다.")
    assert "국내" not in show(sales, "국내보다 해외에서 더 판다.")
    assert "내수(960)은 수출(170)보다 크다" in show(sales, "국내보다 해외에서 더 판다.")


def test_nine_months_are_not_compared_with_a_year():
    rows = table(("제56기 3분기", "제55기"), ("유류", "262", "295"), title="매출")
    assert "295" not in show(rows, "유류매출은 1년 전보다 줄었다.")
    assert "295" in show(rows, "유류매출은 2025년 한 해보다 적다.")
    both = table(("제56기 3분기", "제55기 3분기", "제55기"), ("유류", "262", "210", "295"), title="매출")
    assert "295" in show(both, "유류매출은 1년 전보다 늘었다.")
    assert "제55기(2025년 한 해) = 295" in show(rows, "유류매출은 이미 2025년 한 해의 절반을 넘었다.")


def test_paragraph_amounts_are_also_shown_in_eok():
    text = "각각 7,500,000천원 및 500,000천원을 상환"
    assert in_eok(text, "80억 원을 갚았다") == "각각 7,500,000천원(75억 원) 및 500,000천원(5억 원)을 상환"
    assert in_eok(text, "사채를 갚았다") == text


def test_the_largest_holder_is_named():
    rows = table(("기말 지분율",), ("홀딩스", "29.59"), ("곽정소", "0.07"), ("계", "31.27"))
    assert "1위 홀딩스(29.59)" in show(rows, "최대주주는 곽정소다.")
    assert "1위" not in show(rows, "최대주주 홀딩스의 지분율은 29.59%다.")


def test_long_owner_tables_keep_the_total_and_the_owner():
    rows = table(
        ("지분율",), ("홍길동 > 본인", "32.69"),
        *((f"친척{i:03} > 특수관계인", "0.1") for i in range(200)), ("계", "63.13"),
    )
    text = show(rows, "최대주주 쪽 지분은 특수관계인까지 합쳐 60%가 넘는다")
    assert "지분율 = 32.69" in text and "지분율 = 63.13" in text


def test_more_at_home_means_more_than_abroad():
    rows = table(("제56기 3분기",), ("부품 > 내수", "437"), ("부품 > 수출", "120"))
    assert "내수(437)은 수출(120)보다 크다" in show(rows, "부품은 국내에서 더 많이 팔린다.")
    assert "수출(120)은 내수(437)보다 작다" in show(rows, "부품은 해외에서 더 많이 팔린다.")
    assert "보다" not in show(rows, "부품은 국내에서 팔린다.")


def test_opening_and_closing_balances_are_compared():
    rows = table(("기초장부가액", "당기상각", "기말장부가액"), ("기계장치", "8,762", "1,192", "7,819"), title="설비")
    assert "(계산) 기계장치 장부가액: 기말(7,819)은 기초(8,762)보다 작다" in show(rows, "기계장치 장부가액은 줄었다")
    assert "기초(8,762)" not in show(rows, "기계장치를 쓴다")


def test_opening_and_closing_rows_are_compared():
    rows = table(("제56기 3분기", "제55기"), ("기초금액", "52", "40"), ("설정", "13", "12"), ("기말금액", "65", "52"))
    assert "(계산) 금액 제56기 3분기(2026년 1~9월): 기말(65)은 기초(52)보다 크다" in show(rows, "손실충당금은 2026년 들어 늘었다")


def test_total_sales_is_not_a_business():
    rows = table(("매출액",), ("의약품", "433"), ("금속", "250"), ("총매출액", "1,064"), ("사업부 매출액", "433"))
    assert "매출액 순위: 1위 의약품(433), 2위 금속(250)" in show(rows, "가장 큰 사업은 의약품이다")


def test_yes_and_no_are_spelled_out():
    rows = table(("매입액", "특수관계 여부"), ("가나메탈", "133", "여"), ("다라금속", "124", "부"))
    text = show(rows, "원재료를 가장 많이 사 오는 곳은 가나메탈이다")
    assert "특수관계 여부 = 여(그렇다)" in text and "특수관계 여부 = 부(아니다)" in text


def test_empty_export_rows_are_pointed_out():
    rows = table(("금액", "중량"), ("강판 > 수출", "-", "-"), ("강판 > 내수", "128", "112"), ("강관 > 수 출", "-", "-"))
    assert "(계산) 수출 줄의 값은 모두 '-'이다. 수출이 없다" in show(rows, "제품을 모두 국내에서만 판다")
    assert "수출이 없다" not in show(rows, "강판을 판다")


def test_long_tables_lose_the_oldest_year_first():
    rows = table(("제56기 3분기", "제55기", "제54기"), *((f"품목{i:02}", *["1,234,567,890"] * 3) for i in range(16)))
    text = show(rows, "품목들의 매출이 2025년보다 줄었다")
    assert text.count("[품목") == 16 and "2024년" not in text
    assert "2024년" in show(rows, "품목들의 매출이 2024년부터 줄었다")


def test_english_names_said_in_korean():
    rows = table(
        ("금액",), *((f"제품{i:03} > 내수", "1,000") for i in range(90)), ("VALVE > 내수", "241"), ("VALVE > 수출", "146")
    )
    text = show(rows, "밸브는 수출보다 내수가 많다")
    assert "[VALVE > 내수] 금액 = 241" in text and "수출(146)은 내수(241)보다 작다" in text


def test_rows_of_the_month_in_the_sentence_come_first():
    rows = table(("등급",), *((f"2025.0{m}.{d:02} > 회사채 평가 결과", "3") for m in range(1, 10) for d in range(10, 20)), ("2026.09.17 > 회사채", "4"))
    assert "2026.09.17" in show(rows, "회사채 등급은 2026년 9월에도 같다")


def test_the_size_of_a_change_is_worked_out():
    price = table(("제56기 3분기말", "제55기말"), ("철근 가격", "968,000", "788,000"))
    assert "보다 180,000(22.8%) 크다" in show(price, "철근 가격은 톤당 18만 원 올랐다")
    assert "보다 크다" in show(price, "철근 가격이 올랐다")
    rate = table(("제56기 3분기", "제55기"), ("평균 가동률", "91.5", "95.0"))
    assert "보다 3.5%p 작다" in show(rate, "가동률이 3%포인트 넘게 떨어졌다")


def test_pay_is_shown_in_man_won():
    staff = table(("1인평균급여액",), ("합계", "80"))
    assert "80(8,000만 원)" in show(staff, "1인당 평균 급여는 8천만 원이다", "백만원")


def test_merged_cells_are_filled_from_the_row_above():
    cells = [
        [("제품", "제지", "매출유형"), ("산업용지", "제지", "품목"), ("내수", "제지", "품목"), ("70,262", "제지", "매출액")],
        [("수출", "제지", "품목"), ("36,142", "제지", "매출액")],
        [("106,404", "합계", "매출액")],
    ]
    rows = read_rows("머리글\n제품 | 산업용지 | 내수 | 70,262\n수출 | 36,142\n106,404", cells, Q3.when)
    text = show(rows, "수출이 적다")
    assert "[제지] 매출유형 = 제품; 품목 = 산업용지; 품목 = 수출; 매출액 = 36,142" in text
    assert "[합계] 매출액 = 106,404" in text


def test_the_group_of_the_two_rows_is_named():
    cells = [
        [("10", f"{group} > {way}", "제56기 3분기") if way == "내수" else ("20", f"{group} > {way}", "제56기 3분기")]
        for group in ("제품", "상품") for way in ("내수", "수출")
    ]
    rows = read_rows("머리글\n10\n20\n10\n20", cells, Q3.when)
    assert "(계산) 상품, " in show(rows, "상품은 내수보다 수출이 많다")


def test_prices_written_with_their_unit():
    price = table(("제56기 3분기말", "제55기말"), ("철근", "968,000원/Ton", "788,000원/Ton"))
    text = show(price, "철근은 톤당 18만 원 올랐다", "백만원")
    assert "968,000원/Ton;" in text and "보다 180,000(22.8%) 크다" in text


def test_a_channel_without_sales_is_pointed_out():
    rows = table(("제56기 3분기", "제55기"), ("백화점", "90", "80"), ("홈쇼핑", "-", "-"))
    assert "(계산) 홈쇼핑 줄의 값은 모두 '-'이다. 홈쇼핑이 없다" in show(rows, "홈쇼핑에서도 옷을 판다")
    assert "홈쇼핑이 없다" not in show(rows, "백화점에서 옷을 판다")


def test_gains_and_losses_are_told_from_the_sign():
    rows = table(("지분법손익", "기말금액"), ("가나홀딩스", "(29,447)", "344,516"), ("다라", "37,282", "408,314"))
    text = show(rows, "가나홀딩스 때문에 지분법손실을 봤다")
    assert "지분법손익 = (29,447)(손실); 기말금액 = 344,516" in text and "지분법손익 = 37,282(이익)" in text
    assert "(손실)" not in show(rows, "가나홀딩스 주식을 갖고 있다")
    assert "(손실)" not in show(rows, "가나홀딩스 때문에 지분법손실을 봤다", signs=False)
    margin = table(("제56기 3분기",), ("설치 > 매출액", "16,636"), ("설치 > 매출총이익", "(160)"))
    said = show(margin, "설치는 매출총이익이 적자다")
    assert "= (160)(손실)" in said
    assert "(계산) 설치 > 매출총이익 제56기 3분기(2026년 1~9월): (160)(손실)이므로 적자다" in said


def test_parts_are_compared_by_their_totals():
    """부문마다 회사별 줄이 있으면 한 회사의 줄이 아니라 부문의 "계"를 견준다."""
    rows = table(
        ("제55기", "제54기"),
        ("방산사업부문 > 가나", "34", "20"), ("방산사업부문 > 다라", "28", "22"), ("방산사업부문 > 계", "62", "42"),
        ("통신사업부문 > 가나", "12", "28"), ("통신사업부문 > 마바", "3", "5"), ("통신사업부문 > 계", "15", "33"),
    )
    assert "통신(33)은 방산(42)보다 작다" in show(rows, "2024년 통신 매출은 방산 매출보다 많았다")
    assert "통신(33)은 방산(42)보다 작다" in show(rows, "2024년에는 방산 사업보다 통신 사업에서 매출을 더 올렸다")


def test_a_new_holder_is_pointed_out():
    rows = table(("전기말 > 주식수", "당분기말 > 주식수"), ("가나산업(주)", "0", "662,401"), ("김철수", "10", "20"))
    assert "그사이에 새로 생겼다" in show(rows, "가나산업은 2026년에 주주가 됐다")
    assert "그사이에 새로 생겼다" not in show(rows, "김철수는 2026년에 주주가 됐다")
