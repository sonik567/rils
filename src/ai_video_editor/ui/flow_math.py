"""Раскладка «с переносом» без Qt: вычисляет координаты элементов по их размерам.

Отдельно от виджета, чтобы логику можно было проверить тестами без PySide6.
"""
from __future__ import annotations

from typing import List, Sequence, Tuple


def flow_positions(sizes: Sequence[Tuple[int, int]], max_width: int,
                   spacing: int) -> Tuple[List[Tuple[int, int]], int]:
    """Раскладывает элементы (ширина, высота) в строки шириной max_width.

    Возвращает координаты левого верхнего угла каждого элемента и общую высоту.
    Элемент шире max_width не сжимается: он занимает строку целиком.
    """
    positions: List[Tuple[int, int]] = []
    if not sizes:
        return positions, 0
    x = 0
    y = 0
    row_height = 0
    for width, height in sizes:
        if x > 0 and x + width > max_width:
            x = 0
            y += row_height + spacing
            row_height = 0
        positions.append((x, y))
        x += width + spacing
        row_height = max(row_height, height)
    return positions, y + row_height


def natural_width(sizes: Sequence[Tuple[int, int]], spacing: int) -> int:
    """Ширина, если все элементы стоят в одну строку."""
    if not sizes:
        return 0
    return sum(width for width, _h in sizes) + spacing * (len(sizes) - 1)


def minimum_width(sizes: Sequence[Tuple[int, int]]) -> int:
    """Минимальная ширина: самый широкий элемент. Ряд можно сжать до одной кнопки в строке."""
    return max((width for width, _h in sizes), default=0)
