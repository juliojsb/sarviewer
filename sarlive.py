#!/usr/bin/env python3
"""sarlive - live sysstat (sar) graphs in your terminal.

Inspired by https://github.com/juliojsb/sarviewer, which turns sar data into
PNG files. sarlive draws the same ten graphs directly in the console and
updates them as sar produces each sample.

Needs only Python 3.8+ and the sysstat package. No pip modules.

  sarlive.py                 live, one sample per second
  sarlive.py -i 5            live, one sample every 5 seconds
  sarlive.py -n 60           take 60 samples, then stop and keep the graphs
  sarlive.py -I eth0         choose the network interface
  sarlive.py -l              list the files saved by the sysstat daemon
  sarlive.py -f 24           graph saved data for the 24th (or give a path)
  sarlive.py -f 24 -s 09:00:00 -e 12:00:00
"""
import argparse
import curses
import glob
import locale
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

SA_DIRS = ("/var/log/sysstat", "/var/log/sa")
SAR_REPORTS = ["-u", "-P", "ALL", "-r", "-S", "-q", "-b", "-w",
               "-n", "DEV", "-n", "SOCK"]
TIME_RE = re.compile(r"^\d\d:\d\d:\d\d$")
ZOOMS = (1, 2, 5, 10, 30, 60)

# A column that appears in exactly one sar report identifies its header line.
HEADER_MARKS = {"%idle": "cpu", "cswch/s": "flat", "bread/s": "flat",
                "kbmemfree": "flat", "kbswpfree": "flat", "runq-sz": "flat",
                "rxkB/s": "net", "totsck": "flat"}


# --------------------------------------------------------------------------
# Reading sar
# --------------------------------------------------------------------------
class SarParser:
    """Turns sar's text output into one dict per timestamp.

    Columns are found by header name, not position, because the columns differ
    between sysstat versions.
    """

    def __init__(self):
        self.kind = None
        self.cols = []
        self.frames = {}      # timestamp -> frame, in order of appearance
        self.host = ""

    def feed(self, line):
        parts = line.split()
        if not parts:
            return
        if parts[0] == "Linux":
            self.host = " ".join(parts[1:3])
            return
        if not TIME_RE.match(parts[0]):
            return            # "Average:" lines and the like
        ts, rest = parts[0], parts[1:]
        if "RESTART" in rest:
            self._frame(ts)   # an empty frame shows up as a gap in the graphs
            return
        kind = next((HEADER_MARKS[c] for c in rest if c in HEADER_MARKS), None)
        if kind:
            self.kind, self.cols = kind, rest
            return
        if self.kind is None or len(rest) != len(self.cols):
            return
        frame = self._frame(ts)
        if self.kind == "flat":
            frame.update(self._numbers(self.cols, rest))
            return
        values = self._numbers(self.cols[1:], rest[1:])
        if self.kind == "net":
            frame["net"][rest[0]] = values
        elif rest[0] == "all":
            frame.update(values)
        elif "%idle" in values:
            frame["cores"][rest[0]] = max(0.0, 100 - values["%idle"])

    def _frame(self, ts):
        if ts not in self.frames:
            self.frames[ts] = {"ts": ts, "net": {}, "cores": {}}
        return self.frames[ts]

    @staticmethod
    def _numbers(cols, vals):
        out = {}
        for col, val in zip(cols, vals):
            try:
                out[col] = float(val)
            except ValueError:
                pass
        return out


