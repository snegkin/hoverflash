"""Translation catalog: every marked string is translated and keeps the same placeholders."""
import string
import unittest

from hf import i18n


def fields(s: str) -> set:
    return {f for _lit, f, spec, _conv in string.Formatter().parse(s) if f is not None}


class I18nTest(unittest.TestCase):
    def test_catalogs_complete_and_consistent(self):
        found = i18n.extract(i18n.sources())
        for lang in i18n.LANGS[1:]:
            cat = i18n.load_po(i18n.LOCALES / f"{lang}.po")
            missing = [m for m in found if m not in cat]
            self.assertEqual(missing, [], f"{lang}: untranslated")
            for m in found:
                if "{" in m:
                    self.assertEqual(fields(m), fields(cat[m]), f"{lang}: placeholders differ in {m!r}")

    def test_setup_switches_language(self):
        try:
            i18n.setup("ru")
            self.assertEqual(i18n._("Main loop"), "Основной цикл")
            i18n.setup("en")
            self.assertEqual(i18n._("Main loop"), "Main loop")
            i18n.setup("xx")
            self.assertEqual(i18n.lang(), "en")
        finally:
            i18n.setup("en")


if __name__ == "__main__":
    unittest.main()
