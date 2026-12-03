"""Cairo drawing widgets for Windows Task Manager style performance charts."""

from __future__ import annotations

import math
from typing import Iterable, List, Optional, Tuple

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk


def hex_to_rgb(hex_color: str) -> Tuple[float, float, float]:
    """Convert '#rrggbb' hex string to (r, g, b) floats in 0..1."""
    clean = hex_color.lstrip("#")
    if len(clean) != 6:
        return (0.05, 0.65, 0.91)
    r = int(clean[0:2], 16) / 255.0
    g = int(clean[2:4], 16) / 255.0
    b = int(clean[4:6], 16) / 255.0
    return (r, g, b)


class SparklineChart(Gtk.DrawingArea):
    """Compact mini-chart used inside the left Performance resource selector."""

    def __init__(self, color_hex: str = "#0ea5e9", max_value: float = 100.0) -> None:
        super().__init__()
        self._rgb = hex_to_rgb(color_hex)
        self._values: List[float] = []
        self._max_value = max_value
        self._auto_scale = max_value <= 0
        self.set_content_width(72)
        self.set_content_height(36)
        self.set_draw_func(self._on_draw)

    def update_data(self, values: Iterable[float], max_value: Optional[float] = None) -> None:
        self._values = list(values)
        if max_value is not None:
            self._max_value = max_value
            self._auto_scale = max_value <= 0
        self.queue_draw()

    def _on_draw(self, _area: Gtk.DrawingArea, cr, width: int, height: int) -> None:
        if width < 4 or height < 4:
            return
        r, g, b = self._rgb

        # Subtle frame
        cr.set_source_rgba(r, g, b, 0.08)
        cr.rectangle(0, 0, width, height)
        cr.fill()
        cr.set_source_rgba(r, g, b, 0.35)
        cr.set_line_width(1.0)
        cr.rectangle(0.5, 0.5, width - 1, height - 1)
        cr.stroke()

        vals = self._values
        if len(vals) < 2:
            return

        vmax = self._max_value
        if self._auto_scale or vmax <= 0:
            peak = max(vals)
            vmax = max(1024.0, peak * 1.2)

        step_x = (width - 2) / max(1, len(vals) - 1)
        pts = []
        for idx, val in enumerate(vals):
            x = 1.0 + idx * step_x
            frac = max(0.0, min(1.0, val / vmax))
            y = (height - 2) - frac * (height - 4)
            pts.append((x, y))

        # Fill
        cr.move_to(pts[0][0], height - 1)
        for x, y in pts:
            cr.line_to(x, y)
        cr.line_to(pts[-1][0], height - 1)
        cr.close_path()
        cr.set_source_rgba(r, g, b, 0.25)
        cr.fill()

        # Stroke
        cr.move_to(*pts[0])
        for x, y in pts[1:]:
            cr.line_to(x, y)
        cr.set_source_rgba(r, g, b, 0.95)
        cr.set_line_width(1.5)
        cr.stroke()


