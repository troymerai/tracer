"""1차 계정 9개의 이름 사전."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Account:
    code: str
    name: str
    is_balance: bool  # 재무상태표 계정이면 기간이 아니라 기준일로 센다
    xbrl_ids: tuple[str, ...]
    labels: tuple[str, ...]  # 표와 초안에서 쓰는 다른 이름


ACCOUNTS = {
    a.code: a
    for a in (
        Account(
            "revenue", "매출액", False, ("ifrs-full_Revenue",),
            ("매출액", "매출", "영업수익", "수익", "수익(매출액)"),
        ),
        Account("cost_of_sales", "매출원가", False, ("ifrs-full_CostOfSales",), ("매출원가",)),
        Account(
            "gross_profit", "매출총이익", False, ("ifrs-full_GrossProfit",),
            ("매출총이익", "매출총손실", "매출총손익", "매출이익", "총이익"),
        ),
        Account(
            "sga", "판매비와관리비", False,
            (
                "dart_TotalSellingGeneralAdministrativeExpenses",
                "ifrs-full_SellingGeneralAndAdministrativeExpense",
            ),
            ("판매비와관리비", "판매비와일반관리비", "판매및일반관리비", "판매비및관리비", "판매관리비", "판관비"),
        ),
        Account(
            "operating_income", "영업이익", False, ("dart_OperatingIncomeLoss",),
            ("영업이익", "영업손실", "영업손익", "영업적자"),
        ),
        Account(
            "net_income", "당기순이익", False, ("ifrs-full_ProfitLoss",),
            (
                "당기순이익", "당기순손실", "당기순손익", "순이익", "순손실",
                "분기순이익", "분기순손실", "반기순이익", "반기순손실",
                "연결당기순이익", "연결분기순이익", "연결반기순이익",
            ),
        ),
        Account("assets", "자산총계", True, ("ifrs-full_Assets",), ("자산총계", "자산", "총자산")),
        Account(
            "liabilities", "부채총계", True, ("ifrs-full_Liabilities",),
            ("부채총계", "부채", "총부채"),
        ),
        Account(
            "equity", "자본총계", True, ("ifrs-full_Equity",),
            ("자본총계", "자본", "총자본", "자기자본"),
        ),
    )
}

BY_XBRL_ID = {xbrl_id: a for a in ACCOUNTS.values() for xbrl_id in a.xbrl_ids}


def normalize_label(text: str) -> str:
    """ "Ⅴ. 영업이익(손실) (주석 3)" 같은 이름을 "영업이익"으로 줄인다."""
    text = re.sub(r"\s", "", text)
    text = re.sub(r"^(?:[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX]+|\d+)\.", "", text)
    if text == "수익(매출액)":
        return "매출액"
    return re.sub(r"\([^)]*\)|\[|\]", "", text)


_BY_LABEL = {normalize_label(label): a for a in ACCOUNTS.values() for label in a.labels}


def find_account(label: str) -> Account | None:
    return _BY_LABEL.get(normalize_label(label))
