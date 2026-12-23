# -*- coding: utf-8 -*-
import unittest

from geol_route_mapper.core.outcrop_points import label_colour


class UnitColourTest(unittest.TestCase):
    def test_numbered_units_of_one_letter_get_their_own_colours(self):
        self.assertEqual(len({label_colour(f"A{n}") for n in range(1, 5)}), 4)
        self.assertEqual(label_colour("A1"), label_colour("A"))
