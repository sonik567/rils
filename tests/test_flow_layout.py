"""Раскладка рядов кнопок с переносом. Тесты чистой логики, без Qt и без окна.

Здесь проверяется, что ряд переносится и что минимальная ширина ряда — одна кнопка,
а не сумма всех кнопок (именно из-за суммы окна раньше выходили за экран).
"""
import unittest

from ai_video_editor.ui.flow_math import flow_positions, minimum_width, natural_width


class FlowPositionsTests(unittest.TestCase):
    def test_empty_row(self):
        self.assertEqual(flow_positions([], 300, 8), ([], 0))

    def test_fits_in_one_row(self):
        positions, height = flow_positions([(100, 30), (100, 30), (100, 30)], 400, 8)
        self.assertEqual(positions, [(0, 0), (108, 0), (216, 0)])
        self.assertEqual(height, 30)

    def test_wraps_to_next_row(self):
        positions, height = flow_positions([(100, 30), (100, 30), (100, 30)], 250, 8)
        self.assertEqual(positions, [(0, 0), (108, 0), (0, 38)])
        self.assertEqual(height, 68)

    def test_row_height_is_tallest_item_in_row(self):
        positions, height = flow_positions([(100, 30), (100, 50), (100, 20)], 250, 8)
        self.assertEqual(positions[2], (0, 58))
        self.assertEqual(height, 78)

    def test_item_wider_than_row_takes_its_own_line(self):
        positions, height = flow_positions([(50, 20), (500, 20), (50, 20)], 300, 8)
        self.assertEqual(positions, [(0, 0), (0, 28), (0, 56)])
        self.assertEqual(height, 76)

    def test_narrow_width_puts_one_item_per_row(self):
        positions, _h = flow_positions([(80, 20), (80, 20)], 10, 4)
        self.assertEqual(positions, [(0, 0), (0, 24)])


class WidthTests(unittest.TestCase):
    def test_minimum_width_is_widest_item_not_sum(self):
        sizes = [(120, 30), (140, 30), (90, 30), (160, 30)]
        self.assertEqual(minimum_width(sizes), 160)

    def test_natural_width_is_sum_plus_spacing(self):
        sizes = [(120, 30), (140, 30), (90, 30)]
        self.assertEqual(natural_width(sizes, 8), 120 + 140 + 90 + 16)

    def test_empty_widths(self):
        self.assertEqual(minimum_width([]), 0)
        self.assertEqual(natural_width([], 8), 0)


if __name__ == "__main__":
    unittest.main()
