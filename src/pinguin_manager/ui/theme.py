"""Windows-inspired GTK4 + Libadwaita CSS theme helpers."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk

APP_CSS = """
.pm-sidebar {
    background-color: alpha(@window_fg_color, 0.03);
    border-right: 1px solid alpha(@window_fg_color, 0.10);
}

.pm-nav-btn {
    border-radius: 8px;
    padding: 10px 12px;
    margin: 2px 6px;
    font-weight: 500;
}

.pm-nav-btn.active {
    background-color: alpha(@accent_bg_color, 0.16);
    color: @accent_color;
    font-weight: 700;
}

.pm-summary-pill {
    background-color: alpha(@window_fg_color, 0.05);
    border: 1px solid alpha(@window_fg_color, 0.09);
    border-radius: 8px;
    padding: 6px 12px;
}

.pm-card {
    background-color: @card_bg_color;
    border: 1px solid alpha(@window_fg_color, 0.10);
    border-radius: 10px;
    padding: 12px;
}

.pm-drive-card {
    background-color: @card_bg_color;
    border: 1px solid alpha(@window_fg_color, 0.12);
    border-radius: 10px;
    padding: 10px 14px;
    min-width: 220px;
}

.pm-drive-card:hover {
    border-color: @accent_color;
    background-color: alpha(@accent_bg_color, 0.06);
}

.pm-drive-bar trough {
    min-height: 10px;
    border-radius: 5px;
    background-color: alpha(@window_fg_color, 0.12);
}

.pm-drive-bar progress {
    min-height: 10px;
    border-radius: 5px;
    background-color: #0ea5e9;
}

.pm-drive-bar.warn progress {
    background-color: #f59e0b;
}

.pm-drive-bar.crit progress {
    background-color: #ef4444;
}

.pm-share-bar trough {
    min-height: 8px;
    border-radius: 4px;
    background-color: alpha(@window_fg_color, 0.10);
}

.pm-share-bar progress {
    min-height: 8px;
    border-radius: 4px;
    background-color: #0ea5e9;
}

.pm-mono {
    font-variant-numeric: tabular-nums;
}

.pm-heat-low {
    border-radius: 4px;
    padding: 2px 6px;
}

.pm-heat-med {
    background-color: rgba(245, 158, 11, 0.22);
    border-radius: 4px;
    padding: 2px 6px;
    font-weight: 600;
}

.pm-heat-high {
    background-color: rgba(239, 68, 68, 0.26);
    border-radius: 4px;
    padding: 2px 6px;
    font-weight: 700;
}

.pm-perf-tile {
    border-radius: 8px;
    padding: 8px 10px;
    border: 1px solid transparent;
}

.pm-perf-tile.selected {
    background-color: alpha(@accent_bg_color, 0.14);
    border-color: alpha(@accent_color, 0.45);
}

.pm-stat-label {
    font-size: 0.85em;
    opacity: 0.72;
}

.pm-stat-value {
    font-size: 1.25em;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
}

.pm-bottom-bar {
    background-color: alpha(@window_fg_color, 0.03);
    border-top: 1px solid alpha(@window_fg_color, 0.10);
    padding: 8px 14px;
}

.pm-rank-badge {
    background-color: alpha(@accent_bg_color, 0.18);
    color: @accent_color;
    border-radius: 6px;
    padding: 2px 8px;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
}

.pm-breadcrumb-btn {
    padding: 4px 8px;
    border-radius: 6px;
}

.pm-expander-btn {
    min-width: 24px;
    min-height: 24px;
    padding: 0px 2px;
    border-radius: 6px;
}

.pm-app-pill {
    background-color: alpha(@accent_bg_color, 0.16);
    color: @accent_color;
    border-radius: 5px;
    padding: 1px 6px;
    font-size: 0.78em;
    font-weight: 700;
}

.compat-pill {
    border-radius: 999px;
    padding: 3px 11px;
    font-size: 0.82em;
    font-weight: 600;
}

.compat-ok {
    background-color: alpha(@success_color, 0.16);
    color: @success_color;
}
"""


def install_css() -> None:
    """Register application-wide CSS provider on the default Gdk display."""
    display = Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(APP_CSS.encode("utf-8"))
    Gtk.StyleContext.add_provider_for_display(
        display,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
