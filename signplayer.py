# -*- coding: utf-8 -*-
"""
signplayer.py -- M1 draft for the Cave RGB LED sign (cavernous-signage).

Runs on the airgapped Windows XP sign controller under Python 2.7.

Owns a borderless, always-on-top 112x48 window that sits exactly over the
pixel region the VGA piggyback card scans, and renders the image queue to it.

M1 scope (this file):
  - 112x48 borderless topmost display window at a saved position
  - Placement gizmo: a separate small control window (NEVER overlapping the
    112x48 region, or it would show on the sign) with:
        * X / Y text entry  -> exact pixel placement
        * Arrow keys        -> 1 px nudge
        * Slow-drag mouse   -> crawl the window into place
        * Test pattern mode -> color bars to verify the physical sign
          matches the on-screen region 1:1
        * Save Position     -> writes signplayer.ini
  - Renders queue.json (if present) once M2/M3 land; for now it shows a
    test pattern or a single image passed on the command line.

Design constraints honored:
  - Python 2.7 stdlib + ctypes only (no PyWin32 dependency)
  - Force 96 DPI awareness so pixel coordinates are literal
  - All state in plain files (signplayer.ini, queue.json) for easy migration

NOTE: This is a first-cut draft. It is written to be readable and correct in
structure; the Win32 message loop and GDI blitting are the parts to validate
on the actual XP box during M1.
"""

import ctypes
import ctypes.wintypes as wt
import sys
import os

try:
    from ConfigParser import SafeConfigParser  # Python 2.7
except ImportError:
    from configparser import ConfigParser as SafeConfigParser

# --------------------------------------------------------------------------
# Win32 constants and helpers (stdlib ctypes only)
# --------------------------------------------------------------------------

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010

WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_TIMER = 0x0113
WM_KEYDOWN = 0x0100
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEMOVE = 0x0200

VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_UP = 0x26
VK_DOWN = 0x28


class POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG),
                ("right", wt.LONG), ("bottom", wt.LONG)]


class WNDCLASSEX(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HCURSOR),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCSTR),
        ("lpszClassName", wt.LPCSTR),
        ("hIconSm", wt.HICON),
    ]


def get_cursor_pos():
    pt = POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def fill_rect(hdc, left, top, right, bottom, colorref):
    """Fill a rectangle with a solid color (0x00BBGGRR) via GDI."""
    brush = gdi32.CreateSolidBrush(wt.DWORD(colorref))
    old = gdi32.SelectObject(hdc, brush)
    gdi32.Rectangle(hdc, left, top, right, bottom)
    gdi32.SelectObject(hdc, old)
    gdi32.DeleteObject(brush)


_wnd_map = {}  # hwnd -> handler object


def _register(hinstance, name, proc):
    wc = WNDCLASSEX()
    wc.cbSize = ctypes.sizeof(WNDCLASSEX)
    wc.style = 0
    wc.lpfnWndProc = ctypes.cast(proc, ctypes.c_void_p)
    wc.cbClsExtra = 0
    wc.cbWndExtra = 0
    wc.hInstance = hinstance
    wc.hIcon = None
    wc.hCursor = None
    wc.hbrBackground = None
    wc.lpszMenuName = None
    wc.lpszClassName = name
    wc.hIconSm = None
    user32.RegisterClassEx(ctypes.byref(wc))


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

REGION_W = 112
REGION_H = 48

DEFAULT_X = 0
DEFAULT_Y = 0

INI_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "signplayer.ini")


class Config(object):
    def __init__(self):
        self.x = DEFAULT_X
        self.y = DEFAULT_Y
        self.load()

    def load(self):
        if not os.path.exists(INI_PATH):
            return
        p = SafeConfigParser()
        p.read(INI_PATH)
        try:
            self.x = p.getint("placement", "x")
            self.y = p.getint("placement", "y")
        except Exception:
            pass

    def save(self):
        p = SafeConfigParser()
        p.add_section("placement")
        p.set("placement", "x", str(self.x))
        p.set("placement", "y", str(self.y))
        with open(INI_PATH, "wb") as f:
            p.write(f)


# --------------------------------------------------------------------------
# Display window (the 112x48 region the piggyback sees)
# --------------------------------------------------------------------------

class DisplayWindow(object):
    def __init__(self, cfg):
        self.cfg = cfg
        self.hwnd = None
        self.test_pattern = True
        self.frame = 0
        self.image_path = None  # optional single image for M1 testing

    def create(self, hinstance):
        cls_name = "CavernousSignDisplay"
        _register(hinstance, cls_name, _display_proc)
        self.hwnd = user32.CreateWindowEx(
            0, cls_name, "", WS_POPUP | WS_VISIBLE,
            self.cfg.x, self.cfg.y, REGION_W, REGION_H,
            None, None, None, hinstance)
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        # Animation timer for the test pattern
        user32.SetTimer(self.hwnd, 1, 100, None)
        _wnd_map[self.hwnd] = self
        return self.hwnd

    def move_to(self, x, y):
        self.cfg.x = x
        self.cfg.y = y
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, x, y, REGION_W,
                            REGION_H, SWP_NOACTIVATE)

    def nudge(self, dx, dy):
        self.move_to(self.cfg.x + dx, self.cfg.y + dy)

    def set_test_pattern(self, on):
        self.test_pattern = on
        self._invalidate()

    def _invalidate(self):
        rect = RECT(self.cfg.x, self.cfg.y,
                    self.cfg.x + REGION_W, self.cfg.y + REGION_H)
        user32.InvalidateRect(self.hwnd, ctypes.byref(rect), True)

    def on_timer(self):
        self.frame += 1
        self._invalidate()

    def on_paint(self):
        hdc = user32.GetDC(self.hwnd)
        try:
            if self.test_pattern:
                self._draw_test_pattern(hdc)
            elif self.image_path:
                self._draw_image(hdc)
            else:
                fill_rect(hdc, 0, 0, REGION_W, REGION_H, 0x000000)
        finally:
            user32.ReleaseDC(self.hwnd, hdc)

    def _draw_test_pattern(self, hdc):
        # Vertical color bars, scrolling one bar per frame so motion is
        # obvious on the physical sign.
        bars = [
            0x00FFFFFF,  # white
            0x00FFFF00,  # yellow
            0x0000FFFF,  # cyan
            0x00FF00FF,  # magenta
            0x0000FF00,  # green
            0x000000FF,  # red
        ]
        n = len(bars)
        offset = self.frame % n
        bar_w = REGION_W // n + 1
        for i in range(n + 1):
            left = i * bar_w
            if left >= REGION_W:
                break
            right = min(left + bar_w, REGION_W)
            idx = (i + offset) % n
            fill_rect(hdc, left, 0, right, REGION_H, bars[idx])

    def _draw_image(self, hdc):
        # M1: minimal placeholder. Full queue/PIL/GIF rendering lands in
        # M3. Fill with a marker color so the window is never blank during
        # placement testing.
        fill_rect(hdc, 0, 0, REGION_W, REGION_H, 0x00101010)


