"""Tests for XDG autostart reader and toggle helper."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pinguin_manager.autostart import list_autostart_entries, set_autostart_enabled


class TestAutostart(unittest.TestCase):
    def test_list_and_toggle_autostart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sys_dir = base / "sys"
            usr_dir = base / "usr"
            sys_dir.mkdir()
            usr_dir.mkdir()

            (sys_dir / "demo.desktop").write_text(
                "[Desktop Entry]\nName=Demo App\nExec=/usr/bin/true\nHidden=false\n",
                encoding="utf-8",
            )

            entries = list_autostart_entries(user_dir=usr_dir, system_dirs=[sys_dir])
            self.assertEqual(len(entries), 1)
            self.assertTrue(entries[0].enabled)
            self.assertTrue(entries[0].is_system_wide)

            ok, err = set_autostart_enabled(entries[0], False, user_dir=usr_dir)
            self.assertTrue(ok, err)
            self.assertTrue((usr_dir / "demo.desktop").exists())

            entries_after = list_autostart_entries(user_dir=usr_dir, system_dirs=[sys_dir])
            self.assertEqual(len(entries_after), 1)
            self.assertFalse(entries_after[0].enabled)


if __name__ == "__main__":
    unittest.main()