class SarSource:
    """Runs one sar process and collects its samples without blocking."""

    def __init__(self, args, path=None):
        cmd = ["sar"] + SAR_REPORTS
        if path:
            cmd += ["-f", path]
            if args.start:
                cmd += ["-s", args.start]
            if args.end:
                cmd += ["-e", args.end]
        else:
            cmd.append(str(args.interval))
            if args.samples:
                cmd.append(str(args.samples))
        # The C locale guarantees 24-hour times and "." as the decimal mark.
        env = dict(os.environ, LC_ALL="C", S_TIME_FORMAT="ISO",
                   S_COLORS="never")
        self.live = path is None
        self.keep = args.history
        self.parser = SarParser()
        self.samples = []
        self.dropped = 0          # samples trimmed from the front of history
        self.done = False
        self._buf = b""
        self._last_data = 0.0
        self._err = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                     stderr=self._err, env=env,
                                     stdin=subprocess.DEVNULL,
                                     start_new_session=True)
        os.set_blocking(self.proc.stdout.fileno(), False)

    def poll(self):
        """Read what is available. Returns True when samples were added."""
        while not self.done:
            try:
                chunk = os.read(self.proc.stdout.fileno(), 65536)
            except BlockingIOError:
                break
            if not chunk:
                self.done = True
                self.proc.wait()
                break
            self._last_data = time.monotonic()
            *lines, self._buf = (self._buf + chunk).split(b"\n")
            for line in lines:
                self.parser.feed(line.decode("utf-8", "replace"))

        # sar prints one block per report. A live sample is complete once its
        # output has gone quiet. A saved file is complete only at the end.
        frames = self.parser.frames
        if not frames:
            return False
        quiet = time.monotonic() - self._last_data > 0.15
        if not (self.done or (self.live and quiet)):
            return False
        self.samples.extend(frames.values())
        self.parser.frames = {}
        if self.live and len(self.samples) > self.keep:
            extra = len(self.samples) - self.keep
            del self.samples[:extra]
            self.dropped += extra
        return True

    def error(self):
        self._err.seek(0)
        return self._err.read().decode("utf-8", "replace").strip()

    def close(self):
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=2)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                self.proc.kill()
        self.proc.stdout.close()


# --------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------
def col(name, scale=1.0):
    def get(frame, _iface):
        value = frame.get(name)
        return None if value is None else value * scale
    return get


def net(name):
    def get(frame, iface):
        value = frame["net"].get(iface, {}).get(name)
        return None if value is None else value * 1024
    return get


def cpu_busy(frame, _iface):
    return None if "%idle" not in frame else max(0.0, 100 - frame["%idle"])


def mem_split(frame):
    """Return (used, total) in kB, with buffers and cache not counted as used.

    Older sysstat versions include buffers and cache in kbmemused and newer
    ones do not. Total is not printed, but %memused reveals it.
    """
    try:
        used, free = frame["kbmemused"], frame["kbmemfree"]
        cache = frame["kbbuffers"] + frame["kbcached"]
    except KeyError:
        return None, None
    pct = frame.get("%memused", 0)
    total = used * 100 / pct if pct else free + used + cache
    if abs(total - (free + used)) < abs(total - (free + used + cache)):
        return max(0.0, used - cache), free + used
    return used, max(total, free + used + cache)


def mem_used(frame, _iface):
    used = mem_split(frame)[0]
    return None if used is None else used * 1024


def mem_total(frame):
    total = mem_split(frame)[1]
    return total * 1024 if total else None


def swap_total(frame):
    total = frame.get("kbswpfree", 0) + frame.get("kbswpused", 0)
    return total * 1024 if total else None


def fmt_pct(v):
    return f"{v:.0f}%" if v >= 99.95 or v == 0 else f"{v:.1f}%"


def fmt_num(v):
    if v >= 1e6:
        return f"{v / 1e6:.1f}M"
    if v >= 1e4:
        return f"{v / 1e3:.1f}k"
    return f"{v:.0f}" if v >= 100 or v == int(v) else f"{v:.2f}"


def fmt_bytes(v):
    for unit in ("B", "K", "M", "G"):
        if v < 1024:
            break
        v /= 1024
    else:
        unit = "T"
    return f"{v:.0f}{unit}" if v >= 100 or v == int(v) else f"{v:.1f}{unit}"


class Panel:
    def __init__(self, title, series, fmt, top=None, floor=1.0, base=1000,
                 extra=None):
        self.title = title
        self.series = series      # [(label, getter), ...]
        self.fmt = fmt
        self.top = top            # fixed axis maximum: frame -> value
        self.floor = floor        # smallest automatic axis maximum
        self.base = base
        self.extra = extra        # frame -> short text for the title bar


def tasks_extra(frame):
    n = frame.get("plist-sz")
    return "" if n is None else f"{n:.0f} total"


