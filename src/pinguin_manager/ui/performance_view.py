"""Windows Task Manager style Performance tab with live sparklines and grid charts."""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from ..formatting import format_bytes, format_rate, format_uptime
from ..i18n import t
from ..models import PerfSnapshot, SystemSummary
from ..system_monitor import SystemMonitor
from .charts import GridHistoryChart, SparklineChart, StackedMemoryBar, auto_rate_ceiling


class _ResourceTile(Gtk.Button):
    """Clickable left-pane resource tile with live sparkline."""

    def __init__(self, key: str, title: str, color_hex: str, max_val: float) -> None:
        super().__init__()
        self.key = key
        self.set_hexpand(False)
        self.add_css_class("flat")
        self.add_css_class("pm-perf-tile")

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.spark = SparklineChart(color_hex=color_hex, max_value=max_val)
        row.append(self.spark)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.title_lbl = Gtk.Label(label=title, xalign=0.0)
        self.title_lbl.add_css_class("heading")
        self.title_lbl.set_ellipsize(3)
        self.sub_lbl = Gtk.Label(label="—", xalign=0.0)
        self.sub_lbl.add_css_class("dim-label")
        self.sub_lbl.add_css_class("caption")
        self.sub_lbl.add_css_class("pm-mono")
        self.sub_lbl.set_ellipsize(3)
        self.sub_lbl.set_max_width_chars(22)
        vbox.append(self.title_lbl)
        vbox.append(self.sub_lbl)
        row.append(vbox)

        self.set_child(row)

    def set_selected(self, selected: bool) -> None:
        if selected:
            self.add_css_class("selected")
        else:
            self.remove_css_class("selected")


