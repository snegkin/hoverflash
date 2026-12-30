import json
import tempfile
import unittest
from pathlib import Path

from hf import chip


class ButtonPinTest(unittest.TestCase):
    def _fw(self, meta: dict) -> Path:
        d = Path(tempfile.mkdtemp())
        fw = d / "x.bin"
        fw.write_bytes(b"\0")
        fw.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
        return fw

    def test_foc_board_button(self):
        fw = self._fw({"firmware": "foc", "set": {}, "board_file": '[pins]\nbutton = "PA1"\n'})
        self.assertEqual(chip._button_pin(fw), "PA1")

    def test_no_pin_for_gen2_key_or_unknown(self):
        self.assertIsNone(chip._button_pin(self._fw({"firmware": "gen2", "board_file": '[pins]\nbutton = "PA1"\n'})))
        self.assertIsNone(chip._button_pin(self._fw({"firmware": "foc", "set": {"POWER_KEY": ""},
                                                     "board_file": '[pins]\nbutton = "PA1"\n'})))
        self.assertIsNone(chip._button_pin(Path(tempfile.mkdtemp()) / "none.bin"))


if __name__ == "__main__":
    unittest.main()
