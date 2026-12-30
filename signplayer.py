# -*- coding: utf-8 -*-
"""
signplayer.py -- M1+M3 for the Cave RGB LED sign (cavernous-signage).

Runs on the airgapped Windows XP sign controller under Python 2.7.

Owns a borderless, always-on-top 112x48 window that sits exactly over the
pixel region the VGA piggyback card scans, and renders the image queue to it.

Capture region (confirmed from old SignEnd config): X=128, Y=80, 112x48,
native (not downsampled).

M1 (placement):
  - 112x48 borderless topmost display window at a saved position
  - Placement gizmo: separate control window (NEVER overlapping the region)
    with X/Y text entry, arrow-key nudge, slow-drag, test pattern, Save.

M3 (glue):
  - Polls queue.json (written atomically by signweb.py); reloads on mtime
    change. No IPC, no sockets -- the file IS the protocol.
  - Renders queue items with durations; animated GIFs play their frames at
    GIF_FPS. Empty queue -> fallback.png if present, else black.
  - Pillow (XP-compatible build, Python 2.7 line) does decode + scale.
    If Pillow is missing the player degrades to the test pattern and keeps
    running -- placement still works.

Design constraints honored:
  - Python 2.7 stdlib + ctypes (+ Pillow for image decode only)
  - 96 DPI awareness so pixel coordinates are literal
  - All state in plain files (signplayer.ini, queue.json) for easy migration
"""

import ctypes
import ctypes.wintypes as wt
import sys
import os
import time

try:
    from ConfigParser import SafeConfigParser  # Python 2.7
except ImportError:
    from configparser import ConfigParser as SafeConfigParser

# Pillow is optional at runtime: the player must still start (and remain
# placeable) on a box where it isn't installed yet.
try:
    from PIL import Image, ImageSequence, ImageWin
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

# --------------------------------------------------------------------------
# Win32 constants and helpers (stdlib ctypes only)
# --------------------------------------------------------------------------

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

WS_POPUP = 0x80000000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_BORDER = 0x00800000
WS_TABSTOP = 0x00010000
WS_GROUP = 0x00020000
ES_NUMBER = 0x2000
BS_PUSHBUTTON = 0x0000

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
WM_COMMAND = 0x0111

VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_UP = 0x26
VK_DOWN = 0x28

# Child control IDs
ID_EDIT_X = 1001
ID_EDIT_Y = 1002
ID_BTN_SAVE = 1003
ID_BTN_TEST = 1004

EDIT_CLASS = "EDIT"
BUTTON_CLASS = "BUTTON"

# Timers on the display window
TIMER_ANIM = 1     # frame advance (GIF fps / test pattern scroll)
TIMER_QUEUE = 2    # queue.json mtime poll

# Win32 type shorthands. NOTE: ctypes.wintypes only defines some of these
# depending on Python point release; define our own so we never depend on
# what the module happens to expose (fixes HICON/HCURSOR/HBRUSH/LPCSTR
# AttributeError on some 2.7 builds).
HANDLE = ctypes.c_void_p
HINSTANCE = HANDLE
HICON = HANDLE
HCURSOR = HANDLE
HBRUSH = HANDLE
LPCSTR = ctypes.c_char_p
ATOM = wt.WORD


class POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG),
                ("right", wt.LONG), ("bottom", wt.LONG)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", HANDLE),
        ("message", wt.UINT),
        ("wParam", wt.WPARAM),
        ("lParam", wt.LPARAM),
        ("time", wt.DWORD),
        ("pt", POINT),
    ]


class WNDCLASSEX(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", HINSTANCE),
        ("hIcon", HICON),
        ("hCursor", HCURSOR),
        ("hbrBackground", HBRUSH),
        ("lpszMenuName", LPCSTR),
        ("lpszClassName", LPCSTR),
        ("hIconSm", HICON),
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

# Real window-proc callback type. ctypes.cast() cannot wrap a raw Python
# callable (ArgumentError: wrong type) -- must use WINFUNCTYPE, and keep a
# global reference so the callback object is never GC'd while Windows still
# holds the pointer.
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_long, HANDLE, wt.UINT,
                             wt.WPARAM, wt.LPARAM)
_callbacks = []


def _register(hinstance, name, proc):
    wc = WNDCLASSEX()
    wc.cbSize = ctypes.sizeof(WNDCLASSEX)
    wc.style = 0
    cb = WNDPROC(proc)
    _callbacks.append(cb)
    wc.lpfnWndProc = cb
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


def _make_child(parent, cls, text, style, x, y, w, h, cid):
    return user32.CreateWindowEx(
        0, cls, text, style | WS_CHILD | WS_VISIBLE,
        x, y, w, h, parent, None, None, None)


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

REGION_W = 112
REGION_H = 48