def io_extra(frame):
    n = frame.get("tps")
    return "" if n is None else f"{fmt_num(n)} IOPS"


def total_extra(getter):
    def extra(frame):
        total = getter(frame)
        return f"of {fmt_bytes(total)}" if total else ""
    return extra


def swap_extra(frame):
    if "kbswpfree" not in frame:
        return ""
    return total_extra(swap_total)(frame) or "none configured"


BLOCK = 512     # sar counts bread/s and bwrtn/s in 512-byte sectors
PANELS = [
    Panel("CPU", [("busy", cpu_busy), ("user", col("%user")),
                  ("sys", col("%system")), ("wait", col("%iowait"))],
          fmt_pct, top=lambda f: 100.0),
    Panel("Load average", [("1m", col("ldavg-1")), ("5m", col("ldavg-5")),
                           ("15m", col("ldavg-15"))], fmt_num),
    Panel("Memory", [("used", mem_used), ("cached", col("kbcached", 1024)),
                     ("buffers", col("kbbuffers", 1024))],
          fmt_bytes, top=mem_total, base=1024, extra=total_extra(mem_total)),
    Panel("Swap", [("used", col("kbswpused", 1024))],
          fmt_bytes, top=swap_total, base=1024, extra=swap_extra),
    Panel("Disk bytes/s", [("read", col("bread/s", BLOCK)),
                                  ("write", col("bwrtn/s", BLOCK))],
          fmt_bytes, floor=1024, base=1024, extra=io_extra),
    Panel("Network bytes/s", [("in", net("rxkB/s")),
                                 ("out", net("txkB/s"))],
          fmt_bytes, floor=1024, base=1024),
    Panel("Processes created/s", [("proc/s", col("proc/s"))], fmt_num),
    Panel("Context switches/s", [("cswch/s", col("cswch/s"))], fmt_num),
    Panel("Tasks", [("run queue", col("runq-sz")),
                    ("blocked", col("blocked"))], fmt_num, floor=5,
          extra=tasks_extra),
    Panel("Sockets", [("TCP in use", col("tcpsck")),
                      ("UDP", col("udpsck")),
                      ("TIME_WAIT", col("tcp-tw"))], fmt_num, floor=10),
]
NET_PANEL = 5


def nice_ceiling(value, base):
    """Round an axis maximum up to 1, 2 or 5 times a power of ten."""
    unit = 1.0
    while value / unit > base:
        unit *= base
    if value < 1:
        while value / unit <= 0.1 and unit > 1e-3:
            unit /= 10
        for step in (0.2, 0.5, 1):
            if value <= step * unit * 1.0001:
                return step * unit
    for step in (1, 2, 5, 10, 20, 50, 100, 200, 500):
        if value <= step * unit:
            return step * unit
    return base * unit


