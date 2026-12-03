"""Microsoft PC Manager inspired Linux System-Boost, Health & Smart Cleanup tab."""

from __future__ import annotations

import threading
from typing import Callable, Dict, List

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ..formatting import format_bytes
from ..i18n import t
from ..models import PerfSnapshot
from ..optimizer import (
    BootStats,
    CleanupItem,
    PowerProfileState,
    ZramStats,
    count_failed_user_units,
    execute_cleanup,
    get_power_state,
    read_boot_stats,
    read_zram_stats,
    reset_failed_user_units,
    run_quick_boost,
    scan_cleanup_items,
    set_power_profile,
)

_FRIENDLY_PROFILE_KEYS = {
    "throughput-performance": "boost_prof_throughput",
    "performance": "boost_prof_throughput",
    "desktop": "boost_prof_desktop",
    "balanced": "boost_prof_balanced",
    "balanced-battery": "boost_prof_balanced",
    "powersave": "boost_prof_powersave",
    "power-saver": "boost_prof_powersave",
    "latency-performance": "boost_prof_latency",
}

_DESKTOP_PROFILE_ORDER = [
    "throughput-performance",
    "performance",
    "desktop",
    "balanced",
    "powersave",
    "power-saver",
    "latency-performance",
]


def _esc(text: str) -> str:
    return GLib.markup_escape_text(text, -1)


def _friendly_profile_label(profile: str) -> str:
    key = _FRIENDLY_PROFILE_KEYS.get(profile)
    return t(key) if key else profile