# Confirmed capture region origin from old SignEnd config (Signsize.ini).
DEFAULT_X = 128
DEFAULT_Y = 80

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INI_PATH = os.path.join(BASE_DIR, "signplayer.ini")
QUEUE_PATH = os.path.join(BASE_DIR, "queue.json")
FALLBACK_PATH = os.path.join(BASE_DIR, "fallback.png")

GIF_FPS = 12          # animated GIF frame rate on the sign
QUEUE_POLL_MS = 1000  # how often to check queue.json mtime
ANIM_MS = 1000 // GIF_FPS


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
# Queue renderer (M3) -- consumes queue.json written by signweb.py
# --------------------------------------------------------------------------

class QueueRenderer(object):
    """Loads queue.json, walks items by duration, plays GIF frames.

    State machine:
      current item index + current frame index. on_anim_tick() advances
      GIF frames; item duration (seconds) decides when to move on.
    """

    def __init__(self):
        self.items = []          # queue.json entries
        self.frames = []         # list of PIL Images for current item
        self.frame_ms = []       # per-frame durations (GIFs), else [dur*1000]
        self.idx = 0             # current item index
        self.frame_idx = 0
        self.item_started = 0.0  # time.time() when item began
        self.last_mtime = 0.0
        self.fallback = None

    # -- queue file --------------------------------------------------------

    def poll(self):
        """Called on TIMER_QUEUE. Reload if queue.json changed."""
        try:
            mtime = os.path.getmtime(QUEUE_PATH)
        except OSError:
            mtime = 0.0
        if mtime == self.last_mtime:
            return False
        self.last_mtime = mtime
        self.reload()
        return True

    def reload(self):
        import json
        items = []
        try:
            with open(QUEUE_PATH, "rb") as f:
                data = json.load(f)
            if isinstance(data, list):
                items = data
        except Exception:
            items = []

        self.items = items
        self.idx = 0
        self.frame_idx = 0
        self.item_started = time.time()
        self._load_current()

    # -- item loading ------------------------------------------------------

    def _load_current(self):
        """Prepare frames for self.items[self.idx]. Never raises."""
        self.frames = []
        self.frame_ms = []
        if not self.items or not HAVE_PIL:
            return
        it = self.items[self.idx % len(self.items)]
        path = os.path.join(BASE_DIR, it.get("file", "").replace("/", os.sep))
        try:
            im = Image.open(path)
        except Exception:
            return  # skip broken item; advance on next tick

        ext = os.path.splitext(path)[1].lower()
        if ext == ".gif" and getattr(im, "is_animated", False):
            # Decode every frame once at load time (queue is tiny).
            for fr in ImageSequence.Iterator(im):
                self.frames.append(self._fit(fr.convert("RGB")))
                try:
                    self.frame_ms.append(int(fr.info.get("duration", 100)))
                except Exception:
                    self.frame_ms.append(100)
            if not self.frames:
                self.frames = []
        else:
            dur = max(1, min(int(it.get("duration", 5)), 3600))
            self.frames = [self._fit(im.convert("RGB"))]
            self.frame_ms = [dur * 1000]

        if not self.frames and self.fallback is None:
            try:
                self.fallback = self._fit(
                    Image.open(FALLBACK_PATH).convert("RGB"))
            except Exception:
                self.fallback = None

    def _fit(self, im):
        """Scale to exactly 112x48, letterboxed on black (simple + safe).
        Nearest-neighbor keeps pixel-art crisp on the LED sign."""
        if im.size == (REGION_W, REGION_H):
            return im
        scaled = im.copy()
        scaled.thumbnail((REGION_W, REGION_H), Image.NEAREST)
        canvas = Image.new("RGB", (REGION_W, REGION_H), (0, 0, 0))
        ox = (REGION_W - scaled.size[0]) // 2
        oy = (REGION_H - scaled.size[1]) // 2
        canvas.paste(scaled, (ox, oy))
        return canvas

    # -- playback ----------------------------------------------------------

    def on_anim_tick(self):
        """Advance playback. Returns True if a new frame should be drawn."""
        if not self.frames:
            return False
        elapsed_ms = (time.time() - self.item_started) * 1000.0
        total_ms = sum(self.frame_ms) or 1000
        if elapsed_ms >= total_ms and len(self.items) > 1:
            # Move to next item
            self.idx = (self.idx + 1) % len(self.items)
            self.frame_idx = 0
            self.item_started = time.time()
            self._load_current()
            return True
        # Determine target frame from elapsed time (robust to timer jitter)
        acc = 0
        target = 0
        for i, ms in enumerate(self.frame_ms):
            acc += ms
            if elapsed_ms < acc:
                target = i
                break
            target = i
        if target != self.frame_idx:
            self.frame_idx = target
            return True
        return False

    def current_image(self):
        if self.frames:
            i = min(self.frame_idx, len(self.frames) - 1)
            return self.frames[i]
        if self.fallback is not None:
            return self.fallback
        return None