class PerformanceView(Gtk.Box):
    """Two-pane Task Manager Performance tab."""

    def __init__(self, monitor: SystemMonitor, summary: SystemSummary) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self._monitor = monitor
        self._summary = summary
        self._active_key = "cpu"
        self._last_perf: Optional[PerfSnapshot] = None
        self._core_bars: List[Tuple[Gtk.ProgressBar, Gtk.Label]] = []
        self._stat_cards: List[Tuple[Gtk.Box, Gtk.Label, Gtk.Label]] = []

        self._build_ui()

    def _build_ui(self) -> None:
        # Left resource sidebar (fixed compact width, never expands)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.set_hexpand(False)
        left.set_size_request(236, -1)
        left.set_margin_top(12)
        left.set_margin_bottom(12)
        left.set_margin_start(10)
        left.set_margin_end(8)

        self._tiles: Dict[str, _ResourceTile] = {
            "cpu": _ResourceTile("cpu", t("perf_cpu"), "#0ea5e9", 100.0),
            "memory": _ResourceTile("memory", t("perf_memory"), "#8b5cf6", 100.0),
            "disk": _ResourceTile("disk", t("perf_disk"), "#10b981", 0.0),
            "network": _ResourceTile("network", t("perf_network"), "#f59e0b", 0.0),
            "gpu": _ResourceTile("gpu", t("perf_gpu"), "#ec4899", 100.0),
        }
        for key, tile in self._tiles.items():
            tile.connect("clicked", lambda _b, k=key: self._select_resource(k))
            left.append(tile)
        self._tiles["gpu"].set_visible(False)
        self._tiles["cpu"].set_selected(True)

        self.append(left)

        sep = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        self.append(sep)

        # Right detail view (vertical scroll only, never clips horizontally)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        right.set_margin_top(14)
        right.set_margin_bottom(16)
        right.set_margin_start(16)
        right.set_margin_end(16)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self._detail_title = Gtk.Label(label=t("perf_cpu"), xalign=0.0)
        self._detail_title.add_css_class("title-1")
        header.append(self._detail_title)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)

        self._detail_subtitle = Gtk.Label(label=self._summary.cpu_model, xalign=1.0)
        self._detail_subtitle.add_css_class("dim-label")
        self._detail_subtitle.set_ellipsize(3)
        self._detail_subtitle.set_max_width_chars(38)
        header.append(self._detail_subtitle)
        right.append(header)

        # Main scrolling chart
        self._main_chart = GridHistoryChart(color_hex="#0ea5e9", max_value=100.0)
        self._main_chart.set_content_height(195)
        right.append(self._main_chart)

        # Resource-specific middle section (Per-core CPU grid / Memory stacked bar / Adapters)
        self._extra_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right.append(self._extra_box)

        # Memory composition bar
        self._mem_comp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        mem_comp_lbl = Gtk.Label(label=t("perf_mem_composition"), xalign=0.0)
        mem_comp_lbl.add_css_class("pm-stat-label")
        self._mem_bar = StackedMemoryBar()
        self._mem_legend = Gtk.Label(label="", xalign=0.0)
        self._mem_legend.add_css_class("caption")
        self._mem_legend.add_css_class("dim-label")
        self._mem_legend.set_wrap(True)
        self._mem_comp_box.append(mem_comp_lbl)
        self._mem_comp_box.append(self._mem_bar)
        self._mem_comp_box.append(self._mem_legend)

        # Per-core flowbox
        self._core_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        core_title = Gtk.Label(label=t("perf_per_core"), xalign=0.0)
        core_title.add_css_class("pm-stat-label")
        self._core_flow = Gtk.FlowBox()
        self._core_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._core_flow.set_max_children_per_line(8)
        self._core_flow.set_min_children_per_line(4)
        self._core_flow.set_column_spacing(8)
        self._core_flow.set_row_spacing(6)
        self._core_box.append(core_title)
        self._core_box.append(self._core_flow)

        # Adapter / Disk breakdown box
        self._io_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        # Responsive FlowBox for telemetry stats cards (auto-wraps instead of overflowing!)
        self._stats_flow = Gtk.FlowBox()
        self._stats_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._stats_flow.set_homogeneous(True)
        self._stats_flow.set_min_children_per_line(2)
        self._stats_flow.set_max_children_per_line(4)
        self._stats_flow.set_column_spacing(10)
        self._stats_flow.set_row_spacing(10)

        for _ in range(8):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            card.add_css_class("pm-card")
            k_lbl = Gtk.Label(label="", xalign=0.0)
            k_lbl.add_css_class("pm-stat-label")
            k_lbl.set_ellipsize(3)
            v_lbl = Gtk.Label(label="—", xalign=0.0)
            v_lbl.add_css_class("pm-stat-value")
            v_lbl.set_ellipsize(3)
            card.append(k_lbl)
            card.append(v_lbl)
            self._stats_flow.append(card)
            self._stat_cards.append((card, k_lbl, v_lbl))
        right.append(self._stats_flow)

        scroll.set_child(right)
        self.append(scroll)

    def _select_resource(self, key: str) -> None:
        self._active_key = key
        for k, tile in self._tiles.items():
            tile.set_selected(k == key)
        if self._last_perf is not None:
            self._render_detail(self._last_perf)

    def update_data(self, perf: PerfSnapshot) -> None:
        """Update sidebar sparklines and active detail graph."""
        self._last_perf = perf

        self._tiles["cpu"].spark.update_data(self._monitor.cpu_history, 100.0)
        freq_ghz = perf.cpu_freq_mhz / 1000.0
        self._tiles["cpu"].sub_lbl.set_text(f"{perf.cpu_total_percent:.0f}%  {freq_ghz:.2f} GHz")

        self._tiles["memory"].spark.update_data(self._monitor.mem_history, 100.0)
        self._tiles["memory"].sub_lbl.set_text(
            f"{format_bytes(perf.mem_used, 1)} / {format_bytes(perf.mem_total, 0)} ({perf.mem_percent:.0f}%)"
        )

        disk_combined = [r + w for r, w in zip(self._monitor.disk_read_history, self._monitor.disk_write_history)]
        disk_ceil = auto_rate_ceiling(disk_combined)
        self._tiles["disk"].spark.update_data(disk_combined, disk_ceil)
        self._tiles["disk"].sub_lbl.set_text(
            f"L: {format_rate(perf.disk_read_rate)} · S: {format_rate(perf.disk_write_rate)}"
        )

        net_combined = [r + s for r, s in zip(self._monitor.net_recv_history, self._monitor.net_sent_history)]
        net_ceil = auto_rate_ceiling(net_combined)
        self._tiles["network"].spark.update_data(net_combined, net_ceil)
        self._tiles["network"].sub_lbl.set_text(
            f"↓ {format_rate(perf.net_recv_rate)} · ↑ {format_rate(perf.net_sent_rate)}"
        )

        if perf.gpu is not None:
            self._tiles["gpu"].set_visible(True)
            self._tiles["gpu"].spark.update_data(self._monitor.gpu_history, 100.0)
            busy = f"{perf.gpu.busy_percent:.0f}%" if perf.gpu.busy_percent is not None else "—"
            temp = f" · {perf.gpu.temp_celsius:.0f}°C" if perf.gpu.temp_celsius is not None else ""
            self._tiles["gpu"].sub_lbl.set_text(f"{busy}{temp}")

        self._render_detail(perf)

    def _clear_extra_box(self) -> None:
        child = self._extra_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._extra_box.remove(child)
            child = nxt

    def _set_stats(self, pairs: List[Tuple[str, str]]) -> None:
        for idx, (card, k_lbl, v_lbl) in enumerate(self._stat_cards):
            flow_child = card.get_parent()
            if idx < len(pairs):
                k_lbl.set_text(pairs[idx][0])
                v_lbl.set_text(pairs[idx][1])
                if flow_child:
                    flow_child.set_visible(True)
            else:
                if flow_child:
                    flow_child.set_visible(False)

    def _render_detail(self, perf: PerfSnapshot) -> None:
        self._clear_extra_box()
        key = self._active_key

        if key == "cpu":
            self._detail_title.set_text(t("perf_cpu"))
            self._detail_subtitle.set_text(self._summary.cpu_model)
            self._main_chart.set_series(
                self._monitor.cpu_history,
                color_hex="#0ea5e9",
                max_value=100.0,
                top_label="100%",
            )
            self._ensure_core_widgets(len(perf.cpu_per_core))
            for idx, pct in enumerate(perf.cpu_per_core):
                bar, lbl = self._core_bars[idx]
                bar.set_fraction(max(0.0, min(1.0, pct / 100.0)))
                lbl.set_text(f"#{idx}: {pct:.0f}%")
            self._extra_box.append(self._core_box)

            self._set_stats([
                (t("perf_utilization"), f"{perf.cpu_total_percent:.1f}%"),
                (t("perf_speed"), f"{perf.cpu_freq_mhz / 1000.0:.2f} GHz"),
                (t("perf_base_max"), f"{perf.cpu_freq_max_mhz / 1000.0:.2f} GHz" if perf.cpu_freq_max_mhz else "—"),
                (t("perf_uptime"), format_uptime(perf.uptime_seconds)),
                (t("perf_processes"), str(perf.process_count)),
                (t("perf_threads"), str(perf.thread_count)),
                (t("perf_cores_phys"), str(perf.cpu_cores_physical)),
                (t("perf_cores_log"), str(perf.cpu_cores_logical)),
            ])

        elif key == "memory":
            self._detail_title.set_text(t("perf_memory"))
            self._detail_subtitle.set_text(f"{format_bytes(perf.mem_total, 1)} RAM")
            self._main_chart.set_series(
                self._monitor.mem_history,
                color_hex="#8b5cf6",
                max_value=100.0,
                top_label=format_bytes(perf.mem_total, 0),
            )
            total = max(1, perf.mem_total)
            used_active = max(0, perf.mem_used)
            cached = max(0, perf.mem_cached)
            buffers = max(0, perf.mem_buffers)
            self._mem_bar.set_segments([
                (used_active / total, "#8b5cf6"),
                (cached / total, "#0ea5e9"),
                (buffers / total, "#f59e0b"),
            ])
            self._mem_legend.set_text(
                f"■ {t('perf_mem_in_use')}: {format_bytes(used_active)}   "
                f"■ {t('perf_mem_cached')}: {format_bytes(cached)}   "
                f"■ {t('perf_mem_buffers')}: {format_bytes(buffers)}   "
                f"□ {t('perf_mem_available')}: {format_bytes(perf.mem_available)}"
            )
            self._extra_box.append(self._mem_comp_box)

            swap_txt = (
                f"{format_bytes(perf.swap_used)} / {format_bytes(perf.swap_total)} ({perf.swap_percent:.0f}%)"
                if perf.swap_total > 0
                else "—"
            )
            self._set_stats([
                (t("perf_mem_in_use"), f"{format_bytes(perf.mem_used)} ({perf.mem_percent:.1f}%)"),
                (t("perf_mem_available"), format_bytes(perf.mem_available)),
                (t("perf_mem_cached"), format_bytes(perf.mem_cached)),
                (t("perf_mem_buffers"), format_bytes(perf.mem_buffers)),
                (t("perf_mem_swap"), swap_txt),
            ])

        elif key == "disk":
            self._detail_title.set_text(t("perf_disk"))
            self._detail_subtitle.set_text(", ".join(d.name for d in perf.disks) or "Block devices")
            ceil = auto_rate_ceiling(list(self._monitor.disk_read_history) + list(self._monitor.disk_write_history))
            self._main_chart.set_series(
                self._monitor.disk_read_history,
                secondary=self._monitor.disk_write_history,
                color_hex="#10b981",
                secondary_hex="#0ea5e9",
                max_value=ceil,
                top_label=format_rate(ceil),
            )
            self._populate_io_cards([
                (d.name, f"{t('perf_disk_read')}: {format_rate(d.read_bytes_per_sec)}  ·  {t('perf_disk_write')}: {format_rate(d.write_bytes_per_sec)}")
                for d in perf.disks
            ])
            self._extra_box.append(self._io_list_box)

            tot_r = sum(d.total_read_bytes for d in perf.disks)
            tot_w = sum(d.total_write_bytes for d in perf.disks)
            self._set_stats([
                (t("perf_disk_read"), format_rate(perf.disk_read_rate)),
                (t("perf_disk_write"), format_rate(perf.disk_write_rate)),
                (t("perf_disk_total_read"), format_bytes(tot_r)),
                (t("perf_disk_total_write"), format_bytes(tot_w)),
            ])

        elif key == "network":
            self._detail_title.set_text(t("perf_network"))
            active_nics = [n.name for n in perf.networks if n.is_up]
            self._detail_subtitle.set_text(", ".join(active_nics) or "Network")
            ceil = auto_rate_ceiling(list(self._monitor.net_recv_history) + list(self._monitor.net_sent_history))
            self._main_chart.set_series(
                self._monitor.net_recv_history,
                secondary=self._monitor.net_sent_history,
                color_hex="#f59e0b",
                secondary_hex="#6366f1",
                max_value=ceil,
                top_label=format_rate(ceil),
            )
            self._populate_io_cards([
                (
                    f"{n.name} ({n.ipv4 or '—'})",
                    f"↓ {format_rate(n.recv_bytes_per_sec)}  ·  ↑ {format_rate(n.sent_bytes_per_sec)}",
                )
                for n in perf.networks
            ])
            self._extra_box.append(self._io_list_box)

            tot_rx = sum(n.total_recv_bytes for n in perf.networks)
            tot_tx = sum(n.total_sent_bytes for n in perf.networks)
            primary_ip = next((n.ipv4 for n in perf.networks if n.ipv4), "—")
            self._set_stats([
                (t("perf_net_recv"), format_rate(perf.net_recv_rate)),
                (t("perf_net_sent"), format_rate(perf.net_sent_rate)),
                (t("perf_net_ip"), primary_ip),
                (t("perf_net_total_recv"), format_bytes(tot_rx)),
                (t("perf_net_total_sent"), format_bytes(tot_tx)),
            ])

        elif key == "gpu" and perf.gpu is not None:
            gpu = perf.gpu
            self._detail_title.set_text(t("perf_gpu"))
            self._detail_subtitle.set_text(gpu.name)
            self._main_chart.set_series(
                self._monitor.gpu_history,
                color_hex="#ec4899",
                max_value=100.0,
                top_label="100%",
            )
            vram_txt = (
                f"{format_bytes(gpu.vram_used_bytes)} / {format_bytes(gpu.vram_total_bytes)}"
                if gpu.vram_used_bytes is not None and gpu.vram_total_bytes
                else "—"
            )
            self._set_stats([
                (t("perf_gpu_busy"), f"{gpu.busy_percent:.0f}%" if gpu.busy_percent is not None else "—"),
                (t("perf_gpu_vram"), vram_txt),
                (t("perf_gpu_temp"), f"{gpu.temp_celsius:.0f} °C" if gpu.temp_celsius is not None else "—"),
            ])

    def _ensure_core_widgets(self, count: int) -> None:
        if len(self._core_bars) == count:
            return
        child = self._core_flow.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._core_flow.remove(child)
            child = nxt
        self._core_bars.clear()

        for _ in range(count):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            box.set_size_request(76, -1)
            lbl = Gtk.Label(label="#0: 0%", xalign=0.0)
            lbl.add_css_class("caption")
            lbl.add_css_class("pm-mono")
            bar = Gtk.ProgressBar()
            box.append(lbl)
            box.append(bar)
            self._core_flow.append(box)
            self._core_bars.append((bar, lbl))

    def _populate_io_cards(self, items: List[Tuple[str, str]]) -> None:
        child = self._io_list_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._io_list_box.remove(child)
            child = nxt

        for title, detail in items[:6]:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("pm-card")
            t_lbl = Gtk.Label(label=title, xalign=0.0)
            t_lbl.add_css_class("heading")
            t_lbl.set_ellipsize(3)
            d_lbl = Gtk.Label(label=detail, xalign=1.0)
            d_lbl.add_css_class("pm-mono")
            d_lbl.set_hexpand(True)
            d_lbl.set_ellipsize(3)
            row.append(t_lbl)
            row.append(d_lbl)
            self._io_list_box.append(row)
