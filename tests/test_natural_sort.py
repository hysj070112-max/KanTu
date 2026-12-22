"""自然排序算法单元测试。"""

from __future__ import annotations

from kantu.core.playlist import natural_sort_key


def test_numeric_natural_order() -> None:
    """验证 2.jpg 排在 10.jpg 之前。"""
    raw = ["10.jpg", "1.jpg", "20.jpg", "2.jpg", "100.jpg", "3.jpg"]
    ordered = sorted(raw, key=natural_sort_key)
    assert ordered == ["1.jpg", "2.jpg", "3.jpg", "10.jpg", "20.jpg", "100.jpg"]


def test_case_insensitive_natural_order() -> None:
    """验证大小写混合文件名按自然顺序排列。"""
    raw = ["IMG_10.JPG", "img_2.jpg", "Img_1.Jpg"]
    ordered = sorted(raw, key=natural_sort_key)
    assert ordered == ["Img_1.Jpg", "img_2.jpg", "IMG_10.JPG"]


def test_chinese_and_multi_segment_numbers() -> None:
    """验证中文话数与多段章节页码的自然排序。"""
    raw = [
        "第10话_第2页.png",
        "第2话_第10页.png",
        "第2话_第2页.png",
        "第1话_第1页.png",
    ]
    ordered = sorted(raw, key=natural_sort_key)
    assert ordered == [
        "第1话_第1页.png",
        "第2话_第2页.png",
        "第2话_第10页.png",
        "第10话_第2页.png",
    ]


def test_leading_zeros_deterministic_tiebreak() -> None:
    """验证带前导零的同数值文件名具有确定性排序且不会抛出类型比较异常。"""
    raw = ["2.jpg", "02.jpg", "002.jpg", "1.jpg"]
    ordered = sorted(raw, key=natural_sort_key)
    assert ordered[0] == "1.jpg"
    assert set(ordered[1:]) == {"002.jpg", "02.jpg", "2.jpg"}
    # 再次打乱顺序排序结果必须完全一致
    reversed_ordered = sorted(list(reversed(raw)), key=natural_sort_key)
    assert ordered == reversed_ordered