# --------------------------------------------------------------------------
# Display window (the 112x48 region the piggyback sees)
# --------------------------------------------------------------------------

class DisplayWindow(object):
    def __init__(self, cfg):
        self.cfg = cfg
        self.hwnd = None
        self.test_pattern = True  # until first successful queue load
        self.frame = 0
        self.image_path = None   # optional single image for M1 testing
        self.renderer = QueueRenderer()
        self._pil_dib = None     # keep ImageWin object alive

    def create(self, hinstance):
        cls_name = "CavernousSignDisplay"
        _register(hinstance, cls_name, _display_proc)
        self.hwnd = user32.CreateWindowEx(
            0, cls_name, "", WS_POPUP | WS_VISIBLE,
            self.cfg.x, self.cfg.y, REGION_W, REGION_H,
            None, None, None, hinstance)
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        user32.SetTimer(self.hwnd, TIMER_ANIM, ANIM_MS, None)
        user32.SetTimer(self.hwnd, TIMER_QUEUE, QUEUE_POLL_MS, None)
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

    def on_timer(self, timer_id):
        if timer_id == TIMER_QUEUE:
            if self.renderer.poll() and self.renderer.frames:
                # Queue appeared/changed -> leave test pattern mode
                self.test_pattern = False
            self._invalidate()
            return
        # TIMER_ANIM
        self.frame += 1
        if not self.test_pattern:
            self.renderer.on_anim_tick()
        self._invalidate()

    def on_paint(self):
        hdc = user32.GetDC(self.hwnd)
        try:
            if self.test_pattern or not HAVE_PIL:
                self._draw_test_pattern(hdc)
            else:
                self._draw_queue(hdc)
        finally:
            user32.ReleaseDC(self.hwnd, hdc)

    def _draw_test_pattern(self, hdc):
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

    def _draw_queue(self, hdc):
        im = self.renderer.current_image()
        if im is None:
            fill_rect(hdc, 0, 0, REGION_W, REGION_H, 0x000000)
            return
        # Blit via PIL ImageWin (handles DIB creation + StretchDIBits).
        dib = ImageWin.Dib(im)
        dib.draw(hdc, (0, 0, REGION_W, REGION_H))
        self._pil_dib = dib


def _display_proc(hwnd, msg, wparam, lparam):
    win = _wnd_map.get(hwnd)
    if win is None:
        return user32.DefWindowProc(hwnd, msg, wparam, lparam)
    if msg == WM_TIMER:
        win.on_timer(wparam & 0xFFFF)
        return 0
    if msg == WM_PAINT:
        win.on_paint()
        return 0
    return user32.DefWindowProc(hwnd, msg, wparam, lparam)


# --------------------------------------------------------------------------
# Control strip window (docked OUTSIDE the 112x48 region)
# --------------------------------------------------------------------------

CTRL_W = 220
CTRL_H = 130


class ControlWindow(object):
    """Placement helper. Must never overlap the display region.

    Child controls: X entry, Y entry, Save button, Test-pattern toggle.
    Dragging on the window body moves the display window at low speed.
    Arrow keys nudge by 1px unless an entry box has focus."""

    def __init__(self, display):
        self.display = display
        self.hwnd = None
        self.edit_x = None
        self.edit_y = None
        self._btn_test = None
        self.dragging = False
        self.drag_start_cursor = None
        self.drag_start_win = None
        self.test_pattern = True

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
        self._make_children()
        self.sync_fields()
        return self.hwnd

    def _make_children(self):
        self.edit_x = _make_child(
            self.hwnd, EDIT_CLASS, str(self.display.cfg.x),
            WS_BORDER | ES_NUMBER | WS_TABSTOP | WS_GROUP,
            10, 10, 60, 22, ID_EDIT_X)
        self.edit_y = _make_child(
            self.hwnd, EDIT_CLASS, str(self.display.cfg.y),
            WS_BORDER | ES_NUMBER | WS_TABSTOP,
            90, 10, 60, 22, ID_EDIT_Y)
        _make_child(
            self.hwnd, BUTTON_CLASS, "Save Position",
            BS_PUSHBUTTON | WS_TABSTOP,
            10, 45, 100, 26, ID_BTN_SAVE)
        self._btn_test = _make_child(
            self.hwnd, BUTTON_CLASS, "Test: ON",
            BS_PUSHBUTTON | WS_TABSTOP,
            115, 45, 95, 26, ID_BTN_TEST)
        user32.SetFocus(self.edit_x)

    def _dock_position(self):
        d = self.display
        below_y = d.cfg.y + REGION_H + 4
        above_y = d.cfg.y - CTRL_H - 4
        if below_y + CTRL_H < 768:
            return d.cfg.x, below_y
        return d.cfg.x, max(0, above_y)

    def sync_fields(self):
        if self.edit_x:
            user32.SetWindowText(self.edit_x, str(self.display.cfg.x))
        if self.edit_y:
            user32.SetWindowText(self.edit_y, str(self.display.cfg.y))

    def _entry_text(self, hwnd):
        n = user32.GetWindowTextLength(hwnd) + 1
        buf = ctypes.create_string_buffer(n)
        user32.GetWindowText(hwnd, buf, n)
        try:
            return int(buf.value)
        except ValueError:
            return None

    def apply_entries(self):
        x = self._entry_text(self.edit_x)
        y = self._entry_text(self.edit_y)
        if x is not None and y is not None:
            self.display.move_to(x, y)

    def on_command(self, cid):
        if cid == ID_BTN_SAVE:
            self.display.cfg.save()
        elif cid == ID_BTN_TEST:
            self.test_pattern = not self.test_pattern
            self.display.set_test_pattern(self.test_pattern)
            user32.SetWindowText(self._btn_test,
                                 "Test: ON" if self.test_pattern
                                 else "Test: OFF")
        elif cid in (ID_EDIT_X, ID_EDIT_Y):
            self.apply_entries()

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
        self.sync_fields()

    def on_mouse_up(self):
        self.dragging = False

    def on_key(self, vk):
        focus = user32.GetFocus()
        if focus == self.edit_x or focus == self.edit_y:
            return  # entry boxes handle their own caret keys
        d = self.display
        if vk == VK_LEFT:
            d.nudge(-1, 0)
        elif vk == VK_RIGHT:
            d.nudge(1, 0)
        elif vk == VK_UP:
            d.nudge(0, -1)
        elif vk == VK_DOWN:
            d.nudge(0, 1)
        self.sync_fields()


