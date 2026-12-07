"""Диагноз стендового импульса на синтетических замерах (без адаптера)."""
import unittest

from hf.bench import Sample, _diagnose


def pulse(rpm, iq, idd, pwm=70, n=20, err=0):
    return [Sample(t=0.05 * i, thr=70, pwm=pwm, rpm=rpm(i) if callable(rpm) else rpm, err=err,
                   iq=iq, id=idd, dc=0.0, hall=1, enable=1) for i in range(n)]


class DiagnoseTest(unittest.TestCase):
    def v(self, samples, stop=""):
        return _diagnose(samples, True, stop, 0.6).verdict

    def test_spinning(self):
        self.assertEqual(self.v(pulse(30, 0.1, 0.0)), "spinning")
        self.assertEqual(self.v(pulse(-32, -0.1, 0.0, pwm=-70)), "spinning")

    def test_held(self):
        self.assertEqual(self.v(pulse(0, 1.2, 0.2), "stall"), "held")
        self.assertEqual(self.v(pulse(0, -1.2, 0.2, pwm=-70), "stall"), "held")

    def test_wrong_halls(self):
        # как на реальном неверном порядке: iq против команды, большой id
        self.assertEqual(self.v(pulse(0, -1.07, 0.76), "stall"), "wrong_halls")

    def test_jerky(self):
        self.assertEqual(self.v(pulse(lambda i: 20 if i % 2 else -20, 0.5, 0.5)), "jerky")

    def test_no_current(self):
        self.assertEqual(self.v(pulse(0, 0.01, 0.02)), "no_current")

    def test_not_enabled(self):
        self.assertEqual(_diagnose(pulse(0, 0, 0), False, "", 0).verdict, "not_enabled")


if __name__ == "__main__":
    unittest.main()