class BoostView(Gtk.ScrolledWindow):
    """PC-Manager style Linux acceleration, tuning, boot analysis, and smart cleanup."""

    def __init__(self, notify_cb: Callable[[str], None]) -> None:
        super().__init__()
        self._notify = notify_cb
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_vexpand(True)
        self.set_hexpand(True)

        self._cleanup_items: List[CleanupItem] = []
        self._cleanup_checks: Dict[str, Gtk.CheckButton] = {}
        self._cleanup_rows: List[Gtk.Widget] = []
        self._boot_rows: List[Gtk.Widget] = []
        self._power_profiles: List[str] = []
        self._updating_power_ui = False
        self._initialized = False

        self._build_ui()

    def ensure_loaded(self) -> None:
        """Scan cleanup sizes, power profile, ZRAM, and boot speed on first visit."""
        if not self._initialized:
            self._initialized = True
            self.refresh_all()

    def update_live(self, perf: PerfSnapshot) -> None:
        """Update live RAM pill in the hero boost card."""
        zram = read_zram_stats()
        zram_part = (
            f" · ZRAM {format_bytes(zram.orig_bytes, 1)} → {format_bytes(zram.mem_used_bytes, 1)} ({zram.ratio:.1f}×)"
            if zram.active and zram.orig_bytes > 0
            else ""
        )
        self._hero_stats.set_text(
            f"RAM {perf.mem_percent:.0f}% ({format_bytes(perf.mem_used, 1)} / {format_bytes(perf.mem_total, 0)}){zram_part}"
        )

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        root.set_margin_top(16)
        root.set_margin_bottom(22)
        root.set_margin_start(18)
        root.set_margin_end(18)

        # 1. Hero Boost Card
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        hero.add_css_class("pm-card")

        hero_icon = Gtk.Image.new_from_icon_name("system-run-symbolic")
        hero_icon.set_pixel_size(40)
        hero_icon.set_valign(Gtk.Align.CENTER)
        hero.append(hero_icon)

        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        hero_text.set_hexpand(True)
        hero_title = Gtk.Label(label=t("boost_hero_title"), xalign=0.0)
        hero_title.add_css_class("title-2")
        hero_sub = Gtk.Label(label=t("boost_hero_sub"), xalign=0.0)
        hero_sub.add_css_class("dim-label")
        hero_sub.set_wrap(True)
        self._hero_stats = Gtk.Label(label="RAM —", xalign=0.0)
        self._hero_stats.add_css_class("pm-mono")
        self._hero_stats.add_css_class("caption")
        hero_text.append(hero_title)
        hero_text.append(hero_sub)
        hero_text.append(self._hero_stats)
        hero.append(hero_text)

        self._boost_spinner = Gtk.Spinner()
        self._boost_spinner.set_valign(Gtk.Align.CENTER)
        hero.append(self._boost_spinner)

        btn_help = Gtk.Button(label=t("boost_help_btn"))
        btn_help.set_icon_name("dialog-question-symbolic")
        btn_help.set_valign(Gtk.Align.CENTER)
        btn_help.connect("clicked", self._on_show_help)
        hero.append(btn_help)

        self._btn_boost = Gtk.Button(label=t("boost_btn_now"))
        self._btn_boost.add_css_class("suggested-action")
        self._btn_boost.add_css_class("pill")
        self._btn_boost.set_valign(Gtk.Align.CENTER)
        self._btn_boost.connect("clicked", self._on_quick_boost)
        hero.append(self._btn_boost)
        root.append(hero)

        # 2. Power Profile & System Health Group
        tuning_group = Adw.PreferencesGroup()
        tuning_group.set_title(_esc(t("boost_maint_title")))

        self._power_row = Adw.ActionRow(
            title=_esc(t("boost_power_title")),
            subtitle="—",
        )
        self._power_dropdown = Gtk.DropDown.new_from_strings(["—"])
        self._power_dropdown.set_valign(Gtk.Align.CENTER)
        self._power_dropdown.connect("notify::selected", self._on_power_selected)
        self._power_row.add_suffix(self._power_dropdown)
        tuning_group.add(self._power_row)

        self._zram_row = Adw.ActionRow(
            title=_esc(t("boost_zram_title")),
            subtitle=_esc(t("boost_zram_inactive")),
        )
        zram_icon = Gtk.Image.new_from_icon_name("drive-harddisk-solidstate-symbolic")
        zram_icon.set_pixel_size(20)
        self._zram_row.add_prefix(zram_icon)
        tuning_group.add(self._zram_row)

        self._failed_row = Adw.ActionRow(
            title=_esc(t("boost_failed_units", count=0)),
            subtitle=_esc(t("boost_failed_sub")),
        )
        self._btn_reset_failed = Gtk.Button(label=t("boost_btn_reset_failed"))
        self._btn_reset_failed.set_valign(Gtk.Align.CENTER)
        self._btn_reset_failed.connect("clicked", self._on_reset_failed)
        self._failed_row.add_suffix(self._btn_reset_failed)

        self._btn_fstrim = Gtk.Button(label=t("boost_btn_fstrim"))
        self._btn_fstrim.set_valign(Gtk.Align.CENTER)
        self._btn_fstrim.connect("clicked", self._on_fstrim)
        self._failed_row.add_suffix(self._btn_fstrim)
        tuning_group.add(self._failed_row)

        root.append(tuning_group)

        # 3. Smart Cleanup Group
        self._cleanup_group = Adw.PreferencesGroup()
        self._cleanup_group.set_title(_esc(t("boost_cleanup_title")))
        self._cleanup_group.set_description(_esc(t("boost_cleanup_sub")))

        hdr_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_rescan = Gtk.Button(label=t("boost_btn_scan"))
        btn_rescan.set_icon_name("view-refresh-symbolic")
        btn_rescan.connect("clicked", lambda _b: self.refresh_all())
        hdr_box.append(btn_rescan)

        self._btn_clean = Gtk.Button(label=t("boost_btn_clean", size="0 B"))
        self._btn_clean.add_css_class("suggested-action")
        self._btn_clean.connect("clicked", self._on_run_cleanup)
        hdr_box.append(self._btn_clean)
        self._cleanup_group.set_header_suffix(hdr_box)

        # Extra cleanup switches with clear plain explanations
        self._sw_unused_fp = Adw.SwitchRow(
            title=_esc(t("boost_opt_unused_fp")),
            subtitle=_esc(t("boost_opt_unused_fp_sub")),
        )
        self._sw_unused_fp.set_active(False)
        self._sw_unused_fp.connect("notify::active", lambda *_a: self._update_clean_total())

        self._sw_drop_cache = Adw.SwitchRow(
            title=_esc(t("boost_opt_drop_cache")),
            subtitle=_esc(t("boost_opt_drop_cache_sub")),
        )
        self._sw_drop_cache.set_active(False)
        self._sw_drop_cache.connect("notify::active", lambda *_a: self._update_clean_total())
        self._cleanup_group.add(self._sw_unused_fp)
        self._cleanup_group.add(self._sw_drop_cache)

        root.append(self._cleanup_group)

        # 4. Boot Speed Group (`systemd-analyze`)
        self._boot_group = Adw.PreferencesGroup()
        self._boot_group.set_title(_esc(t("boost_boot_title")))
        self._boot_group.set_description("—")
        root.append(self._boot_group)

        self.set_child(root)

    def _on_show_help(self, _btn: Gtk.Button) -> None:
        dialog = Adw.AlertDialog.new(t("boost_help_title"), t("boost_help_body"))
        dialog.add_response("close", "OK")
        dialog.set_default_response("close")
        dialog.present(self.get_root())

    def refresh_all(self) -> None:
        """Scan cleanup buckets, power profile, ZRAM, failed units, and boot blame."""
        def worker() -> None:
            power = get_power_state()
            zram = read_zram_stats()
            failed = count_failed_user_units()
            items = scan_cleanup_items()
            boot = read_boot_stats()
            GLib.idle_add(self._apply_refresh, power, zram, failed, items, boot)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_refresh(
        self,
        power: PowerProfileState,
        zram: ZramStats,
        failed: int,
        items: List[CleanupItem],
        boot: BootStats,
    ) -> bool:
        # Filter to clear desktop/laptop profiles (plus active if custom)
        self._updating_power_ui = True
        try:
            avail_set = set(power.available_profiles)
            ordered = [p for p in _DESKTOP_PROFILE_ORDER if p in avail_set]
            if power.active_profile and power.active_profile not in ordered:
                ordered.insert(0, power.active_profile)
            if not ordered:
                ordered = list(power.available_profiles)

            self._power_profiles = ordered
            if self._power_profiles:
                labels = [_friendly_profile_label(p) for p in self._power_profiles]
                model = Gtk.StringList.new(labels)
                self._power_dropdown.set_model(model)
                if power.active_profile in self._power_profiles:
                    self._power_dropdown.set_selected(self._power_profiles.index(power.active_profile))
                self._power_dropdown.set_sensitive(True)
            else:
                self._power_dropdown.set_sensitive(False)
            self._power_row.set_subtitle(
                _esc(t("boost_power_sub", gov=power.cpu_governor or "—"))
            )
        finally:
            self._updating_power_ui = False

        # ZRAM
        if zram.active and zram.orig_bytes > 0:
            self._zram_row.set_subtitle(
                _esc(
                    t(
                        "boost_zram_sub",
                        orig=format_bytes(zram.orig_bytes, 1),
                        mem=format_bytes(zram.mem_used_bytes, 1),
                        saved=format_bytes(zram.saved_bytes, 1),
                    )
                )
            )
        else:
            self._zram_row.set_subtitle(_esc(t("boost_zram_inactive")))

        # Failed units
        self._failed_row.set_title(_esc(t("boost_failed_units", count=failed)))
        self._btn_reset_failed.set_sensitive(failed > 0)

        # Cleanup items
        for row in self._cleanup_rows:
            self._cleanup_group.remove(row)
        self._cleanup_rows.clear()
        self._cleanup_checks.clear()
        self._cleanup_items = items

        for item in items:
            if item.key == "flatpak_cache":
                sub = t("boost_item_flatpak_cache_sub", count=item.detail or "0")
            else:
                sub = t(f"boost_item_{item.key}_sub")
            if item.needs_root:
                sub = f"{sub} ({t('boost_admin_badge')})"
            row = Adw.ActionRow(
                title=_esc(t(f"boost_item_{item.key}")),
                subtitle=_esc(sub),
            )
            chk = Gtk.CheckButton()
            chk.set_active(item.default_checked and item.size_bytes > 0)
            chk.set_valign(Gtk.Align.CENTER)
            chk.connect("toggled", lambda _c: self._update_clean_total())
            row.add_prefix(chk)

            sz_lbl = Gtk.Label(label=format_bytes(item.size_bytes, 1))
            sz_lbl.add_css_class("pm-mono")
            sz_lbl.add_css_class("heading")
            sz_lbl.set_valign(Gtk.Align.CENTER)
            row.add_suffix(sz_lbl)

            self._cleanup_group.add(row)
            self._cleanup_rows.append(row)
            self._cleanup_checks[item.key] = chk

        self._update_clean_total()

        # Boot stats
        self._boot_group.set_description(
            _esc(
                t(
                    "boost_boot_sub",
                    total=boot.total_time,
                    user=boot.userspace_time,
                    kernel=boot.kernel_time,
                )
            )
        )
        for row in self._boot_rows:
            self._boot_group.remove(row)
        self._boot_rows.clear()

        for dur, unit in boot.top_blame:
            brow = Adw.ActionRow(title=_esc(unit))
            dlbl = Gtk.Label(label=dur)
            dlbl.add_css_class("pm-mono")
            dlbl.add_css_class("dim-label")
            brow.add_suffix(dlbl)
            self._boot_group.add(brow)
            self._boot_rows.append(brow)

        return False

    def _update_clean_total(self) -> None:
        total = sum(
            it.size_bytes
            for it in self._cleanup_items
            if self._cleanup_checks.get(it.key) and self._cleanup_checks[it.key].get_active()
        )
        self._btn_clean.set_label(t("boost_btn_clean", size=format_bytes(total, 1)))
        self._btn_clean.set_sensitive(
            total > 0 or self._sw_unused_fp.get_active() or self._sw_drop_cache.get_active()
        )

    def _on_power_selected(self, dd: Gtk.DropDown, _pspec: object) -> None:
        if self._updating_power_ui:
            return
        idx = dd.get_selected()
        if idx >= len(self._power_profiles):
            return
        prof = self._power_profiles[idx]

        def worker() -> None:
            ok, err = set_power_profile(prof)
            GLib.idle_add(self._on_power_done, prof, ok, err)

        threading.Thread(target=worker, daemon=True).start()

    def _on_power_done(self, prof: str, ok: bool, err: str) -> bool:
        if ok:
            self._notify(t("boost_power_changed", profile=_friendly_profile_label(prof)))
        else:
            self._notify(t("boost_power_err", err=err))
        self.refresh_all()
        return False

    def _on_quick_boost(self, _btn: Gtk.Button) -> None:
        self._btn_boost.set_sensitive(False)
        self._boost_spinner.set_spinning(True)

        def worker() -> None:
            freed, reset_cnt, _ = run_quick_boost()
            GLib.idle_add(self._on_quick_boost_done, freed, reset_cnt)

        threading.Thread(target=worker, daemon=True).start()

    def _on_quick_boost_done(self, freed: int, reset_cnt: int) -> bool:
        self._btn_boost.set_sensitive(True)
        self._boost_spinner.set_spinning(False)
        self._notify(t("boost_done", size=format_bytes(freed, 1), failed=reset_cnt))
        self.refresh_all()
        return False

    def _on_reset_failed(self, _btn: Gtk.Button) -> None:
        reset_failed_user_units()
        self.refresh_all()

    def _on_fstrim(self, _btn: Gtk.Button) -> None:
        self._btn_fstrim.set_sensitive(False)

        def worker() -> None:
            _, logs = execute_cleanup([], run_fstrim=True)
            GLib.idle_add(self._on_fstrim_done, logs)

        threading.Thread(target=worker, daemon=True).start()

    def _on_fstrim_done(self, logs: List[str]) -> bool:
        self._btn_fstrim.set_sensitive(True)
        if logs:
            self._notify(logs[-1])
        return False

    def _on_run_cleanup(self, _btn: Gtk.Button) -> None:
        selected = [k for k, chk in self._cleanup_checks.items() if chk.get_active()]
        unused_fp = self._sw_unused_fp.get_active()
        drop_cache = self._sw_drop_cache.get_active()
        self._btn_clean.set_sensitive(False)
        self._boost_spinner.set_spinning(True)

        def worker() -> None:
            freed, _ = execute_cleanup(
                selected,
                drop_page_cache=drop_cache,
                remove_unused_flatpaks=unused_fp,
            )
            GLib.idle_add(self._on_cleanup_done, freed)

        threading.Thread(target=worker, daemon=True).start()

    def _on_cleanup_done(self, freed: int) -> bool:
        self._boost_spinner.set_spinning(False)
        self._notify(t("boost_clean_done", size=format_bytes(freed, 1)))
        self.refresh_all()
        return False
