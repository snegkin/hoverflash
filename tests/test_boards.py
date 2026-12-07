"""Файлы плат: генерация заголовка, правка, запись результата перебора Холлов."""
import unittest

from hf import boards
from hf.boardcmd import PERM_TUPLES


class BoardsTest(unittest.TestCase):
    def test_all_board_files_valid(self):
        names = boards.names()
        self.assertTrue({"stm32", "gd32", "at32", "gd32b", "alt1"} <= set(names))
        for b in boards.all_boards():
            h = boards.header(b)
            for macro in ("LEFT_HALL_U_PIN", "OFF_PIN", "BUTTON_PIN", "ADC_CH_VBAT", "BAT_CALIB_ADC"):
                self.assertIn(macro, h, b.name)

    def test_roundtrip(self):
        b = boards.load("at32")
        self.assertEqual(boards.dumps(b), boards.dumps(boards.load("at32")))

    def test_hall_search_reproduces_gd32b(self):
        # первая версия варианта 3: Холлы угаданы с перепутанными разъёмами и порядком
        b = boards.load("gd32b")
        b.hall_left, b.hall_right = ["PB6", "PB7", "PB8"], ["PC9", "PC10", "PA12"]
        # левый мост: перебор нашёл «разъёмы переставлены, UWV» (индекс 1)
        boards.apply_hall_search(b, 0, PERM_TUPLES[1], swap=True)
        self.assertEqual(b.hall_left, ["PC9", "PA12", "PC10"])
        self.assertEqual(b.hall_right, ["PB6", "PB7", "PB8"])
        # правый мост после этого: WVU (индекс 5) без перестановки
        boards.apply_hall_search(b, 1, PERM_TUPLES[5], swap=False)
        self.assertEqual(b.hall_right, ["PB8", "PB7", "PB6"])
        self.assertEqual((b.hall_left, b.hall_right), (boards.load("gd32b").hall_left, boards.load("gd32b").hall_right))

    def test_validation(self):
        b = boards.load("stm32")
        with self.assertRaises(boards.BoardError):
            boards.set_value(b, "latch", "PB5")          # занят Холлом
        b = boards.load("stm32")
        with self.assertRaises(boards.BoardError):
            boards.set_value(b, "vbat", "PB5")           # нет канала АЦП
        b = boards.load("stm32")
        boards.set_value(b, "invert_left", "да")
        self.assertEqual(boards.build_defines(b), {"INVERT_L_DIRECTION": ""})


if __name__ == "__main__":
    unittest.main()
