#!/usr/bin/env python3
"""sarlive desktop - live sysstat (sar) graphs in a window.

Uses Qt 6, so it runs on GNOME, KDE Plasma and other Linux desktops.
Keep this file in the same folder as sarlive.py, which reads the data.

  sarlive_gui.py               open the window with live data
  sarlive_gui.py -i 5          one sample every 5 seconds
  sarlive_gui.py -f 24         open the saved data for the 24th (or a path)
  sarlive_gui.py --install     add sarlive to your applications menu
  sarlive_gui.py --uninstall   remove it again
"""
import argparse
import math
import os
import shutil
import signal
import subprocess
import sys
import time

import sarlive as core

QT_HELP = """sarlive: Qt for Python was not found. Install it with one of:
  Debian/Ubuntu:  sudo apt install python3-pyqt6
  Fedora:         sudo dnf install python3-pyqt6
  Arch:           sudo pacman -S python-pyqt6
  Any (in a virtual environment):  pip install PyQt6"""

try:
    from PyQt6 import QtCore, QtGui, QtWidgets
except ImportError:
    try:
        from PySide6 import QtCore, QtGui, QtWidgets
    except ImportError as problem:
        sys.exit(f"{QT_HELP}\n\nDetails: {problem}")

Qt = QtCore.Qt
APP_ID = "sarlive"
HISTORY = 7200                  # live samples kept in memory

# Series colours, stepped separately for light and dark themes.
LIGHT = ("#257de0", "#f47230", "#00b894", "#f2a600")
DARK = ("#338ced", "#e76624", "#00a888", "#d28e05")

SPANS = (("1 minute", 60), ("5 minutes", 300), ("15 minutes", 900),
         ("1 hour", 3600), ("Everything", None))
INTERVALS = (1, 2, 5, 10, 30, 60)

ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect x="4" y="4" width="56" height="56" rx="12" fill="#191919"/>
<path d="M12 46H52M12 32H52M12 18H52" stroke="#444" stroke-width="1.5"/>
<path d="M12 42L22 38L29 20L36 34L43 26L52 30" fill="none" stroke="#338ced"
 stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
<path d="M12 47L24 45L33 41L42 43L52 40" fill="none" stroke="#e76624"
 stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
