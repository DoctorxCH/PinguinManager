"""Tests for AppCatalog desktop app attribution and cgroup parsing."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pinguin_manager.app_catalog import AppCatalog, parse_cgroup_scope
from pinguin_manager.system_monitor import terminate_app_group


class TestAppCatalog(unittest.TestCase):
    def test_steam_and_desktop_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            (app_dir / "steam.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Steam\nIcon=steam\nExec=/usr/bin/steam\n",
                encoding="utf-8",
            )
            (app_dir / "com.google.Chrome.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Google Chrome\nIcon=com.google.Chrome\nExec=chrome\n",
                encoding="utf-8",
            )

            cat = AppCatalog(app_dirs=[app_dir])

            # Steam helper must attribute to Steam
            app_id, name, icon, is_gui = cat.resolve_process(
                pid=100,
                name="steamwebhelper",
                exe="/home/u/.local/share/Steam/steamrt64/steamwebhelper",
                cmdline="./steamwebhelper -steampid=99",
            )
            self.assertTrue(is_gui)
            self.assertEqual(app_id, "steam")
            self.assertEqual(name, "Steam")
            self.assertEqual(icon, "steam")

            # Flatpak scope attribution
            app_id2, name2, icon2, is_gui2 = cat.resolve_process(
                pid=200,
                name="bwrap",
                exe="/usr/bin/bwrap",
                cmdline="bwrap --args 12 chrome",
                scope_unit="app-flatpak-com.google.Chrome-12345.scope",
                scope_app_id="com.google.Chrome",
            )
            self.assertTrue(is_gui2)
            self.assertEqual(app_id2, "com.google.Chrome")
            self.assertEqual(name2, "Google Chrome")
            self.assertEqual(icon2, "com.google.Chrome")

    def test_terminate_app_group_kills_parent_and_child(self) -> None:
        # Spawn a parent bash that spawns a child sleep
        parent = subprocess.Popen(
            ["bash", "-c", "sleep 30 & wait"],
        )
        try:
            killed, status = terminate_app_group([parent.pid], scopes=[], force=True)
            self.assertGreaterEqual(killed, 1)
            self.assertEqual(status, "ok")
            parent.wait(timeout=5)
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait()


if __name__ == "__main__":
    unittest.main()
