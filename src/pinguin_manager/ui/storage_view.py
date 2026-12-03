"""Windows 'This PC' + TreeSize-inspired Storage Analyzer & Logical Space Explorer."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Callable, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from ..formatting import format_bytes
from ..i18n import t
from ..models import DriveInfo, ScanResult, StorageCategory, StorageNode
from ..storage_analyzer import (
    list_drives,
    load_direct_files_for_node,
    move_to_trash,
    open_in_file_manager,
    scan_directory,
)


class StorageRowItem(GObject.Object):
    """GObject wrapper for a StorageNode in Gtk.ColumnView."""

    name = GObject.Property(type=str, default="")
    path_str = GObject.Property(type=str, default="")
    size_bytes = GObject.Property(type=GObject.TYPE_INT64, default=0)
    percent = GObject.Property(type=float, default=0.0)
    is_dir = GObject.Property(type=bool, default=True)
    item_count = GObject.Property(type=int, default=0)

    def __init__(self, node: StorageNode) -> None:
        super().__init__()
        self.node = node
        self.name = node.name
        self.path_str = str(node.path)
        self.size_bytes = node.size_bytes
        self.percent = node.percent_of_parent
        self.is_dir = node.is_dir
        self.item_count = node.file_count + node.dir_count if node.is_dir else 1


class StorageView(Gtk.Box):
    """Storage tab: Drives overview + Folder Explorer + Largest Ranked + Logical Buckets."""

    def __init__(self, notify_cb: Callable[[str], None]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._notify = notify_cb
        self._scan_result: Optional[ScanResult] = None
        self._current_dir_node: Optional[StorageNode] = None
        self._cancel_event: Optional[threading.Event] = None
        self._scanning = False
        self._auto_scanned = False
        self._last_scanned_path: Optional[Path] = None

        self._build_ui()
        self.refresh_drives()

    def ensure_initial_scan(self) -> None:
        """Start an initial scan of Home on first visit if not yet scanned."""
        if not self._auto_scanned and not self._scanning and self._scan_result is None:
            self._auto_scanned = True
            self.start_scan(Path.home())

    def _build_ui(self) -> None:
        # Top Drives section ("Dieser PC")
        drives_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        drives_header.set_margin_top(12)
        drives_header.set_margin_start(14)
        drives_header.set_margin_end(14)
        drives_lbl = Gtk.Label(label=t("stor_drives_title"), xalign=0.0)
        drives_lbl.add_css_class("heading")
        drives_header.append(drives_lbl)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        drives_header.append(spacer)

        btn_refresh_drives = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        btn_refresh_drives.add_css_class("flat")
        btn_refresh_drives.connect("clicked", lambda _b: self.refresh_drives())
        drives_header.append(btn_refresh_drives)
        self.append(drives_header)

        self._drives_flow = Gtk.FlowBox()
        self._drives_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._drives_flow.set_max_children_per_line(4)
        self._drives_flow.set_min_children_per_line(1)
        self._drives_flow.set_column_spacing(10)
        self._drives_flow.set_row_spacing(8)
        self._drives_flow.set_margin_top(6)
        self._drives_flow.set_margin_start(14)
        self._drives_flow.set_margin_end(14)
        self.append(self._drives_flow)

        # Scan quick actions + view mode switcher
        ctrl_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ctrl_bar.set_margin_top(10)
        ctrl_bar.set_margin_bottom(6)
        ctrl_bar.set_margin_start(14)
        ctrl_bar.set_margin_end(14)

        btn_home = Gtk.Button(label=t("stor_scan_home"))
        btn_home.set_icon_name("user-home-symbolic")
        btn_home.connect("clicked", lambda _b: self.start_scan(Path.home()))
        ctrl_bar.append(btn_home)

        btn_sys = Gtk.Button(label=t("stor_scan_system"))
        btn_sys.set_icon_name("drive-harddisk-symbolic")
        btn_sys.connect("clicked", lambda _b: self.start_scan(Path("/")))
        ctrl_bar.append(btn_sys)

        dl_dir = Path.home() / "Downloads"
        if dl_dir.is_dir():
            btn_dl = Gtk.Button(label=t("stor_scan_downloads"))
            btn_dl.set_icon_name("folder-download-symbolic")
            btn_dl.connect("clicked", lambda _b, p=dl_dir: self.start_scan(p))
            ctrl_bar.append(btn_dl)

        btn_pick = Gtk.Button(label=t("stor_scan_choose"))
        btn_pick.set_icon_name("folder-open-symbolic")
        btn_pick.connect("clicked", self._on_choose_folder)
        ctrl_bar.append(btn_pick)

        ctrl_spacer = Gtk.Box()
        ctrl_spacer.set_hexpand(True)
        ctrl_bar.append(ctrl_spacer)

        # Linked sub-view switcher
        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        mode_box.add_css_class("linked")
        self._mode_explorer = Gtk.ToggleButton(label=t("stor_view_explorer"))
        self._mode_ranking = Gtk.ToggleButton(label=t("stor_view_ranking"))
        self._mode_logical = Gtk.ToggleButton(label=t("stor_view_logical"))
        self._mode_ranking.set_group(self._mode_explorer)
        self._mode_logical.set_group(self._mode_explorer)
        self._mode_explorer.set_active(True)
        self._mode_explorer.connect("toggled", self._on_mode_changed)
        self._mode_ranking.connect("toggled", self._on_mode_changed)
        self._mode_logical.connect("toggled", self._on_mode_changed)
        mode_box.append(self._mode_explorer)
        mode_box.append(self._mode_ranking)
        mode_box.append(self._mode_logical)
        ctrl_bar.append(mode_box)
        self.append(ctrl_bar)

        # Progress / status bar
        self._status_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._status_bar.set_margin_start(14)
        self._status_bar.set_margin_end(14)
        self._status_bar.set_margin_bottom(6)
        self._spinner = Gtk.Spinner()
        self._status_lbl = Gtk.Label(label=t("stor_empty_state"), xalign=0.0)
        self._status_lbl.add_css_class("dim-label")
        self._status_lbl.set_hexpand(True)
        self._status_lbl.set_ellipsize(3)
        self._cancel_btn = Gtk.Button(label=t("stor_scan_cancel"))
        self._cancel_btn.set_visible(False)
        self._cancel_btn.connect("clicked", self._on_cancel_scan)
        self._rescan_btn = Gtk.Button(label=t("stor_scan_refresh"))
        self._rescan_btn.set_icon_name("view-refresh-symbolic")
        self._rescan_btn.set_visible(False)
        self._rescan_btn.connect("clicked", self._on_rescan)
        self._status_bar.append(self._spinner)
        self._status_bar.append(self._status_lbl)
        self._status_bar.append(self._cancel_btn)
        self._status_bar.append(self._rescan_btn)
        self.append(self._status_bar)

        # Main stack for the 3 storage views
        self._sub_stack = Gtk.Stack()
        self._sub_stack.set_vexpand(True)
        self._sub_stack.set_hexpand(True)
        self._sub_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        self._sub_stack.add_named(self._build_explorer_page(), "explorer")
        self._sub_stack.add_named(self._build_ranking_page(), "ranking")
        self._sub_stack.add_named(self._build_logical_page(), "logical")
        self.append(self._sub_stack)

    def _build_explorer_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # Breadcrumb navigation row
        nav_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        nav_row.set_margin_start(14)
        nav_row.set_margin_end(14)
        nav_row.set_margin_bottom(6)

        self._btn_up = Gtk.Button.new_from_icon_name("go-up-symbolic")
        self._btn_up.set_tooltip_text(t("stor_up"))
        self._btn_up.set_sensitive(False)
        self._btn_up.connect("clicked", self._on_go_up)
        nav_row.append(self._btn_up)

        bc_scroll = Gtk.ScrolledWindow()
        bc_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        bc_scroll.set_hexpand(True)
        self._breadcrumb_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        bc_scroll.set_child(self._breadcrumb_box)
        nav_row.append(bc_scroll)
        box.append(nav_row)

        # Explorer ColumnView
        self._exp_store = Gio.ListStore(item_type=StorageRowItem)
        self._exp_sort_model = Gtk.SortListModel(model=self._exp_store, sorter=None)
        self._exp_selection = Gtk.SingleSelection(model=self._exp_sort_model)
        self._exp_selection.set_autoselect(False)
        self._exp_selection.connect("selection-changed", self._on_explorer_sel_changed)

        self._exp_view = Gtk.ColumnView(model=self._exp_selection)
        self._exp_view.set_show_row_separators(True)
        self._exp_view.connect("activate", self._on_explorer_activated)
        self._exp_sort_model.set_sorter(self._exp_view.get_sorter())

        self._add_explorer_columns()

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_hexpand(True)
        scroll.set_child(self._exp_view)
        box.append(scroll)

        # Bottom action bar
        bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bottom.add_css_class("pm-bottom-bar")

        self._exp_btn_open = Gtk.Button(label=t("stor_btn_open_fm"))
        self._exp_btn_open.set_icon_name("folder-open-symbolic")
        self._exp_btn_open.set_sensitive(False)
        self._exp_btn_open.connect("clicked", self._on_open_selected)
        bottom.append(self._exp_btn_open)

        self._exp_btn_copy = Gtk.Button(label=t("stor_btn_copy_path"))
        self._exp_btn_copy.set_icon_name("edit-copy-symbolic")
        self._exp_btn_copy.set_sensitive(False)
        self._exp_btn_copy.connect("clicked", self._on_copy_selected)
        bottom.append(self._exp_btn_copy)

        sp = Gtk.Box()
        sp.set_hexpand(True)
        bottom.append(sp)

        self._exp_btn_trash = Gtk.Button(label=t("stor_btn_trash"))
        self._exp_btn_trash.set_icon_name("user-trash-symbolic")
        self._exp_btn_trash.add_css_class("destructive-action")
        self._exp_btn_trash.set_sensitive(False)
        self._exp_btn_trash.connect("clicked", self._on_trash_selected)
        bottom.append(self._exp_btn_trash)

        box.append(bottom)
        return box

    def _add_explorer_columns(self) -> None:
        # Name column
        nf = Gtk.SignalListItemFactory()
        nf.connect("setup", self._setup_exp_name)
        nf.connect("bind", self._bind_exp_name)
        ncol = Gtk.ColumnViewColumn(title=t("stor_col_item"), factory=nf)
        ncol.set_expand(True)
        ncol.set_resizable(True)
        ncol.set_sorter(Gtk.StringSorter.new(Gtk.PropertyExpression.new(StorageRowItem, None, "name")))
        self._exp_view.append_column(ncol)

        # Share bar column
        sf = Gtk.SignalListItemFactory()
        sf.connect("setup", self._setup_share_cell)
        sf.connect("bind", self._bind_share_cell)
        scol = Gtk.ColumnViewColumn(title=t("stor_col_share"), factory=sf)
        scol.set_fixed_width(180)
        scol.set_resizable(True)
        scol.set_sorter(Gtk.NumericSorter.new(Gtk.PropertyExpression.new(StorageRowItem, None, "percent")))
        self._exp_view.append_column(scol)

        # Size column
        zf = Gtk.SignalListItemFactory()
        zf.connect("setup", lambda _f, li: li.set_child(self._mono_label(1.0)))
        zf.connect("bind", lambda _f, li: li.get_child().set_text(format_bytes(li.get_item().size_bytes, 1)))
        zcol = Gtk.ColumnViewColumn(title=t("stor_col_size"), factory=zf)
        zcol.set_fixed_width(110)
        zcol.set_resizable(True)
        zcol.set_sorter(Gtk.NumericSorter.new(Gtk.PropertyExpression.new(StorageRowItem, None, "size_bytes")))
        self._exp_view.append_column(zcol)

        # Items count column
        cf = Gtk.SignalListItemFactory()
        cf.connect("setup", lambda _f, li: li.set_child(self._mono_label(1.0)))
        cf.connect(
            "bind",
            lambda _f, li: li.get_child().set_text(
                f"{li.get_item().item_count:,}" if li.get_item().is_dir else "1"
            ),
        )
        ccol = Gtk.ColumnViewColumn(title=t("stor_col_items"), factory=cf)
        ccol.set_fixed_width(95)
        ccol.set_resizable(True)
        ccol.set_sorter(Gtk.NumericSorter.new(Gtk.PropertyExpression.new(StorageRowItem, None, "item_count")))
        self._exp_view.append_column(ccol)

        self._exp_view.sort_by_column(zcol, Gtk.SortType.DESCENDING)

    @staticmethod
    def _mono_label(align: float) -> Gtk.Label:
        lbl = Gtk.Label(xalign=align)
        lbl.add_css_class("pm-mono")
        return lbl

    def _setup_exp_name(self, _f, li: Gtk.ListItem) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon = Gtk.Image.new_from_icon_name("folder-symbolic")
        icon.set_pixel_size(18)
        lbl = Gtk.Label(xalign=0.0)
        lbl.set_ellipsize(3)
        box.append(icon)
        box.append(lbl)
        li.set_child(box)

    def _bind_exp_name(self, _f, li: Gtk.ListItem) -> None:
        item: StorageRowItem = li.get_item()
        box: Gtk.Box = li.get_child()
        icon: Gtk.Image = box.get_first_child()
        lbl: Gtk.Label = icon.get_next_sibling()
        icon.set_from_icon_name("folder-symbolic" if item.is_dir else "text-x-generic-symbolic")
        lbl.set_text(item.name)

    def _setup_share_cell(self, _f, li: Gtk.ListItem) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        bar = Gtk.ProgressBar()
        bar.add_css_class("pm-share-bar")
        bar.set_valign(Gtk.Align.CENTER)
        bar.set_hexpand(True)
        lbl = Gtk.Label(xalign=1.0)
        lbl.add_css_class("pm-mono")
        lbl.add_css_class("caption")
        lbl.set_size_request(46, -1)
        box.append(bar)
        box.append(lbl)
        li.set_child(box)

    def _bind_share_cell(self, _f, li: Gtk.ListItem) -> None:
        item: StorageRowItem = li.get_item()
        box: Gtk.Box = li.get_child()
        bar: Gtk.ProgressBar = box.get_first_child()
        lbl: Gtk.Label = bar.get_next_sibling()
        bar.set_fraction(max(0.0, min(1.0, item.percent / 100.0)))
        lbl.set_text(f"{item.percent:.1f}%")

    def _build_ranking_page(self) -> Gtk.Widget:
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_shrink_start_child(True)
        paned.set_shrink_end_child(True)
        paned.set_margin_start(14)
        paned.set_margin_end(14)
        paned.set_margin_bottom(12)

        # Left: Largest Folders nacheinander
        left_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left_box.set_margin_end(8)
        lt = Gtk.Label(label=t("stor_top_folders_title"), xalign=0.0)
        lt.add_css_class("heading")
        left_box.append(lt)
        lscroll = Gtk.ScrolledWindow()
        lscroll.set_vexpand(True)
        lscroll.set_hexpand(True)
        self._rank_folders_list = Gtk.ListBox()
        self._rank_folders_list.add_css_class("boxed-list")
        self._rank_folders_list.set_selection_mode(Gtk.SelectionMode.NONE)
        lscroll.set_child(self._rank_folders_list)
        left_box.append(lscroll)
        paned.set_start_child(left_box)

        # Right: Largest individual files
        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        right_box.set_margin_start(8)
        rt = Gtk.Label(label=t("stor_top_files_title"), xalign=0.0)
        rt.add_css_class("heading")
        right_box.append(rt)
        rscroll = Gtk.ScrolledWindow()
        rscroll.set_vexpand(True)
        rscroll.set_hexpand(True)
        self._rank_files_list = Gtk.ListBox()
        self._rank_files_list.add_css_class("boxed-list")
        self._rank_files_list.set_selection_mode(Gtk.SelectionMode.NONE)
        rscroll.set_child(self._rank_files_list)
        right_box.append(rscroll)
        paned.set_end_child(right_box)
        paned.set_position(460)
        return paned

    def _build_logical_page(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_hexpand(True)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(4)
        box.set_margin_bottom(16)
        box.set_margin_start(14)
        box.set_margin_end(14)

        hint = Gtk.Label(label=t("stor_logical_hint"), xalign=0.0)
        hint.add_css_class("dim-label")
        box.append(hint)

        self._logical_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(self._logical_list)

        scroll.set_child(box)
        return scroll

    def refresh_drives(self) -> None:
        """Reload Windows 'This PC' drive tiles."""
        child = self._drives_flow.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._drives_flow.remove(child)
            child = nxt

        for drv in list_drives():
            self._drives_flow.append(self._make_drive_card(drv))

    def _make_drive_card(self, drv: DriveInfo) -> Gtk.Button:
        btn = Gtk.Button()
        btn.add_css_class("flat")
        btn.add_css_class("pm-drive-card")
        btn.connect("clicked", lambda _b, mp=drv.mountpoint: self.start_scan(Path(mp)))

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon_name = "drive-removable-media-symbolic" if drv.is_removable else "drive-harddisk-symbolic"
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(22)
        title = Gtk.Label(label=drv.label, xalign=0.0)
        title.add_css_class("heading")
        title.set_hexpand(True)
        title.set_ellipsize(3)
        fs_lbl = Gtk.Label(label=drv.fstype.upper(), xalign=1.0)
        fs_lbl.add_css_class("caption")
        fs_lbl.add_css_class("dim-label")
        top.append(icon)
        top.append(title)
        top.append(fs_lbl)
        vbox.append(top)

        bar = Gtk.ProgressBar()
        bar.set_fraction(max(0.0, min(1.0, drv.percent / 100.0)))
        bar.add_css_class("pm-drive-bar")
        if drv.percent >= 90.0:
            bar.add_css_class("crit")
        elif drv.percent >= 75.0:
            bar.add_css_class("warn")
        vbox.append(bar)

        sub = Gtk.Label(
            label=f"{t('stor_free_of', free=format_bytes(drv.free_bytes), total=format_bytes(drv.total_bytes))} ({drv.percent:.0f}%)",
            xalign=0.0,
        )
        sub.add_css_class("caption")
        sub.add_css_class("dim-label")
        sub.add_css_class("pm-mono")
        vbox.append(sub)

        btn.set_child(vbox)
        return btn

    def start_scan(self, target: Path) -> None:
        """Start an asynchronous directory scan."""
        if self._scanning and self._cancel_event:
            self._cancel_event.set()

        self._last_scanned_path = target
        self._cancel_event = threading.Event()
        self._scanning = True
        self._spinner.set_spinning(True)
        self._cancel_btn.set_visible(True)
        self._rescan_btn.set_visible(False)
        self._status_lbl.set_text(t("stor_scanning", path=str(target), files=0, dirs=0, size="0 B"))

        cancel_ev = self._cancel_event

        def progress_cb(cur: Path, files: int, dirs: int, total_b: int) -> None:
            GLib.idle_add(
                self._on_scan_progress,
                str(cur),
                files,
                dirs,
                total_b,
            )

        def worker() -> None:
            result = scan_directory(target, cancel_event=cancel_ev, progress_cb=progress_cb)
            GLib.idle_add(self._on_scan_finished, result)

        threading.Thread(target=worker, daemon=True).start()

    def _on_scan_progress(self, cur: str, files: int, dirs: int, total_b: int) -> bool:
        if self._scanning:
            self._status_lbl.set_text(
                t("stor_scanning", path=cur, files=f"{files:,}", dirs=f"{dirs:,}", size=format_bytes(total_b))
            )
        return False

    def _on_scan_finished(self, result: ScanResult) -> bool:
        self._scanning = False
        self._spinner.set_spinning(False)
        self._cancel_btn.set_visible(False)
        self._rescan_btn.set_visible(True)
        self._scan_result = result

        if result.cancelled:
            self._status_lbl.set_text(t("stor_scan_cancelled", size=format_bytes(result.total_bytes)))
        else:
            self._status_lbl.set_text(
                t(
                    "stor_scan_done",
                    path=str(result.root.path),
                    size=format_bytes(result.total_bytes),
                    files=f"{result.total_files:,}",
                    dirs=f"{result.total_dirs:,}",
                    sec=result.duration_seconds,
                )
            )

        self._show_explorer_node(result.root)
        self._populate_ranking(result)
        self._populate_logical(result)
        return False

    def _on_cancel_scan(self, _btn: Gtk.Button) -> None:
        if self._cancel_event:
            self._cancel_event.set()

    def _on_rescan(self, _btn: Gtk.Button) -> None:
        if self._last_scanned_path:
            self.start_scan(self._last_scanned_path)

    def _on_choose_folder(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_initial_folder(Gio.File.new_for_path(str(Path.home())))

        def on_done(dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                folder = dlg.select_folder_finish(res)
                if folder and folder.get_path():
                    self.start_scan(Path(folder.get_path()))
            except GLib.Error:
                pass

        dialog.select_folder(self.get_root(), None, on_done)

    def _on_mode_changed(self, _btn: Gtk.ToggleButton) -> None:
        if self._mode_explorer.get_active():
            self._sub_stack.set_visible_child_name("explorer")
        elif self._mode_ranking.get_active():
            self._sub_stack.set_visible_child_name("ranking")
        else:
            self._sub_stack.set_visible_child_name("logical")

    def _show_explorer_node(self, node: StorageNode) -> None:
        self._current_dir_node = node
        self._btn_up.set_sensitive(node.parent is not None)

        # Update breadcrumbs
        child = self._breadcrumb_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._breadcrumb_box.remove(child)
            child = nxt

        chain: List[StorageNode] = []
        cur: Optional[StorageNode] = node
        while cur is not None:
            chain.append(cur)
            cur = cur.parent
        chain.reverse()

        for idx, crumb in enumerate(chain):
            if idx > 0:
                sep = Gtk.Label(label="›")
                sep.add_css_class("dim-label")
                self._breadcrumb_box.append(sep)
            btn = Gtk.Button(label=crumb.name or str(crumb.path))
            btn.add_css_class("flat")
            btn.add_css_class("pm-breadcrumb-btn")
            if idx == len(chain) - 1:
                btn.add_css_class("heading")
            btn.connect("clicked", lambda _b, n=crumb: self._show_explorer_node(n))
            self._breadcrumb_box.append(btn)

        children = load_direct_files_for_node(node)
        rows = [StorageRowItem(c) for c in children]
        self._exp_store.splice(0, self._exp_store.get_n_items(), rows)
        self._on_explorer_sel_changed(self._exp_selection, 0, 0)

    def _on_go_up(self, _btn: Gtk.Button) -> None:
        if self._current_dir_node and self._current_dir_node.parent:
            self._show_explorer_node(self._current_dir_node.parent)

    def _on_explorer_activated(self, _view: Gtk.ColumnView, pos: int) -> None:
        item: Optional[StorageRowItem] = self._exp_sort_model.get_item(pos)
        if item and item.node.is_dir:
            self._show_explorer_node(item.node)
        elif item:
            open_in_file_manager(item.node.path)

    def _on_explorer_sel_changed(self, _sel: Gtk.SingleSelection, _p: int, _n: int) -> None:
        item: Optional[StorageRowItem] = self._exp_selection.get_selected_item()
        has = item is not None
        self._exp_btn_open.set_sensitive(has)
        self._exp_btn_copy.set_sensitive(has)
        self._exp_btn_trash.set_sensitive(has)

    def _on_open_selected(self, _btn: Gtk.Button) -> None:
        item: Optional[StorageRowItem] = self._exp_selection.get_selected_item()
        if item:
            ok, err = open_in_file_manager(item.node.path)
            if not ok:
                self._notify(err)

    def _on_copy_selected(self, _btn: Gtk.Button) -> None:
        item: Optional[StorageRowItem] = self._exp_selection.get_selected_item()
        if item:
            clipboard = Gdk.Display.get_default().get_clipboard()
            clipboard.set(item.path_str)
            self._notify(t("stor_copied"))

    def _on_trash_selected(self, _btn: Gtk.Button) -> None:
        item: Optional[StorageRowItem] = self._exp_selection.get_selected_item()
        if item:
            self._confirm_trash_node(item.node)

    def _confirm_trash_node(self, node: StorageNode) -> None:
        dialog = Adw.AlertDialog.new(
            t("stor_trash_confirm_title", name=node.name),
            t("stor_trash_confirm_body", path=str(node.path), size=format_bytes(node.size_bytes)),
        )
        dialog.add_response("cancel", t("proc_cancel"))
        dialog.add_response("trash", t("stor_btn_trash"))
        dialog.set_response_appearance("trash", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")

        def on_resp(_d, resp_id: str) -> None:
            if resp_id != "trash":
                return
            ok, err = move_to_trash(node.path)
            if ok:
                self._notify(t("stor_trash_ok", name=node.name))
                if self._last_scanned_path:
                    self.start_scan(self._last_scanned_path)
            else:
                self._notify(t("stor_trash_err", err=err))

        dialog.connect("response", on_resp)
        dialog.present(self.get_root())

    def _populate_ranking(self, result: ScanResult) -> None:
        self._clear_listbox(self._rank_folders_list)
        self._clear_listbox(self._rank_files_list)

        total = max(1, result.total_bytes)

        for idx, folder in enumerate(result.largest_folders[:50], start=1):
            row = self._make_rank_row(idx, folder, total, is_folder=True)
            self._rank_folders_list.append(row)

        for idx, fnode in enumerate(result.largest_files[:50], start=1):
            row = self._make_rank_row(idx, fnode, total, is_folder=False)
            self._rank_files_list.append(row)

    def _make_rank_row(self, rank: int, node: StorageNode, total_bytes: int, is_folder: bool) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(10)
        box.set_margin_end(10)

        badge = Gtk.Label(label=f"#{rank}")
        badge.add_css_class("pm-rank-badge")
        badge.set_valign(Gtk.Align.CENTER)
        box.append(badge)

        mid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        mid.set_hexpand(True)
        title = Gtk.Label(label=node.name, xalign=0.0)
        title.add_css_class("heading")
        title.set_ellipsize(3)
        sub = Gtk.Label(label=str(node.path), xalign=0.0)
        sub.add_css_class("caption")
        sub.add_css_class("dim-label")
        sub.set_ellipsize(3)

        pct = min(100.0, (node.size_bytes / total_bytes) * 100.0)
        bar = Gtk.ProgressBar()
        bar.set_fraction(pct / 100.0)
        bar.add_css_class("pm-share-bar")

        mid.append(title)
        mid.append(sub)
        mid.append(bar)
        box.append(mid)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        right.set_valign(Gtk.Align.CENTER)
        sz = Gtk.Label(label=f"{format_bytes(node.size_bytes)} ({pct:.1f}%)", xalign=1.0)
        sz.add_css_class("pm-mono")
        sz.add_css_class("heading")
        right.append(sz)

        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        btns.set_halign(Gtk.Align.END)

        if is_folder:
            btn_jump = Gtk.Button.new_from_icon_name("go-next-symbolic")
            btn_jump.add_css_class("flat")
            btn_jump.set_tooltip_text(t("stor_view_explorer"))
            btn_jump.connect("clicked", lambda _b, n=node: self._jump_to_folder(n))
            btns.append(btn_jump)

        btn_fm = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        btn_fm.add_css_class("flat")
        btn_fm.set_tooltip_text(t("stor_btn_open_fm"))
        btn_fm.connect("clicked", lambda _b, p=node.path: open_in_file_manager(p))
        btns.append(btn_fm)

        btn_tr = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        btn_tr.add_css_class("flat")
        btn_tr.set_tooltip_text(t("stor_btn_trash"))
        btn_tr.connect("clicked", lambda _b, n=node: self._confirm_trash_node(n))
        btns.append(btn_tr)

        right.append(btns)
        box.append(right)
        row.set_child(box)
        return row

    def _jump_to_folder(self, node: StorageNode) -> None:
        self._mode_explorer.set_active(True)
        self._sub_stack.set_visible_child_name("explorer")
        self._show_explorer_node(node)

    def _populate_logical(self, result: ScanResult) -> None:
        child = self._logical_list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._logical_list.remove(child)
            child = nxt

        total = max(1, result.total_bytes)
        for cat in result.categories:
            self._logical_list.append(self._make_category_card(cat, total))

    def _make_category_card(self, cat: StorageCategory, total_bytes: int) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("pm-card")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        icon = Gtk.Image.new_from_icon_name(cat.icon_name)
        icon.set_pixel_size(22)
        top.append(icon)

        title = Gtk.Label(label=t(f"stor_cat_{cat.key}"), xalign=0.0)
        title.add_css_class("heading")
        title.set_hexpand(True)
        top.append(title)

        pct = min(100.0, (cat.size_bytes / total_bytes) * 100.0)
        sz = Gtk.Label(
            label=f"{format_bytes(cat.size_bytes)}  ({pct:.1f}%) · {cat.item_count:,}",
            xalign=1.0,
        )
        sz.add_css_class("pm-mono")
        sz.add_css_class("heading")
        top.append(sz)

        if cat.sample_paths:
            btn_open = Gtk.Button(label=t("stor_btn_open_fm"))
            btn_open.add_css_class("flat")
            btn_open.connect("clicked", lambda _b, p=cat.sample_paths[0]: open_in_file_manager(p))
            top.append(btn_open)

        if cat.key == "trash" and cat.size_bytes > 0:
            btn_empty = Gtk.Button(label=t("stor_btn_empty_trash"))
            btn_empty.add_css_class("destructive-action")
            btn_empty.connect("clicked", self._on_empty_trash)
            top.append(btn_empty)

        card.append(top)

        bar = Gtk.ProgressBar()
        bar.set_fraction(pct / 100.0)
        bar.add_css_class("pm-share-bar")
        card.append(bar)

        if cat.sample_paths:
            sample_txt = " · ".join(str(p) for p in cat.sample_paths[:3])
            slbl = Gtk.Label(label=sample_txt, xalign=0.0)
            slbl.add_css_class("caption")
            slbl.add_css_class("dim-label")
            slbl.set_ellipsize(3)
            card.append(slbl)

        return card

    def _on_empty_trash(self, _btn: Gtk.Button) -> None:
        try:
            subprocess.run(["gio", "trash", "--empty"], check=False, timeout=20)
            self._notify(t("stor_btn_empty_trash"))
            if self._last_scanned_path:
                self.start_scan(self._last_scanned_path)
        except OSError as exc:
            self._notify(str(exc))

    @staticmethod
    def _clear_listbox(lb: Gtk.ListBox) -> None:
        row = lb.get_first_child()
        while row is not None:
            nxt = row.get_next_sibling()
            lb.remove(row)
            row = nxt
