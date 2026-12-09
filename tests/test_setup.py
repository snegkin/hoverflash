"""Setup menu: which options are offered per firmware/handles, config.h edits, files, scripted menu run."""
import tempfile
import unittest
from pathlib import Path

from hf import options as opts
from hf import setupcmd


class OptionsTest(unittest.TestCase):
    def test_defaults_match_hovercar(self):
        sel = opts.defaults("foc", "hovercar")
        sets, unsets = opts.config_edits("foc", "hovercar", "hovercar", sel)
        self.assertEqual(sets["CTRL_MOD_REQ"], "VLT_MODE")
        self.assertIn("MULTI_MODE_DRIVE", sets)
        self.assertEqual((sets["I_MOT_MAX"], sets["I_DC_MAX"]), ("15", "17"))
        self.assertIn("ELECTRIC_BRAKE_ENABLE", unsets)
        self.assertNotIn("ELECTRIC_BRAKE_MAX", sets)

    def test_ebrake(self):
        sel = dict(opts.defaults("foc", "hovercar"), release="ebrake", ebrake_strength=250)
        sets, unsets = opts.config_edits("foc", "hovercar", "hovercar", sel)
        self.assertEqual((sets["CTRL_MOD_REQ"], sets["ELECTRIC_BRAKE_MAX"]), ("TRQ_MODE", "250"))
        self.assertNotIn("ELECTRIC_BRAKE_ENABLE", unsets)
        self.assertIsNone(opts.status(opts.BY_KEY["ebrake_strength"], "foc", "hovercar", sel))
        sel["release"] = "brake"
        self.assertIsNotNone(opts.status(opts.BY_KEY["ebrake_strength"], "foc", "hovercar", sel))

    def test_availability(self):
        foc = opts.defaults("foc", "throttle-only")
        self.assertIsNotNone(opts.status(opts.BY_KEY["reverse"], "foc", "throttle-only", foc))     # no brake handle
        self.assertIsNone(opts.status(opts.BY_KEY["reverse"], "foc", "hovercar", foc))
        self.assertIsNotNone(opts.status(opts.BY_KEY["release"], "gen2", "gen2-master", {}))    # FOC-only option
        sel = dict(opts.defaults("foc", "hovercar"), motor_ctrl="sin", release="coast")
        self.assertIsNotNone(opts.status(opts.BY_KEY["release"], "foc", "hovercar", sel))       # TRQ needs FOC_CTRL
        self.assertEqual(opts.handle_profiles("gen2"), ["gen2-master"])
        self.assertEqual(opts.companions("gen2-master"), ["gen2-master", "gen2-slave"])

    def test_slave_gets_shared_options_only(self):
        sel = dict(opts.defaults("gen2", "gen2-master"), g2_motor="bc", g2_inactivity=20)
        master, _ = opts.config_edits("gen2", "gen2-master", "gen2-master", sel)
        slave, slave_unsets = opts.config_edits("gen2", "gen2-master", "gen2-slave", sel)
        self.assertEqual(master["INACTIVITY_TIMEOUT"], "20")
        self.assertNotIn("INACTIVITY_TIMEOUT", slave)
        self.assertIn("BLDC_BC", slave)
        self.assertIn("BLDC_SINE", slave_unsets)

    def test_gen2_cart_handles(self):
        from hf.profiles import PROFILES
        sel = opts.defaults("gen2", "gen2-master")
        self.assertEqual(sel["g2_handles"], "cart")            # default = the profile itself (same binary)
        self.assertIn("PILOT_CART", PROFILES["gen2-master"]["set"])
        sets, _ = opts.config_edits("gen2", "gen2-master", "gen2-master", sel)
        self.assertIn("PILOT_CART", sets)
        _, unsets = opts.config_edits("gen2", "gen2-master", "gen2-master", dict(sel, g2_handles="speed_steer"))
        self.assertIn("PILOT_CART", unsets)
        slave, slave_unsets = opts.config_edits("gen2", "gen2-master", "gen2-slave", sel)
        self.assertNotIn("PILOT_CART", slave)                   # the slave has no handles
        self.assertNotIn("PILOT_CART", slave_unsets)
        self.assertEqual(sets["CART_IDLE_OFF_MS"], "10000")      # = the default of Inc/PilotCart.h
        sets, _ = opts.config_edits("gen2", "gen2-master", "gen2-master", dict(sel, g2_park_off=0))
        self.assertEqual(sets["CART_IDLE_OFF_MS"], "0")
        self.assertNotIn("CART_IDLE_OFF_MS", slave)
        self.assertIsNotNone(opts.status(opts.BY_KEY["g2_park_off"], "gen2", "gen2-master",
                                         dict(sel, g2_handles="speed_steer")))


    def test_power_key(self):
        for fw, prof, key in (("foc", "hovercar", "power"), ("gen2", "gen2-master", "g2_power")):
            sel = dict(opts.defaults(fw, prof))
            sets, unsets = opts.config_edits(fw, prof, prof, sel)
            self.assertIn("POWER_KEY", unsets)
            sel[key] = "key"
            sets, _ = opts.config_edits(fw, prof, prof, sel)
            self.assertIn("POWER_KEY", sets)
            self.assertNotIn("INACTIVITY_TIMEOUT", sets)          # no idle power-off with the key
        slave, _ = opts.config_edits("gen2", "gen2-master", "gen2-slave", sel)
        self.assertIn("POWER_KEY", slave)                         # the slave is powered by the key too

    def test_power_key_needs_adc_button(self):
        from hf import boards
        sel = dict(opts.defaults("foc", "hovercar"), power="key")
        sets, _ = opts.config_edits("foc", "hovercar", "hovercar", sel, boards.load("stm32"))     # button PA1
        self.assertIn("POWER_KEY", sets)
        sets, _ = opts.config_edits("foc", "hovercar", "hovercar", sel, boards.load("gd32b"))     # button PC14
        self.assertNotIn("POWER_KEY", sets)
        self.assertIn("BUTTON_ADC_CH           ADC_CHANNEL_1", boards.header(boards.load("stm32")))


class SetupFileTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.old = setupcmd.SETUPS_DIR
        setupcmd.SETUPS_DIR = Path(self.td.name)

    def tearDown(self):
        setupcmd.SETUPS_DIR = self.old
        self.td.cleanup()

    def test_roundtrip(self):
        s = setupcmd.Setup("x", "at32", "hovercar", {"release": "ebrake", "ebrake_strength": 300, "hold": True})
        setupcmd.save(s)
        t = setupcmd.load("x")
        self.assertEqual((t.board, t.profile, t.values), (s.board, s.profile, s.values))
        self.assertEqual(setupcmd.dumps(t), setupcmd.dumps(s))

    def test_bad_file(self):
        (setupcmd.SETUPS_DIR / "bad.toml").write_text('board = "tt-sd22"\nprofile = "hovercar"\n')
        with self.assertRaises(setupcmd.SetupError):
            setupcmd.load("bad")
        (setupcmd.SETUPS_DIR / "bad.toml").write_text('board = "at32"\nprofile = "hovercar"\n[options]\nimax = 99\n')
        with self.assertRaises(setupcmd.SetupError):
            setupcmd.load("bad")

    def test_scripted_menu(self):
        answers = iter(["at32", "hovercar", "car", "release", "3", "ebrake_strength", "250", "s", "q"])
        out = []
        menu = setupcmd.Menu(ask=lambda prompt: "", say=out.append)
        boards = [b.name for b in setupcmd.boardsmod.all_boards()]

        def ask(prompt):
            a = next(answers)
            if a in boards:
                return str(boards.index(a) + 1)
            if a in ("hovercar", "throttle-only"):
                return str(opts.handle_profiles("foc").index(a) + 1)
            if a in opts.BY_KEY:                 # option key -> its number in the shown menu
                shown = [o for o in opts.OPTIONS if o.kind != "fixed"
                         and opts.status(o, "foc", "hovercar", menu_state["s"].values) is None]
                return str(shown.index(opts.BY_KEY[a]) + 1)
            return a

        menu_state = {}
        orig_show = menu.show
        menu.show = lambda s: (menu_state.update(s=s), orig_show(s))[1]
        menu.ask = ask
        self.assertEqual(menu.run(None), 0)
        t = setupcmd.load("car")
        self.assertEqual((t.board, t.values["release"], t.values["ebrake_strength"]), ("at32", "ebrake", 250))


if __name__ == "__main__":
    unittest.main()
