"""hf.elf against binutils on a built firmware (skipped if there is none or no binutils)."""
import glob
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hf import ROOT
from hf.elf import Elf

ELFS = sorted(glob.glob(str(ROOT / "firmware" / "*.elf")))[:3]


@unittest.skipUnless(ELFS and shutil.which("arm-none-eabi-nm") and shutil.which("arm-none-eabi-objcopy"),
                     "needs built firmware and binutils")
class ElfTest(unittest.TestCase):
    def test_symbols_and_image_match_binutils(self):
        for f in ELFS:
            nm = {}
            for line in subprocess.run(["arm-none-eabi-nm", f], capture_output=True, text=True).stdout.splitlines():
                p = line.split()
                if len(p) == 3 and p[1] in "bBdD":
                    nm[p[2]] = int(p[0], 16)
            e = Elf(Path(f))
            self.assertEqual(e.symbols(), nm, f)
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / "o.bin"
                subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", f, str(out)], check=True)
                self.assertEqual(e.image(), out.read_bytes(), f)


if __name__ == "__main__":
    unittest.main()
