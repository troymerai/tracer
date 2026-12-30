"""사진에서 읽은 글자를 다듬는 규칙. 글자 인식 모델은 부르지 않는다."""

import numpy
import pytest

from tracer.drafts.layout import Word
from tracer.drafts.photo import _commas, _places, _quarters, _tidy


@pytest.mark.parametrize(
    "seen, meant",
    [
        ("38,455,9", "38,455.9"),
        ("2,34", "2.34"),
        ("566.409.3", "566,409.3"),
        ("1,234,567", "1,234,567"),
        ("12.5", "12.5"),
        ("−3.2", "-3.2"),
        ("1，234", "1,234"),
    ],
)
def test_only_numbers_with_one_meaning_are_mended(seen, meant):
    assert _tidy(seen) == meant


def words(*texts, top=10):
    return [Word(t, 50 * i, 50 * i + 30, top, top + 10, 8, True) for i, t in enumerate(texts)]


@pytest.mark.parametrize(
    "seen, meant",
    [
        (["1025", "2025", "3025", "4025", "1026F"], ["1Q25", "2Q25", "3Q25", "4Q25", "1Q26F"]),
        (["2023", "2024", "2025", "2026"], ["2023", "2024", "2025", "2026"]),
        (["3025", "4025", "2025", "2026"], ["3Q25", "4Q25", "2025", "2026"]),
        (["1026"], ["1026"]),
    ],
)
def test_quarters_in_a_head_row(seen, meant):
    assert [w.text for w in _quarters(words(*seen))] == meant


def test_point_read_for_a_comma():
    assert [w.text for w in _commas(words("14.558", "15,020", "16,331"))] == ["14,558", "15,020", "16,331"]
    assert [w.text for w in _commas(words("1.234", "2.345", "16,331"))] == ["1.234", "2.345", "16,331"]
    assert [w.text for w in _commas(words("1.234", "98"))] == ["1.234", "98"]


def test_words_read_together_are_placed_by_the_gap():
    ink = numpy.full((10, 200, 3), 255, dtype=numpy.uint8)
    ink[:, 0:20] = ink[:, 22:40] = ink[:, 150:170] = ink[:, 172:200] = 0
    assert _places(ink, ["2025", "2026"]) == [(0, 40), (150, 200)]


def test_words_without_a_clear_gap_are_divided_by_letters():
    ink = numpy.zeros((10, 90, 3), dtype=numpy.uint8)
    assert _places(ink, ["ab", "abcdef"]) == [(0, 20), (30, 90)]
