"""초안에서 회사를 부르는 말과 다른 회사 가리기."""

import pytest

from tracer.drafts.names import called, name_places, subject_firm

FIRMS = {"삼성전자", "SK하이닉스", "심텍", "심텍홀딩스", "엠플러스"}


@pytest.mark.parametrize(
    "text, names, found",
    [
        ("심텍은 1987년 설립됐다.", ("심텍",), 1),
        ("심텍홀딩스는 지주회사다.", ("심텍",), 0),
        ("심텍의 최대주주는 심텍홀딩스다.", ("심텍",), 1),
    ],
)
def test_a_longer_name_is_another_company(text, names, found):
    assert len(name_places(text, names)) == found


@pytest.mark.parametrize(
    "text, firm",
    [
        ("SK하이닉스의 3분기 매출액은 90조 원이다.", "SK하이닉스"),
        ("심텍의 매출액은 1.4조 원이다.", ""),
        ("매출액은 1.4조 원이다.", ""),
        ("주요 고객은 삼성전자, SK하이닉스 등이다.", ""),
    ],
)
def test_whose_sentence(text, firm):
    assert subject_firm(text, ("심텍",), FIRMS) == firm


def test_short_name_is_found():
    assert called("한올바이오는 매출이 늘었다.", ("한올바이오파마",)) == ("한올바이오",)
    assert called("한올은 매출이 늘었다.", ("한올바이오파마",)) == ()