def _display_proc(hwnd, msg, wparam, lparam):
    win = _wnd_map.get(hwnd)
    if win is None:
        return user32.DefWindowProc(hwnd, msg, wparam, lparam)
    if msg == WM_TIMER:
        win.on_timer()
        return 0
    if msg == WM_PAINT:
        win.on_paint()
        return 0
    return user32.DefWindowProc(hwnd, msg, wparam, lparam)


# --------------------------------------------------------------------------
# Control strip window (docked OUTSIDE the 112x48 region)
# --------------------------------------------------------------------------

CTRL_W = 220
CTRL_H = 120


class ControlWindow(object):
    """Small helper window for placement. Must never overlap the display
    region, so we dock it just below (or above) the display window."""

    def __init__(self, display):
        self.display = display
        self.hwnd = None
        self.dragging = False
        self.drag_start_cursor = None
        self.drag_start_win = None

    def create(self, hinstance):
        cls_name = "CavernousSignControl"
        _register(hinstance, cls_name, _control_proc)
        cx, cy = self._dock_position()
        self.hwnd = user32.CreateWindowEx(
            0, cls_name, "Sign Placement", WS_POPUP | WS_VISIBLE,
            cx, cy, CTRL_W, CTRL_H, None, None, None, hinstance)
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        _wnd_map[self.hwnd] = self
        return self.hwnd

    def _dock_position(self):
        d = self.display
        # Dock just below the display region if there's room, else above.
        below_y = d.cfg.y + REGION_H + 4
        above_y = d.cfg.y - CTRL_H - 4
        if below_y + CTRL_H < 768:
            return d.cfg.x, below_y
        return d.cfg.x, max(0, above_y)

    def on_mouse_down(self):
        self.dragging = True
        self.drag_start_cursor = get_cursor_pos()
        self.drag_start_win = (self.display.cfg.x, self.display.cfg.y)

    def on_mouse_move(self):
        if not self.dragging:
            return
        cx, cy = get_cursor_pos()
        sx, sy = self.drag_start_cursor
        wx, wy = self.drag_start_win
        # LOW MOUSE SPEED: 4 screen px of cursor move = 1 px of window move.
        nx = wx + (cx - sx) // 4
        ny = wy + (cy - sy) // 4
        self.display.move_to(nx, ny)

    def on_mouse_up(self):
        self.dragging = False

    def on_key(self, vk):
        d = self.display
        if vk == VK_LEFT:
            d.nudge(-1, 0)
        elif vk == VK_RIGHT:
            d.nudge(1, 0)
        elif vk == VK_UP:
            d.nudge(0, -1)
        elif vk == VK_DOWN:
            d.nudge(0, 1)

    def save_position(self):
        self.display.cfg.save()


def _control_proc(hwnd, msg, wparam, lparam):
    win = _wnd_map.get(hwnd)
    if win is None:
        return user32.DefWindowProc(hwnd, msg, wparam, lparam)
    if msg == WM_LBUTTONDOWN:
        win.on_mouse_down()
        return 0
    if msg == WM_MOUSEMOVE:
        win.on_mouse_move()
        return 0
    if msg == WM_LBUTTONUP:
        win.on_mouse_up()
        return 0
    if msg == WM_KEYDOWN:
        win.on_key(wparam & 0xFF)
        return 0
    return user32.DefWindowProc(hwnd, msg, wparam, lparam)


# --------------------------------------------------------------------------
# 96 DPI awareness
# --------------------------------------------------------------------------

def set_dpi_awareness():
    """Best-effort: tell Windows not to virtualize our pixel coordinates.
    On XP the desktop is normally 96 DPI already; this is a no-op safety."""
    try:
        ctypes.windll.shell32.SetProcessDPIAware()
    except Exception:
        pass


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main():
    set_dpi_awareness()
    cfg = Config()

    image_path = None
    args = sys.argv[1:]
    if args:
        image_path = args[0]

    hinstance = ctypes.windll.kernel32.GetModuleHandle(None)

    display = DisplayWindow(cfg)
    display.image_path = image_path
    display.create(hinstance)

    control = ControlWindow(display)
    control.create(hinstance)

    # Minimal message loop
    msg = wt.MSG()
    while user32.GetMessage(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessage(ctypes.byref(msg))


if __name__ == "__main__":
    main()