class GridHistoryChart(Gtk.DrawingArea):
    """Full Windows Task Manager scrolling grid chart with optional secondary series."""

    def __init__(
        self,
        color_hex: str = "#0ea5e9",
        secondary_hex: Optional[str] = None,
        max_value: float = 100.0,
    ) -> None:
        super().__init__()
        self._rgb = hex_to_rgb(color_hex)
        self._sec_rgb = hex_to_rgb(secondary_hex) if secondary_hex else self._rgb
        self._primary: List[float] = []
        self._secondary: List[float] = []
        self._max_value = max_value
        self._auto_scale = max_value <= 0
        self._top_label = "100%"
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_content_height(210)
        self.set_draw_func(self._on_draw)

    def set_series(
        self,
        primary: Iterable[float],
        secondary: Optional[Iterable[float]] = None,
        color_hex: Optional[str] = None,
        secondary_hex: Optional[str] = None,
        max_value: float = 100.0,
        top_label: str = "100%",
    ) -> None:
        self._primary = list(primary)
        self._secondary = list(secondary) if secondary is not None else []
        if color_hex:
            self._rgb = hex_to_rgb(color_hex)
        if secondary_hex:
            self._sec_rgb = hex_to_rgb(secondary_hex)
        self._max_value = max_value
        self._auto_scale = max_value <= 0
        self._top_label = top_label
        self.queue_draw()

    def _on_draw(self, _area: Gtk.DrawingArea, cr, width: int, height: int) -> None:
        if width < 20 or height < 20:
            return
        r, g, b = self._rgb

        # Background fill
        cr.set_source_rgba(r, g, b, 0.04)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        # Grid lines (6 rows x 10 cols, Task Manager style)
        cr.set_line_width(1.0)
        cr.set_source_rgba(r, g, b, 0.15)
        for i in range(1, 5):
            y = round(height * i / 5.0) + 0.5
            cr.move_to(0, y)
            cr.line_to(width, y)
        for j in range(1, 10):
            x = round(width * j / 10.0) + 0.5
            cr.move_to(x, 0)
            cr.line_to(x, height)
        cr.stroke()

        # Border
        cr.set_source_rgba(r, g, b, 0.45)
        cr.rectangle(0.5, 0.5, width - 1, height - 1)
        cr.stroke()

        vals = self._primary
        if len(vals) >= 2:
            vmax = self._max_value
            if self._auto_scale or vmax <= 0:
                peak = max(vals + (self._secondary or [0.0]))
                vmax = max(1024.0, peak * 1.25)

            self._draw_series(cr, vals, vmax, width, height, self._rgb, filled=True, dashed=False)
            if len(self._secondary) >= 2:
                self._draw_series(
                    cr, self._secondary, vmax, width, height, self._sec_rgb, filled=False, dashed=True
                )

        # Top-right scale label
        if self._top_label:
            cr.set_source_rgba(r, g, b, 0.85)
            cr.select_font_face("Sans", 0, 1)
            cr.set_font_size(11.0)
            ext = cr.text_extents(self._top_label)
            cr.move_to(width - ext.width - 8, 16)
            cr.show_text(self._top_label)

    def _draw_series(
        self,
        cr,
        vals: List[float],
        vmax: float,
        width: int,
        height: int,
        rgb: Tuple[float, float, float],
        filled: bool,
        dashed: bool,
    ) -> None:
        r, g, b = rgb
        step_x = (width - 2) / max(1, len(vals) - 1)
        pts = []
        for idx, val in enumerate(vals):
            x = 1.0 + idx * step_x
            frac = max(0.0, min(1.0, val / vmax))
            y = (height - 2) - frac * (height - 6)
            pts.append((x, y))

        if filled:
            cr.move_to(pts[0][0], height - 1)
            for x, y in pts:
                cr.line_to(x, y)
            cr.line_to(pts[-1][0], height - 1)
            cr.close_path()
            cr.set_source_rgba(r, g, b, 0.22)
            cr.fill()

        cr.save()
        if dashed:
            cr.set_dash([5.0, 4.0])
        cr.move_to(*pts[0])
        for x, y in pts[1:]:
            cr.line_to(x, y)
        cr.set_source_rgba(r, g, b, 0.95)
        cr.set_line_width(2.0)
        cr.stroke()
        cr.restore()


class StackedMemoryBar(Gtk.DrawingArea):
    """Windows Task Manager style horizontal memory composition bar."""

    def __init__(self) -> None:
        super().__init__()
        self._segments: List[Tuple[float, Tuple[float, float, float]]] = []
        self.set_hexpand(True)
        self.set_content_height(26)
        self.set_draw_func(self._on_draw)

    def set_segments(self, segments: List[Tuple[float, str]]) -> None:
        self._segments = [(max(0.0, frac), hex_to_rgb(c)) for frac, c in segments]
        self.queue_draw()

    def _on_draw(self, _area: Gtk.DrawingArea, cr, width: int, height: int) -> None:
        if width < 10 or height < 6:
            return
        # Background track
        cr.set_source_rgba(0.5, 0.5, 0.55, 0.16)
        cr.rectangle(0, 2, width, height - 4)
        cr.fill()

        x = 0.0
        for frac, (r, g, b) in self._segments:
            w = min(width - x, frac * width)
            if w >= 1.0:
                cr.set_source_rgba(r, g, b, 0.85)
                cr.rectangle(x, 2, w, height - 4)
                cr.fill()
                x += w

        cr.set_source_rgba(0.55, 0.55, 0.65, 0.45)
        cr.set_line_width(1.0)
        cr.rectangle(0.5, 2.5, width - 1, height - 5)
        cr.stroke()


def auto_rate_ceiling(values: Iterable[float]) -> float:
    """Round up peak throughput to a clean Windows Task Manager scale ceiling."""
    peak = max(values, default=0.0)
    if peak <= 100 * 1024:
        return 100 * 1024.0
    exp = math.ceil(math.log10(peak / 1024.0))
    step = (10 ** exp) * 1024.0
    for mult in (0.1, 0.25, 0.5, 1.0):
        candidate = step * mult
        if candidate >= peak * 1.15:
            return candidate
    return step
