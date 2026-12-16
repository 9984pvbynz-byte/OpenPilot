import pytest

from openpilot_runtime.agent.tools import COMPARE, ToolRegistry
from openpilot_runtime.text_comparison import compare_texts


@pytest.mark.parametrize(("left", "right", "position", "single"), [
    ("", "", None, False),
    ("文😀" * 32768, "文😀" * 32768, None, False),
    ("", "甲", 1, True),
    ("😀甲", "😀乙", 2, True),
    ("a\nb", "a\r\nb", 2, True),
    ("甲乙丙", "甲丙", 2, True),
    ("a" * 65536, "a" * 65535, 65536, True),
    ("甲乙丙", "甲丁戊", 2, False),
    ("甲" * 6000, "甲" * 6000 + "丁戊", 6001, False),
])
def test_exact_difference_uses_original_code_points(left, right, position, single):
    output = ToolRegistry().validate_output(COMPARE, compare_texts("A", left, "B", right))
    assert output["equal"] == (position is None)
    assert output["first_difference"] == position
    assert output["single_change"] is single
    for name, text in (("left", left), ("right", right)):
        side = output[name]
        start = side["quote_start"] - 1
        assert side["length"] == len(text)
        assert side["quote"] == text[start:start + len(side["quote"])]
        if position and position <= len(text):
            assert start < position <= start + len(side["quote"])
