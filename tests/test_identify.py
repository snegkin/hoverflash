"""Проверка identify на сохранённых регистрах реальных плат (без адаптера).

Запуск: python3 -m unittest discover -s tests
"""
import unittest
from unittest import mock

from hf import identify
from hf.chip import Chip

# GD32F103-плата №4 с заводской (защищённой) прошивкой, прочитано 2026-12-07
GD32B_STOCK = {
    "APB2EN": 0x0000ae3d, "AFIO_MAPR": 0x02008000,
    "TIM1_CR1": 0xd5, "TIM1_CCER": 0xddd, "TIM1_BDTR": 0x1064,
    "TIM8_CR1": 0xc5, "TIM8_CCER": 0xddd, "TIM8_BDTR": 0x1064,
    "GPIOA_CRL": 0xb4004b00, "GPIOA_CRH": 0x22248bbb, "GPIOA_IDR": 0x50cc, "GPIOA_ODR": 0x2000,
    "GPIOB_CRL": 0x443773bb, "GPIOB_CRH": 0xbbb48b34, "GPIOB_IDR": 0xfddb, "GPIOB_ODR": 0x0810,
    "GPIOC_CRL": 0xbb000000, "GPIOC_CRH": 0x2422844b, "GPIOC_IDR": 0x2600, "GPIOC_ODR": 0x2800,
    "GPIOD_CRL": 0x44444428, "GPIOD_CRH": 0x44444444, "GPIOD_IDR": 0xfffc, "GPIOD_ODR": 0,
    "ADC1_CR2": 1, "ADC1_SQR1": 0, "ADC1_SQR2": 0, "ADC1_SQR3": 0, "ADC1_JSQR": 0,
    "ADC2_CR2": 1, "ADC2_SQR1": 0, "ADC2_SQR2": 0, "ADC2_SQR3": 0, "ADC2_JSQR": 0x0035b1cf,
    "ADC3_CR2": 1, "ADC3_SQR1": 0, "ADC3_SQR2": 0, "ADC3_SQR3": 0, "ADC3_JSQR": 0x0035040d,
}

BLANK = {k: (0x44444444 if "_CR" in k and k.startswith("GPIO") else 0) for k in GD32B_STOCK}


def chip(family="gd32f1"):
    return Chip(family, "test", "Cortex-M3", 0x13090414, 256, True, None, "GigaDevice", None)


def fake_run(regs):
    return lambda body, **kw: {k: f"0x{v:08x}" for k, v in regs.items()}


class IdentifyTest(unittest.TestCase):
    def test_gd32b_stock_is_variant3(self):
        with mock.patch.object(identify.ocd, "run", fake_run(GD32B_STOCK)):
            b = identify.read_board()
        self.assertEqual(b.adc_channels, {0, 1, 10, 11, 12, 13, 14, 15})
        scores = {v.num: identify.score(b, v)[0] for v in identify.load_variants()}
        self.assertGreaterEqual(scores[3], 0.9)
        self.assertEqual(max(scores, key=scores.get), 3)
        with mock.patch.object(identify.ocd, "run", fake_run(GD32B_STOCK)), \
             mock.patch.object(identify, "LOG_DIR", identify.LOG_DIR.parent / "logs"):
            self.assertEqual(identify.identify(chip()), 0)

    def test_blank_mcu(self):
        with mock.patch.object(identify.ocd, "run", fake_run(BLANK)):
            self.assertEqual(identify.identify(chip()), 1)

    def test_mode_decode(self):
        self.assertEqual(identify.mode_of(0x0), "analog")
        self.assertEqual(identify.mode_of(0x4), "in")
        self.assertEqual(identify.mode_of(0x8), "in")
        self.assertEqual(identify.mode_of(0x2), "out")
        self.assertEqual(identify.mode_of(0xb), "af")


if __name__ == "__main__":
    unittest.main()