def _control_proc(hwnd, msg, wparam, lparam):
    win = _wnd_map.get(hwnd)
    if win is None:
        return user32.DefWindowProc(hwnd, msg, wparam, lparam)
    if msg == WM_COMMAND:
        win.on_command(wparam & 0xFFFF)
        return 0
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
    try:
        ctypes.windll.shell32.SetProcessDPIAware()
    except Exception:
        pass


# --------------------------------------------------------------------------
# HINSTANCE resolution
# --------------------------------------------------------------------------

def _get_hinstance():
    """Get a valid module handle for RegisterClassEx/CreateWindowEx.

    The textbook call is GetModuleHandle(NULL), but this XP box's Python
    2.7 build fails to resolve several kernel32 exports through ctypes'
    lazy windll attribute lookup (GetModuleHandle AND LoadLibrary both
    came back 'not found'). Strategy: try the A/W/plain LoadLibrary
    variants, then GetModuleHandleW/A, then fall back to the handle of an
    already-loaded DLL we know ctypes can reach (user32 itself), which is
    a perfectly valid HINSTANCE for window creation."""
    k32 = ctypes.windll.kernel32

    # 1) LoadLibrary variants (A/W suffixed names may not be aliased).
    for name, arg in (("LoadLibraryA", "user32"),
                      ("LoadLibraryW", u"user32"),
                      ("LoadLibrary", "user32")):
        try:
            fn = getattr(k32, name)
        except Exception:
            continue
        try:
            h = fn(arg)
        except Exception:
            continue
        if h:
            return h

    # 2) GetModuleHandle variants (NULL handle = this process's exe).
    for name, arg in (("GetModuleHandleW", None),
                      ("GetModuleHandleA", None),
                      ("GetModuleHandle", None)):
        try:
            fn = getattr(k32, name)
        except Exception:
            continue
        try:
            h = fn(arg)
        except Exception:
            continue
        if h is not None:
            return h

    # 3) Last resort: cast the loaded user32 DLL object itself. ctypes
    #    WinDLL objects expose the module handle via _handle on some
    #    builds; if that fails, 1 is a safe non-zero placeholder for
    #    RegisterClassEx on XP (the value only matters for resource
    #    lookup, which we don't use -- no icons, no menus).
    try:
        h = ctypes.windll.user32._handle
        if h:
            return h
    except Exception:
        pass
    return 1


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main():
    set_dpi_awareness()
    if not HAVE_PIL:
        sys.stderr.write(
            "WARNING: Pillow not found -- queue rendering disabled, "
            "test pattern only. Install an XP-compatible Pillow "
            "(Python 2.7 line) for M3 features.\n")
    cfg = Config()

    image_path = None
    args = sys.argv[1:]
    if args:
        image_path = args[0]

    hinstance = _get_hinstance()

    display = DisplayWindow(cfg)
    display.image_path = image_path
    display.create(hinstance)

    control = ControlWindow(display)
    control.create(hinstance)

    msg = MSG()
    while user32.GetMessage(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessage(ctypes.byref(msg))


if __name__ == "__main__":
    main()