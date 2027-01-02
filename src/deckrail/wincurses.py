"""The small part of curses the sidebar uses, for Windows, where Python has none.

Draws with escape codes and reads keys and clicks from the Windows console.
"""
import ctypes
import os
import sys
import time
from ctypes import wintypes

KEY_DOWN, KEY_UP, KEY_LEFT, KEY_RIGHT, KEY_BACKSPACE, KEY_ENTER, KEY_MOUSE, KEY_RESIZE = (
    258, 259, 260, 261, 263, 343, 409, 410)
BUTTON1_RELEASED, BUTTON1_PRESSED, BUTTON1_CLICKED = 1, 2, 4
BUTTON4_PRESSED, BUTTON5_PRESSED = 1 << 16, 1 << 21
ALL_MOUSE_EVENTS = (1 << 28) - 1
A_REVERSE, A_BOLD = 1 << 18, 1 << 21
COLORS = 256
COLOR_PAIRS = 256

ARROWS = {0x25: KEY_LEFT, 0x26: KEY_UP, 0x27: KEY_RIGHT, 0x28: KEY_DOWN}
ALT = 0x12
ALT_MASK = 0x0001 | 0x0002    # RIGHT_ALT_PRESSED | LEFT_ALT_PRESSED
CTRL_MASK = 0x0004 | 0x0008   # RIGHT_CTRL_PRESSED | LEFT_CTRL_PRESSED
KEY_EVENT, MOUSE_EVENT, SIZE_EVENT = 1, 2, 4
WHEEL = 4
INPUT_MODE = 0x08 | 0x10 | 0x80  # size and mouse events, and no text selection by the console
OUTPUT_MODE = 0x01 | 0x04        # understand escape codes

pairs = {0: (-1, -1)}
mouse = (0, 0, 0, 0, 0)
pending = []


class error(Exception):
    pass


class KeyEvent(ctypes.Structure):
    _fields_ = [("down", wintypes.BOOL), ("repeat", wintypes.WORD), ("key", wintypes.WORD),
                ("scan", wintypes.WORD), ("char", wintypes.WCHAR), ("control", wintypes.DWORD)]


class MouseEvent(ctypes.Structure):
    _fields_ = [("x", wintypes.SHORT), ("y", wintypes.SHORT), ("buttons", wintypes.DWORD),
                ("control", wintypes.DWORD), ("flags", wintypes.DWORD)]


class Event(ctypes.Union):
    _fields_ = [("key", KeyEvent), ("mouse", MouseEvent)]


class InputRecord(ctypes.Structure):
    _fields_ = [("type", wintypes.WORD), ("event", Event)]


def init_pair(n, text, back):
    pairs[n] = text, back


def color_pair(n):
    return n << 8


def getmouse():
    return mouse


def unget_wch(ch):
    pending.append(ch)


ungetch = unget_wch


def ignore(*args):
    pass


curs_set = use_default_colors = mousemask = mouseinterval = ignore


def style(attr):
    """The escape code for an attribute."""
    text, back = pairs.get(attr >> 8 & 0xff, (-1, -1))
    codes = ["0"]
    if attr & A_BOLD:
        codes.append("1")
    if attr & A_REVERSE:
        codes.append("7")
    if text >= 0:
        codes.append("38;5;%d" % text)
    if back >= 0:
        codes.append("48;5;%d" % back)
    return "\x1b[%sm" % ";".join(codes)


