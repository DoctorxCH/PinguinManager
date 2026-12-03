"""Main GTK4 + Libadwaita application window for PinguinManager."""

from __future__ import annotations

from typing import Dict

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from .. import APP_ID, APP_NAME, __version__
from ..formatting import format_bytes
from ..i18n import available_languages_detailed, get_language, set_language, t
from ..system_monitor import SystemMonitor, get_system_summary
from .autostart_view import AutostartSystemView
from .boost_view import BoostView
from .performance_view import PerformanceView
from .processes_view import ProcessesView
from .storage_view import StorageView
from .theme import install_css


class PinguinManagerWindow(Adw.ApplicationWindow):
    """Windows-inspired Task Manager & Storage Analyzer main window."""

    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title=t("app_title"))
        self.set_default_size(1160, 740)
        self.set_size_request(860, 560)

        self._monitor = SystemMonitor()
        self._summary = get_system_summary()
        self._paused = False
        self._interval_ms = 2000
        self._timer_id: int = 0
        self._nav_buttons: Dict[str, Gtk.Button] = {}

        self._build_ui()
        self._tick()
        self._restart_timer()

    def _build_ui(self) -> None:
        self._toast_overlay = Adw.ToastOverlay()
        toolbar_view = Adw.ToolbarView()

        # HeaderBar
        header = Adw.HeaderBar()
        title_widget = Adw.WindowTitle(title=t("app_title"), subtitle=t("app_subtitle"))
        header.set_title_widget(title_widget)

        # Left header: Pause/Resume & Speed selector
        self._pause_btn = Gtk.ToggleButton()
        self._pause_btn.set_icon_name("media-playback-pause-symbolic")
        self._pause_btn.set_tooltip_text(t("header_pause"))
        self._pause_btn.connect("toggled", self._on_pause_toggled)
        header.pack_start(self._pause_btn)

        speed_menu = Gio.Menu()
        speed_menu.append(t("header_speed_fast"), "win.speed::1000")
        speed_menu.append(t("header_speed_normal"), "win.speed::2000")
        speed_menu.append(t("header_speed_slow"), "win.speed::5000")
        speed_btn = Gtk.MenuButton()
        speed_btn.set_icon_name("preferences-system-time-symbolic")
        speed_btn.set_menu_model(speed_menu)
        header.pack_start(speed_btn)

        # Right header: Live CPU/RAM badge + main menu (Language / About)
        self._header_badge = Gtk.Label(label="")
        self._header_badge.add_css_class("pm-summary-pill")
        self._header_badge.add_css_class("pm-mono")
        self._header_badge.add_css_class("caption")
        header.pack_end(self._header_badge)

        app_menu = Gio.Menu()
        lang_menu = Gio.Menu()
        for code, flag, name in available_languages_detailed():
            lang_menu.append(f"{flag} {name}", f"win.lang::{code}")
        app_menu.append_submenu(t("header_language"), lang_menu)
        app_menu.append(t("header_about"), "win.about")

        menu_btn = Gtk.MenuButton()
        menu_btn.set_icon_name("open-menu-symbolic")
        menu_btn.set_menu_model(app_menu)
        header.pack_end(menu_btn)

        toolbar_view.add_top_bar(header)

        # Main split: Left Windows-style Navigation Rail + Content Stack
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)

        nav_rail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        nav_rail.add_css_class("pm-sidebar")
        nav_rail.set_hexpand(False)
        nav_rail.set_size_request(192, -1)
        nav_rail.set_margin_top(0)

        nav_top_pad = Gtk.Box()
        nav_top_pad.set_size_request(-1, 10)
        nav_rail.append(nav_top_pad)

        nav_items = [
            ("processes", t("nav_processes"), "view-list-symbolic"),
            ("performance", t("nav_performance"), "power-profile-performance-symbolic"),
            ("boost", t("nav_boost"), "emblem-system-symbolic"),
            ("storage", t("nav_storage"), "drive-harddisk-symbolic"),
            ("autostart", t("nav_autostart"), "system-run-symbolic"),
        ]
        for key, label, icon_name in nav_items:
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.add_css_class("pm-nav-btn")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            ico = Gtk.Image.new_from_icon_name(icon_name)
            ico.set_pixel_size(18)
            lbl = Gtk.Label(label=label, xalign=0.0)
            row.append(ico)
            row.append(lbl)
            btn.set_child(row)
            btn.connect("clicked", lambda _b, k=key: self._switch_page(k))
            nav_rail.append(btn)
            self._nav_buttons[key] = btn

        nav_spacer = Gtk.Box()
        nav_spacer.set_vexpand(True)
        nav_rail.append(nav_spacer)

        # Bottom system quick badge in sidebar
        short_host = self._summary.hostname.split(".")[0] or self._summary.hostname
        sys_mini = Gtk.Label(
            label=f"{short_host}\n{self._summary.os_name}",
            xalign=0.0,
        )
        sys_mini.add_css_class("caption")
        sys_mini.add_css_class("dim-label")
        sys_mini.set_ellipsize(3)
        sys_mini.set_max_width_chars(22)
        sys_mini.set_margin_start(14)
        sys_mini.set_margin_end(10)
        sys_mini.set_margin_bottom(12)
        nav_rail.append(sys_mini)

        body.append(nav_rail)

        # Content stack
        self._stack = Gtk.Stack()
        self._stack.set_hexpand(True)
        self._stack.set_vexpand(True)
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        self._processes_view = ProcessesView(self.show_toast, self._tick)
        self._performance_view = PerformanceView(self._monitor, self._summary)
        self._boost_view = BoostView(self.show_toast)
        self._storage_view = StorageView(self.show_toast)
        self._autostart_view = AutostartSystemView(self._summary, self.show_toast)

        self._stack.add_named(self._processes_view, "processes")
        self._stack.add_named(self._performance_view, "performance")
        self._stack.add_named(self._boost_view, "boost")
        self._stack.add_named(self._storage_view, "storage")
        self._stack.add_named(self._autostart_view, "autostart")
        body.append(self._stack)

        toolbar_view.set_content(body)
        self._toast_overlay.set_child(toolbar_view)
        self.set_content(self._toast_overlay)

        self._register_actions()
        self._switch_page("processes")

    def _register_actions(self) -> None:
        speed_act = Gio.SimpleAction.new("speed", GLib.VariantType.new("s"))
        speed_act.connect("activate", self._on_speed_action)
        self.add_action(speed_act)

        lang_act = Gio.SimpleAction.new("lang", GLib.VariantType.new("s"))
        lang_act.connect("activate", self._on_lang_action)
        self.add_action(lang_act)

        about_act = Gio.SimpleAction.new("about", None)
        about_act.connect("activate", self._on_about_action)
        self.add_action(about_act)

    def _on_speed_action(self, _act: Gio.SimpleAction, param: GLib.Variant) -> None:
        try:
            self._interval_ms = max(500, int(param.get_string()))
            self._restart_timer()
        except ValueError:
            pass

    def _on_lang_action(self, _act: Gio.SimpleAction, param: GLib.Variant) -> None:
        new_lang = param.get_string()
        if new_lang != get_language():
            set_language(new_lang)
            # Rebuild window cleanly on language switch
            app = self.get_application()
            if app is not None:
                if self._timer_id:
                    GLib.source_remove(self._timer_id)
                new_win = PinguinManagerWindow(app)
                new_win.present()
                self.destroy()

    def _on_about_action(self, _act: Gio.SimpleAction, _param: object) -> None:
        about = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=APP_ID,
            version=__version__,
            developer_name="Martin Kurka (DoctorxCH)",
            copyright="© 2026 Martin Kurka (DoctorxCH)",
            license_type=Gtk.License.MIT_X11,
            comments=t("app_subtitle"),
            website="https://github.com/DoctorxCH/PinguinManager",
            issue_url="https://github.com/DoctorxCH/PinguinManager/issues",
        )
        about.add_link(t("about.donate_link"), "https://buymeacoffee.com/doctorxch")
        for name, key, url in (
            ("PinguinInstaller", "about.suite_installer", "https://github.com/DoctorxCH/PinguinInstaller"),
            ("PinguinManager", "about.suite_manager", "https://github.com/DoctorxCH/PinguinManager"),
            ("PinguinTerminal", "about.suite_terminal", "https://github.com/DoctorxCH/PinguinTerminal"),
            ("PinguinPhone", "about.suite_phone", "https://github.com/DoctorxCH/PinguinPhone"),
            ("PinguinShot", "about.suite_shot", "https://github.com/DoctorxCH/PinguinShot"),
        ):
            if name != APP_NAME:
                about.add_link(t(key), url)
        about.add_link(t("about.suite_all"), "https://github.com/DoctorxCH?tab=repositories")
        about.present(self)

    def _switch_page(self, key: str) -> None:
        self._stack.set_visible_child_name(key)
        for k, btn in self._nav_buttons.items():
            if k == key:
                btn.add_css_class("active")
            else:
                btn.remove_css_class("active")
        if key == "storage":
            self._storage_view.ensure_initial_scan()
        elif key == "boost":
            self._boost_view.ensure_loaded()

    def _on_pause_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._paused = btn.get_active()
        btn.set_icon_name(
            "media-playback-start-symbolic" if self._paused else "media-playback-pause-symbolic"
        )
        btn.set_tooltip_text(t("header_resume") if self._paused else t("header_pause"))

    def _restart_timer(self) -> None:
        if self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = 0
        self._timer_id = GLib.timeout_add(self._interval_ms, self._on_timer)

    def _on_timer(self) -> bool:
        if not self._paused:
            self._tick()
        return True

    def _tick(self) -> None:
        perf = self._monitor.sample_performance()
        procs = self._monitor.sample_processes()

        self._header_badge.set_text(
            f"CPU {perf.cpu_total_percent:.0f}%  ·  RAM {format_bytes(perf.mem_used, 1)} ({perf.mem_percent:.0f}%)"
        )
        self._processes_view.update_data(procs, perf)
        self._performance_view.update_data(perf)
        self._boost_view.update_live(perf)

    def show_toast(self, message: str) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(3)
        self._toast_overlay.add_toast(toast)


class PinguinManagerApp(Adw.Application):
    """Libadwaita application wrapper."""

    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)

    def do_activate(self) -> None:
        install_css()
        win = self.props.active_window
        if not win:
            win = PinguinManagerWindow(self)
        win.present()


def run_app(argv: list[str] | None = None) -> int:
    """Launch the PinguinManager GUI."""
    app = PinguinManagerApp()
    return app.run(argv)
