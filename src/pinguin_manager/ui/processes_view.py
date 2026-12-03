"""Windows Task Manager style Processes tab with App Icons, Expandable Groups & Clean App Kill."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from ..formatting import format_bytes, format_rate
from ..i18n import t
from ..models import PerfSnapshot, ProcessInfo
from ..storage_analyzer import open_in_file_manager
from ..system_monitor import (
    terminate_app_group,
    terminate_process,
    terminate_process_tree,
)


class ProcessRowItem(GObject.Object):
    """GObject row item representing a flat process, an expandable app group, or a group child."""

    __gsignals__ = {
        "refreshed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self) -> None:
        super().__init__()
        self.row_key: str = ""
        self.group_key: str = ""
        self.is_group: bool = False
        self.is_child: bool = False
        self.is_expanded: bool = False
        self.is_gui_app: bool = False
        self.app_icon: str = ""
        self.pid: int = 0
        self.ppid: int = 0
        self.name: str = ""
        self.display_name: str = ""
        self.exe: str = ""
        self.cmdline: str = ""
        self.username: str = ""
        self.status: str = ""
        self.cpu_percent: float = 0.0
        self.memory_bytes: int = 0
        self.memory_percent: float = 0.0
        self.disk_rate: float = 0.0
        self.num_threads: int = 1
        self.instance_count: int = 1
        self.is_system: bool = False
        self.member_pids: List[int] = []
        self.member_scopes: List[str] = []

    def update_from(
        self,
        row_key: str,
        proc: ProcessInfo,
        display_name: str,
        instance_count: int,
        member_pids: List[int],
        member_scopes: List[str],
        group_key: str = "",
        is_group: bool = False,
        is_child: bool = False,
        is_expanded: bool = False,
    ) -> None:
        self.row_key = row_key
        self.group_key = group_key
        self.is_group = is_group
        self.is_child = is_child
        self.is_expanded = is_expanded
        self.is_gui_app = proc.is_gui_app
        self.app_icon = proc.app_icon
        self.pid = proc.pid
        self.ppid = proc.ppid
        self.name = proc.name
        self.display_name = display_name
        self.exe = proc.exe
        self.cmdline = proc.cmdline
        self.username = proc.username
        self.status = proc.status
        self.cpu_percent = proc.cpu_percent
        self.memory_bytes = proc.memory_bytes
        self.memory_percent = proc.memory_percent
        self.disk_rate = proc.io_read_rate + proc.io_write_rate
        self.num_threads = proc.num_threads
        self.instance_count = instance_count
        self.is_system = proc.is_system_process
        self.member_pids = member_pids
        self.member_scopes = member_scopes
        self.emit("refreshed")


def _translate_status(raw: str) -> str:
    mapping = {
        "running": "proc_status_running",
        "sleeping": "proc_status_sleeping",
        "idle": "proc_status_idle",
        "stopped": "proc_status_stopped",
        "zombie": "proc_status_zombie",
    }
    key = mapping.get(raw.lower())
    return t(key) if key else raw


def _apply_heat_class(widget: Gtk.Widget, level: int) -> None:
    for cls in ("pm-heat-low", "pm-heat-med", "pm-heat-high"):
        widget.remove_css_class(cls)
    if level == 2:
        widget.add_css_class("pm-heat-high")
    elif level == 1:
        widget.add_css_class("pm-heat-med")
    else:
        widget.add_css_class("pm-heat-low")


class ProcessesView(Gtk.Box):
    """Task Manager Processes tab with app icons, expandable groups, and atomic app kill."""

    def __init__(
        self,
        notify_cb: Callable[[str], None],
        refresh_now_cb: Callable[[], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._notify = notify_cb
        self._refresh_now = refresh_now_cb
        self._search_text = ""
        self._group_apps = True
        self._only_apps = False
        self._show_system = True
        self._last_processes: List[ProcessInfo] = []
        self._col_sort_keys: Dict[Gtk.ColumnViewColumn, str] = {}
        self._expanded_groups: Set[str] = set()
        self._syncing_selection = False
        self._selected_row_key: Optional[str] = None
        self._icon_exists_cache: Dict[str, bool] = {}

        self._build_ui()

    def _build_ui(self) -> None:
        # Top toolbar
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        toolbar.set_margin_top(12)
        toolbar.set_margin_bottom(8)
        toolbar.set_margin_start(14)
        toolbar.set_margin_end(14)

        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text(t("proc_search_placeholder"))
        self._search_entry.set_width_chars(15)
        self._search_entry.set_hexpand(True)
        self._search_entry.connect("search-changed", self._on_search_changed)
        toolbar.append(self._search_entry)

        self._only_apps_btn = Gtk.ToggleButton(label=t("proc_only_apps"))
        self._only_apps_btn.connect("toggled", self._on_filter_toggled)
        toolbar.append(self._only_apps_btn)

        self._group_btn = Gtk.ToggleButton(label=t("proc_group_apps"))
        self._group_btn.set_active(True)
        self._group_btn.connect("toggled", self._on_filter_toggled)
        toolbar.append(self._group_btn)

        self._sys_btn = Gtk.ToggleButton(label=t("proc_show_system"))
        self._sys_btn.set_active(True)
        self._sys_btn.connect("toggled", self._on_filter_toggled)
        toolbar.append(self._sys_btn)

        self._summary_label = Gtk.Label(label="")
        self._summary_label.add_css_class("pm-summary-pill")
        self._summary_label.add_css_class("pm-mono")
        self._summary_label.set_ellipsize(3)
        toolbar.append(self._summary_label)

        self.append(toolbar)

        # Direct ListStore -> SingleSelection -> ColumnView (zero-jump in-place updates)
        self._store = Gio.ListStore(item_type=ProcessRowItem)
        self._selection = Gtk.SingleSelection(model=self._store)
        self._selection.set_autoselect(False)
        self._selection.connect("selection-changed", self._on_selection_changed)

        self._column_view = Gtk.ColumnView(model=self._selection)
        self._column_view.set_show_row_separators(True)
        self._column_view.set_show_column_separators(False)
        self._column_view.add_css_class("data-table")
        self._column_view.connect("activate", self._on_row_activated)

        mem_col = self._add_columns()
        # Sort by Memory descending by default so top apps are immediately visible at the top
        self._column_view.sort_by_column(mem_col, Gtk.SortType.DESCENDING)
        self._column_view.get_sorter().connect("changed", self._on_sort_changed)

        self._scrolled = Gtk.ScrolledWindow()
        self._scrolled.set_vexpand(True)
        self._scrolled.set_hexpand(True)
        self._scrolled.set_child(self._column_view)
        self.append(self._scrolled)

        # Bottom action bar (Windows Task Manager style)
        bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bottom.add_css_class("pm-bottom-bar")

        self._btn_open_folder = Gtk.Button(label=t("proc_btn_open_folder"))
        self._btn_open_folder.set_icon_name("folder-open-symbolic")
        self._btn_open_folder.set_sensitive(False)
        self._btn_open_folder.connect("clicked", self._on_open_folder)
        bottom.append(self._btn_open_folder)

        self._btn_details = Gtk.Button(label=t("proc_btn_details"))
        self._btn_details.set_icon_name("dialog-information-symbolic")
        self._btn_details.set_sensitive(False)
        self._btn_details.connect("clicked", self._on_show_details)
        bottom.append(self._btn_details)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        bottom.append(spacer)

        self._btn_end_tree = Gtk.Button(label=t("proc_btn_end_tree"))
        self._btn_end_tree.set_sensitive(False)
        self._btn_end_tree.connect("clicked", self._on_end_tree_clicked)
        bottom.append(self._btn_end_tree)

        self._btn_force_kill = Gtk.Button(label=t("proc_btn_force_kill"))
        self._btn_force_kill.add_css_class("destructive-action")
        self._btn_force_kill.set_sensitive(False)
        self._btn_force_kill.connect("clicked", lambda _b: self._confirm_end_task(force=True))
        bottom.append(self._btn_force_kill)

        self._btn_end_task = Gtk.Button(label=t("proc_btn_end_task"))
        self._btn_end_task.add_css_class("suggested-action")
        self._btn_end_task.set_sensitive(False)
        self._btn_end_task.connect("clicked", lambda _b: self._confirm_end_task(force=False))
        bottom.append(self._btn_end_task)

        self.append(bottom)

    @staticmethod
    def _attach_refresh_binding(list_item: Gtk.ListItem, updater: Callable[[ProcessRowItem], None]) -> None:
        item: ProcessRowItem = list_item.get_item()
        old = getattr(list_item, "_pm_binding", None)
        if old is not None:
            old_item, old_hid = old
            old_item.disconnect(old_hid)
        hid = item.connect("refreshed", lambda it: updater(it))
        list_item._pm_binding = (item, hid)
        updater(item)

    @staticmethod
    def _detach_refresh_binding(list_item: Gtk.ListItem) -> None:
        old = getattr(list_item, "_pm_binding", None)
        if old is not None:
            old_item, old_hid = old
            old_item.disconnect(old_hid)
            list_item._pm_binding = None

    def _add_columns(self) -> Gtk.ColumnViewColumn:
        # 1. Name (with dropdown expander + real app icon + App badge)
        name_factory = Gtk.SignalListItemFactory()
        name_factory.connect("setup", self._setup_name_cell)
        name_factory.connect("bind", self._bind_name_cell)
        name_factory.connect("unbind", lambda _f, li: self._detach_refresh_binding(li))
        name_col = Gtk.ColumnViewColumn(title=t("proc_col_name"), factory=name_factory)
        name_col.set_expand(True)
        name_col.set_resizable(True)
        name_col.set_sorter(Gtk.CustomSorter.new(lambda _a, _b, _u: 0, None))
        self._col_sort_keys[name_col] = "name"
        self._column_view.append_column(name_col)

        # 2. PID
        pid_col = self._make_text_col(
            title=t("proc_col_pid"),
            sort_key="pid",
            width=82,
            align=1.0,
            formatter=lambda item: str(item.pid) if item.instance_count <= 1 else f"{item.instance_count}×",
        )
        self._column_view.append_column(pid_col)

        # 3. Status
        status_col = self._make_text_col(
            title=t("proc_col_status"),
            sort_key="status",
            width=92,
            align=0.0,
            formatter=lambda item: _translate_status(item.status),
        )
        self._column_view.append_column(status_col)

        # 4. CPU %
        cpu_factory = Gtk.SignalListItemFactory()
        cpu_factory.connect("setup", self._setup_heat_cell)
        cpu_factory.connect("bind", self._bind_cpu_cell)
        cpu_factory.connect("unbind", lambda _f, li: self._detach_refresh_binding(li))
        cpu_col = Gtk.ColumnViewColumn(title=t("proc_col_cpu"), factory=cpu_factory)
        cpu_col.set_fixed_width(88)
        cpu_col.set_resizable(True)
        cpu_col.set_sorter(Gtk.CustomSorter.new(lambda _a, _b, _u: 0, None))
        self._col_sort_keys[cpu_col] = "cpu"
        self._column_view.append_column(cpu_col)

        # 5. Memory
        mem_factory = Gtk.SignalListItemFactory()
        mem_factory.connect("setup", self._setup_heat_cell)
        mem_factory.connect("bind", self._bind_mem_cell)
        mem_factory.connect("unbind", lambda _f, li: self._detach_refresh_binding(li))
        mem_col = Gtk.ColumnViewColumn(title=t("proc_col_memory"), factory=mem_factory)
        mem_col.set_fixed_width(118)
        mem_col.set_resizable(True)
        mem_col.set_sorter(Gtk.CustomSorter.new(lambda _a, _b, _u: 0, None))
        self._col_sort_keys[mem_col] = "memory"
        self._column_view.append_column(mem_col)

        # 6. Disk I/O
        disk_col = self._make_text_col(
            title=t("proc_col_disk"),
            sort_key="disk",
            width=102,
            align=1.0,
            formatter=lambda item: format_rate(item.disk_rate) if item.disk_rate >= 1024 else "0 B/s",
        )
        self._column_view.append_column(disk_col)

        # 7. User
        user_col = self._make_text_col(
            title=t("proc_col_user"),
            sort_key="user",
            width=100,
            align=0.0,
            formatter=lambda item: item.username,
        )
        self._column_view.append_column(user_col)

        return mem_col

    def _make_text_col(
        self,
        title: str,
        sort_key: str,
        width: int,
        align: float,
        formatter: Callable[[ProcessRowItem], str],
    ) -> Gtk.ColumnViewColumn:
        factory = Gtk.SignalListItemFactory()

        def on_setup(_f, list_item: Gtk.ListItem) -> None:
            lbl = Gtk.Label(xalign=align)
            lbl.add_css_class("pm-mono")
            lbl.set_ellipsize(3)
            list_item.set_child(lbl)

        def on_bind(_f, list_item: Gtk.ListItem) -> None:
            lbl: Gtk.Label = list_item.get_child()
            self._attach_refresh_binding(list_item, lambda it: lbl.set_text(formatter(it)))

        factory.connect("setup", on_setup)
        factory.connect("bind", on_bind)
        factory.connect("unbind", lambda _f, li: self._detach_refresh_binding(li))
        col = Gtk.ColumnViewColumn(title=title, factory=factory)
        col.set_fixed_width(width)
        col.set_resizable(True)
        col.set_sorter(Gtk.CustomSorter.new(lambda _a, _b, _u: 0, None))
        self._col_sort_keys[col] = sort_key
        return col

    def _setup_name_cell(self, _f, list_item: Gtk.ListItem) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        exp_btn = Gtk.Button()
        exp_btn.add_css_class("flat")
        exp_btn.add_css_class("pm-expander-btn")
        exp_btn.set_valign(Gtk.Align.CENTER)
        exp_btn.set_focusable(False)
        exp_btn.connect("clicked", self._on_expander_clicked, list_item)

        exp_spacer = Gtk.Box()
        exp_spacer.set_size_request(24, 1)

        icon = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
        icon.set_pixel_size(20)
        icon.set_valign(Gtk.Align.CENTER)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        vbox.set_hexpand(True)
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title = Gtk.Label(xalign=0.0)
        title.set_ellipsize(3)
        app_pill = Gtk.Label(label=t("proc_app_badge"))
        app_pill.add_css_class("pm-app-pill")
        app_pill.set_valign(Gtk.Align.CENTER)
        title_row.append(title)
        title_row.append(app_pill)

        sub = Gtk.Label(xalign=0.0)
        sub.set_ellipsize(3)
        sub.add_css_class("dim-label")
        sub.add_css_class("caption")
        vbox.append(title_row)
        vbox.append(sub)

        box.append(exp_btn)
        box.append(exp_spacer)
        box.append(icon)
        box.append(vbox)
        list_item.set_child(box)

    def _on_expander_clicked(self, _btn: Gtk.Button, list_item: Gtk.ListItem) -> None:
        item: Optional[ProcessRowItem] = list_item.get_item()
        if item and item.group_key:
            self._toggle_group_expanded(item.group_key)

    def _toggle_group_expanded(self, group_key: str) -> None:
        if group_key in self._expanded_groups:
            self._expanded_groups.remove(group_key)
        else:
            self._expanded_groups.add(group_key)
        self._rebuild_rows(self._last_processes)

    def _apply_icon(self, image: Gtk.Image, item: ProcessRowItem) -> None:
        icon_str = item.app_icon
        if icon_str:
            if icon_str.startswith("/"):
                if Path(icon_str).is_file():
                    image.set_from_file(icon_str)
                    return
            else:
                exists = self._icon_exists_cache.get(icon_str)
                if exists is None:
                    display = Gdk.Display.get_default()
                    exists = (
                        Gtk.IconTheme.get_for_display(display).has_icon(icon_str)
                        if display is not None
                        else False
                    )
                    self._icon_exists_cache[icon_str] = exists
                if exists:
                    image.set_from_icon_name(icon_str)
                    return

        fallback = (
            "utilities-system-monitor-symbolic"
            if item.is_system
            else "application-x-executable-symbolic"
        )
        image.set_from_icon_name(fallback)

    def _bind_name_cell(self, _f, list_item: Gtk.ListItem) -> None:
        box: Gtk.Box = list_item.get_child()
        exp_btn: Gtk.Button = box.get_first_child()
        exp_spacer: Gtk.Box = exp_btn.get_next_sibling()
        icon: Gtk.Image = exp_spacer.get_next_sibling()
        vbox: Gtk.Box = icon.get_next_sibling()
        title_row: Gtk.Box = vbox.get_first_child()
        title: Gtk.Label = title_row.get_first_child()
        app_pill: Gtk.Label = title.get_next_sibling()
        sub: Gtk.Label = title_row.get_next_sibling()

        def update(item: ProcessRowItem) -> None:
            can_expand = item.is_group and item.instance_count > 1
            exp_btn.set_visible(can_expand)
            exp_spacer.set_visible(not can_expand)
            if can_expand:
                exp_btn.set_icon_name(
                    "pan-down-symbolic" if item.is_expanded else "pan-end-symbolic"
                )

            box.set_margin_start(22 if item.is_child else 0)
            icon.set_pixel_size(16 if item.is_child else 22)
            self._apply_icon(icon, item)

            title.set_text(item.display_name)
            app_pill.set_visible(item.is_gui_app and not item.is_child)

            if item.is_child:
                sub_txt = f"PID {item.pid} · {item.cmdline}"
            elif item.is_group and item.instance_count > 1:
                sub_txt = t("proc_instances", n=item.instance_count)
            else:
                sub_txt = item.cmdline if item.cmdline != item.name else (item.exe or "")
            sub.set_text(sub_txt)
            sub.set_visible(bool(sub_txt))

        self._attach_refresh_binding(list_item, update)

    def _setup_heat_cell(self, _f, list_item: Gtk.ListItem) -> None:
        lbl = Gtk.Label(xalign=1.0)
        lbl.add_css_class("pm-mono")
        list_item.set_child(lbl)

    def _bind_cpu_cell(self, _f, list_item: Gtk.ListItem) -> None:
        lbl: Gtk.Label = list_item.get_child()

        def update(item: ProcessRowItem) -> None:
            lbl.set_text(f"{item.cpu_percent:.1f}%")
            level = 2 if item.cpu_percent >= 40.0 else 1 if item.cpu_percent >= 12.0 else 0
            _apply_heat_class(lbl, level)

        self._attach_refresh_binding(list_item, update)

    def _bind_mem_cell(self, _f, list_item: Gtk.ListItem) -> None:
        lbl: Gtk.Label = list_item.get_child()

        def update(item: ProcessRowItem) -> None:
            lbl.set_text(format_bytes(item.memory_bytes, decimals=1))
            level = 2 if item.memory_percent >= 12.0 else 1 if item.memory_percent >= 4.0 else 0
            _apply_heat_class(lbl, level)

        self._attach_refresh_binding(list_item, update)

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._search_text = entry.get_text().strip().lower()
        self._rebuild_rows(self._last_processes)

    def _on_filter_toggled(self, _btn: Gtk.ToggleButton) -> None:
        self._only_apps = self._only_apps_btn.get_active()
        self._group_apps = self._group_btn.get_active()
        self._show_system = self._sys_btn.get_active()
        self._rebuild_rows(self._last_processes)

    def _on_sort_changed(self, _sorter: Gtk.Sorter, _change: Gtk.SorterChange) -> None:
        self._rebuild_rows(self._last_processes)
        vadj = self._scrolled.get_vadjustment()
        if vadj is not None:
            vadj.set_value(0.0)

    def update_data(self, processes: List[ProcessInfo], perf: PerfSnapshot) -> None:
        """Refresh table contents without disturbing scroll position."""
        self._last_processes = processes
        self._summary_label.set_text(
            t(
                "proc_summary",
                count=len(processes),
                cpu=perf.cpu_total_percent,
                mem=perf.mem_percent,
                mem_used=format_bytes(perf.mem_used, 1),
                mem_total=format_bytes(perf.mem_total, 1),
            )
        )
        self._rebuild_rows(processes)

    def _prepare_rows(
        self,
        processes: List[ProcessInfo],
    ) -> List[Tuple[str, ProcessInfo, str, int, List[int], List[str], str, bool, bool, bool]]:
        """Build filtered, sorted list of row tuples ready for in-place table sync."""
        q = self._search_text

        def matches(p: ProcessInfo) -> bool:
            if self._only_apps and not p.is_gui_app:
                return False
            if not self._show_system and p.is_system_process:
                return False
            if q:
                if (
                    q not in p.name.lower()
                    and q not in p.app_name.lower()
                    and q not in p.cmdline.lower()
                    and q not in str(p.pid)
                    and q not in p.username.lower()
                ):
                    return False
            return True

        sorter = self._column_view.get_sorter()
        primary_col = sorter.get_primary_sort_column() if sorter else None
        sort_key = self._col_sort_keys.get(primary_col, "memory")
        descending = (
            sorter.get_primary_sort_order() == Gtk.SortType.DESCENDING
            if sorter and primary_col
            else True
        )

        def sort_val(proc: ProcessInfo) -> object:
            if sort_key == "name":
                return ((proc.app_name or proc.name).lower(), proc.pid)
            if sort_key == "pid":
                return proc.pid
            if sort_key == "status":
                return (_translate_status(proc.status).lower(), proc.pid)
            if sort_key == "cpu":
                return (proc.cpu_percent, proc.memory_bytes, -proc.pid)
            if sort_key == "disk":
                return (proc.io_read_rate + proc.io_write_rate, proc.cpu_percent)
            if sort_key == "user":
                return (proc.username.lower(), (proc.app_name or proc.name).lower())
            return (proc.memory_bytes, proc.cpu_percent, -proc.pid)

        out: List[Tuple[str, ProcessInfo, str, int, List[int], List[str], str, bool, bool, bool]] = []

        if not self._group_apps:
            visible = [p for p in processes if matches(p)]
            visible.sort(key=sort_val, reverse=descending)
            for p in visible:
                title = p.app_name if p.is_gui_app and p.app_name else p.name
                scopes = [p.systemd_scope] if p.systemd_scope else []
                out.append((f"pid:{p.pid}", p, title, 1, [p.pid], scopes, "", False, False, False))
            return out

        # Group by recognized desktop app (`app:<app_id>`) or fallback process name (`bin:<name>`)
        grouped: Dict[str, List[ProcessInfo]] = defaultdict(list)
        for p in processes:
            if not matches(p):
                continue
            gkey = f"app:{p.app_id}" if p.is_gui_app and p.app_id else f"bin:{p.name}"
            grouped[gkey].append(p)

        group_entries: List[
            Tuple[str, ProcessInfo, str, int, List[int], List[str], List[ProcessInfo]]
        ] = []
        for gkey, members in grouped.items():
            members.sort(key=lambda m: (m.ppid == 1, m.memory_bytes, m.cpu_percent), reverse=True)
            lead = members[0]
            app_title = lead.app_name if lead.is_gui_app and lead.app_name else lead.name
            agg = ProcessInfo(
                pid=lead.pid,
                ppid=lead.ppid,
                name=app_title,
                exe=lead.exe,
                cmdline=lead.cmdline,
                username=lead.username,
                status=lead.status,
                cpu_percent=min(100.0, sum(m.cpu_percent for m in members)),
                memory_bytes=sum(m.memory_bytes for m in members),
                memory_percent=sum(m.memory_percent for m in members),
                num_threads=sum(m.num_threads for m in members),
                io_read_rate=sum(m.io_read_rate for m in members),
                io_write_rate=sum(m.io_write_rate for m in members),
                create_time=lead.create_time,
                app_id=lead.app_id,
                app_name=app_title,
                app_icon=lead.app_icon,
                is_gui_app=lead.is_gui_app,
                systemd_scope=lead.systemd_scope,
            )
            disp = f"{app_title} ({len(members)})" if len(members) > 1 else app_title
            scopes = sorted({m.systemd_scope for m in members if m.systemd_scope})
            pids = [m.pid for m in members]
            group_entries.append((gkey, agg, disp, len(members), pids, scopes, members))

        group_entries.sort(key=lambda entry: sort_val(entry[1]), reverse=descending)

        for gkey, agg, disp, cnt, pids, scopes, members in group_entries:
            is_exp = cnt > 1 and gkey in self._expanded_groups
            out.append((gkey, agg, disp, cnt, pids, scopes, gkey, True, False, is_exp))
            if is_exp:
                sorted_children = sorted(members, key=sort_val, reverse=descending)
                for child in sorted_children:
                    c_scopes = [child.systemd_scope] if child.systemd_scope else []
                    out.append(
                        (
                            f"child:{child.pid}",
                            child,
                            child.name,
                            1,
                            [child.pid],
                            c_scopes,
                            gkey,
                            False,
                            True,
                            False,
                        )
                    )

        return out

    def _rebuild_rows(self, processes: List[ProcessInfo]) -> None:
        sorted_rows = self._prepare_rows(processes)
        old_len = self._store.get_n_items()
        new_len = len(sorted_rows)
        common_len = min(old_len, new_len)

        self._syncing_selection = True
        try:
            for idx in range(common_len):
                row_data = sorted_rows[idx]
                item: ProcessRowItem = self._store.get_item(idx)
                item.update_from(*row_data)

            if new_len > old_len:
                extra: List[ProcessRowItem] = []
                for idx in range(old_len, new_len):
                    item = ProcessRowItem()
                    item.update_from(*sorted_rows[idx])
                    extra.append(item)
                self._store.splice(old_len, 0, extra)
            elif new_len < old_len:
                self._store.splice(new_len, old_len - new_len, [])

            if self._selected_row_key is not None:
                found_idx = Gtk.INVALID_LIST_POSITION
                for idx, row_data in enumerate(sorted_rows):
                    if row_data[0] == self._selected_row_key:
                        found_idx = idx
                        break
                if found_idx == Gtk.INVALID_LIST_POSITION:
                    self._selected_row_key = None
                    self._selection.unselect_all()
                elif self._selection.get_selected() != found_idx:
                    self._selection.set_selected(found_idx)
        finally:
            self._syncing_selection = False

        self._update_action_sensitivity()

    def _on_selection_changed(self, _sel: Gtk.SingleSelection, _pos: int, _n: int) -> None:
        if not self._syncing_selection:
            item: Optional[ProcessRowItem] = self._selection.get_selected_item()
            self._selected_row_key = item.row_key if item is not None else None
        self._update_action_sensitivity()

    def _update_action_sensitivity(self) -> None:
        item: Optional[ProcessRowItem] = self._selection.get_selected_item()
        has_sel = item is not None
        self._btn_end_task.set_sensitive(has_sel)
        self._btn_force_kill.set_sensitive(has_sel)
        self._btn_end_tree.set_sensitive(has_sel)
        self._btn_details.set_sensitive(has_sel)
        self._btn_open_folder.set_sensitive(bool(item and item.exe))

    def _on_row_activated(self, _view: Gtk.ColumnView, pos: int) -> None:
        item: Optional[ProcessRowItem] = self._store.get_item(pos)
        if item and item.is_group and item.instance_count > 1:
            self._toggle_group_expanded(item.group_key)
        else:
            self._on_show_details(None)

    def _on_open_folder(self, _btn: Gtk.Button) -> None:
        item: Optional[ProcessRowItem] = self._selection.get_selected_item()
        if item and item.exe:
            ok, err = open_in_file_manager(Path(item.exe))
            if not ok:
                self._notify(err)

    def _on_show_details(self, _btn: Optional[Gtk.Button]) -> None:
        item: Optional[ProcessRowItem] = self._selection.get_selected_item()
        if item is None:
            return
        body = (
            f"PID: {item.pid} (PPID: {item.ppid})\n"
            f"{t('proc_col_user')}: {item.username}\n"
            f"{t('proc_col_status')}: {_translate_status(item.status)}\n"
            f"{t('proc_col_cpu')}: {item.cpu_percent:.1f}%\n"
            f"{t('proc_col_memory')}: {format_bytes(item.memory_bytes, 1)} ({item.memory_percent:.1f}%)\n"
            f"{t('proc_col_threads')}: {item.num_threads}\n"
            f"Scope: {', '.join(item.member_scopes) or '-'}\n"
            f"Executable: {item.exe or '-'}\n"
            f"Command: {item.cmdline or '-'}"
        )
        dialog = Adw.AlertDialog.new(
            t("proc_details_title", name=item.name),
            body,
        )
        dialog.add_response("close", "OK")
        dialog.set_default_response("close")
        dialog.present(self.get_root())

    def _confirm_end_task(self, force: bool) -> None:
        item: Optional[ProcessRowItem] = self._selection.get_selected_item()
        if item is None:
            return

        is_multi = len(item.member_pids) > 1 or bool(item.member_scopes)
        if is_multi and item.is_group:
            title_key = "proc_confirm_force_group_title" if force else "proc_confirm_kill_group_title"
            title_txt = t(title_key, name=item.name, count=len(item.member_pids))
        else:
            title_key = "proc_confirm_force_title" if force else "proc_confirm_kill_title"
            title_txt = t(title_key, name=item.display_name, pid=item.pid)

        dialog = Adw.AlertDialog.new(title_txt, t("proc_confirm_kill_body"))
        dialog.add_response("cancel", t("proc_cancel"))
        dialog.add_response("kill", t("proc_btn_force_kill") if force else t("proc_btn_end_task"))
        dialog.set_response_appearance("kill", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        pids = list(item.member_pids) or [item.pid]
        scopes = list(item.member_scopes) if item.is_group else []
        name = item.name if item.is_group else item.display_name

        def on_resp(_d, resp_id: str) -> None:
            if resp_id != "kill":
                return
            if item.is_group and (len(pids) > 1 or scopes):
                cnt, status = terminate_app_group(pids, scopes=scopes, force=force)
                ok = cnt > 0
            else:
                ok, status = terminate_process(pids[0], force=force)

            if ok:
                self._notify(t("proc_killed_ok", name=name, pid=pids[0]))
            elif status == "denied":
                self._notify(t("proc_kill_denied", name=name, pid=pids[0]))
            else:
                self._notify(t("proc_kill_missing", pid=pids[0]))

            self._refresh_now()
            GLib.timeout_add(350, lambda: (self._refresh_now(), False)[-1])

        dialog.connect("response", on_resp)
        dialog.present(self.get_root())

    def _on_end_tree_clicked(self, _btn: Gtk.Button) -> None:
        item: Optional[ProcessRowItem] = self._selection.get_selected_item()
        if item is None:
            return
        dialog = Adw.AlertDialog.new(
            t("proc_confirm_tree_title", name=item.display_name, count=len(item.member_pids)),
            t("proc_confirm_kill_body"),
        )
        dialog.add_response("cancel", t("proc_cancel"))
        dialog.add_response("kill", t("proc_btn_end_tree"))
        dialog.set_response_appearance("kill", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        pids = list(item.member_pids) or [item.pid]
        scopes = list(item.member_scopes)
        name = item.display_name

        def on_resp(_d, resp_id: str) -> None:
            if resp_id != "kill":
                return
            if scopes or len(pids) > 1:
                cnt, status = terminate_app_group(pids, scopes=scopes, force=False)
            else:
                cnt, status = terminate_process_tree(pids[0], force=False)
            if cnt > 0:
                self._notify(t("proc_killed_ok", name=name, pid=pids[0]))
            elif status == "denied":
                self._notify(t("proc_kill_denied", name=name, pid=pids[0]))
            else:
                self._notify(t("proc_kill_missing", pid=pids[0]))
            self._refresh_now()
            GLib.timeout_add(350, lambda: (self._refresh_now(), False)[-1])

        dialog.connect("response", on_resp)
        dialog.present(self.get_root())
