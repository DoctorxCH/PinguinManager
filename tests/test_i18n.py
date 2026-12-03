"""Tests for i18n locale loading and translation keys."""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pinguin_manager import i18n


class TestI18n(unittest.TestCase):
    def test_de_and_en_keys_match(self) -> None:
        i18n.reload_locales()
        langs = {code for code, _, _ in i18n.available_languages_detailed()}
        self.assertIn("de", langs)
        self.assertIn("en", langs)

        i18n.set_language("de")
        self.assertEqual(i18n.t("nav_processes"), "Prozesse")
        i18n.set_language("en")
        self.assertEqual(i18n.t("nav_processes"), "Processes")

    def test_format_placeholders(self) -> None:
        i18n.set_language("de")
        txt = i18n.t("proc_confirm_kill_title", name="firefox", pid=1234)
        self.assertIn("firefox", txt)
        self.assertIn("1234", txt)


if __name__ == "__main__":
    unittest.main()
