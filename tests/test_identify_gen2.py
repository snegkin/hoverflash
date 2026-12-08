"""identify for GD32F130: the stock TT-SD2.2 master registers fit the Gen2.x 2.1.1 family of layouts."""
import json
import unittest
from pathlib import Path

from hf import identify_gen2 as g
from hf.build import DEFAULT_GEN2_DIR

DATA = Path(__file__).parent / "data" / "tt-sd22-master-stock.json"


@unittest.skipUnless((DEFAULT_GEN2_DIR / "HoverBoardGigaDevice").is_dir(), "no gen2 sources")
class IdentifyGen2Test(unittest.TestCase):
    def setUp(self):
        regs = json.loads(DATA.read_text())["regs"]
        self.pins = g.Pins({k: int(v, 16) for k, v in regs.items()})
        self.layouts = {lay.name: lay for lay in g.load_layouts(DEFAULT_GEN2_DIR)}

    def test_decode(self):
        p = self.pins
        self.assertEqual((p.mode("PA8"), p.af("PA8")), ("AF", 2))
        self.assertEqual(p.mode("PB11"), "in")
        self.assertEqual(p.mode("PA4"), "analog")
        self.assertEqual((p.mode("PB10"), p.level("PB10")), ("out", 1))
        self.assertEqual((p.mode("PB2"), p.level("PB2")), ("out", 0))
        self.assertFalse(p.blank())

    def test_211_fits(self):
        self.assertIn("2.1.1", self.layouts)
        s, rows = g.score(self.pins, self.layouts["2.1.1"])
        self.assertEqual(s, 1.0)
        self.assertLess(g.score(self.pins, self.layouts["2.1.2"])[0], 0.9)


if __name__ == "__main__":
    unittest.main()
