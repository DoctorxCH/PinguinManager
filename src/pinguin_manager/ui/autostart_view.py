"""Windows Task Manager style Startup Apps & System Info tab."""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from ..autostart import list_autostart_entries, set_autostart_enabled
from ..formatting import format_bytes
from ..i18n import t
from ..models import AutostartEntry, SystemSummary


class AutostartSystemView(Gtk.ScrolledWindow):
    """Startup applications toggle list plus System specification overview."""

    def __init__(self, summary: SystemSummary, notify_cb: Callable[[str], None]) -> None:
        super().__init__()
        self._summary = summary
        self._notify = notify_cb
        self.set_vexpand(True)
        self.set_hexpand(True)

        self._build_ui()
        self.refresh_autostart()

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        root.set_margin_top(16)
        root.set_margin_bottom(20)
        root.set_margin_start(18)
        root.set_margin_end(18)

        # System Info card ("Über dieses System")
        sys_group = Adw.PreferencesGroup()
        sys_group.set_title(t("sys_title"))
        specs = [
            (t("sys_host"), self._summary.hostname),
            (t("sys_os"), self._summary.os_name),
            (t("sys_kernel"), f"{self._summary.kernel} ({self._summary.architecture})"),
            (t("sys_desktop"), f"{self._summary.desktop_env} ({self._summary.session_type})"),
            (t("sys_cpu"), self._summary.cpu_model),
            (t("sys_ram"), format_bytes(self._summary.mem_total_bytes, 1)),
        ]
        for label, val in specs:
            row = Adw.ActionRow(title=label, subtitle=val, use_markup=False)
            row.set_subtitle_selectable(True)
            sys_group.add(row)
        root.append(sys_group)

        # Startup Apps section
        self._auto_group = Adw.PreferencesGroup()
        self._auto_group.set_title(t("auto_title"))
        self._auto_group.set_description(t("auto_subtitle"))
        refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_btn.add_css_class("flat")
        refresh_btn.connect("clicked", lambda _b: self.refresh_autostart())
        self._auto_group.set_header_suffix(refresh_btn)

        self._auto_rows: list[Gtk.Widget] = []
        root.append(self._auto_group)

        self.set_child(root)

    def refresh_autostart(self) -> None:
        for row in self._auto_rows:
            self._auto_group.remove(row)
        self._auto_rows.clear()

        for entry in list_autostart_entries():
            row = self._make_autostart_row(entry)
            self._auto_group.add(row)
            self._auto_rows.append(row)

    def _make_autostart_row(self, entry: AutostartEntry) -> Adw.ActionRow:
        scope = t("auto_system_badge") if entry.is_system_wide else t("auto_user_badge")
        subtitle = f"{scope} · {entry.comment or entry.exec_cmd}"
        row = Adw.ActionRow(title=entry.name, subtitle=subtitle, use_markup=False)

        icon = Gtk.Image.new_from_icon_name(entry.icon_name or "application-x-executable-symbolic")
        icon.set_pixel_size(24)
        row.add_prefix(icon)

        sw = Gtk.Switch()
        sw.set_active(entry.enabled)
        sw.set_valign(Gtk.Align.CENTER)
        sw.connect("state-set", self._on_toggle, entry)
        row.add_suffix(sw)
        return row

    def _on_toggle(self, sw: Gtk.Switch, state: bool, entry: AutostartEntry) -> bool:
        ok, err = set_autostart_enabled(entry, state)
        if not ok:
            self._notify(t("auto_toggle_err", err=err))
            return True
        return False
