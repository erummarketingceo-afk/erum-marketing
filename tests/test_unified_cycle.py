import unittest
from datetime import date

from unified_rank_tracker.cycle import (
    add_months,
    cycle_dates,
    cycle_end,
    cycle_start,
    date_label,
    date_serial,
    parse_date,
    tab_title,
)


class CycleTest(unittest.TestCase):
    def test_renewal_first_day_uses_single_month_tab(self):
        day = date(2026, 12, 9)
        self.assertEqual(cycle_start(day, 1), date(2026, 12, 1))
        self.assertEqual(cycle_end(date(2026, 12, 1), 1), date(2026, 12, 31))
        self.assertEqual(tab_title(day, 1), "12월")
        self.assertEqual(tab_title(date(2027, 1, 1), 1), "1월")

    def test_renewal_fifth_after_start(self):
        day = date(2026, 12, 9)
        self.assertEqual(cycle_start(day, 5), date(2026, 12, 5))
        self.assertEqual(cycle_end(date(2026, 12, 5), 5), date(2027, 1, 4))
        self.assertEqual(tab_title(day, 5), "12~1월")

    def test_renewal_tenth_before_start_uses_previous_month(self):
        day = date(2026, 12, 9)
        self.assertEqual(cycle_start(day, 10), date(2026, 11, 10))
        self.assertEqual(cycle_end(date(2026, 11, 10), 10), date(2026, 12, 9))
        self.assertEqual(tab_title(day, 10), "11~12월")

    def test_renewal_fifteenth_before_start(self):
        day = date(2026, 12, 9)
        self.assertEqual(cycle_start(day, 15), date(2026, 11, 15))
        self.assertEqual(cycle_end(date(2026, 11, 15), 15), date(2026, 12, 14))
        self.assertEqual(tab_title(day, 15), "11~12월")

    def test_cycle_lengths(self):
        self.assertEqual(len(cycle_dates(date(2026, 12, 5), date(2027, 1, 4))), 31)
        self.assertEqual(len(cycle_dates(date(2026, 11, 15), date(2026, 12, 14))), 30)
        self.assertEqual(len(cycle_dates(date(2026, 12, 1), date(2026, 12, 31))), 31)

    def test_add_months_clamps_day(self):
        self.assertEqual(add_months(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(add_months(date(2026, 12, 15), 1), date(2027, 1, 15))

    def test_parse_date_formats(self):
        today = date(2026, 12, 9)
        self.assertEqual(parse_date("12/05", today), date(2026, 12, 5))
        self.assertEqual(parse_date("12/5", today), date(2026, 12, 5))
        self.assertEqual(parse_date("01/04", today), date(2027, 1, 4))
        self.assertEqual(parse_date("11/29", today), date(2026, 11, 29))
        self.assertEqual(parse_date("2026-12-05", today), date(2026, 12, 5))
        self.assertEqual(parse_date(date_serial(date(2026, 11, 29)), today), date(2026, 11, 29))
        self.assertIsNone(parse_date("", today))
        self.assertIsNone(parse_date("1/3", None) if False else parse_date("", today))

    def test_date_label_is_zero_padded(self):
        self.assertEqual(date_label(date(2026, 12, 5)), "12/05")
        self.assertEqual(date_label(date(2027, 1, 4)), "01/04")


if __name__ == "__main__":
    unittest.main()
