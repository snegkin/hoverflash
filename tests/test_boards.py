"""Board files: header generation, editing, storing hall search results."""
import unittest
from pathlib import Path

from hf import boards
from hf.boardcmd import PERM_TUPLES


class BoardsTest(unittest.TestCase):
    def test_all_board_files_valid(self):
        names = boards.names()
        self.assertTrue({"stm32", "gd32", "at32", "gd32b", "alt1"} <= set(names))
        for b in boards.all_boards():
            if b.firmware != "foc":
                continue
            h = boards.header(b)
            for macro in ("LEFT_HALL_U_PIN", "OFF_PIN", "BUTTON_PIN", "ADC_CH_VBAT", "BAT_CALIB_ADC"):
                self.assertIn(macro, h, b.name)

    def test_roundtrip(self):
        b = boards.load("at32")
        self.assertEqual(boards.dumps(b), boards.dumps(boards.load("at32")))

    def test_hall_search_reproduces_gd32b(self):
        # first version of variant 3: halls guessed with swapped connectors and order
        b = boards.load("gd32b")
        b.hall_left, b.hall_right = ["PB6", "PB7", "PB8"], ["PC9", "PC10", "PA12"]
        # left bridge: the search found "connectors swapped, UWV" (index 1)
        boards.apply_hall_search(b, 0, PERM_TUPLES[1], swap=True)
        self.assertEqual(b.hall_left, ["PC9", "PA12", "PC10"])
        self.assertEqual(b.hall_right, ["PB6", "PB7", "PB8"])
        # right bridge after that: WVU (index 5) without swap
        boards.apply_hall_search(b, 1, PERM_TUPLES[5], swap=False)
        self.assertEqual(b.hall_right, ["PB8", "PB7", "PB6"])
        self.assertEqual((b.hall_left, b.hall_right), (boards.load("gd32b").hall_left, boards.load("gd32b").hall_right))

    def test_validation(self):
        b = boards.load("stm32")
        with self.assertRaises(boards.BoardError):
            boards.set_value(b, "latch", "PB5")          # used by a hall
        b = boards.load("stm32")
        with self.assertRaises(boards.BoardError):
            boards.set_value(b, "vbat", "PB5")           # no ADC channel
        b = boards.load("stm32")
        boards.set_value(b, "invert_left", "да")
        self.assertEqual(boards.build_defines(b), {"INVERT_L_DIRECTION": ""})

    def test_gen2_board(self):
        b = boards.load("tt-sd22")
        self.assertEqual((b.firmware, b.gen2_layout()), ("gen2", (1, 1, None)))
        self.assertEqual(boards.dumps(b), Path(b.path).read_text())
        with self.assertRaises(boards.BoardError):
            boards.header(b)                              # no board_custom.h for Gen2.x
        with self.assertRaises(boards.BoardError):
            boards.set_value(b, "latch", "PB2")           # pins live in the firmware
        boards.set_value(b, "layout", "2.1.7.1")
        self.assertEqual(b.gen2_layout(), (1, 7, 1))
        with self.assertRaises(boards.BoardError):
            boards.set_value(b, "layout", "2.1")

    def test_gen2_battery_calibration_optional(self):
        b = boards.load("tt-sd22")
        b.bat_set = False                                 # uncalibrated: Gen2.x's own ADC_BATTERY_VOLT
        self.assertNotIn("[battery]", boards.dumps(b))
        boards.set_value(b, "calib_adc", "1500")
        self.assertTrue(b.bat_set)
        self.assertIn("calib_adc     = 1500", boards.dumps(b))

    def test_profile_firmware_mismatch(self):
        from hf import build
        with self.assertRaisesRegex(build.BuildError, "gen2-master"):
            build.build("hovercar", "tt-sd22")
        with self.assertRaises(build.BuildError):
            build.build("gen2-master", "stm32")


if __name__ == "__main__":
    unittest.main()