class Screen:
    def __init__(self, console=None):
        self.console = console
        self.wait = -1          # ms, or -1 to wait forever
        self.back = 0
        self.rows = {}          # y -> what to write there
        self.drawn = {}
        self.size = None
        self.buttons = 0
        self.half = ""          # the first half of a character outside the basic plane

    # ---- output -----------------------------------------------------------
    def getmaxyx(self):
        try:
            size = os.get_terminal_size(sys.__stdout__.fileno())
        except OSError:
            return 24, 80
        return size.lines, size.columns

    def keypad(self, on):
        pass

    def timeout(self, ms):
        self.wait = ms

    def bkgd(self, char, attr=0):
        self.back = attr
        self.drawn = {}

    def erase(self):
        self.rows = {}

    def addstr(self, y, x, text, attr=0):
        if not attr >> 8 & 0xff:
            attr |= self.back  # like curses, plain text takes the background's colors
        self.rows[y] = self.rows.get(y, "") + "\x1b[%d;%dH%s%s" % (y + 1, x + 1, style(attr), text)

    def frame(self, size):
        """The escape codes that bring the terminal up to date. Unchanged rows are left alone."""
        out = []
        if size != self.size:
            self.size, self.drawn = size, {}
        for y in range(size[0]):
            row = self.rows.get(y, "")
            if self.drawn.get(y) != row:
                out.append("\x1b[%d;1H%s\x1b[K%s" % (y + 1, style(self.back), row))
                self.drawn[y] = row
        return "".join(out)

    def refresh(self):
        sys.__stdout__.write(self.frame(self.getmaxyx()))
        sys.__stdout__.flush()

    # ---- input ------------------------------------------------------------
    def get_wch(self):
        if pending:
            return pending.pop()
        end = None if self.wait < 0 else time.monotonic() + self.wait / 1000
        while True:
            left = -1 if end is None else max(0, int((end - time.monotonic()) * 1000))
            record = self.console.read(left)
            if record is None:
                raise error("no input")
            key = self.translate(record)
            if key is not None:
                return key

    def translate(self, record):
        """What curses would return for a console event, or None if it is of no interest."""
        global mouse
        if record.type == SIZE_EVENT:
            return KEY_RESIZE
        if record.type == MOUSE_EVENT:
            e = record.event.mouse
            pressed, released = e.buttons & ~self.buttons & 1, self.buttons & ~e.buttons & 1
            self.buttons = e.buttons & 0xffff
            if e.flags & WHEEL:
                button = BUTTON5_PRESSED if e.buttons & 0x80000000 else BUTTON4_PRESSED
            elif pressed:
                button = BUTTON1_PRESSED
            elif released:
                button = BUTTON1_RELEASED
            else:
                return None
            mouse = 0, e.x, e.y, 0, button
            return KEY_MOUSE
        if record.type != KEY_EVENT:
            return None
        e = record.event.key
        if not e.down and not (e.key == ALT and e.char != "\0"):  # a pasted character arrives as Alt going up
            return None
        if e.char == "\0":
            return ARROWS.get(e.key)
        if "\ud800" <= e.char <= "\udbff":
            self.half = e.char
            return None
        char, self.half = self.half + e.char, ""
        if len(char) == 2:
            char = char.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
        char = "\n" if char == "\r" else char
        if e.down and e.key != ALT and (e.control & ALT_MASK) and not (e.control & CTRL_MASK) and len(char) == 1:
            return "\x1b" + char
        return char


class Console:
    def __init__(self):
        k = self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetStdHandle.restype = wintypes.HANDLE
        k.GetStdHandle.argtypes = [wintypes.DWORD]
        k.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.ReadConsoleInputW.argtypes = [wintypes.HANDLE, ctypes.POINTER(InputRecord), wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
        self.input, self.output = (k.GetStdHandle(n & 0xffffffff) for n in (-10, -11))
        self.before = [self.mode(self.input), self.mode(self.output)]
        k.SetConsoleMode(self.input, INPUT_MODE)
        k.SetConsoleMode(self.output, self.before[1] | OUTPUT_MODE)

    def mode(self, handle):
        value = wintypes.DWORD()
        if not self.kernel.GetConsoleMode(handle, ctypes.byref(value)):
            raise error("not a console")
        return value.value

    def read(self, ms):
        """The next console event, or None if none arrives in time."""
        if self.kernel.WaitForSingleObject(self.input, ms & 0xffffffff):
            return None
        record, count = InputRecord(), wintypes.DWORD()
        if not self.kernel.ReadConsoleInputW(self.input, ctypes.byref(record), 1, ctypes.byref(count)):
            raise OSError("can't read from the console")
        return record

    def restore(self):
        self.kernel.SetConsoleMode(self.input, self.before[0])
        self.kernel.SetConsoleMode(self.output, self.before[1])


def wrapper(run):
    console = Console()
    try:
        sys.__stdout__.write("\x1b[?1049h\x1b[?25l")
        return run(Screen(console))
    finally:
        sys.__stdout__.write("\x1b[0m\x1b[?25h\x1b[?1049l")
        sys.__stdout__.flush()
        console.restore()
