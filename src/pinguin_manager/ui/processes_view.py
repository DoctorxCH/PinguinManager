"""Windows Task Manager style Processes tab (Gtk.ColumnView + live heat-map)."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Callable, Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GObject, Gtk

from ..formatting import format_bytes, format_rate
from ..i18n import t
from ..models import PerfSnapshot, ProcessInfo
from ..storage_analyzer import open_in_file_manager
from ..system_monitor import terminate_process, terminate_process_tree


class ProcessRowItem(GObject.Object):
    """GObject wrapper representing a single process or grouped app row."""

    pid = GObject.Property(type=int, default=0)
    ppid = GObject.Property(type=int, default=0)
    name = GObject.Property(type=str, default="")
    display_name = GObject.Property(type=str, default="")
    exe = GObject.Property(type=str, default="")
    cmdline = GObject.Property(type=str, default="")
    username = GObject.Property(type=str, default="")
    status = GObject.Property(type=str, default="")
    cpu_percent = GObject.Property(type=float, default=0.0)
    memory_bytes = GObject.Property(type=GObject.TYPE_INT64, default=0)
    memory_percent = GObject.Property(type=float, default=0.0)
    disk_rate = GObject.Property(type=float, default=0.0)
    num_threads = GObject.Property(type=int, default=1)
    instance_count = GObject.Property(type=int, default=1)
    is_system = GObject.Property(type=bool, default=False)

    def __init__(self) -> None:
        super().__init__()
        self.member_pids: List[int] = []

    def update_from(
        self,
        proc: ProcessInfo,
        display_name: str,
        instance_count: int,
        member_pids: List[int],
    ) -> None:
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
    """Task Manager Processes tab with search, grouping, sorting, and kill controls."""

    def __init__(
        self,
        notify_cb: Callable[[str], None],
        refresh_now_cb: Callable[[], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._notify = notify_cb
        self._refresh_now = refresh_now_cb
        self._search_text = ""
        self._group_apps = False
        self._show_system = True
        self._last_processes: List[ProcessInfo] = []
        self._row_pool: Dict[str, ProcessRowItem] = {}

        self._build_ui()

    def _build_ui(self) -> None:
        # Top toolbar
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        toolbar.set_margin_top(12)
        toolbar.set_margin_bottom(8)
        toolbar.set_margin_start(14)
        toolbar.set_margin_end(14)

        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text(t("proc_search_placeholder"))
        self._search_entry.set_width_chars(16)
        self._search_entry.set_hexpand(True)
        self._search_entry.connect("search-changed", self._on_search_changed)
        toolbar.append(self._search_entry)

        self._group_btn = Gtk.ToggleButton(label=t("proc_group_apps"))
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

        # Data pipeline: ListStore -> FilterListModel -> SortListModel -> SingleSelection
        self._store = Gio.ListStore(item_type=ProcessRowItem)
        self._filter = Gtk.CustomFilter.new(self._filter_func, None)
        self._filter_model = Gtk.FilterListModel(model=self._store, filter=self._filter)

        self._sort_model = Gtk.SortListModel(model=self._filter_model, sorter=None)
        self._selection = Gtk.SingleSelection(model=self._sort_model)
        self._selection.set_autoselect(False)
        self._selection.connect("selection-changed", self._on_selection_changed)

        self._column_view = Gtk.ColumnView(model=self._selection)
        self._column_view.set_show_row_separators(True)
        self._column_view.set_show_column_separators(False)
        self._column_view.add_css_class("data-table")
        self._column_view.connect("activate", self._on_row_activated)

        self._sort_model.set_sorter(self._column_view.get_sorter())

        # Columns
        self._cpu_col = self._add_columns()

        # Default sort: CPU descending (like Task Manager)
        self._column_view.sort_by_column(self._cpu_col, Gtk.SortType.DESCENDING)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_hexpand(True)
        scrolled.set_child(self._column_view)
        self.append(scrolled)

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

    def _add_columns(self) -> Gtk.ColumnViewColumn:
        # 1. Name
        name_factory = Gtk.SignalListItemFactory()
        name_factory.connect("setup", self._setup_name_cell)
        name_factory.connect("bind", self._bind_name_cell)
        name_col = Gtk.ColumnViewColumn(title=t("proc_col_name"), factory=name_factory)
        name_col.set_expand(True)
        name_col.set_resizable(True)
        name_col.set_sorter(Gtk.StringSorter.new(Gtk.PropertyExpression.new(ProcessRowItem, None, "name")))
        self._column_view.append_column(name_col)

        # 2. PID
        pid_col = self._make_text_col(
            title=t("proc_col_pid"),
            prop="pid",
            width=78,
            align=1.0,
            formatter=lambda item: str(item.pid) if item.instance_count == 1 else f"{item.pid}+",
            numeric=True,
        )
        self._column_view.append_column(pid_col)

        # 3. Status
        status_col = self._make_text_col(
            title=t("proc_col_status"),
            prop="status",
            width=95,
            align=0.0,
            formatter=lambda item: _translate_status(item.status),
            numeric=False,
        )
        self._column_view.append_column(status_col)

        # 4. CPU %
        cpu_factory = Gtk.SignalListItemFactory()
        cpu_factory.connect("setup", self._setup_heat_cell)
        cpu_factory.connect("bind", self._bind_cpu_cell)
        cpu_col = Gtk.ColumnViewColumn(title=t("proc_col_cpu"), factory=cpu_factory)
        cpu_col.set_fixed_width(92)
        cpu_col.set_resizable(True)
        cpu_col.set_sorter(Gtk.NumericSorter.new(Gtk.PropertyExpression.new(ProcessRowItem, None, "cpu_percent")))
        self._column_view.append_column(cpu_col)

        # 5. Memory
        mem_factory = Gtk.SignalListItemFactory()
        mem_factory.connect("setup", self._setup_heat_cell)
        mem_factory.connect("bind", self._bind_mem_cell)
        mem_col = Gtk.ColumnViewColumn(title=t("proc_col_memory"), factory=mem_factory)
        mem_col.set_fixed_width(120)
        mem_col.set_resizable(True)
        mem_col.set_sorter(Gtk.NumericSorter.new(Gtk.PropertyExpression.new(ProcessRowItem, None, "memory_bytes")))
        self._column_view.append_column(mem_col)

        # 6. Disk I/O
        disk_col = self._make_text_col(
            title=t("proc_col_disk"),
            prop="disk_rate",
            width=105,
            align=1.0,
            formatter=lambda item: format_rate(item.disk_rate) if item.disk_rate >= 1024 else "0 B/s",
            numeric=True,
        )
        self._column_view.append_column(disk_col)

        # 7. User
        user_col = self._make_text_col(
            title=t("proc_col_user"),
            prop="username",
            width=105,
            align=0.0,
            formatter=lambda item: item.username,
            numeric=False,
        )
        self._column_view.append_column(user_col)

        return cpu_col

    def _make_text_col(
        self,
        title: str,
        prop: str,
        width: int,
        align: float,
        formatter: Callable[[ProcessRowItem], str],
        numeric: bool,
    ) -> Gtk.ColumnViewColumn:
        factory = Gtk.SignalListItemFactory()

        def on_setup(_f, list_item: Gtk.ListItem) -> None:
            lbl = Gtk.Label(xalign=align)
            lbl.add_css_class("pm-mono")
            lbl.set_ellipsize(3)
            list_item.set_child(lbl)

        def on_bind(_f, list_item: Gtk.ListItem) -> None:
            item: ProcessRowItem = list_item.get_item()
            lbl: Gtk.Label = list_item.get_child()
            lbl.set_text(formatter(item))

        factory.connect("setup", on_setup)
        factory.connect("bind", on_bind)
        col = Gtk.ColumnViewColumn(title=title, factory=factory)
        col.set_fixed_width(width)
        col.set_resizable(True)
        expr = Gtk.PropertyExpression.new(ProcessRowItem, None, prop)
        col.set_sorter(Gtk.NumericSorter.new(expr) if numeric else Gtk.StringSorter.new(expr))
        return col

    def _setup_name_cell(self, _f, list_item: Gtk.ListItem) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
        icon.set_pixel_size(16)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = Gtk.Label(xalign=0.0)
        title.set_ellipsize(3)
        sub = Gtk.Label(xalign=0.0)
        sub.set_ellipsize(3)
        sub.add_css_class("dim-label")
        sub.add_css_class("caption")
        vbox.append(title)
        vbox.append(sub)
        box.append(icon)
        box.append(vbox)
        list_item.set_child(box)

    def _bind_name_cell(self, _f, list_item: Gtk.ListItem) -> None:
        item: ProcessRowItem = list_item.get_item()
        box: Gtk.Box = list_item.get_child()
        icon: Gtk.Image = box.get_first_child()
        vbox: Gtk.Box = icon.get_next_sibling()
        title: Gtk.Label = vbox.get_first_child()
        sub: Gtk.Label = title.get_next_sibling()

        icon.set_from_icon_name("utilities-system-monitor-symbolic" if item.is_system else "application-x-executable-symbolic")
        title.set_text(item.display_name)
        sub.set_text(item.cmdline if item.cmdline != item.name else (item.exe or ""))
        sub.set_visible(bool(sub.get_text()))

    def _setup_heat_cell(self, _f, list_item: Gtk.ListItem) -> None:
        lbl = Gtk.Label(xalign=1.0)
        lbl.add_css_class("pm-mono")
        list_item.set_child(lbl)

    def _bind_cpu_cell(self, _f, list_item: Gtk.ListItem) -> None:
        item: ProcessRowItem = list_item.get_item()
        lbl: Gtk.Label = list_item.get_child()
        lbl.set_text(f"{item.cpu_percent:.1f}%")
        level = 2 if item.cpu_percent >= 40.0 else 1 if item.cpu_percent >= 12.0 else 0
        _apply_heat_class(lbl, level)

    def _bind_mem_cell(self, _f, list_item: Gtk.ListItem) -> None:
        item: ProcessRowItem = list_item.get_item()
        lbl: Gtk.Label = list_item.get_child()
        lbl.set_text(format_bytes(item.memory_bytes, decimals=1))
        level = 2 if item.memory_percent >= 12.0 else 1 if item.memory_percent >= 4.0 else 0
        _apply_heat_class(lbl, level)

    def _filter_func(self, item: ProcessRowItem, _user_data: object) -> bool:
        if not self._show_system and item.is_system:
            return False
        if self._search_text:
            q = self._search_text
            if (
                q not in item.name.lower()
                and q not in item.cmdline.lower()
                and q not in str(item.pid)
                and q not in item.username.lower()
            ):
                return False
        return True

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._search_text = entry.get_text().strip().lower()
        self._filter.changed(Gtk.FilterChange.DIFFERENT)

    def _on_filter_toggled(self, _btn: Gtk.ToggleButton) -> None:
        self._group_apps = self._group_btn.get_active()
        self._show_system = self._sys_btn.get_active()
        self._rebuild_rows(self._last_processes)
        self._filter.changed(Gtk.FilterChange.DIFFERENT)

    def update_data(self, processes: List[ProcessInfo], perf: PerfSnapshot) -> None:
        """Refresh table contents while keeping selection stable."""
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

    def _rebuild_rows(self, processes: List[ProcessInfo]) -> None:
        selected_item: Optional[ProcessRowItem] = self._selection.get_selected_item()
        selected_key = None
        if selected_item is not None:
            selected_key = f"grp:{selected_item.name}" if self._group_apps else f"pid:{selected_item.pid}"

        rows_data: List[tuple[str, ProcessInfo, str, int, List[int]]] = []
        if self._group_apps:
            grouped: Dict[str, List[ProcessInfo]] = defaultdict(list)
            for p in processes:
                grouped[p.name].append(p)
            for app_name, members in grouped.items():
                members.sort(key=lambda m: (m.ppid == 1, m.cpu_percent, m.memory_bytes), reverse=True)
                lead = members[0]
                agg = ProcessInfo(
                    pid=lead.pid,
                    ppid=lead.ppid,
                    name=app_name,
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
                )
                disp = f"{app_name} ({len(members)})" if len(members) > 1 else app_name
                rows_data.append((f"grp:{app_name}", agg, disp, len(members), [m.pid for m in members]))
        else:
            for p in processes:
                rows_data.append((f"pid:{p.pid}", p, p.name, 1, [p.pid]))

        new_items: List[ProcessRowItem] = []
        new_pool: Dict[str, ProcessRowItem] = {}
        for key, proc, disp, cnt, pids in rows_data:
            obj = self._row_pool.get(key) or ProcessRowItem()
            obj.update_from(proc, disp, cnt, pids)
            new_pool[key] = obj
            new_items.append(obj)

        self._row_pool = new_pool
        self._store.splice(0, self._store.get_n_items(), new_items)

        sorter = self._sort_model.get_sorter()
        if sorter is not None:
            sorter.changed(Gtk.SorterChange.DIFFERENT)

        if selected_key and selected_key in self._row_pool:
            target = self._row_pool[selected_key]
            n = self._sort_model.get_n_items()
            for idx in range(n):
                if self._sort_model.get_item(idx) is target:
                    self._selection.set_selected(idx)
                    break

        self._update_action_sensitivity()

    def _on_selection_changed(self, _sel: Gtk.SingleSelection, _pos: int, _n: int) -> None:
        self._update_action_sensitivity()

    def _update_action_sensitivity(self) -> None:
        item: Optional[ProcessRowItem] = self._selection.get_selected_item()
        has_sel = item is not None
        self._btn_end_task.set_sensitive(has_sel)
        self._btn_force_kill.set_sensitive(has_sel)
        self._btn_end_tree.set_sensitive(has_sel)
        self._btn_details.set_sensitive(has_sel)
        self._btn_open_folder.set_sensitive(bool(item and item.exe))

    def _on_row_activated(self, _view: Gtk.ColumnView, _pos: int) -> None:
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
        title_key = "proc_confirm_force_title" if force else "proc_confirm_kill_title"
        dialog = Adw.AlertDialog.new(
            t(title_key, name=item.display_name, pid=item.pid),
            t("proc_confirm_kill_body"),
        )
        dialog.add_response("cancel", t("proc_cancel"))
        dialog.add_response("kill", t("proc_btn_force_kill") if force else t("proc_btn_end_task"))
        dialog.set_response_appearance("kill", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        pids = list(item.member_pids) or [item.pid]
        name = item.display_name

        def on_resp(_d, resp_id: str) -> None:
            if resp_id != "kill":
                return
            last_status = "ok"
            for pid in pids:
                ok, status = terminate_process(pid, force=force)
                if not ok:
                    last_status = status
            if last_status == "ok":
                self._notify(t("proc_killed_ok", name=name, pid=pids[0]))
            elif last_status == "denied":
                self._notify(t("proc_kill_denied", name=name, pid=pids[0]))
            else:
                self._notify(t("proc_kill_missing", pid=pids[0]))
            self._refresh_now()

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

        pid = item.pid
        name = item.display_name

        def on_resp(_d, resp_id: str) -> None:
            if resp_id != "kill":
                return
            cnt, status = terminate_process_tree(pid, force=False)
            if cnt > 0:
                self._notify(t("proc_killed_ok", name=name, pid=pid))
            elif status == "denied":
                self._notify(t("proc_kill_denied", name=name, pid=pid))
            else:
                self._notify(t("proc_kill_missing", pid=pid))
            self._refresh_now()

        dialog.connect("response", on_resp)
        dialog.present(self.get_root())