</svg>
"""


class View:
    """What all graphs share: data source, visible period, hover position."""

    def __init__(self):
        self.source = None
        self.iface = None
        self.span = 300           # visible seconds, or None for everything
        self.interval = 1
        self.autoscale = False
        self.frozen = None        # absolute end index while paused
        self.hover = None         # mouse position across the plot, 0 to 1

    def limits(self):
        """Return (left edge, first sample, end), as absolute indexes."""
        first = self.source.dropped
        end = first + len(self.source.samples)
        if self.frozen is not None:
            end = min(end, max(self.frozen, first + 1))
        if not self.source.live or self.span is None:
            return first, first, end
        left = end - max(2, self.span // self.interval)
        return left, max(first, left), end

    def sample(self, index):
        i = index - self.source.dropped
        return self.source.samples[i] \
            if 0 <= i < len(self.source.samples) else None

    def hover_index(self):
        """The sample under the mouse, or None."""
        if self.hover is None or not self.source.samples:
            return None
        left, first, end = self.limits()
        index = left + round(self.hover * max(1, end - 1 - left))
        return index if first <= index < end else None

    def current(self):
        """The sample whose values are printed: hovered, or the latest."""
        if not self.source or not self.source.samples:
            return None
        index = self.hover_index()
        if index is not None:
            return self.sample(index)
        _, first, end = self.limits()
        for i in range(end - 1, first - 1, -1):
            if "%idle" in self.sample(i):
                return self.sample(i)
        return self.sample(end - 1)


class Card(QtWidgets.QWidget):
    """Shared look of every tile: rounded background, title, note."""

    def ink(self, alpha=255):
        colour = QtGui.QColor(self.palette().color(
            QtGui.QPalette.ColorRole.WindowText))
        colour.setAlpha(alpha)
        return colour

    def series_colour(self, i):
        window = self.palette().color(QtGui.QPalette.ColorRole.Window)
        return QtGui.QColor((DARK if window.lightness() < 128 else LIGHT)[i])

    def paint_card(self, p, title, note):
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setPen(QtGui.QPen(self.ink(40), 1))
        p.setBrush(self.palette().color(QtGui.QPalette.ColorRole.Base))
        p.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(.5, .5, -.5,
                                                             -.5), 8, 8)
        fm = self.fontMetrics()
        area = QtCore.QRect(12, 8, self.width() - 24, fm.height() + 2)
        bold = QtGui.QFont(self.font())
        bold.setBold(True)
        p.setFont(bold)
        p.setPen(self.ink())
        p.drawText(area, Qt.AlignmentFlag.AlignLeft, title)
        used = QtGui.QFontMetrics(bold).horizontalAdvance(title)
        p.setFont(self.font())
        if used + fm.horizontalAdvance(note) + 16 <= area.width():
            p.setPen(self.ink(170))
            p.drawText(area, Qt.AlignmentFlag.AlignRight, note)
        return area.bottom()


class Chart(Card):
    """One graph, painted directly so no charting library is needed."""

    def __init__(self, view, number, on_hover, on_toggle):
        super().__init__()
        self.view = view
        self.number = number
        self.panel = core.PANELS[number]
        self.on_hover = on_hover
        self.on_toggle = on_toggle
        self.enlarged = False
        self.plot = QtCore.QRectF()
        self.cache_key = None
        self.cache = None
        self.layer_key = None
        self.layer = None
        self.setMouseTracking(True)
        self.setAccessibleName(self.panel.title + " graph")

    # ---- mouse ----
    def mouseMoveEvent(self, event):
        pos = event.position()
        if self.plot.width() > 0 and self.plot.contains(pos):
            self.on_hover((pos.x() - self.plot.left()) / self.plot.width())
        else:
            self.on_hover(None)

    def leaveEvent(self, _event):
        self.on_hover(None)

    def mouseDoubleClickEvent(self, _event):
        self.on_toggle(self.number)

    # ---- data ----
    def series_points(self, columns):
        """Return one list of (sample index, value) per series.

        When there are more samples than pixels, each point is the highest of
        its group, so short peaks stay visible. Moving the mouse repaints the
        graph, so the result is cached until the data or the size changes.
        """
        v = self.view
        left, first, end = v.limits()
        key = (id(v.source), left, first, end, columns, v.iface)
        if key == self.cache_key:
            return self.cache
        group = max(1, math.ceil((end - left) / max(1, columns)))
        out = []
        for _, getter in self.panel.series:
            points = []
            # Groups start at multiples of their size, so the curve does not
            # change shape while it scrolls.
            for g in range(first // group, (end - 1) // group + 1):
                lo, hi = max(first, g * group), min(end, (g + 1) * group)
                best = None
                for i in range(lo, hi):
                    value = getter(v.sample(i), v.iface)
                    if value is not None and (best is None or
                                              value > best[1]):
                        best = (i, value)
                points.append(best)       # None makes a gap in the line
            out.append(points)
        self.cache_key, self.cache = key, out
        return out

    # ---- painting ----
    def paintEvent(self, _event):
        p = QtGui.QPainter(self)
        v, panel = self.view, self.panel
        now = v.current()
        note = panel.extra(now) if panel.extra and now else ""
        if self.number == core.NET_PANEL:
            note = v.iface or ""
        y = self.paint_card(p, panel.title, note)
        if now is None:
            self.plot = QtCore.QRectF()
            return
        y = self.paint_legend(p, now, y + 4)

        fm = self.fontMetrics()
        if note == "none configured":
            self.plot = QtCore.QRectF()
            p.setPen(self.ink(150))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       "No swap configured")
            return
        stats = (len(panel.series) + 1) * (fm.height() + 4) + 12 \
            if self.enlarged else 0
        gutter = fm.horizontalAdvance("1023M") + 18
        plot = QtCore.QRectF(gutter, y + 8, self.width() - gutter - 14,
                             self.height() - y - 8 - fm.height() - 12 - stats)
        if plot.width() < 40 or plot.height() < 20:
            self.plot = QtCore.QRectF()
            return
        self.plot = plot

        data = self.series_points(int(plot.width()))
        peak = max((pt[1] for pts in data for pt in pts if pt), default=0)
        top = panel.top(now) if panel.top and not v.autoscale else None
        if not top or top < peak * 0.999:
            top = core.nice_ceiling(
                max(peak, 0.01 if v.autoscale else panel.floor), panel.base)

        left, _, end = v.limits()
        width = max(1, end - 1 - left)

        def place(point):
            return QtCore.QPointF(
                plot.left() + (point[0] - left) / width * plot.width(),
                plot.bottom() - min(point[1], top) / top * plot.height())

        # Axes and lines are kept as a picture, so that moving the mouse only
        # redraws the legend and the marker.
        ratio = self.devicePixelRatioF()
        key = (self.cache_key, plot.getRect(), top, ratio,
               self.width(), self.height(), self.ink().name(),
               self.series_colour(0).name(), self.font().toString())
        if key != self.layer_key:
            layer = QtGui.QPixmap(math.ceil(self.width() * ratio),
                                  math.ceil(self.height() * ratio))
            layer.setDevicePixelRatio(ratio)
            layer.fill(Qt.GlobalColor.transparent)
            q = QtGui.QPainter(layer)
            q.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            q.setFont(self.font())
            self.paint_axes(q, plot, top)
            # Reverse order leaves the first, most important series on top.
            for i in reversed(range(len(data))):
                self.paint_line(q, plot, [pt and place(pt) for pt in data[i]],
                                self.series_colour(i), len(data) == 1)
            q.end()
            self.layer_key, self.layer = key, layer
        p.drawPixmap(0, 0, self.layer)
        self.paint_hover(p, plot, place)
        if stats:
            self.paint_stats(p, plot.bottom() + fm.height() + 14)

    def paint_legend(self, p, now, y):
        fm = self.fontMetrics()
        x = 12
        for i, (label, getter) in enumerate(self.panel.series):
            value = getter(now, self.view.iface)
            text = "-" if value is None else self.panel.fmt(value)
            wide = fm.horizontalAdvance(f"{label}  {text}") + 14
            if x > 12 and x + wide > self.width() - 10:
                x, y = 12, y + fm.height() + 2
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self.series_colour(i))
            p.drawEllipse(QtCore.QPointF(x + 4, y + fm.height() / 2), 4, 4)
            p.setPen(self.ink(170))
            p.drawText(QtCore.QPointF(x + 13, y + fm.ascent()), label)
            p.setPen(self.ink())
            p.drawText(QtCore.QPointF(
                x + 13 + fm.horizontalAdvance(label + " "), y + fm.ascent()),
                text)
            x += wide + 14
        return y + fm.height()

    def paint_axes(self, p, plot, top):
        fm = self.fontMetrics()
        steps = 4 if plot.height() > 260 else 2
        for i in range(steps + 1):
            y = plot.bottom() - plot.height() * i / steps
            p.setPen(QtGui.QPen(self.ink(70 if i == 0 else 28), 1))
            p.drawLine(QtCore.QPointF(plot.left(), y),
                       QtCore.QPointF(plot.right(), y))
            p.setPen(self.ink(150))
            p.drawText(QtCore.QRectF(0, y - fm.height() / 2,
                                     plot.left() - 7, fm.height()),
                       Qt.AlignmentFlag.AlignRight,
                       self.panel.fmt(top * i / steps))
        left, first, end = self.view.limits()
        line = QtCore.QRectF(plot.left(), plot.bottom() + 4, plot.width(),
                             fm.height())
        p.drawText(line, Qt.AlignmentFlag.AlignRight,
                   self.view.sample(end - 1)["ts"])
        text = self.view.sample(first)["ts"]
        x = (first - left) / max(1, end - 1 - left) * plot.width()
        if x + 2.3 * fm.horizontalAdvance(text) < plot.width():
            p.drawText(line.adjusted(x, 0, 0, 0),
                       Qt.AlignmentFlag.AlignLeft, text)

    @staticmethod
    def paint_line(p, plot, points, colour, fill):
        runs, run = [], []
        for pt in points + [None]:
            if pt is not None:
                run.append(pt)
            elif run:
                runs.append(run)
                run = []
        for run in runs:
            if len(run) == 1:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(colour)
                p.drawEllipse(run[0], 2, 2)
                continue
            line = QtGui.QPolygonF(run)
            if fill:
                area = QtGui.QPolygonF(
                    run + [QtCore.QPointF(run[-1].x(), plot.bottom()),
                           QtCore.QPointF(run[0].x(), plot.bottom())])
                soft = QtGui.QColor(colour)
                soft.setAlpha(40)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(soft)
                p.drawPolygon(area)
            pen = QtGui.QPen(colour, 2)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline(line)

    def paint_hover(self, p, plot, place):
        index = self.view.hover_index()
        if index is None:
            return
        frame = self.view.sample(index)
        x = place((index, 0)).x()
        p.setPen(QtGui.QPen(self.ink(120), 1))
        p.drawLine(QtCore.QPointF(x, plot.top()),
                   QtCore.QPointF(x, plot.bottom()))
        base = self.palette().color(QtGui.QPalette.ColorRole.Base)
        for i, (_, getter) in reversed(list(enumerate(self.panel.series))):
            value = getter(frame, self.view.iface)
            if value is not None:
                p.setPen(QtGui.QPen(base, 2))
                p.setBrush(self.series_colour(i))
                p.drawEllipse(place((index, value)), 5, 5)
        # The time of the hovered sample replaces the axis labels under it.
        fm = self.fontMetrics()
        wide = fm.horizontalAdvance(frame["ts"]) + 12
        tx = min(max(x - wide / 2, plot.left()), plot.right() - wide)
        tag = QtCore.QRectF(tx, plot.bottom() + 3, wide, fm.height() + 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self.ink())
        p.drawRoundedRect(tag, 4, 4)
        p.setPen(base)
        p.drawText(tag, Qt.AlignmentFlag.AlignCenter, frame["ts"])

    def paint_stats(self, p, y):
        fm = self.fontMetrics()
        row = fm.height() + 4
        _, first, end = self.view.limits()
        heads = ("", "Min", "Average", "Max", "Max at")
        cell = min(110.0, (self.width() - 40) / 5)

        def write(cells, y, alpha):
            p.setPen(self.ink(alpha))
            p.drawText(QtCore.QPointF(26, y + fm.ascent()), cells[0])
            for c, text in enumerate(cells[1:], 1):
                p.drawText(QtCore.QRectF(12 + cell * c, y, cell - 6, row),
                           Qt.AlignmentFlag.AlignRight, text)

        write(heads, y, 150)
        for i, (label, getter) in enumerate(self.panel.series):
            y += row
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self.series_colour(i))
            p.drawEllipse(QtCore.QPointF(16, y + fm.height() / 2), 4, 4)
            vals = [(getter(self.view.sample(n), self.view.iface), n)
                    for n in range(first, end)]
            vals = [pair for pair in vals if pair[0] is not None]
            if not vals:
                write((label, "-", "-", "-", "-"), y, 255)
                continue
            high, at = max(vals, key=lambda pair: pair[0])
            fmt = self.panel.fmt
            write((label, fmt(min(vals)[0]),
                   fmt(sum(pair[0] for pair in vals) / len(vals)),
                   fmt(high), self.view.sample(at)["ts"]), y, 255)


class CoresCard(Card):
    """Busy percentage of each CPU core as horizontal bars."""

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.setAccessibleName("CPU cores, percent busy")

    def paintEvent(self, _event):
        p = QtGui.QPainter(self)
        now = self.view.current()
        cores = now["cores"] if now else {}
        y = self.paint_card(p, "CPU cores, % busy",
                            f"{len(cores)} cores") + 10
        fm = self.fontMetrics()
        if not cores:
            p.setPen(self.ink(150))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       "No per-core data in this sample")
            return
        # Use the fewest columns that fit; shrink the rows on huge machines.
        space = self.height() - y - 10
        most = max(1, (self.width() - 24) // 150)
        cols = min(most, math.ceil(len(cores) * (fm.height() + 8) / space))
        rows = math.ceil(len(cores) / max(1, cols))
        step = min(fm.height() + 14, space / rows)
        cell = (self.width() - 24) / cols
        name_w = fm.horizontalAdvance("999") + 8
        value_w = fm.horizontalAdvance("99.9%") + 8
        for i, (name, busy) in enumerate(cores.items()):
            c, r = divmod(i, rows)
            x, top = 12 + c * cell, y + r * step
            line = QtCore.QRectF(x, top, name_w - 8, step)
            middle = Qt.AlignmentFlag.AlignVCenter
            p.setPen(self.ink(170))
            p.drawText(line, Qt.AlignmentFlag.AlignRight | middle, name)
            bar = QtCore.QRectF(x + name_w, top + step * .25,
                                cell - name_w - value_w - 12, step * .5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self.ink(22))
            p.drawRoundedRect(bar, 3, 3)
            if busy > 0:
                bar.setWidth(max(2, bar.width() * busy / 100))
                p.setBrush(self.series_colour(0))
                p.drawRoundedRect(bar, 3, 3)
            p.setPen(self.ink())
            p.drawText(QtCore.QRectF(x + cell - value_w - 12, top, value_w,
                                     step),
                       Qt.AlignmentFlag.AlignRight | middle,
                       core.fmt_pct(busy))


class Board(QtWidgets.QWidget):
    """Lays the graphs out in as many columns as the window allows."""

    GAP = 10
    ROW = 165                    # smallest comfortable row height

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.charts = [Chart(view, i, self.set_hover, self.toggle)
                       for i in range(len(core.PANELS))]
        self.cores = CoresCard(view)
        for child in self.charts + [self.cores]:
            child.setParent(self)
        self.enlarged = None
        self.show_cores = False
        self.on_layout = lambda: None
        self.setMinimumWidth(320)

    def set_hover(self, position):
        if position != self.view.hover:
            self.view.hover = position
            self.refresh()

    def toggle(self, number):
        self.enlarged = None if self.enlarged == number else number
        self.show_cores = False
        self.view.hover = None
        self.arrange()

    def set_cores(self, on):
        self.show_cores, self.enlarged = on, None
        self.arrange()

    def refresh(self):
        for child in self.charts + [self.cores]:
            if child.isVisible():
                child.update()

    def resizeEvent(self, _event):
        self.arrange()

    def arrange(self):
        g = self.GAP
        single = self.cores if self.show_cores else \
            None if self.enlarged is None else self.charts[self.enlarged]
        for i, chart in enumerate(self.charts):
            chart.enlarged = i == self.enlarged
            chart.setVisible(single is None or single is chart)
        self.cores.setVisible(self.show_cores)
        if single:
            self.setMinimumHeight(320)
            single.setGeometry(self.rect().adjusted(g, g, -g, -g))
        else:
            n = len(self.charts)
            cols = min(4, max(1, (self.width() - g) // 330))
            rows = math.ceil(n / cols)
            self.setMinimumHeight(rows * (self.ROW + g) + g)
            high = (max(self.height(), self.minimumHeight()) - g) / rows
            for r in range(rows):
                line = self.charts[r * cols:(r + 1) * cols]
                wide = (self.width() - g) / len(line)
                for c, chart in enumerate(line):
                    x0, x1 = round(g + c * wide), round(g + (c + 1) * wide)
                    y0, y1 = round(g + r * high), round(g + (r + 1) * high)
                    chart.setGeometry(x0, y0, x1 - x0 - g, y1 - y0 - g)
        self.on_layout()
        self.refresh()


class Window(QtWidgets.QMainWindow):
    def __init__(self, args):
        super().__init__()
        self.args = args
        self.view = View()
        self.view.interval = args.interval
        self.wanted_iface = args.iface
        self.path = None
        self.stop_reported = False

        self.board = Board(self.view)
        self.board.on_layout = self.sync_actions
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.board)
        self.setCentralWidget(scroll)
        self.build_toolbar()
        self.state = QtWidgets.QLabel()
        self.statusBar().addWidget(self.state)
        self.statusBar().addPermanentWidget(QtWidgets.QLabel(
            "Double-click a graph to enlarge it"))
        self.setWindowTitle("sarlive")
        self.resize(1180, 820)

        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(100)

    # ---- toolbar ----
    def build_toolbar(self):
        bar = self.addToolBar("Main")
        bar.setMovable(False)
        bar.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)

        self.source_button = QtWidgets.QToolButton()
        self.source_button.setPopupMode(
            QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.source_button.setToolTip("Choose live or saved data")
        self.source_menu = QtWidgets.QMenu(self)
        self.source_menu.aboutToShow.connect(self.fill_source_menu)
        self.source_button.setMenu(self.source_menu)
        bar.addWidget(self.source_button)
        bar.addSeparator()

        def combo(label, items, tip):
            bar.addWidget(QtWidgets.QLabel(f" {label} "))
            box = QtWidgets.QComboBox()
            for text, value in items:
                box.addItem(text, value)
            box.setToolTip(tip)
            box.setAccessibleName(label)
            bar.addWidget(box)
            return box

        steps = sorted(set(INTERVALS) | {self.args.interval})
        self.interval_box = combo("Every", [(f"{s} s", s) for s in steps],
                                  "Time between samples (restarts the "
                                  "graphs)")
        self.interval_box.setCurrentIndex(steps.index(self.args.interval))
        self.span_box = combo("Show", SPANS, "Visible time span")
        self.span_box.setCurrentIndex(1)
        self.iface_box = combo("Network", (), "Network interface")
        self.iface_box.setSizeAdjustPolicy(
            QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.interval_box.currentIndexChanged.connect(self.change_interval)
        self.span_box.currentIndexChanged.connect(self.change_span)
        self.iface_box.activated.connect(self.change_iface)
        bar.addSeparator()

        def action(text, slot, key, tip, checkable=False):
            item = QtGui.QAction(text, self)
            item.setCheckable(checkable)
            item.setShortcut(QtGui.QKeySequence(key))
            item.setToolTip(f"{tip} ({key})")
            item.triggered.connect(slot)
            bar.addAction(item)
            return item

        self.pause_action = action(
            "Pause", self.set_paused, "Space",
            "Hold the graphs still; sampling continues", True)
        self.scale_action = action(
            "Zoom to peak", self.set_autoscale, "A",
            "Scale CPU, memory and swap to their highest value", True)
        self.cores_action = action(
            "CPU cores", self.board.set_cores, "C",
            "Show how busy each core is", True)
        self.back_action = action(
            "All graphs", self.go_back, "Esc", "Back to all graphs")
        action("Save image", self.save_image, "Ctrl+S",
               "Save the visible graphs as a PNG file")
        full = QtGui.QAction(self)
        full.setShortcut(QtGui.QKeySequence("F11"))
        full.triggered.connect(lambda: self.showNormal()
                               if self.isFullScreen()
                               else self.showFullScreen())
        self.addAction(full)

    def sync_actions(self):
        if hasattr(self, "back_action"):
            self.cores_action.setChecked(self.board.show_cores)
            self.back_action.setEnabled(
                self.board.show_cores or self.board.enlarged is not None)

    def fill_source_menu(self):
        self.source_menu.clear()
        self.source_menu.addAction("Live data").triggered.connect(
            lambda: self.open_source(None))
        self.source_menu.addSeparator()
        files = core.saved_files()
        for path in reversed(files[-31:]):
            day = time.strftime("%A %d %B %Y",
                                time.localtime(os.path.getmtime(path)))
            item = self.source_menu.addAction(
                f"{day}  ({os.path.basename(path)})")
            item.triggered.connect(
                lambda _=False, path=path: self.open_source(path))
        if not files:
            self.source_menu.addAction(
                "No saved days: the sysstat service is not recording"
            ).setEnabled(False)
        self.source_menu.addSeparator()
        self.source_menu.addAction("Open file...").triggered.connect(
            self.open_file)

    # ---- actions ----
    def open_file(self):
        start = next((d for d in core.SA_DIRS if os.path.isdir(d)), "")
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Open a saved sar file", start)
        if path:
            self.open_source(path)

    def open_source(self, path):
        options = argparse.Namespace(
            interval=self.view.interval, samples=None, history=HISTORY,
            start=None, end=None)
        source = core.SarSource(options, path)
        if path:
            # Read the file completely before replacing what is on screen.
            self.setCursor(Qt.CursorShape.WaitCursor)
            while not source.done:
                source.poll()
                QtWidgets.QApplication.processEvents(
                    QtCore.QEventLoop.ProcessEventsFlag
                    .ExcludeUserInputEvents, 20)
                time.sleep(0.01)
            self.unsetCursor()
            if not source.samples:
                message = source.error() or "The file contains no samples."
                source.close()
                QtWidgets.QMessageBox.warning(
                    self, "sarlive", f"Could not read {path}\n\n{message}")
                if self.view.source is None:
                    self.open_source(None)
                return
        if self.view.source:
            self.view.source.close()
        self.view.source = source
        self.path = path
        self.stop_reported = False
        self.view.hover = None
        self.set_paused(False)
        self.iface_box.clear()
        self.view.iface = None
        self.source_button.setText(
            (os.path.basename(path) if path else "Live data") + "  ")
        for widget in (self.interval_box, self.span_box):
            widget.setEnabled(path is None)
        self.pause_action.setEnabled(path is None)
        self.data_changed()

    def change_interval(self):
        self.view.interval = self.interval_box.currentData()
        self.open_source(None)

    def change_span(self):
        self.view.span = self.span_box.currentData()
        self.board.refresh()

    def change_iface(self):
        self.view.iface = self.wanted_iface = self.iface_box.currentText()
        self.board.refresh()

    def set_paused(self, on):
        source = self.view.source
        self.view.frozen = source.dropped + len(source.samples) \
            if on and source.samples else None
        self.pause_action.setChecked(self.view.frozen is not None)
        self.show_state()
        self.board.refresh()

    def set_autoscale(self, on):
        self.view.autoscale = on
        self.board.refresh()

    def go_back(self):
        self.board.set_cores(False)

    def save_image(self):
        picture = self.board.grab()       # taken before the dialog opens
        folder = QtCore.QStandardPaths.writableLocation(
            QtCore.QStandardPaths.StandardLocation.PicturesLocation)
        name = time.strftime("sarlive-%Y%m%d-%H%M%S.png")
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save image", os.path.join(folder, name),
            "PNG image (*.png)")
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        if picture.save(path, "PNG"):
            self.statusBar().showMessage(f"Saved {path}", 5000)
        else:
            QtWidgets.QMessageBox.warning(self, "sarlive",
                                          f"Could not write {path}")

    # ---- data ----
    def tick(self):
        source = self.view.source
        if source is None or not source.live:
            return
        if source.poll():
            self.data_changed()
        if source.done and not self.stop_reported:
            self.stop_reported = True
            self.show_state()
            QtWidgets.QMessageBox.warning(
                self, "sarlive", "sar stopped unexpectedly.\n\n" +
                (source.error() or "It gave no error message."))

    def data_changed(self):
        self.update_interfaces()
        self.show_state()
        self.board.refresh()

    def update_interfaces(self):
        samples = self.view.source.samples
        names = {}
        # Interfaces of a saved day may come and go; live ones are recent.
        for frame in samples[-60:] if self.view.source.live else samples:
            names.update(dict.fromkeys(frame["net"]))
        names = list(names)
        if not names:
            return
        shown = [self.iface_box.itemText(i)
                 for i in range(self.iface_box.count())]
        if self.view.iface not in names:
            choice = self.wanted_iface
            if choice not in names and self.view.source.live:
                choice = core.default_route_interface()
            if choice not in names:
                def traffic(name):
                    return sum(f["net"].get(name, {}).get("rxkB/s", 0) +
                               f["net"].get(name, {}).get("txkB/s", 0)
                               for f in samples)
                choice = max((n for n in names if n != "lo"), key=traffic,
                             default=names[0])
            self.view.iface = choice
        if shown != names:
            self.iface_box.clear()
            self.iface_box.addItems(names)
        self.iface_box.setCurrentText(self.view.iface)

    def show_state(self):
        source = self.view.source
        host = source.parser.host
        if self.path:
            text = f"Saved data: {self.path}"
        elif source.done:
            text = "Stopped"
        elif not source.samples:
            text = "Waiting for the first sample from sar..."
        elif self.view.frozen is not None:
            text = "Paused"
        else:
            text = f"Live, last sample {source.samples[-1]['ts']}"
        self.state.setText(f"{text}   {host}")

    def closeEvent(self, event):
        self.timer.stop()
        if self.view.source:
            self.view.source.close()
        event.accept()


# --------------------------------------------------------------------------
# Applications menu entry
# --------------------------------------------------------------------------
def install_paths():
    data = os.environ.get("XDG_DATA_HOME") or \
        os.path.expanduser("~/.local/share")
    return (os.path.join(data, "sarlive"),
            os.path.join(data, "applications", APP_ID + ".desktop"),
            os.path.join(data, "icons", "hicolor", "scalable", "apps",
                         APP_ID + ".svg"))


def refresh_menu(entry):
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", os.path.dirname(entry)],
                       check=False, stderr=subprocess.DEVNULL)


def install():
    folder, entry, icon = install_paths()
    for path in (folder, os.path.dirname(entry), os.path.dirname(icon)):
        os.makedirs(path, exist_ok=True)
    for source in (__file__, core.__file__):
        target = os.path.join(folder, os.path.basename(source))
        if os.path.realpath(source) != os.path.realpath(target):
            shutil.copyfile(source, target)
    with open(icon, "w", encoding="utf-8") as out:
        out.write(ICON)
    script = os.path.join(folder, os.path.basename(__file__))
    with open(entry, "w", encoding="utf-8") as out:
        out.write("[Desktop Entry]\nType=Application\nName=sarlive\n"
                  "GenericName=System Monitor\n"
                  "Comment=Live graphs of sysstat data\n"
                  f'Exec="{sys.executable}" "{script}"\n'
                  f"Icon={APP_ID}\nTerminal=false\n"
                  "Categories=System;Monitor;\n"
                  "Keywords=sar;sysstat;cpu;memory;monitor;\n"
                  f"StartupWMClass={APP_ID}\n")
    refresh_menu(entry)
    print(f"Installed in {folder}\n"
          "Look for 'sarlive' in your applications menu.")


def uninstall():
    folder, entry, icon = install_paths()
    for path in (entry, icon, os.path.join(folder, "sarlive.py"),
                 os.path.join(folder, "sarlive_gui.py")):
        if os.path.exists(path):
            os.remove(path)
    shutil.rmtree(os.path.join(folder, "__pycache__"), ignore_errors=True)
    if os.path.isdir(folder) and not os.listdir(folder):
        os.rmdir(folder)
    refresh_menu(entry)
    print("sarlive was removed from your applications menu.")


def parse_args():
    p = argparse.ArgumentParser(
        prog="sarlive_gui", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-i", "--interval", type=core.positive, default=1,
                   metavar="SEC", help="seconds between samples (default 1)")
    p.add_argument("-I", "--iface", help="network interface to graph")
    p.add_argument("-f", "--file", metavar="FILE|DAY",
                   help="open a saved sar file instead of live data")
    p.add_argument("--install", action="store_true",
                   help="add sarlive to your applications menu")
    p.add_argument("--uninstall", action="store_true",
                   help="remove it from your applications menu")
    return p.parse_args()


def main():
    args = parse_args()
    if args.install:
        install()
        return
    if args.uninstall:
        uninstall()
        return
    path = core.find_saved(args.file) if args.file else None

    signal.signal(signal.SIGINT, signal.SIG_DFL)    # Ctrl+C closes the app
    app = QtWidgets.QApplication(sys.argv[:1])
    app.setApplicationName("sarlive")
    app.setDesktopFileName(APP_ID)
    pixmap = QtGui.QPixmap()
    if pixmap.loadFromData(ICON.encode(), "SVG"):
        app.setWindowIcon(QtGui.QIcon.fromTheme(APP_ID, QtGui.QIcon(pixmap)))
    if not shutil.which("sar"):
        QtWidgets.QMessageBox.critical(
            None, "sarlive", "The 'sar' command was not found.\n\n"
            "Install the sysstat package first, for example:\n"
            "sudo apt install sysstat\nsudo dnf install sysstat")
        sys.exit(1)
    window = Window(args)
    window.show()
    window.open_source(path)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