# --------------------------------------------------------------------------
# Braille canvas: every character cell holds 2 x 4 dots
# --------------------------------------------------------------------------
class Canvas:
    BITS = ((0x01, 0x02, 0x04, 0x40), (0x08, 0x10, 0x20, 0x80))

    def __init__(self, width, height):
        self.w, self.h = width * 2, height * 4
        self.cells = {}       # (row, column) -> [dots, series number]

    def dot(self, x, y, series):
        if 0 <= x < self.w and 0 <= y < self.h:
            cell = self.cells.setdefault((y // 4, x // 2), [0, series])
            cell[0] |= self.BITS[x % 2][y % 4]
            cell[1] = series

    def line(self, x0, y0, x1, y1, series):
        steps = max(abs(x1 - x0), abs(y1 - y0), 1)
        for i in range(steps + 1):
            self.dot(round(x0 + (x1 - x0) * i / steps),
                     round(y0 + (y1 - y0) * i / steps), series)


# --------------------------------------------------------------------------
# User interface
# --------------------------------------------------------------------------
class App:
    def __init__(self, screen, source, args, label):
        self.scr = screen
        self.src = source
        self.label = label
        self.interval = args.interval
        self.iface = args.iface
        self.zoom = 1
        self.fit = not source.live    # saved data: show the whole period
        self.autoscale = False
        self.full = None              # panel shown full screen
        self.cores = False
        self.help = False
        self.page = 0
        self.pages = 1
        self.frozen = None            # absolute end index while paused
        self.cursor = None            # absolute index of the inspected sample
        self.setup_colors()

    def setup_colors(self):
        curses.curs_set(0)
        self.series_attr = [curses.A_NORMAL] * 4
        self.warn = curses.A_BOLD
        if not curses.has_colors():
            return
        curses.start_color()
        curses.use_default_colors()
        if curses.COLORS >= 256:
            palette = (33, 202, 36, 178)
        else:
            palette = (curses.COLOR_BLUE, curses.COLOR_RED,
                       curses.COLOR_CYAN, curses.COLOR_YELLOW)
        for i, colour in enumerate(palette):
            curses.init_pair(i + 1, colour, -1)
            self.series_attr[i] = curses.color_pair(i + 1)
        curses.init_pair(5, curses.COLOR_RED, -1)
        self.warn = curses.color_pair(5) | curses.A_BOLD

    # ---- data access: samples are addressed by an absolute index ----
    @property
    def first(self):
        return self.src.dropped

    @property
    def end(self):
        newest = self.src.dropped + len(self.src.samples)
        if self.frozen is None:
            return newest
        return max(self.first + 1, min(self.frozen, newest))

    def sample(self, index):
        i = index - self.src.dropped
        return self.src.samples[i] if 0 <= i < len(self.src.samples) else None

    def current(self):
        """The sample whose values are printed: the cursor, or the latest."""
        if self.cursor is not None:
            return self.sample(self.cursor)
        for i in range(self.end - 1, self.first - 1, -1):
            if "%idle" in self.sample(i):
                return self.sample(i)
        return self.sample(self.end - 1)

    def interfaces(self):
        names = {}
        for frame in self.src.samples[-60:]:
            names.update(dict.fromkeys(frame["net"]))
        return list(names)

    def pick_interface(self):
        names = self.interfaces()
        if self.iface or not names:
            return
        if self.src.live:
            self.iface = default_route_interface()
        if self.iface not in names:
            def traffic(name):
                return sum(f["net"].get(name, {}).get("rxkB/s", 0) +
                           f["net"].get(name, {}).get("txkB/s", 0)
                           for f in self.src.samples)
            self.iface = max((n for n in names if n != "lo"),
                             key=traffic, default=names[0])

    # ---- drawing helpers ----
    def put(self, y, x, text, attr=curses.A_NORMAL):
        height, width = self.scr.getmaxyx()
        if 0 <= y < height and 0 <= x < width:
            try:
                self.scr.addnstr(y, x, text, width - x, attr)
            except curses.error:
                pass          # writing the bottom-right cell always raises

    def box(self, y, x, h, w, title, extra=""):
        dim = curses.A_DIM
        self.put(y, x, "╭" + "─" * (w - 2) + "╮", dim)
        for row in range(y + 1, y + h - 1):
            self.put(row, x, "│", dim)
            self.put(row, x + w - 1, "│", dim)
        self.put(y + h - 1, x, "╰" + "─" * (w - 2) + "╯", dim)
        title = f" {title} "[:w - 4]
        self.put(y, x + 2, title, curses.A_BOLD)
        if extra and len(title) + len(extra) + 8 <= w:
            self.put(y, x + w - len(extra) - 4, f" {extra} ")

    def window(self, dots):
        """Map samples to dot columns.

        Returns [(x, first sample, last sample + 1), ...]. When several samples
        share a column the graph shows the highest, so short peaks stay visible.
        """
        end, first = self.end, self.first
        count = end - first
        if self.fit:
            if count <= dots:
                gap = (dots - 1) / max(1, count - 1)
                return [(round(i * gap), first + i, first + i + 1)
                        for i in range(count)]
            return [(x, first + x * count // dots,
                     first + (x + 1) * count // dots) for x in range(dots)]
        # Columns are aligned to multiples of the zoom so old points do not
        # change shape as new samples arrive.
        z = self.zoom
        last = (end - 1) // z
        out = []
        for x in range(dots):
            b = last - (dots - 1 - x)
            lo, hi = max(first, b * z), min(end, (b + 1) * z)
            if lo < hi:
                out.append((x, lo, hi))
        return out

    def draw_panel(self, number, y, x, h, w, stats=False):
        panel = PANELS[number]
        now = self.current()
        title = f"{(number + 1) % 10} {panel.title}"
        extra = panel.extra(now) if panel.extra and now else ""
        if number == NET_PANEL:
            extra = self.iface or ""
            if self.iface and now and now["net"] and \
                    self.iface not in now["net"]:
                extra += " not found"
        self.box(y, x, h, w, title, extra)

        texts = []
        for label, getter in panel.series:
            value = getter(now, self.iface) if now else None
            texts.append(
                f"{label} {'-' if value is None else panel.fmt(value)}")
        gap = 2
        if sum(len(t) + 4 for t in texts) - 2 > w - 4:
            gap = 1           # narrow panel: tighter legend, no decimals
            texts = [re.sub(r"\.\d+%", "%", t) for t in texts]
        lx, series = x + 2, []
        for i, text in enumerate(texts):
            if lx + len(text) + gap > x + w - 1:
                break         # never draw a line the legend cannot name
            self.put(y + 1, lx, "●", self.series_attr[i])
            self.put(y + 1, lx + gap, text)
            lx += len(text) + 2 * gap
            series.append(panel.series[i])
        if extra == "none configured":
            return

        margin = 7
        pw = w - 3 - margin
        ph = h - 4 - (len(panel.series) + 2 if stats else 0)
        if pw < 4 or ph < 1:
            return
        gx, gy = x + 1 + margin, y + 2
        columns = self.window(pw * 2)

        # Highest value in each column, per series.
        data = []
        for _, getter in series:
            points = []
            for px, lo, hi in columns:
                vals = [v for v in (getter(self.sample(i), self.iface)
                                    for i in range(lo, hi)) if v is not None]
                points.append((px, max(vals) if vals else None))
            data.append(points)
        peak = max((v for pts in data for _, v in pts if v is not None),
                   default=0)
        top = None
        if panel.top and now and not self.autoscale:
            top = panel.top(now)
        if not top or top < peak * 0.999:
            top = nice_ceiling(max(peak, 0.01 if self.autoscale
                                   else panel.floor), panel.base)

        grid = {0: top, ph - 1: 0.0}
        if ph >= 5 and ph % 2:
            grid[ph // 2] = top / 2
        for row, value in grid.items():
            self.put(gy + row, x + 1, panel.fmt(value).rjust(margin - 1),
                     curses.A_DIM)
            self.put(gy + row, gx, "┈" * pw, curses.A_DIM)

        canvas = Canvas(pw, ph)
        # Draw in reverse so the first, most important series ends up on top.
        for i in reversed(range(len(data))):
            prev = None
            for px, value in data[i]:
                if value is None:
                    prev = None
                    continue
                py = round((1 - min(value, top) / top) * (canvas.h - 1))
                canvas.line(*(prev or (px, py)), px, py, i)
                prev = (px, py)
        for (row, column), (bits, i) in canvas.cells.items():
            self.put(gy + row, gx + column, chr(0x2800 + bits),
                     self.series_attr[i])

        if self.cursor is not None:
            for px, lo, hi in columns:
                if lo <= self.cursor < hi:
                    for row in range(ph):
                        if (row, px // 2) not in canvas.cells:
                            self.put(gy + row, gx + px // 2, "│")
                    break

        if columns:
            left = self.sample(columns[0][1])["ts"]
            right = self.sample(columns[-1][2] - 1)["ts"]
            lpos = min(columns[0][0] // 2, pw - 8)
            self.put(gy + ph, gx + pw - 8, right, curses.A_DIM)
            if lpos + 9 <= pw - 8:
                self.put(gy + ph, gx + lpos, left, curses.A_DIM)
        if stats and columns:
            self.draw_stats(panel, columns, gy + ph + 1, x + 2)

    def draw_stats(self, panel, columns, y, x):
        lo, hi = columns[0][1], columns[-1][2]
        self.put(y, x, f"{'':14}{'min':>10}{'average':>10}{'max':>10}"
                       f"   max at", curses.A_DIM)
        for i, (label, getter) in enumerate(panel.series):
            vals = [(getter(self.sample(n), self.iface), n)
                    for n in range(lo, hi)]
            vals = [v for v in vals if v[0] is not None]
            self.put(y + 1 + i, x, "●", self.series_attr[i])
            if not vals:
                self.put(y + 1 + i, x + 2, f"{label:12}{'-':>10}")
                continue
            high, at = max(vals, key=lambda v: v[0])
            mean = sum(v[0] for v in vals) / len(vals)
            self.put(y + 1 + i, x + 2,
                     f"{label:12}{panel.fmt(min(vals)[0]):>10}"
                     f"{panel.fmt(mean):>10}{panel.fmt(high):>10}"
                     f"   {self.sample(at)['ts']}")

    def draw_cores(self, y, x, h, w):
        now = self.current()
        cores = now["cores"] if now else {}
        self.box(y, x, h, w, "CPU cores, % busy", f"{len(cores)} cores")
        rows = h - 2
        if not cores:
            self.put(y + 1, x + 2, "No per-core data in this sample.")
            return
        ncols = max(1, min(math.ceil(len(cores) / rows), (w - 2) // 18))
        cw = (w - 2) // ncols
        bar = max(1, cw - 13)
        for i, (name, busy) in enumerate(cores.items()):
            c, r = divmod(i, rows)
            if c >= ncols:
                self.put(y + h - 1, x + 2,
                         f" {len(cores) - i} more: enlarge the terminal ",
                         self.warn)
                break
            cx = x + 2 + c * cw
            eighths = round(busy / 100 * bar * 8)
            full, part = divmod(eighths, 8)
            text = "█" * full + (" ▏▎▍▌▋▊▉"[part] if part else "")
            self.put(y + 1 + r, cx, name.rjust(3))
            self.put(y + 1 + r, cx + 4, "·" * bar, curses.A_DIM)
            self.put(y + 1 + r, cx + 4, text, self.series_attr[0])
            self.put(y + 1 + r, cx + 5 + bar, fmt_pct(busy).rjust(5))

    def draw_help(self, y, x, h, w):
        self.box(y, x, h, w, "Help")
        rows = (("1-9, 0", "show one graph full screen, with min/avg/max"),
                ("Esc", "back to all graphs"),
                ("c", "busy percentage of each CPU core"),
                ("n", "next network interface"),
                ("+ / -", "longer / shorter time span"),
                ("← / →", "pause and inspect earlier samples"),
                ("Space", "pause or resume (sampling continues)"),
                ("a", "scale CPU, memory and swap to their peak"),
                ("Tab", "next page, when the graphs do not all fit"),
                ("q", "quit"))
        for i, (key, text) in enumerate(rows):
            self.put(y + 1 + i, x + 3, key, curses.A_BOLD)
            self.put(y + 1 + i, x + 12, text)

    # ---- layout ----
    @staticmethod
    def layout(h, w):
        """Choose the grid that shows most panels, then the best shape."""
        best = None
        for cols in range(1, max(1, w // 38) + 1):
            need = math.ceil(len(PANELS) / cols)
            rows = max(1, min(h // 7, need))
            shown = min(len(PANELS), rows * cols)
            shape = -abs(math.log((w / cols) / (h / rows) / 4.5))
            if best is None or (shown, shape) > best[0]:
                best = ((shown, shape), rows, cols)
        return best[1], best[2]

    def draw_grid(self, y, x, h, w):
        rows, cols = self.layout(h, w)
        per_page = rows * cols
        self.pages = math.ceil(len(PANELS) / per_page)
        self.page %= self.pages
        shown = range(self.page * per_page,
                      min(len(PANELS), (self.page + 1) * per_page))
        for r in range(rows):
            line = shown[r * cols:(r + 1) * cols]
            if not line:
                break
            top, bottom = h * r // rows, h * (r + 1) // rows
            n = len(line) if self.pages == 1 else cols
            for c, number in enumerate(line):
                left, right = w * c // n, w * (c + 1) // n
                self.draw_panel(number, y + top, x + left,
                                bottom - top, right - left)

    def draw(self):
        self.scr.erase()
        h, w = self.scr.getmaxyx()
        if h < 10 or w < 38:
            self.put(0, 0, "Terminal too small (38x10 minimum)")
            self.scr.refresh()
            return

        now = self.current()
        if self.cursor is not None:
            state = "INSPECT"
        elif self.frozen is not None:
            state = "PAUSED"
        elif not self.src.live:
            state = "SAVED DATA"
        else:
            state = "FINISHED" if self.src.done else "LIVE"
        parts = ["sarlive", state, now["ts"] if now else "", self.label,
                 self.src.parser.host]
        if self.src.live:
            parts.insert(3, f"every {self.interval}s")
        self.put(0, 1, "  ".join(p for p in parts if p), curses.A_BOLD)

        if self.help:
            self.draw_help(1, 0, h - 2, w)
        elif not self.src.samples:
            self.put(2, 2, "Waiting for the first sample from sar...")
        elif self.cores:
            self.draw_cores(1, 0, h - 2, w)
        elif self.full is not None:
            stats = h - 2 >= len(PANELS[self.full].series) + 10
            self.draw_panel(self.full, 1, 0, h - 2, w, stats)
        else:
            self.draw_grid(1, 0, h - 2, w)

        hints = ["q quit", "h help", "1-0 enlarge", "c cores", "n iface",
                 "←→ inspect", "space pause"]
        if not self.fit:
            hints.append("+/- span")
        if self.full is not None or self.cores or self.help:
            hints.insert(0, "Esc back")
        elif self.pages > 1:
            hints.insert(0, f"Tab page {self.page + 1}/{self.pages}")
        while len("  ".join(hints)) > w - 2:
            hints.pop()
        if self.src.live and self.src.done and self.src.proc.returncode:
            self.put(h - 1, 1, "sar stopped: " +
                     (self.src.error().splitlines() or ["no message"])[-1],
                     self.warn)
        else:
            self.put(h - 1, 1, "  ".join(hints), curses.A_DIM)
        self.scr.refresh()

    # ---- input ----
    def key(self, k):
        """Handle a key. Returns False to quit."""
        if k in (ord("q"), ord("Q")):
            return False
        if ord("0") <= k <= ord("9"):
            number = (k - ord("0") - 1) % 10
            self.full = None if self.full == number else number
            self.cores = self.help = False
        elif k == 27:
            if self.help:
                self.help = False
            elif self.full is not None or self.cores:
                self.full, self.cores = None, False
            else:
                self.resume()
        elif k in (ord("h"), ord("?")):
            self.help = not self.help
        elif k == ord("c"):
            self.cores, self.help = not self.cores, False
        elif k == ord("a"):
            self.autoscale = not self.autoscale
        elif k == ord("n"):
            names = self.interfaces()
            if names:
                at = names.index(self.iface) if self.iface in names else -1
                self.iface = names[(at + 1) % len(names)]
        elif k in (9, curses.KEY_NPAGE):
            self.page = (self.page + 1) % self.pages
        elif k in (curses.KEY_BTAB, curses.KEY_PPAGE):
            self.page = (self.page - 1) % self.pages
        elif k in (ord("+"), ord("=")) and not self.fit:
            self.zoom = ZOOMS[min(ZOOMS.index(self.zoom) + 1, len(ZOOMS) - 1)]
        elif k == ord("-") and not self.fit:
            self.zoom = ZOOMS[max(ZOOMS.index(self.zoom) - 1, 0)]
        elif k == ord(" "):
            if self.frozen is None and self.src.live:
                self.frozen = self.end
            else:
                self.resume()
        elif k in (curses.KEY_LEFT, curses.KEY_RIGHT) and self.src.samples:
            if self.frozen is None:
                self.frozen = self.end
            step = self.zoom if k == curses.KEY_RIGHT else -self.zoom
            at = self.end - 1 if self.cursor is None else self.cursor + step
            self.cursor = max(self.first, min(at, self.end - 1))
        return True

    def resume(self):
        self.frozen = self.cursor = None

    def run(self):
        self.scr.timeout(100)
        dirty = True
        while True:
            if self.src.poll():
                self.pick_interface()
                if self.cursor is not None:
                    self.cursor = max(self.cursor, self.first)
                dirty = True
            if self.src.done and not self.src.samples:
                return
            if dirty:
                self.draw()
            k = self.scr.getch()
            dirty = k != -1
            if k != -1 and not self.key(k):
                return


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------
def default_route_interface():
    try:
        with open("/proc/net/route") as routes:
            for line in routes:
                fields = line.split()
                if len(fields) > 1 and fields[1] == "00000000":
                    return fields[0]
    except OSError:
        pass
    return None


def saved_files():
    found = []
    for directory in SA_DIRS:
        found += [p for p in glob.glob(os.path.join(directory, "sa*"))
                  if re.match(r"^sa\d+$", os.path.basename(p))]
    return sorted(found, key=os.path.getmtime)


def find_saved(name):
    """Accept a path, a file name such as sa24, or a day of the month."""
    if os.path.isfile(name):
        return name
    wanted = name.zfill(2) if name.isdigit() else name
    for path in reversed(saved_files()):
        base = os.path.basename(path)
        if base == wanted or base[2:] == wanted or \
                (len(base) == 10 and base[8:] == wanted):
            return path
    sys.exit(f"sarlive: no saved sar file matches '{name}'. "
             "Use -l to list the files.")


def list_saved():
    files = saved_files()
    if not files:
        sys.exit("No saved sar files in " + " or ".join(SA_DIRS) + ".\n"
                 "The sysstat service has to be enabled to record them, "
                 "for example:\n  sudo systemctl enable --now sysstat")
    for path in files:
        day = time.strftime("%Y-%m-%d %H:%M",
                            time.localtime(os.path.getmtime(path)))
        print(f"{path}   last written {day}")


def clock(text):
    if re.match(r"^\d\d:\d\d$", text):
        text += ":00"
    if not TIME_RE.match(text):
        raise argparse.ArgumentTypeError("use HH:MM or HH:MM:SS")
    return text


def positive(text):
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError("must be a whole number, 1 or more")
    return int(text)


def parse_args():
    p = argparse.ArgumentParser(
        prog="sarlive", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-i", "--interval", type=positive, default=1,
                   metavar="SEC", help="seconds between samples (default 1)")
    p.add_argument("-n", "--samples", type=positive, metavar="N",
                   help="stop sampling after N samples")
    p.add_argument("-I", "--iface", help="network interface to graph")
    p.add_argument("--history", type=positive, default=7200, metavar="N",
                   help="live samples kept in memory (default 7200)")
    p.add_argument("-f", "--file", metavar="FILE|DAY",
                   help="graph a saved sar file instead of live data")
    p.add_argument("-s", "--start", type=clock, help="start time, with -f")
    p.add_argument("-e", "--end", type=clock, help="end time, with -f")
    p.add_argument("-l", "--list", action="store_true",
                   help="list saved sar files and exit")
    args = p.parse_args()
    if (args.start or args.end) and not args.file:
        p.error("-s and -e only work together with -f")
    return args


def main():
    args = parse_args()
    if args.list:
        list_saved()
        return
    if not shutil.which("sar"):
        sys.exit("sarlive: 'sar' was not found. Install sysstat first:\n"
                 "  Debian/Ubuntu:  sudo apt install sysstat\n"
                 "  RHEL/Fedora:    sudo dnf install sysstat")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("sarlive: run this in an interactive terminal.")

    # The graphs use Unicode braille characters, so a UTF-8 locale is needed.
    for name in ("", "C.UTF-8", "en_US.UTF-8"):
        try:
            locale.setlocale(locale.LC_ALL, name)
        except locale.Error:
            continue
        if locale.nl_langinfo(locale.CODESET).upper() == "UTF-8":
            break

    os.environ.setdefault("ESCDELAY", "25")
    path = find_saved(args.file) if args.file else None
    source = SarSource(args, path)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        curses.wrapper(lambda screen: App(
            screen, source, args, os.path.basename(path) if path else ""
        ).run())
    except KeyboardInterrupt:
        pass
    finally:
        source.close()
    if source.done and not source.samples:
        sys.exit("sarlive: sar returned no data.\n" + source.error())


if __name__ == "__main__":
    main()
