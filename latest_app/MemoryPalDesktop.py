import base64
import importlib
import math
import os
import random
import re
import struct
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import zlib
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import ttk
from uuid import uuid4

sys.dont_write_bytecode = True

# Windows and popups never fade: they are laid out and painted while fully
# transparent, then shown in one step (see reveal_window).



# Core behavior now lives in the memorypal package. The desktop file keeps the
# Tkinter screens and event flow, while storage, parsing, models, and planning
# are imported from smaller modules.
from memorypal import paths as app_paths
from memorypal.constants import (
    APP_NAME,
    APP_VERSION,
    BASE_DPI,
    BASE_MIN_WINDOW,
    BASE_WINDOW,
    COLORS,
    DARK_COLORS,
    ICON_TONES,
    LIGHT_COLORS,
    SELF_CHECK_ANSWER,
    TONE_KEYS,
    set_tone,
)
from memorypal.core import (
    answer_assessment,
    clamp,
    comparable_text,
    enable_dpi_awareness,
    extract_document_text,
    hangman_hint,
    mnemonic_sentence,
    normalize_space,
    salient_keywords,
    relative_day,
    split_study_bits,
    today_iso,
)
from memorypal.icon import ensure_icon_file, icon_pixels
from memorypal.models import Card, Capture, FeedbackEntry, iso_day, sample_cards
from memorypal.paths import (
    active_profile_name,
    create_profile,
    delete_profile,
    list_profiles,
    normalize_profile_name,
    rename_profile,
    switch_active_profile_paths,
)
from memorypal import cloud, cloud_config, drive, onboarding, progress, repetition, security, techniques
from memorypal import feedback as feedback_report
from memorypal import iconcache, media
from memorypal import listen, popup_geometry, scrolling, setbuilder, windowtheme, winfullscreen
from memorypal import ai, aiflow, liveaudio, livetutor, puzzles, richtext
from memorypal import desktopnotify, notifications
from memorypal import questions as quiz_questions
from memorypal.speech import Speaker
from memorypal.planning import (
    STUDY_HABIT_OPTIONS,
    TIME_UNIT_OPTIONS,
    TIME_UNIT_ORDER,
    build_multi_day_plan,
    build_study_plan,
    plan_for_today,
    plan_insights,
)
from memorypal.store import MemoryStore, capture_deck, days_until, default_accessibility, exam_countdown, load_items, normalize_accessibility, safe_int


APP_ROOT = Path(__file__).resolve().parent

# Mac people press Command where Windows people press Control, and the Mac
# writes shortcuts as symbols (⌘K) rather than words (Ctrl+K).
IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform.startswith("win")
MOD = "Command" if IS_MAC else "Control"


def shortcut(key):
    """How a Command/Control shortcut is written on this platform: ⌘K or Ctrl+K."""
    return f"\u2318{key}" if IS_MAC else f"Ctrl+{key}"


BACK_SHORTCUT = "\u2318[" if IS_MAC else "Alt+Left"


def platform_text(text):
    """Swap the Windows shortcut names in shared copy for the Mac's."""
    if not IS_MAC:
        return text
    return re.sub(r"Ctrl ?\+ ?([A-Za-z0-9])", lambda match: shortcut(match.group(1).upper()), text)


FILE_MANAGER = "Finder" if IS_MAC else "File Explorer"
# Tk on macOS reports a right-click as Button-2, and Control-click means the same.
CONTEXT_CLICKS = ("<Button-2>", "<Control-Button-1>") if IS_MAC else ("<Button-3>",)


def system_open(target):
    """Open a file, folder or link with its default app. os.startfile is Windows-only."""
    if sys.platform.startswith("win"):
        os.startfile(str(target))
        return
    import subprocess

    subprocess.Popen(["open" if IS_MAC else "xdg-open", str(target)])


def system_reveal(target):
    """Show a file selected in Explorer or Finder."""
    import subprocess

    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer", f"/select,{Path(target)}"])
    elif IS_MAC:
        subprocess.Popen(["open", "-R", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(Path(target).parent)])


def bundled_resource_path(*parts):
    """Find a source or packaged resource without generating it at startup."""
    relative = Path(*parts)
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / relative)
    executable_dir = Path(sys.executable).resolve().parent
    candidates.extend(
        (
            APP_ROOT / relative,
            APP_ROOT.parent / relative,
            executable_dir / relative,
            executable_dir.parent / relative,
        )
    )
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def open_web_page(url):
    import webbrowser

    webbrowser.open(url)


def set_window_redraw(widget, enabled):
    """Suspend/resume painting of a Tk widget's native window (Windows only).

    On resume the window and all its children are invalidated and repainted
    together. Returns True if painting was actually changed.
    """
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = widget.winfo_id()
        user32.SendMessageW(hwnd, 0x000B, 1 if enabled else 0, 0)  # WM_SETREDRAW
        if enabled:
            # RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_UPDATENOW (no RDW_ERASE,
            # which would flash the default brush first).
            user32.RedrawWindow(hwnd, None, None, 0x0001 | 0x0080 | 0x0100)
        return True
    except (AttributeError, OSError, tk.TclError):
        return False


def display_refresh_hz(widget, default=60.0):
    """Refresh rate of the screen showing this window (Windows and Mac; else default).

    Asked fresh each time, since the window can move between a 60Hz and a
    144Hz monitor. Values reported as "hardware default" (0 or 1) or
    anything implausible fall back to the default.
    """
    if IS_MAC:
        hz = _mac_refresh_hz()
        return hz if hz else default
    if not sys.platform.startswith("win"):
        return default
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.GetAncestor(widget.winfo_id(), 2) or widget.winfo_id()  # GA_ROOT
        hz = _monitor_refresh_hz(hwnd)
        if hz:
            return hz
        hdc = user32.GetDC(hwnd)
        if not hdc:
            return default
        try:
            hz = ctypes.windll.gdi32.GetDeviceCaps(hdc, 116)  # VREFRESH
        finally:
            user32.ReleaseDC(hwnd, hdc)
        return float(hz) if 24 <= hz <= 500 else default
    except (AttributeError, OSError, tk.TclError):
        return default


_DEVMODEW = None
_MONITOR_HZ = {}


def _monitor_refresh_hz(hwnd):
    """Refresh rate of the monitor the window is (mostly) on, or None.

    GetDeviceCaps(VREFRESH) on a window's DC answers for the display the
    DC belongs to, which with two screens can be the main one: a window on
    a 144Hz monitor next to a 60Hz main screen was animated at 60. This
    asks the window's own monitor for its current mode instead.
    """
    import ctypes
    from ctypes import wintypes

    global _DEVMODEW
    if _DEVMODEW is None:
        # DEVMODEW, display variant of the union; only dmDisplayFrequency is read.
        fields = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                  ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD), ("dmDriverExtra", wintypes.WORD),
                  ("dmFields", wintypes.DWORD), ("dmPositionX", wintypes.LONG), ("dmPositionY", wintypes.LONG),
                  ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
                  ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
                  ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
                  ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD), ("dmPelsWidth", wintypes.DWORD),
                  ("dmPelsHeight", wintypes.DWORD), ("dmDisplayFlags", wintypes.DWORD),
                  ("dmDisplayFrequency", wintypes.DWORD), ("dmICMMethod", wintypes.DWORD),
                  ("dmICMIntent", wintypes.DWORD), ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
                  ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
                  ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD)]
        _DEVMODEW = type("DEVMODEW", (ctypes.Structure,), {"_fields_": fields})

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

    try:
        user32 = ctypes.windll.user32
        user32.MonitorFromWindow.restype = ctypes.c_void_p
        user32.MonitorFromWindow.argtypes = (ctypes.c_void_p, wintypes.DWORD)
        monitor = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        if not monitor:
            return None
        cached = _MONITOR_HZ.get(monitor)
        if cached and time.perf_counter() - cached[0] < 3.0:
            return cached[1]  # asking the driver can take a few ms; scrolls start often
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info)):
            return None
        mode = _DEVMODEW()
        mode.dmSize = ctypes.sizeof(mode)
        if not user32.EnumDisplaySettingsW(info.szDevice, -1, ctypes.byref(mode)):  # ENUM_CURRENT_SETTINGS
            return None
        hz = int(mode.dmDisplayFrequency)
        result = float(hz) if 24 <= hz <= 500 else None
        _MONITOR_HZ[monitor] = (time.perf_counter(), result)
        return result
    except (AttributeError, OSError, ValueError):
        return None


def _mac_refresh_hz():
    """NSScreen.mainScreen.maximumFramesPerSecond (120 on ProMotion), or None."""
    try:
        import ctypes
        import ctypes.util

        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        ctypes.cdll.LoadLibrary(ctypes.util.find_library("AppKit"))
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        address = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        send_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(address)
        send_bool = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(address)
        send_long = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(address)
        screen = send_id(objc.objc_getClass(b"NSScreen"), objc.sel_registerName(b"mainScreen"))
        selector = objc.sel_registerName(b"maximumFramesPerSecond")
        if not screen or not send_bool(screen, objc.sel_registerName(b"respondsToSelector:"), selector):
            return None
        hz = send_long(screen, selector)
        return float(hz) if 24 <= hz <= 500 else None
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def ms_to_next_vblank():
    """Milliseconds until the screen's next refresh (Windows), or None.

    Scroll steps are timed to start just after a refresh, so each one is
    drawn by the next and a steady scroll moves exactly once per frame.
    Timing steps with plain timers drifted against the refresh, so every
    so often one frame showed two steps and the next none (judder).
    """
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes

        timing = _dwm_timing_info()
        if ctypes.windll.dwmapi.DwmGetCompositionTimingInfo(None, ctypes.byref(timing)) != 0:
            return None
        period = timing.qpcRefreshPeriod
        if period <= 0:
            return None
        now, frequency = ctypes.c_int64(), ctypes.c_int64()
        ctypes.windll.kernel32.QueryPerformanceCounter(ctypes.byref(now))
        ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(frequency))
        ahead = (timing.qpcVBlank - now.value) % period
        return ahead * 1000.0 / frequency.value
    except (AttributeError, OSError, ValueError, ZeroDivisionError):
        return None


_DWM_TIMING_INFO = None


def _dwm_timing_info():
    import ctypes

    global _DWM_TIMING_INFO
    if _DWM_TIMING_INFO is None:
        u32, u64 = ctypes.c_uint32, ctypes.c_uint64
        names = [("cbSize", u32), ("rateRefreshNum", u32), ("rateRefreshDen", u32), ("qpcRefreshPeriod", u64),
                 ("rateComposeNum", u32), ("rateComposeDen", u32), ("qpcVBlank", u64), ("cRefresh", u64),
                 ("cDXRefresh", u32), ("qpcCompose", u64), ("cFrame", u64), ("cDXPresent", u32),
                 ("cRefreshFrame", u64), ("cFrameSubmitted", u64), ("cDXPresentSubmitted", u32),
                 ("cFrameConfirmed", u64), ("cDXPresentConfirmed", u32), ("cRefreshConfirmed", u64),
                 ("cDXRefreshConfirmed", u32), ("cFramesLate", u64), ("cFramesOutstanding", u32),
                 ("cFrameDisplayed", u64), ("qpcFrameDisplayed", u64), ("cRefreshFrameDisplayed", u64),
                 ("cFrameComplete", u64), ("qpcFrameComplete", u64), ("cFramePending", u64),
                 ("qpcFramePending", u64), ("cFramesDisplayed", u64), ("cFramesComplete", u64),
                 ("cFramesPending", u64), ("cFramesAvailable", u64), ("cFramesDropped", u64),
                 ("cFramesMissed", u64), ("cRefreshNextDisplayed", u64), ("cRefreshNextPresented", u64),
                 ("cRefreshesDisplayed", u64), ("cRefreshesPresented", u64), ("cRefreshStarted", u64),
                 ("cPixelsReceived", u64), ("cPixelsDrawn", u64), ("cBuffersEmpty", u64)]
        # dwmapi.h packs its structures to 1 byte.
        _DWM_TIMING_INFO = type("DWM_TIMING_INFO", (ctypes.Structure,), {"_pack_": 1, "_fields_": names})
    info = _DWM_TIMING_INFO()
    info.cbSize = ctypes.sizeof(info)
    return info


def set_fine_timers(enabled):
    """Ask Windows for 1ms timer resolution while an animation runs.

    Windows wakes timers on a ~15.6ms tick by default, so Tk's after(8)
    really waited 16 or 31ms and a scroll glide stepped at an uneven 30-60fps.
    Calls must be paired; returns True if the resolution was changed.
    """
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes

        winmm = ctypes.windll.winmm
        (winmm.timeBeginPeriod if enabled else winmm.timeEndPeriod)(1)
        return True
    except (AttributeError, OSError):
        return False


def current_cursor():
    """The mouse pointer showing now (Windows), to put back with restore_cursor."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32")
        user32.GetCursor.restype = ctypes.c_void_p
        return user32.GetCursor()
    except (AttributeError, OSError):
        return None


def restore_cursor(cursor):
    if not cursor or not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32")
        user32.SetCursor.argtypes = (ctypes.c_void_p,)
        user32.SetCursor.restype = ctypes.c_void_p
        user32.SetCursor(cursor)
    except (AttributeError, OSError):
        pass


def mouse_button_down():
    """True while a mouse button is held anywhere (Windows; elsewhere False)."""
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes

        state = ctypes.windll.user32.GetAsyncKeyState
        return any(state(key) & 0x8000 for key in (0x01, 0x02, 0x04))  # left, right, middle
    except (AttributeError, OSError):
        return False


def flush_pending_paint(widget):
    """Draw queued Expose events now instead of on a later event-loop pass."""
    try:
        import _tkinter

        flags = _tkinter.WINDOW_EVENTS | _tkinter.DONT_WAIT
        handled = 0
        while handled < 500 and widget.tk.dooneevent(flags):
            handled += 1
        widget.update_idletasks()
        return handled
    except (AttributeError, tk.TclError):
        return 0


# Classic Talk-back's offline (System.Speech) recogniser misheard answers too
# often to trust, so classic takes typed answers; the AI tutor listens.
CLASSIC_VOICE_ANSWERS = False

_toplevel_destroy = tk.Toplevel.destroy


def _root_hwnd(widget):
    try:
        import ctypes
        from ctypes import wintypes

        get_ancestor = ctypes.windll.user32.GetAncestor
        get_ancestor.restype = wintypes.HWND
        get_ancestor.argtypes = (wintypes.HWND, ctypes.c_uint)
        return get_ancestor(widget.winfo_id(), 2)  # GA_ROOT
    except (AttributeError, OSError, tk.TclError):
        return None


def _hide_before_destroy(top):
    """Take a closing window off the screen in one step (Windows).

    Tk takes a window down piece by piece: each box, label and button
    inside it is destroyed first, and Windows repaints the gap each one
    leaves while the window is still showing, so some dialogs flashed blank
    as they closed. Like new windows (shown cloaked until drawn), the
    closing one is cloaked first, after its owner has been made the active
    window, so nothing half-taken-down is ever on screen and focus never
    passes through another app.
    """
    if not sys.platform.startswith("win"):
        return
    try:
        if not top.winfo_exists() or not top.winfo_ismapped():
            return
        hwnd = _root_hwnd(top)
        if not hwnd:
            return
        import ctypes

        user32 = ctypes.windll.user32
        owner = top.master.winfo_toplevel() if top.master is not None else None
        owner_hwnd = _root_hwnd(owner) if owner is not None and owner.winfo_exists() and owner.winfo_ismapped() else None
        if owner_hwnd and user32.GetForegroundWindow() == hwnd:
            user32.SetForegroundWindow(owner_hwnd)
        windowtheme.cloak(hwnd, True)
    except (tk.TclError, AttributeError, OSError):
        pass


def _destroy_toplevel(self):
    """Toplevel.destroy that first runs the window's _before_close hook
    (patched on the class, so buttons that kept top.destroy still run it),
    then hides the window whole before Tk takes it apart."""
    hook = getattr(self, "_before_close", None)
    if hook is not None:
        self._before_close = None
        hook()
    _hide_before_destroy(self)
    _toplevel_destroy(self)


tk.Toplevel.destroy = _destroy_toplevel


class FrameClock:
    """One timer for all the app's animations, stepped once per screen refresh.

    Each animation used to keep its own after(16) loop: about 60 steps a
    second at best, whatever the screen (a 144Hz monitor still saw 60),
    and with Windows' default ~15.6ms timer tick often 32. Now every
    running animation is stepped from here, just after each refresh of the
    monitor the window is on, with 1ms timers held only while something
    moves. Animations work from the time passed, not from a count of
    frames, so they take the same time at 60Hz or 144Hz.
    """

    RATE_CHECK_S = 1.0

    def __init__(self, widget):
        self.widget = widget
        self.jobs = {}
        self._after = None
        self._fine = False
        self._frame_ms = 1000.0 / 60
        self._rate_checked = 0.0
        self._last_tick = 0.0

    @classmethod
    def of(cls, widget):
        root = widget._root()
        clock = getattr(root, "_memorypal_frame_clock", None)
        if clock is None:
            clock = cls(root)
            root._memorypal_frame_clock = clock
        return clock

    @property
    def frame_ms(self):
        now = time.perf_counter()
        if now - self._rate_checked > self.RATE_CHECK_S:
            self._rate_checked = now
            self._frame_ms = 1000.0 / display_refresh_hz(self.widget)
        return self._frame_ms

    def add(self, key, step):
        """Run step(now) every frame until it returns False (or remove(key))."""
        self.jobs[key] = step
        if self._after is None:
            if not self._fine:
                self._fine = set_fine_timers(True)
            try:
                self._after = self.widget.after(1, self._tick)
            except tk.TclError:
                self._after = None

    def remove(self, key):
        self.jobs.pop(key, None)

    def running(self, key):
        return key in self.jobs

    def _next_wait(self, began):
        frame = self.frame_ms
        spent = (time.perf_counter() - began) * 1000
        ahead = ms_to_next_vblank()
        if ahead is None or spent > frame * 0.85:
            return max(1, round(frame - spent))
        if ahead < frame * 0.3 and spent < frame * 0.3:
            # The refresh is only just ahead and we stepped only just after
            # the last one: step after the one after it instead of twice in
            # one frame.
            ahead += frame
        return max(1, int(ahead) + 1)

    def _tick(self):
        self._after = None
        now = time.perf_counter()
        self._last_tick = now
        for key, step in list(self.jobs.items()):
            try:
                keep = step(now)
            except tk.TclError:
                keep = False
            if not keep and self.jobs.get(key) is step:
                del self.jobs[key]
        if self.jobs:
            try:
                self._after = self.widget.after(self._next_wait(now), self._tick)
                return
            except tk.TclError:
                self.jobs.clear()
        if self._fine:
            set_fine_timers(False)
            self._fine = False


class SweepBar(tk.Canvas):
    """A "working on it" bar whose stripe always travels one way: it slides
    in from the left, runs off the right edge, and comes round again (like
    the Windows and web loading bars), instead of ttk's indeterminate bar,
    which bounces back and forth."""

    def __init__(self, master, width, height, track, fill, bg, **options):
        super().__init__(master, width=width, height=height, bg=bg, bd=0, highlightthickness=0, **options)
        self._bar_w, self._bar_h = width, height
        self._track = self.create_rectangle(0, 0, width, height, fill=track, outline="")
        self._stripe = self.create_rectangle(0, 0, 0, height, fill=fill, outline="")
        self._timer = None
        self._started = 0.0

    PERIOD = 1.4  # seconds for one pass, including a short pause off screen

    def start(self, _interval=None):
        if self._timer is None:
            self._started = time.perf_counter()
            self._timer = ("sweep", id(self))
            FrameClock.of(self).add(self._timer, self._step)

    def stop(self):
        if self._timer is not None:
            FrameClock.of(self).remove(self._timer)
            self._timer = None
        try:
            self.coords(self._stripe, 0, 0, 0, self._bar_h)
        except tk.TclError:
            pass

    def destroy(self):
        if self._timer is not None:
            FrameClock.of(self).remove(self._timer)
            self._timer = None
        super().destroy()

    def _step(self, now=None):
        if not self.winfo_exists():
            self._timer = None
            return False
        try:
            phase = (((now or time.perf_counter()) - self._started) / self.PERIOD) % 1.0
            # Ease in and out so it gathers speed across the middle; the last
            # 15% of each pass it is off the right edge, then re-enters left.
            travel = min(1.0, phase / 0.85)
            eased = travel * travel * (3 - 2 * travel)
            stripe = self._bar_w * 0.35
            left = -stripe + eased * (self._bar_w + stripe)
            self.coords(self._stripe, max(0, left), 0, min(self._bar_w, left + stripe), self._bar_h)
            return True
        except tk.TclError:
            self._timer = None
            return False


class FormMessage(tk.Label):
    """A form's error or progress line that takes no room while it's empty.

    An always-packed empty label left a blank band under the fields of
    every dialog. This one packs itself in place when it gets text (and
    grows its window to fit), and leaves again when the text is cleared.
    """

    def __init__(self, master, after=None, pady=(0, 0), **options):
        super().__init__(master, **options)
        self._after_widget = after
        self._pady = pady

    def configure(self, cnf=None, **kw):
        result = super().configure(cnf, **kw)
        if "text" in kw or (isinstance(cnf, dict) and "text" in cnf):
            self._place()
        return result

    config = configure

    def _place(self):
        try:
            if not str(self.cget("text")):
                self.pack_forget()
                return
            if not self.winfo_manager():
                options = {"fill": "x", "pady": self._pady}
                if self._after_widget is not None and self._after_widget.winfo_exists():
                    options["after"] = self._after_widget
                self.pack(**options)
            # Refit on every change, not only the first: "Working…" takes one
            # line, and the error that replaces it can take two, which cut
            # off the links under it ("Forgot your password?").
            self.after_idle(self._fit_window)
        except tk.TclError:
            pass

    def _fit_window(self):
        try:
            top = self.winfo_toplevel()
            top.update_idletasks()  # let the new request reach the window
            wanted = top.winfo_reqheight()
            limit = top.winfo_screenheight() - 80
            if wanted > top.winfo_height():
                top.geometry(f"{top.winfo_width()}x{min(wanted, limit)}")
        except tk.TclError:
            pass


class FieldText(tk.Text):
    """A text box inside a rounded field frame (MemoryPalApp.text_box).

    Callers place and remove it like any widget; that is passed on to the
    frame, which draws the rounded edge and the focus ring around the text.
    """

    def __init__(self, field, **options):
        super().__init__(field, **options)
        self.field = field

    def pack_configure(self, *args, **kwargs):
        self.field.pack_configure(*args, **kwargs)

    def grid_configure(self, *args, **kwargs):
        self.field.grid_configure(*args, **kwargs)

    def place_configure(self, *args, **kwargs):
        self.field.place_configure(*args, **kwargs)

    def pack_forget(self):
        self.field.pack_forget()

    def grid_forget(self):
        self.field.grid_forget()

    def grid_remove(self):
        self.field.grid_remove()

    def place_forget(self):
        self.field.place_forget()

    pack = pack_configure
    grid = grid_configure
    place = place_configure
    forget = pack_forget

    def destroy(self):
        field, self.field = self.field, None
        super().destroy()
        if field is not None:
            try:
                field.destroy()
            except tk.TclError:
                pass


class ScrollFrame(ttk.Frame):
    """Stable, clipped scrolling surface.

    The viewport never moves or resizes while its contents scroll.  The canvas
    owns the scroll coordinate and the content frame is only a canvas window.
    This avoids the old feedback loop where changing the content position
    changed the measured scroll region, which in turn moved the content again.
    """

    FRAME_MS = 1000 / 60  # wheel glide pacing until the screen's own rate is known
    # When any page last got wheel or trackpad input; background work waits
    # for scrolling to stop so it never costs a frame mid-glide.
    last_wheel_time = 0.0

    def __init__(self, parent, horizontal=False, min_width=0, bottom_padding=None):
        super().__init__(parent)
        self.horizontal = horizontal
        self.min_width = int(min_width or 0)
        root = parent.winfo_toplevel()
        scale = getattr(root, "ui_scale", 1.0)
        self.bottom_padding = max(12, int(round((bottom_padding if bottom_padding is not None else 18) * scale)))
        self._region_after = None
        self._destroyed = False
        self._wheel_remainder_y = 0.0
        self._wheel_remainder_x = 0.0
        self._wheel_step_px = max(36, int(round(72 * scale)))
        self._window_id = None
        self._updating_width = False
        self._wheel_bind_ids = []
        self._settle_after = None
        self._settle_attempts = 0
        self._last_content_h = None
        self._last_inner_size = None
        self._pending_drag = {}
        self._drag_after = None
        self._wheel_pending = {}
        self._wheel_targets = {}
        self._glide_last = {}
        self._wheel_after = None
        self._presenting = False
        self._glide_time = None
        self._fine_timers = False
        self._frame_ms = self.FRAME_MS
        self._last_step = 0.0
        self._step_cost = None  # recent milliseconds one scroll step takes to draw
        self._idle_after = None
        self._touchpad_time = -1.0
        self._last_wheel_event = 0.0
        self._glide_tau = {}

        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        self.viewport = tk.Canvas(
            self, bg=COLORS["bg"], highlightthickness=0, bd=0,
            relief="flat", takefocus=0,
        )
        # Keep the scrollbar compact and inside this frame's exact grid cell.
        self.scrollbar = ttk.Scrollbar(
            self, orient="vertical", command=self._scrollbar_yview, style="Vertical.TScrollbar"
        )
        self.x_scrollbar = (
            ttk.Scrollbar(
                self, orient="horizontal", command=self._scrollbar_xview, style="Horizontal.TScrollbar"
            )
            if horizontal else None
        )

        # A classic Tk frame, not ttk: a ttk widget redraws itself by
        # painting its whole size into an off-screen bitmap and copying all
        # of it back, for any exposed strip. This frame is as tall as the
        # page, so each scroll step built and copied a page-sized bitmap
        # (the cost grew with page length: the choppy Progress and Library
        # pages). tk.Frame fills only what the system asks it to repaint.
        self.inner = tk.Frame(self.viewport, bg=COLORS["bg"], bd=0, highlightthickness=0)
        self._window_id = self.viewport.create_window(0, 0, window=self.inner, anchor="nw")

        self.viewport.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        if self.x_scrollbar is not None:
            self.x_scrollbar.grid(row=1, column=0, sticky="ew")

        self.inner.bind("<Configure>", self._content_configured, add="+")
        self.viewport.bind("<Configure>", self._viewport_configured, add="+")
        for widget in (self.viewport, self.inner):
            widget.bind("<Enter>", self._activate_wheel, add="+")
        self.viewport.bind("<Prior>", lambda _e: self._scroll_pages(-1))
        self.viewport.bind("<Next>", lambda _e: self._scroll_pages(1))
        self.viewport.bind("<Home>", lambda _e: self._scroll_to(0.0))
        self.viewport.bind("<End>", lambda _e: self._scroll_to(1.0))
        self.after_idle(self.refresh_scrollregion)

    def _content_configured(self, event=None):
        # Scrolling moves the content window, which also fires <Configure>.
        # Only a size change needs the scroll region re-measured; doing it on
        # every scroll step forced a full relayout mid-drag and caused tearing.
        size = (event.width, event.height) if event is not None else None
        if size is not None and size == self._last_inner_size:
            return
        self._last_inner_size = size
        self.queue_scrollregion_update()

    def _viewport_configured(self, event):
        if self._window_id is None or self._updating_width:
            return
        if not self.horizontal:
            self._updating_width = True
            try:
                self.viewport.itemconfigure(self._window_id, width=max(1, event.width))
            finally:
                self._updating_width = False
        self.queue_scrollregion_update()

    def queue_scrollregion_update(self):
        if self._region_after is not None or self._destroyed:
            return
        try:
            self._region_after = self.after_idle(self.refresh_scrollregion)
        except tk.TclError:
            self._region_after = None

    def refresh_scrollregion(self):
        self._region_after = None
        if self._destroyed:
            return
        try:
            # Measure the actual requested height of the inner frame.  Canvas
            # window bboxes can lag one geometry pass behind on pages containing
            # wrapped labels, which was the reason some pages stopped short.
            self.update_idletasks()
            bbox = self.viewport.bbox(self._window_id)
            vw = max(1, self.viewport.winfo_width())
            vh = max(1, self.viewport.winfo_height())
            req_w = max(1, self.inner.winfo_reqwidth())
            req_h = max(1, self.inner.winfo_reqheight())
            actual_h = max(1, self.inner.winfo_height())
            if bbox:
                bbox_w = max(1, int(bbox[2] - bbox[0]))
                bbox_h = max(1, int(bbox[3] - bbox[1]))
            else:
                bbox_w = bbox_h = 1
            content_w = max(vw, req_w, bbox_w)
            content_h = max(vh, req_h, actual_h, bbox_h) + self.bottom_padding
            if not self.horizontal:
                content_w = vw
            else:
                content_w = max(content_w, self.min_width)

            self.viewport.configure(scrollregion=(0, 0, int(content_w), int(content_h)))
            self._sync_scrollbars()

            # Wrapped text and some ttk widgets can settle across more than
            # one geometry pass on content-heavy pages (dashboard, stats,
            # library). A single fixed-delay check can land before a page
            # like that has finished growing, which is what silently
            # trimmed the bottom of the scroll range. Keep re-checking on a
            # short schedule as long as the measured height is still
            # growing, and stop once it holds steady (or after a capped
            # number of attempts, so a genuinely still-changing page can't
            # loop forever).
            previous = self._last_content_h
            self._last_content_h = content_h
            if previous is None or content_h > previous + 1:
                if self._settle_after is None and self._settle_attempts < 8:
                    self._settle_attempts += 1
                    self._settle_after = self.after(45, self._settle_scrollregion)
            else:
                self._settle_attempts = 0
        except tk.TclError:
            pass

    def _settle_scrollregion(self):
        self._settle_after = None
        if self._destroyed:
            return
        self.refresh_scrollregion()

    def _activate_wheel(self, _event=None):
        if self._destroyed or self._wheel_bind_ids:
            return
        try:
            root = self.winfo_toplevel()
            self._wheel_bind_ids = [
                root.bind_all("<MouseWheel>", self._wheel, add="+"),
                root.bind_all("<Button-4>", self._wheel, add="+"),
                root.bind_all("<Button-5>", self._wheel, add="+"),
            ]
        except tk.TclError:
            self._wheel_bind_ids = []

    def _nearest_scrollframe_under_pointer(self, event):
        try:
            widget = self.winfo_containing(event.x_root, event.y_root)
        except tk.TclError:
            return None
        while widget is not None:
            if widget is self or isinstance(widget, ScrollFrame):
                return widget
            widget = getattr(widget, "master", None)
        return None

    def _wheel(self, event):
        if self._destroyed or self._nearest_scrollframe_under_pointer(event) is not self:
            return None
        if self._inner_box_scrolls(event.widget):
            return None  # a text box or list with its own scrollbar scrolls alone
        # Wheel notches glide (eased over ~160ms, extra notches push the same
        # glide further); touchpad deltas are followed 1:1, since the system
        # has already smoothed them. See memorypal/scrolling.py.
        number = getattr(event, "num", None)
        button = number if number in (4, 5) else None
        delta = float(getattr(event, "delta", 0) or 0)
        now = time.perf_counter()
        gap, self._last_wheel_event = now - self._last_wheel_event, now
        if scrolling.is_touchpad_delta(delta, IS_MAC, button):
            self._touchpad_time = now
        root = self.winfo_toplevel()
        pixels, tau = scrolling.wheel_motion(
            delta, self._wheel_step_px, mac=IS_MAC, button=button, gap_s=gap,
            since_touchpad_s=now - self._touchpad_time,
            reduce_motion=bool(getattr(root, "accessibility", {}).get("reduce_motion")),
        )
        if not pixels:
            return "break"
        self._close_dropdown_here()
        axis = "x" if self.horizontal and getattr(event, "state", 0) & 0x0001 else "y"
        if tau <= 0:
            self._direct_scroll(pixels, axis=axis)
        else:
            self._queue_wheel(pixels, axis=axis, tau=tau)
        return "break"

    def _close_dropdown_here(self):
        """Close an open dropdown list whose field is on this page, before
        the page moves.

        The list is its own window, so it can't move with the page. It used
        to be closed by a check that ran every 80ms, so on a quick wheel
        notch the page (and the field) slid away for a few frames while the
        list stayed put, then it vanished. Closing it here, on the first
        wheel event and before any scroll step, makes it go at once.
        """
        try:
            root = self._root()
        except (tk.TclError, AttributeError):
            return
        anchor = getattr(root, "_dropdown_anchor", None)
        if getattr(root, "_dropdown", None) is None or anchor is None:
            return
        if str(anchor).startswith(str(self) + "."):
            root.close_dropdown()

    @staticmethod
    def _inner_box_scrolls(widget):
        if not isinstance(widget, (tk.Text, tk.Listbox)):
            return False
        try:
            first, last = widget.yview()
        except (tk.TclError, ValueError):
            return False
        return first > 0.0 or last < 1.0

    def _mac_wheel(self, event):
        """Mac wheels and trackpads send small deltas (about 1 per notch) many
        times a second, already eased by macOS, so they move the page directly
        instead of being counted in Windows' 120-per-notch units."""
        delta = float(getattr(event, "delta", 0) or 0)
        if not delta or abs(delta) >= 120:
            return False
        axis = "x" if self.horizontal and getattr(event, "state", 0) & 0x0001 else "y"
        self._direct_scroll(-delta * self._wheel_step_px / 7, axis)
        return True

    def _direct_scroll(self, pixels, axis="y"):
        """Move with the fingers, 1:1, once per screen refresh.

        Touchpads already ease and coast in the operating system, so easing
        them again made the page lag behind the fingers. Every delta that
        arrives within one frame is summed and drawn in that frame's step.
        """
        ScrollFrame.last_wheel_time = time.perf_counter()
        self._wheel_pending[axis] = self._wheel_pending.get(axis, 0) + pixels
        self._request_frame()

    def _queue_wheel(self, pixels, axis="y", tau=scrolling.NOTCH_TAU_MS):
        # A fast wheel spin delivers many events per frame; moving and
        # repainting for each one outruns the embedded widgets and tears.
        # Sum the distance and apply it once per screen refresh. Timers still
        # fire while input events stream in; idle callbacks (and Tk's
        # repaints) don't.
        root = self.winfo_toplevel()
        if getattr(root, "accessibility", {}).get("reduce_motion"):
            self._direct_scroll(pixels, axis)
            return
        ScrollFrame.last_wheel_time = time.perf_counter()
        # Otherwise glide: each notch moves the target, and every frame covers
        # part of the remaining distance, so a notch eases in over a few
        # frames instead of jumping, and a fast spin becomes one smooth glide.
        position = self._scroll_position(axis)
        if position is None:
            return
        current, maximum = position
        base = self._wheel_targets.get(axis, current)
        self._wheel_targets[axis] = scrolling.clamp_target(base, pixels, maximum)
        self._glide_tau[axis] = tau
        self._request_frame()

    def _request_frame(self):
        if self._wheel_after is not None or self._destroyed:
            return
        if self._idle_after is not None:
            self.after_cancel(self._idle_after)
            self._idle_after = None
        if not self._fine_timers:
            self._fine_timers = set_fine_timers(True)
        if self._glide_time is None or time.perf_counter() - self._last_step > self._frame_ms / 1000.0:
            # Nothing drawn in the last frame: respond to the fingers at once.
            wait = 1
        else:
            wait = self._frame_wait()
        self._wheel_after = self.after(wait, self._scroll_step)

    def _frame_wait(self):
        """Milliseconds to wait so the next step starts just after a refresh.

        A page that takes longer than one refresh to draw used to step "as
        soon as it could", so its steps landed on uneven refreshes (two in
        one, none in the next): that reads as judder, worst on 120-165Hz
        screens and on long pages. Instead it steps on every second (or
        third) refresh on fast screens (see scrolling.frames_per_step); the
        glide is timed, so each step simply moves further and stays even.
        """
        frame = self._frame_ms
        spent = (time.perf_counter() - self._last_step) * 1000
        every = scrolling.frames_per_step(self._step_cost, frame)
        ahead = ms_to_next_vblank()
        if every == 1:
            if ahead is None or spent > frame * 0.85:
                # No refresh timing, or this page takes about a frame to
                # draw: waiting for the next refresh would halve the rate.
                return max(1, round(frame - spent))
            # Starting right after the refresh leaves the whole frame for drawing.
            return max(1, int(ahead) + 1)
        due = every * frame - spent
        wait = (ahead if ahead is not None else 0) + 1
        while wait < due - frame * 0.5:
            wait += frame
        return max(1, int(wait))

    def _flush_wheel(self):
        self._scroll_step()

    def _scroll_position(self, axis):
        """(current offset, largest offset) in pixels, or None if unknown."""
        try:
            region = self.viewport.cget("scrollregion").split()
            if len(region) < 4:
                return None
            total = float(region[3] if axis == "y" else region[2])
            visible = float(self.viewport.winfo_height() if axis == "y" else self.viewport.winfo_width())
            first, _last = self.viewport.yview() if axis == "y" else self.viewport.xview()
            return first * total, max(0.0, total - visible)
        except (tk.TclError, ValueError, TypeError):
            return None

    def _glide_wheel(self):
        self._scroll_step()

    def _scroll_step(self):
        """One frame of scrolling: direct (touchpad) moves plus wheel glides."""
        self._wheel_after = None
        if self._destroyed:
            return
        now = time.perf_counter()
        if self._glide_time is None:
            # Scrolling starts: step at the refresh rate of the screen it's on.
            self._frame_ms = 1000.0 / display_refresh_hz(self)
        # Milliseconds since the last step (one frame for the first),
        # capped so a stall doesn't turn into a jump.
        elapsed = self._frame_ms if self._glide_time is None else min(50.0, max(1.0, (now - self._glide_time) * 1000))
        self._glide_time = now
        moves, self._wheel_pending = self._wheel_pending, {}
        for axis, pixels in moves.items():
            if axis in self._wheel_targets:
                # Fingers on the pad take over from a wheel glide.
                self._wheel_targets.pop(axis, None)
                self._glide_last.pop(axis, None)
        for axis, target in list(self._wheel_targets.items()):
            position = self._scroll_position(axis)
            if position is None:
                self._wheel_targets.pop(axis, None)
                continue
            current, _maximum = position
            remaining = target - current
            stalled = abs(current - self._glide_last.get(axis, current + 99)) < 0.5
            self._glide_last[axis] = current
            if stalled:
                # The page couldn't move (it shrank, or hit an edge): stop.
                step, done = 0, True
            else:
                # An exponential ease-out measured in time, not frames, so a
                # notch takes the same ~160ms at 60Hz or 144Hz; it lands on
                # the exact pixel instead of snapping the last few at once.
                step, done = scrolling.glide_step(remaining, elapsed, self._glide_tau.get(axis, scrolling.NOTCH_TAU_MS))
            if done:
                self._wheel_targets.pop(axis, None)
                self._glide_last.pop(axis, None)
                self._glide_tau.pop(axis, None)
            moves[axis] = moves.get(axis, 0) + step
        drew = False
        for axis, pixels in moves.items():
            if pixels:
                self._scroll_pixels(pixels, axis=axis)
                drew = True
        if drew:
            cost = (time.perf_counter() - now) * 1000
            self._step_cost = cost if self._step_cost is None else self._step_cost * 0.75 + cost * 0.25
        self._last_step = now
        if self._wheel_targets and not self._destroyed:
            self._wheel_after = self.after(self._frame_wait(), self._scroll_step)
        elif not self._destroyed:
            # Touchpad deltas keep arriving between frames; stay on the
            # frame clock until they've stopped for a moment.
            self._idle_after = self.after(250, self._end_glide_timing)

    def _end_glide_timing(self):
        self._idle_after = None
        self._glide_time = None
        if self._fine_timers:
            set_fine_timers(False)
            self._fine_timers = False

    def _stop_glide(self):
        """A scrollbar drag, page key or jump takes over from a wheel glide."""
        self._wheel_targets.clear()
        self._glide_last.clear()
        if self._idle_after is not None:
            self.after_cancel(self._idle_after)
        self._end_glide_timing()

    def _wheel_units(self, event, axis="y"):
        number = getattr(event, "num", None)
        if number == 4:
            return -1
        if number == 5:
            return 1
        delta = float(getattr(event, "delta", 0) or 0)
        if not delta:
            return 0
        remainder_name = "_wheel_remainder_x" if axis == "x" else "_wheel_remainder_y"
        remainder = getattr(self, remainder_name) + delta
        units = int(-remainder / 120.0)
        setattr(self, remainder_name, remainder + units * 120.0)
        return units

    def _scroll_pixels(self, pixels, axis="y"):
        try:
            region = self.viewport.cget("scrollregion").split()
            if len(region) < 4:
                return
            total = float(region[3] if axis == "y" else region[2])
            visible = float(self.viewport.winfo_height() if axis == "y" else self.viewport.winfo_width())
            maximum = max(0.0, total - visible)
            first, _last = self.viewport.yview() if axis == "y" else self.viewport.xview()
            # yview/xview fractions are relative to the full scroll region.
            current = first * total
            target = max(0.0, min(maximum, current + float(pixels)))
            fraction = 0.0 if total <= 0 else target / total
            mover = self.viewport.yview_moveto if axis == "y" else self.viewport.xview_moveto
            self._present(lambda: mover(fraction), distance=abs(target - current))
        except (tk.TclError, ValueError, TypeError):
            pass

    def _present(self, move, distance=None):
        """Apply a scroll move and paint the result before the next one.

        Tk only repaints from idle callbacks, which never run while a
        scrollbar drag streams motion events, so Windows kept shifting stale
        pixels and the page smeared into overlapping ghosts. Each move now
        runs from a timer and immediately draws the newly exposed area.
        Moves are never nested: one requested while painting runs as its own
        frame afterwards.
        """
        if self._presenting:
            # On the window, not this frame (see present_dialog), and only
            # while the frame is still there.
            self.winfo_toplevel().after(1, lambda: None if self._destroyed else self._present(move, distance))
            return
        self._presenting = True
        self._close_dropdown_here()
        try:
            move()
            self._sync_scrollbars()
            self.viewport.update_idletasks()
            flush_pending_paint(self.viewport)
        finally:
            self._presenting = False

    def _scrollbar_yview(self, *args):
        self._scrollbar_view("y", args)

    def _scrollbar_xview(self, *args):
        if self.x_scrollbar is None:
            return
        self._scrollbar_view("x", args)

    def _scrollbar_view(self, axis, args):
        # Thumb drags send a "moveto" per mouse event, far faster than the
        # embedded widgets can repaint, so half-drawn frames tear and overlap.
        # Keep only the latest drag position and apply it on a timer, which
        # still fires during a continuous drag (idle callbacks, including
        # Tk's own repaints, are starved until the mouse stops). Arrow/trough clicks are
        # relative steps and apply immediately.
        self._stop_glide()
        if args and args[0] == "moveto":
            self._pending_drag[axis] = args
            if self._drag_after is None and not self._destroyed:
                self._drag_after = self.after(1, self._flush_scrollbar_drag)
            return
        try:
            self._present(lambda: (self.viewport.yview if axis == "y" else self.viewport.xview)(*args))
        except tk.TclError:
            pass

    def _flush_scrollbar_drag(self):
        self._drag_after = None
        pending, self._pending_drag = self._pending_drag, {}
        if self._destroyed or not pending:
            return

        def move():
            for axis, args in pending.items():
                (self.viewport.yview if axis == "y" else self.viewport.xview)(*args)

        distance = None
        try:
            region = self.viewport.cget("scrollregion").split()
            args = pending.get("y")
            if args is not None and len(args) >= 2 and len(region) >= 4 and len(pending) == 1:
                total = float(region[3])
                distance = abs(float(args[1]) - self.viewport.yview()[0]) * total
        except (tk.TclError, ValueError, TypeError):
            distance = None
        try:
            self._present(move, distance)
        except tk.TclError:
            pass

    def _sync_scrollbars(self):
        try:
            self.scrollbar.set(*self.viewport.yview())
            if self.x_scrollbar is not None:
                self.x_scrollbar.set(*self.viewport.xview())
        except tk.TclError:
            pass

    def begin_scrollbar_drag(self, axis):
        pass

    def commit_scrollbar_drag(self, axis):
        self._sync_scrollbars()

    def preview_scrollbar_drag(self, fraction, axis):
        try:
            fraction = max(0.0, min(1.0, float(fraction)))
            self._close_dropdown_here()
            if axis == "x" and self.x_scrollbar is not None:
                self.viewport.xview_moveto(fraction)
            elif axis == "y":
                self.viewport.yview_moveto(fraction)
            self._sync_scrollbars()
        except (tk.TclError, ValueError, TypeError):
            pass

    def handle_scrollbar(self, args, axis="y"):
        if not args:
            return
        self._close_dropdown_here()
        try:
            if axis == "y":
                self.viewport.yview(*args)
            elif self.x_scrollbar is not None:
                self.viewport.xview(*args)
            self._sync_scrollbars()
        except tk.TclError:
            pass

    def scroll_by(self, dx=0, dy=0):
        if dy:
            self._scroll_pixels(dy, "y")
        if dx:
            self._scroll_pixels(dx, "x")

    def _scroll_pages(self, direction):
        self._stop_glide()
        try:
            self._present(lambda: self.viewport.yview_scroll(direction, "pages"))
        except tk.TclError:
            pass
        return "break"

    def _scroll_to(self, position):
        self._stop_glide()
        try:
            self._present(lambda: self.viewport.yview_moveto(max(0.0, min(1.0, float(position)))))
        except tk.TclError:
            pass
        return "break"

    def max_y_offset(self):
        try:
            region = self.viewport.cget("scrollregion").split()
            return max(0.0, float(region[3]) - self.viewport.winfo_height()) if len(region) >= 4 else 0.0
        except (tk.TclError, ValueError, TypeError):
            return 0.0

    def max_x_offset(self):
        try:
            region = self.viewport.cget("scrollregion").split()
            return max(0.0, float(region[2]) - self.viewport.winfo_width()) if len(region) >= 4 else 0.0
        except (tk.TclError, ValueError, TypeError):
            return 0.0

    def scroll_to_offsets(self, x=None, y=None, sync=True):
        try:
            # xview/yview_moveto take a fraction of the whole scroll region.
            region = self.viewport.cget("scrollregion").split()
            if x is not None and len(region) >= 4 and float(region[2]) > 0:
                self.viewport.xview_moveto(max(0.0, min(float(x), self.max_x_offset())) / float(region[2]))
            if y is not None and len(region) >= 4 and float(region[3]) > 0:
                self.viewport.yview_moveto(max(0.0, min(float(y), self.max_y_offset())) / float(region[3]))
            if sync:
                self._sync_scrollbars()
        except (tk.TclError, ValueError, TypeError):
            pass

    def destroy(self):
        self._destroyed = True
        if self._idle_after is not None:
            try:
                self.after_cancel(self._idle_after)
            except tk.TclError:
                pass
        self._end_glide_timing()
        try:
            if self._region_after is not None:
                self.after_cancel(self._region_after)
            if self._settle_after is not None:
                self.after_cancel(self._settle_after)
            if self._drag_after is not None:
                self.after_cancel(self._drag_after)
            if self._wheel_after is not None:
                self.after_cancel(self._wheel_after)
            root = self.winfo_toplevel()
            for bind_id, sequence in zip(self._wheel_bind_ids, ("<MouseWheel>", "<Button-4>", "<Button-5>")):
                # unbind_all() can't target one callback and would drop every
                # other ScrollFrame's wheel handler, so strip just this one
                # from the shared "all" binding script.
                try:
                    script = str(root.tk.call("bind", "all", sequence))
                    kept = "\n".join(line for line in script.split("\n") if bind_id not in line)
                    root.tk.call("bind", "all", sequence, kept)
                    root.deletecommand(bind_id)
                except tk.TclError:
                    pass
        except tk.TclError:
            pass
        self._wheel_bind_ids = []
        super().destroy()


class Tooltip:
    def __init__(self, widget, text, delay=550):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.after_id = None
        self.tip = None
        widget._memorypal_tooltip = self
        widget.bind("<Enter>", self.schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")

    def schedule(self, _event=None):
        self.cancel()
        self.after_id = self.widget.after(self.delay, self.show)

    def cancel(self):
        if self.after_id:
            self.widget.after_cancel(self.after_id)
            self.after_id = None

    def _px(self, value):
        root = self.widget._root()
        return root.px(value) if hasattr(root, "px") else value

    @staticmethod
    def tidy(text):
        """A short one-line tip reads as a label, without a full stop, as
        system tooltips do; longer explanations keep theirs."""
        text = str(text).strip()
        if len(text) <= 72 and text.endswith(".") and text.count(". ") == 0 and not text.endswith(".."):
            return text[:-1]
        return text

    def show(self):
        if self.tip or not self.text:
            return
        root = self.widget._root()
        if getattr(root, "_dropdown", None) is not None:
            return  # a tip over an open list would cover it
        self.tip = tk.Toplevel(self.widget)
        self.tip.withdraw()
        self.tip.wm_overrideredirect(True)
        try:
            self.tip.attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        # Small and quiet like the system's own tips: caption-size text on a
        # raised surface with a hairline edge (Windows 11 rounds it below).
        self.tip.configure(bg=COLORS["surface_soft"], highlightthickness=1, highlightbackground=COLORS["line"])
        label = tk.Label(
            self.tip,
            text=self.tidy(self.text),
            bg=COLORS["surface_soft"],
            fg=COLORS["ink"],
            padx=self._px(9),
            pady=self._px(5),
            justify="left",
            wraplength=self._px(300),
            font=root.font("Segoe UI", 10) if hasattr(root, "font") else ("Segoe UI", 10),
        )
        label.pack()
        # Under the pointer, as system tips are; flipped above or shifted
        # left when it would run off the screen edge.
        self.tip.update_idletasks()
        width, height = self.tip.winfo_reqwidth(), self.tip.winfo_reqheight()
        try:
            pointer_x = self.widget.winfo_pointerx()
        except tk.TclError:
            pointer_x = self.widget.winfo_rootx()
        top = self.widget.winfo_rooty()
        anchor = (pointer_x - self._px(4), top, pointer_x - self._px(4), top + self.widget.winfo_height())
        screen = (0, 0, self.widget.winfo_screenwidth(), self.widget.winfo_screenheight())
        x, y, width, height = popup_geometry.fit_popup_rect(width, height, anchor, screen, gap=self._px(6), margin=self._px(8))
        self.tip.wm_geometry(f"+{x}+{y}")
        self.tip.deiconify()
        try:
            if hasattr(root, "window_handle") and windowtheme.round_popup(root.window_handle(self.tip), COLORS["line"], small=True):
                self.tip.configure(highlightthickness=0)
            self.tip.update_idletasks()
            self.tip.attributes("-alpha", 1.0)
        except tk.TclError:
            pass

    def hide(self, _event=None):
        self.cancel()
        if self.tip:
            self.tip.destroy()
            self.tip = None


class MemoryPalApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.withdraw()
        self.resizable(True, True)
        try:
            self.attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        self.dpi_scale, self.size_scale = self._display_scales()
        self.base_ui_scale = clamp(max(self.dpi_scale, self.size_scale), 0.95, 1.35)
        self.base_font_scale = clamp(self.size_scale, 0.96, 1.12)
        self.ui_scale = self.base_ui_scale
        self.font_scale = self.base_font_scale
        try:
            self.tk.call("tk", "scaling", clamp(self.dpi_scale * BASE_DPI / 72, 1.0, 2.4))
        except tk.TclError:
            pass
        self.theme = "dark"
        self.store = MemoryStore()
        self.init_cloud()
        self.accessibility = normalize_accessibility(self.store.accessibility)
        self.apply_accessibility_preferences()
        self.current_view = "dashboard"
        self.current_review = None
        self.quiz = {}
        self.quiz_mode = "self"
        self.ai_job = None
        self.ai_notes = None
        self.sequence = ""
        self.review_card = None
        self.return_view = "study"
        self.review_context = "study"
        self.review_mode = "due"
        self.review_deck = None
        self.review_ids = []
        self.review_total = 0
        self.pending_media = {"text_file": "", "image": "", "audio": "", "video": ""}
        self.route_token = 0
        self.media_images = []
        self.view_drafts = {}
        self.draft_savers = {}
        self.deck_filter = None
        self._hotkeys_bound = False
        self.is_fullscreen = False
        self.page_transition_image = None
        self.page_transition_canvas = None
        self.page_transition_photo = None
        self.root_cover = None
        self.logo_photo_cache = {}
        self.shape_photo_cache = {}
        self.logo_source_path = bundled_resource_path("assets", "memorypal-logo-preview.png")
        self._pillow_modules = None
        self._pillow_unavailable = False
        self._font_families = None
        self.speaker = Speaker()
        self.listener = listen.Listener()
        self.talkback = None
        self.audio_player = media.AudioPlayer()
        self.preview_photos = {}

        self.app_icon_path = None
        self.title(f"{APP_NAME} \u2014 {active_profile_name()}")
        self.apply_app_icon()
        self._set_window_size()
        self.configure(bg=COLORS["bg"])
        self._styles()
        self.install_text_selection()
        self.install_smooth_box_scrolling()
        # Turning the wheel anywhere outside an open dropdown list closes it
        # at once, as Windows and Mac menus do, even where nothing scrolls.
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_all(sequence, self._wheel_closes_dropdown, add="+")
        self.keep_flat_buttons_still()
        self.track_focus_source()
        self._shell()
        self.after_idle(self.theme_title_bar)
        self.protocol("WM_DELETE_WINDOW", self.close_app)
        if IS_MAC:
            self.install_mac_menus()
        # The week's notifications, once the window is up and settled.
        self._notify_after = self.after(5000, self.keep_notifications_fresh)
        # Any key, click or pointer move counts as someone using the app, so
        # background page building waits (bound in Tcl on the "all" tag with
        # "+", which leaves every other binding in place).
        noted = self.register(self.note_user_input)
        for sequence in ("<KeyPress>", "<ButtonPress>", "<Motion>", "<MouseWheel>"):
            self.tk.call("bind", "all", sequence, f"+{noted}")
        self.bind("<F11>", lambda _event: self.toggle_true_fullscreen())
        for sequence in ("<Control-Command-f>", "<Command-Control-f>"):
            try:
                self.bind(sequence, lambda _event: self.toggle_true_fullscreen(), add="+")
            except tk.TclError:
                pass
        self.bind("<Escape>", lambda _event: self.exit_fullscreen())
        self.bind("<Alt-Left>", lambda _event: self.go_back())
        if IS_MAC:
            # ⌘[ is Back in Finder, Safari and every Mac app with history.
            self.bind("<Command-bracketleft>", lambda _event: self.go_back())
        for sequence in (f"<{MOD}-k>", f"<{MOD}-K>"):
            self.bind(sequence, self.open_page_finder)
            # Entry/Text use Ctrl+K to delete to the end of the line; open the
            # finder there too instead of silently erasing what was typed.
            # (On a Mac, ⌘K leaves Control-K's line delete alone.)
            for widget_class in ("Entry", "TEntry", "Text"):
                self.bind_class(widget_class, sequence, self.open_page_finder)
        # Every widget's <Configure> also runs the window's bindings (the
        # window is in each widget's bindtags), and a Python handler pays for
        # building an Event each time: a resize step on Progress sent about
        # 150 of them through Python just to be ignored. Tcl checks the
        # widget first, so only the window's own size changes reach Python.
        resized = self.register(self.handle_window_resized)
        self.tk.call("bind", self._w, "<Configure>", f'+if {{"%W" eq "{self._w}"}} {{{resized} %w %h}}')
        self.update_idletasks()
        self.tour = None
        # Map the window while it is still fully transparent, build and settle
        # the first page, then show the finished frame in one step (no fade).
        self.map_hidden(self)
        self.show_view(self.start_view(), transition=False)
        self.settle_layout()
        self.reveal_window(self)
        self._ui_ready = True
        if IS_WINDOWS:
            hwnd = self.window_handle(self)
            if os.environ.get("MEMORYPAL_PROBE_CLASS_STYLES"):
                winfullscreen.probe_class_styles(hwnd, self.winfo_id(), clear_redraw=os.environ.get("MEMORYPAL_PROBE_CLASS_STYLES") == "clear")
            if not os.environ.get("MEMORYPAL_PROBE_NO_WATCH") and winfullscreen.watch_big_resizes(hwnd, self.px(160)):
                winfullscreen.arm_resize_cover(hwnd, True)
                self._keep_border_cursor(hwnd)
                # Why the arrow flickered on the edges: when the mouse leaves
                # the page for the window's edge, Tk notices a moment later
                # and sets the plain arrow itself (its "pointer left all my
                # windows" step), over the resize arrow Windows had just
                # shown. Tk reports that same step as a <Leave> on the main
                # window, so put the resize arrow straight back there, before
                # the screen next refreshes, instead of on the next check.
                self.bind("<Leave>", lambda event, hwnd=hwnd: self._edge_leave(event, hwnd), add="+")

    BORDER_CURSOR_CHECK_MS = 30

    def _edge_leave(self, event, hwnd):
        if event.widget is self and not mouse_button_down():
            winfullscreen.keep_border_cursor(hwnd, check=True)

    def _keep_border_cursor(self, hwnd):
        """Keep Windows' resize arrow showing while the mouse is on the
        window's edge (see winfullscreen.keep_border_cursor). The check is a
        dictionary look-up unless the mouse is on the edge."""
        try:
            if winfullscreen.on_resize_border(hwnd) and not mouse_button_down():
                winfullscreen.keep_border_cursor(hwnd)
            self.after(self.BORDER_CURSOR_CHECK_MS, self._keep_border_cursor, hwnd)
        except tk.TclError:
            pass  # the window has gone

    def install_mac_menus(self):
        """Give the Mac the menu bar every Mac app has.

        Tk only shows menu shortcuts; it doesn't run them (the keys go to the
        bindings in __init__ and to Tk's own text bindings), so each shortcut
        listed here must also be bound. About, Settings… (⌘,) and Quit (⌘Q)
        are the system's own items in the app menu, hooked up through Tk's
        tk::mac commands. A menu named "window" becomes the system's Window
        menu, which brings Minimize (⌘M), Zoom and the window list with it.
        """
        try:
            self.createcommand("tkAboutDialog", lambda: self.tk.call("tk::mac::standardAboutPanel"))
            self.createcommand("tk::mac::ShowPreferences", lambda *_args: self.show_view("settings"))
            self.createcommand("tk::mac::Quit", self.close_app)
        except tk.TclError:
            pass

        def send(event_name):
            widget = self.focus_get()
            if widget is not None:
                widget.event_generate(event_name)

        menubar = tk.Menu(self)
        edit = tk.Menu(menubar, tearoff=False)
        edit.add_command(label="Undo", accelerator="Command-Z", command=lambda: send("<<Undo>>"))
        edit.add_command(label="Redo", accelerator="Shift-Command-Z", command=lambda: send("<<Redo>>"))
        edit.add_separator()
        edit.add_command(label="Cut", accelerator="Command-X", command=lambda: send("<<Cut>>"))
        edit.add_command(label="Copy", accelerator="Command-C", command=lambda: send("<<Copy>>"))
        edit.add_command(label="Paste", accelerator="Command-V", command=lambda: send("<<Paste>>"))
        edit.add_command(label="Select All", accelerator="Command-A", command=lambda: send("<<SelectAll>>"))
        menubar.add_cascade(label="Edit", menu=edit)

        view = tk.Menu(menubar, tearoff=False)
        view.add_command(label="Switch Light / Dark", command=self.toggle_theme)
        view.add_separator()
        view.add_command(label="Toggle Full Screen", accelerator="Control-Command-F", command=self.toggle_true_fullscreen)
        menubar.add_cascade(label="View", menu=view)

        go = tk.Menu(menubar, tearoff=False)
        go.add_command(label="Back", accelerator="Command-[", command=self.go_back)
        go.add_command(label="Go to Page\u2026", accelerator="Command-K", command=self.open_page_finder)
        go.add_separator()
        for key, label in (("dashboard", "Today"), ("review", "Review"), ("capture", "New Set"), ("library", "Library"), ("stats", "Progress")):
            go.add_command(label=label, command=lambda key=key: self.show_view(key))
        menubar.add_cascade(label="Go", menu=go)

        menubar.add_cascade(label="Window", menu=tk.Menu(menubar, name="window", tearoff=False))

        help_menu = tk.Menu(menubar, name="help", tearoff=False)
        help_menu.add_command(label="Take the Guided Tour", command=self.start_tour)
        help_menu.add_command(label="Send Feedback\u2026", command=self.open_feedback)
        menubar.add_cascade(label="Help", menu=help_menu)
        self.configure(menu=menubar)

    def toggle_true_fullscreen(self):
        """F11 (Control-Command-F on a Mac): the system's own full screen."""
        target = not self.is_fullscreen
        failed = []

        def switch():
            # One hidden change for all of it: the new size, the reflow of
            # every page at that size, and Settings' button label. Done as
            # separate passes, each one painted, which read as a flash.
            if not self.native_fullscreen(target):
                try:
                    self.attributes("-fullscreen", target)
                except tk.TclError as exc:
                    failed.append(str(exc))
                    return
            self.is_fullscreen = target
            self.settle_layout()
            if getattr(self, "current_view", None) == "settings":
                self._show_view_now("settings")

        if getattr(self, "_fullscreen_switching", False):
            return  # F11 held down or pressed again mid-switch
        self._fullscreen_switching = True
        winfullscreen.arm_resize_cover(self.window_handle(self), False)  # F11 has its own cover
        cover = self.screen_still_cover()
        try:
            self.run_hidden_change(switch)
            if cover is not None:
                # Let every part of the window draw and the compositor show
                # it before the still picture goes, so the cut is clean.
                flush_pending_paint(self)
                self.update_idletasks()
                winfullscreen.wait_for_compose(1, display_refresh_hz(self))
        finally:
            self._fullscreen_switching = False
            self.drop_screen_still_cover(cover)
            winfullscreen.arm_resize_cover(self.window_handle(self), True)
        if failed:
            self.dialog_alert("Full screen isn't available", failed[0], "error")

    def screen_still_cover(self):
        """Windows: a still picture of the screen as it is now, shown in a
        plain window of its own over the monitor (see winfullscreen.show_cover).
        The app switches underneath it. None where it can't be made."""
        if not IS_WINDOWS or not self.winfo_viewable():
            return None
        rect = winfullscreen.monitor_rect(self.window_handle(self))
        snap = winfullscreen.snapshot(rect)
        if snap is None:
            return None
        hwnd = winfullscreen.show_cover(rect, snap)
        if hwnd is None:
            winfullscreen.free_snapshot(snap)
            return None
        return {"hwnd": hwnd, "snap": snap}

    def drop_screen_still_cover(self, cover):
        if cover is None:
            return
        winfullscreen.hide_cover(cover.get("hwnd"))
        winfullscreen.free_snapshot(cover.get("snap"))

    def native_fullscreen(self, target):
        """Windows: switch by changing the window's style (see winfullscreen),
        keeping the same window so its dark frame and background stay and
        nothing flashes white. False means Tk's own full screen should run."""
        if not sys.platform.startswith("win"):
            return False
        hwnd = self.window_handle(self)
        if target:
            self._fullscreen_saved = winfullscreen.enter(hwnd)
            return self._fullscreen_saved is not None
        saved, self._fullscreen_saved = getattr(self, "_fullscreen_saved", None), None
        return winfullscreen.leave(hwnd, saved)

    @staticmethod
    def geometry_size(geometry):
        match = re.match(r"(\d+)x(\d+)", geometry or "")
        return (int(match.group(1)), int(match.group(2))) if match else None

    def smooth(self, rebuild):
        """Wrap an in-page rebuild so it swaps in finished, in one frame.

        Rebuilding part of a page (new buttons, a different number of rows,
        a taller or shorter section) paints each geometry pass as it happens,
        which reads as a flash and a jump. The wrapped function runs with
        painting paused, like page switches (run_hidden_change). While a page is
        first being built, or inside another hidden change, it just runs.
        """
        def run(*args, **kwargs):
            if getattr(self, "_building_view", False) or getattr(self, "_hidden_active", False):
                return rebuild(*args, **kwargs)
            try:
                viewable = bool(self.winfo_viewable())
            except tk.TclError:
                viewable = False
            if not viewable:
                return rebuild(*args, **kwargs)
            result = {}
            self.run_hidden_change(lambda: result.setdefault("value", rebuild(*args, **kwargs)))
            return result.get("value")

        return run

    def run_hidden_change(self, change, fallback=None):
        """Run a big in-window change and show only the finished result.

        Painting is paused while the change is built and every layout pass
        settles, then the window repaints once (WM_SETREDRAW, the usual
        BeginUpdate/EndUpdate of Windows apps), so nothing half-built or
        blank is painted in between. Where painting can't be paused (macOS,
        or the window isn't visible yet), run `fallback` instead, or the
        change as it is.
        """
        try:
            viewable = bool(self.winfo_viewable())
        except tk.TclError:
            viewable = False
        frozen = viewable and self.set_redraw_frozen(True)
        if not frozen:
            if fallback is not None:
                fallback()
                return
            # Still mark the change as running: a rebuild that wraps itself
            # (the quiz) would otherwise call back in here without end
            # wherever painting can't be paused (Mac, Linux).
            self._hidden_active = True
            try:
                change()
            finally:
                self._hidden_active = False
            return
        self._hidden_active = True
        try:
            change()
            self.settle_layout()
            self.settle_page_scroll()
        finally:
            self._hidden_active = False
            self.set_redraw_frozen(False)
            flush_pending_paint(self)

    def settle_page_scroll(self, rounds=4):
        """Measure the shown page's scroll range until it holds, now.

        A page's height can keep growing for a pass or two after a resize
        (rewrapped text), and the scroll area re-checks it on a 45ms timer.
        Done after the window had been repainted, that re-check redrew the
        scrollbar a moment later: one more changed frame per resize.
        """
        page = self.page_scrollframe(getattr(self, "view_host", None))
        if page is None:
            return
        try:
            for _ in range(rounds):
                before = page._last_content_h
                page.refresh_scrollregion()
                if before is not None and page._last_content_h <= before + 1:
                    break
        except (AttributeError, tk.TclError):
            pass

    def settle_layout(self, rounds=6, relayout_shell=True):
        # Configure-driven work (label rewrapping, scroll regions) runs from
        # window events, not idle tasks, so alternate both until nothing new
        # is queued.
        for _ in range(rounds):
            self.update_idletasks()
            if relayout_shell:
                self.layout_app_body()
            if not flush_pending_paint(self):
                break

    def set_redraw_frozen(self, frozen):
        """Suspend or resume painting of the whole window (Windows only).

        Growing the window exposes new area that Tk fills in over several
        geometry passes (window, shell, pages, scroll regions), and each pass
        was painted as it happened, which read as a flash. Freezing redraw
        while all of that settles lets the window repaint once, fully laid
        out. Tk's client window is frozen, not the outer wrapper: while the
        wrapper's redraw is off Windows reports it as hidden and Tk skips the
        pending resize entirely. Returns True if painting was changed.
        """
        return set_window_redraw(self, not frozen)

    def raise_widget(self, widget):
        try:
            widget.tk.call("raise", widget._w)
        except (AttributeError, tk.TclError):
            pass

    def center_canvas_item(self, canvas, item, x, y):
        try:
            bbox = canvas.bbox(item)
        except tk.TclError:
            bbox = None
        if not bbox:
            return
        current_x = (bbox[0] + bbox[2]) / 2
        current_y = (bbox[1] + bbox[3]) / 2
        # Whole pixels: a half-pixel move lands on whichever side Tk rounds
        # to, which put letters a pixel off centre in round buttons.
        canvas.move(item, round(x - current_x), round(y - current_y))

    ICON_FONTS = ("Segoe MDL2 Assets", "Segoe Fluent Icons", "Segoe UI Symbol", "Segoe UI Emoji")

    def create_centered_canvas_text(self, canvas, x, y, text, **kwargs):
        item = canvas.create_text(x, y, text=text, **kwargs)
        self.center_canvas_item(canvas, item, x, y)
        font = kwargs.get("font")
        family = font[0] if isinstance(font, tuple) and font else ""
        if font and family not in self.ICON_FONTS:
            # The text box includes the font's leading above the capitals and
            # room for descenders below, so box-centred text looks low. Centre
            # on the letters instead: capitals and digits fill ~65% of the
            # ascent in Segoe UI and similar UI fonts.
            try:
                metrics = tkfont.Font(font=font).metrics()
                ascent, descent = metrics["ascent"], metrics["descent"]
                canvas.move(item, 0, -round((ascent - descent - ascent * 0.649) / 2))
            except (tk.TclError, KeyError):
                pass
        return item

    # Font files for drawing badge letters with Pillow, by Tk family and bold.
    BADGE_FONT_FILES = {
        ("Segoe UI Semibold", False): "seguisb.ttf", ("Segoe UI Semibold", True): "seguisb.ttf",
        ("Segoe UI", False): "segoeui.ttf", ("Segoe UI", True): "seguisb.ttf",
        (".AppleSystemUIFont", False): "/System/Library/Fonts/SFNS.ttf",
        (".AppleSystemUIFont", True): "/System/Library/Fonts/SFNS.ttf",
    }

    def draw_badge_text(self, canvas, width, height, text, fill, font):
        """Draw a short label (a profile's initials) centred on its letters'
        own ink, not on Tk's text box.

        Tk centres the box that includes each letter's side bearings, which
        left a "C" in the round profile button a pixel or more right of
        centre. Pillow draws the letters from the same font file, measures
        where the ink landed and centres exactly that. Returns False when
        Pillow or the font file is missing, so the caller can fall back.
        """
        modules = self.pillow_modules()
        if not modules or not text:
            return False
        Image, ImageDraw, ImageTk = modules
        try:
            from PIL import ImageFont

            actual = tkfont.Font(root=self, font=font).actual()
            bold = actual["weight"] == "bold"
            path = self.BADGE_FONT_FILES.get((actual["family"], bold))
            if not path:
                return False
            size = actual["size"]
            pixels = -size if size < 0 else size * float(self.tk.call("tk", "scaling"))
            width, height = int(width), int(height)
            key = ("badge", text, width, height, fill, actual["family"], bold, round(pixels, 2))
            photo = self.shape_photo_cache.get(key)
            if photo is None:
                scale = 4
                face = ImageFont.truetype(path, max(1, int(round(pixels * scale))))
                if actual["family"].startswith(".Apple") and bold:
                    try:
                        face.set_variation_by_name("Semibold")
                    except (OSError, ValueError, AttributeError):
                        pass
                # Draw once to find the ink, then again centred on it.
                probe = Image.new("L", (width * scale * 3, height * scale * 3), 0)
                origin = (width * scale, height * scale)
                ImageDraw.Draw(probe).text(origin, text, font=face, fill=255)
                ink = probe.getbbox()
                if not ink:
                    return False
                dx = width * scale / 2 - (ink[0] + ink[2]) / 2
                dy = height * scale / 2 - (ink[1] + ink[3]) / 2
                image = Image.new("RGBA", (width * scale, height * scale), (0, 0, 0, 0))
                ImageDraw.Draw(image).text((origin[0] + dx, origin[1] + dy), text, font=face, fill=fill)
                resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
                photo = ImageTk.PhotoImage(image.resize((width, height), resampling))
                if len(self.shape_photo_cache) > 48:
                    self.shape_photo_cache.clear()
                self.shape_photo_cache[key] = photo
            canvas.create_image(0, 0, image=photo, anchor="nw")
            self.keep_shape_photo(canvas, photo)
            return True
        except Exception:
            return False

    @staticmethod
    def keep_shape_photo(canvas, photo):
        """Hold on to every picture a canvas shows.

        Tk drops a picture as soon as Python forgets it. Keeping only the last
        one let the shape cache's clean-up throw away an earlier layer (the
        hairline edge under a notice), so the edge came and went at random.
        """
        held = canvas.__dict__.setdefault("_memorypal_shapes", [])
        held.append(photo)
        del held[:-6]
        canvas._memorypal_shape = photo

    def draw_antialiased_shape(self, canvas, width, height, fill, shape="round_rect", radius=None, inset=0, at=(0, 0)):
        """Draw smoother custom UI shapes with Pillow or the built-in fallback.

        at: where the shape's top-left corner goes on the canvas."""
        modules = self.pillow_modules()
        if not modules:
            return self.draw_builtin_antialiased_shape(canvas, width, height, fill, shape, radius, inset, at=at)
        Image, ImageDraw, ImageTk = modules
        try:
            width = int(width)
            height = int(height)
            inset = int(inset)
            radius = int(radius if radius is not None else height / 2)
            # A radius past half the shape made Pillow clip the corners (the
            # round profile button came out with flat top and left edges).
            radius = min(radius, (min(width, height) - 2 * inset) // 2)
            if shape != "oval" and width == height and radius * 2 >= width - 2 * inset:
                shape = "oval"
            key = (width, height, fill, shape, radius, inset)
            photo = self.shape_photo_cache.get(key)
            if photo is None:
                scale = 4 if max(width, height) <= 180 else 3
                image = Image.new("RGBA", (width * scale, height * scale), (0, 0, 0, 0))
                draw = ImageDraw.Draw(image)
                bounds = (
                    inset * scale,
                    inset * scale,
                    (width - inset) * scale - 1,
                    (height - inset) * scale - 1,
                )
                if shape == "oval":
                    draw.ellipse(bounds, fill=fill)
                else:
                    draw.rounded_rectangle(bounds, radius=radius * scale, fill=fill)
                resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
                image = image.resize((width, height), resampling)
                photo = ImageTk.PhotoImage(image)
                if len(self.shape_photo_cache) > 48:
                    self.shape_photo_cache.clear()
                self.shape_photo_cache[key] = photo
            canvas.create_image(at[0], at[1], image=photo, anchor="nw")
            self.keep_shape_photo(canvas, photo)
            return True
        except Exception:
            return False

    def draw_builtin_antialiased_shape(self, canvas, width, height, fill, shape="round_rect", radius=None, inset=0, at=(0, 0)):
        """Draw small antialiased shapes without optional Pillow installed."""
        try:
            width = int(width)
            height = int(height)
            inset = int(inset)
            radius = int(radius if radius is not None else height / 2)
            key = ("builtin", width, height, fill, shape, radius, inset)
            photo = self.shape_photo_cache.get(key)
            if photo is None:
                photo = self.make_shape_photo(width, height, fill, shape, radius, inset)
                if photo is None:
                    return False
                if len(self.shape_photo_cache) > 64:
                    self.shape_photo_cache.clear()
                self.shape_photo_cache[key] = photo
            canvas.create_image(at[0], at[1], image=photo, anchor="nw")
            self.keep_shape_photo(canvas, photo)
            return True
        except Exception:
            return False

    def make_shape_photo(self, width, height, fill, shape="round_rect", radius=None, inset=0):
        rgb = self.hex_to_rgb(fill)
        if rgb is None or width < 1 or height < 1:
            return None
        inset = max(0, float(inset))
        scale = 4 if max(width, height) <= 90 else 3
        samples = scale * scale
        x0 = inset
        y0 = inset
        x1 = max(x0, width - inset)
        y1 = max(y0, height - inset)
        # Measured inside the inset: a radius past half the inset box flattened
        # the top and left of round shapes (the profile button looked clipped).
        radius = max(0, min(float(radius or 0), (x1 - x0) / 2, (y1 - y0) / 2))

        def inside(px, py):
            if shape == "oval":
                cx = (x0 + x1) / 2
                cy = (y0 + y1) / 2
                rx = max(0.5, (x1 - x0) / 2)
                ry = max(0.5, (y1 - y0) / 2)
                return ((px - cx) / rx) ** 2 + ((py - cy) / ry) ** 2 <= 1
            if not (x0 <= px <= x1 and y0 <= py <= y1):
                return False
            corner_x = min(max(px, x0 + radius), x1 - radius)
            corner_y = min(max(py, y0 + radius), y1 - radius)
            return (px - corner_x) ** 2 + (py - corner_y) ** 2 <= radius ** 2

        pixels = bytearray()
        full = (*rgb, 255)
        empty = (*rgb, 0)
        for y in range(height):
            for x in range(width):
                # Shapes are convex: a pixel whose four corners agree is fully
                # in or out, so only edge pixels need supersampling.
                corners = inside(x, y) + inside(x + 1, y) + inside(x, y + 1) + inside(x + 1, y + 1)
                if corners == 4:
                    pixels.extend(full)
                    continue
                if corners == 0 and not inside(x + 0.5, y + 0.5):
                    pixels.extend(empty)
                    continue
                covered = 0
                for sy in range(scale):
                    py = y + (sy + 0.5) / scale
                    for sx in range(scale):
                        px = x + (sx + 0.5) / scale
                        if inside(px, py):
                            covered += 1
                alpha = int(round(255 * covered / samples))
                pixels.extend((*rgb, alpha))
        data = self.png_rgba(width, height, bytes(pixels))
        encoded = base64.b64encode(data).decode("ascii")
        return tk.PhotoImage(data=encoded, format="png")

    def draw_antialiased_ring(self, canvas, size, track_color, progress_color, pct, stroke):
        try:
            size = int(size)
            stroke = int(stroke)
            pct = clamp(float(pct), 0, 1)
            key = ("ring", size, track_color, progress_color, round(pct, 4), stroke)
            photo = self.shape_photo_cache.get(key)
            if photo is None:
                photo = self.make_ring_photo(size, track_color, progress_color, pct, stroke)
                if photo is None:
                    return False
                if len(self.shape_photo_cache) > 72:
                    self.shape_photo_cache.clear()
                self.shape_photo_cache[key] = photo
            canvas.create_image(0, 0, image=photo, anchor="nw")
            canvas._memorypal_ring = photo
            return True
        except Exception:
            return False

    def make_ring_photo(self, size, track_color, progress_color, pct, stroke):
        track_rgb = self.hex_to_rgb(track_color)
        progress_rgb = self.hex_to_rgb(progress_color)
        if track_rgb is None or progress_rgb is None or size < 4 or stroke < 1:
            return None
        scale = 4 if size <= 180 else 3
        samples = scale * scale
        center = size / 2
        radius = max(1, (size - stroke - 2) / 2)
        edge = 0.85
        progress_sweep = pct * 360
        pixels = bytearray()
        clear = (*track_rgb, 0)
        half_stroke = stroke / 2

        for y in range(size):
            for x in range(size):
                dx = x + 0.5 - center
                dy = y + 0.5 - center
                band = abs(math.hypot(dx, dy) - radius) - half_stroke
                if band > edge + 0.75:
                    # Well outside the ring: fully transparent, skip sampling.
                    pixels.extend(clear)
                    continue
                if band < -0.75:
                    # Solidly inside the stroke: only the sweep edge needs care.
                    distance = max(1.0, math.hypot(dx, dy))
                    angle = (math.degrees(math.atan2(dx, -dy)) + 360) % 360
                    margin = math.degrees(1.0 / distance)
                    near_edge = progress_sweep > 0 and (angle < margin or angle > 360 - margin or abs(angle - progress_sweep) < margin)
                    if not near_edge:
                        if progress_sweep > 0 and angle <= progress_sweep:
                            pixels.extend((*progress_rgb, 255))
                        else:
                            pixels.extend((*track_rgb, 255))
                        continue
                track_hits = 0.0
                progress_hits = 0.0
                for sy in range(scale):
                    py = y + (sy + 0.5) / scale
                    for sx in range(scale):
                        px = x + (sx + 0.5) / scale
                        dx = px - center
                        dy = py - center
                        distance = math.hypot(dx, dy)
                        radial = max(0.0, min(1.0, (stroke / 2 + edge - abs(distance - radius)) / edge))
                        if radial <= 0:
                            continue
                        track_hits += radial
                        if progress_sweep > 0:
                            angle = (math.degrees(math.atan2(dx, -dy)) + 360) % 360
                            if angle <= progress_sweep:
                                progress_hits += radial
                track_alpha = int(round(255 * track_hits / samples))
                progress_alpha = int(round(255 * progress_hits / samples))
                if progress_alpha:
                    pixels.extend((*progress_rgb, progress_alpha))
                else:
                    pixels.extend((*track_rgb, track_alpha))
        data = self.png_rgba(size, size, bytes(pixels))
        encoded = base64.b64encode(data).decode("ascii")
        return tk.PhotoImage(data=encoded, format="png")

    # Line icons for the rail and hub tiles, drawn on a 24-unit grid like SF
    # Symbols: one stroke weight, round ends, no fills except small knobs.
    # Each shape is (kind, *numbers); strokes are measured from the centre line.
    LINE_ICONS = {
        # Today: the sun coming up over the horizon, not the stock
        # sun-with-eight-rays of every weather app.
        "dashboard": [("arc", 12, 14.5, 5, 180, 360), ("seg", 2.5, 14.5, 21.5, 14.5), ("seg", 7, 18.5, 17, 18.5)] + [
            ("seg", 12 + 7.5 * dx, 14.5 + 7.5 * dy, 12 + 9.5 * dx, 14.5 + 9.5 * dy)
            for dx, dy in ((0, -1), (-0.7071, -0.7071), (0.7071, -0.7071), (-0.9848, -0.1736), (0.9848, -0.1736))
        ],
        "study": [
            ("box", 3.5, 8, 16.5, 20.5, 2),
            ("seg", 7.5, 4, 18.5, 4), ("seg", 18.5, 4, 20.5, 6), ("seg", 20.5, 6, 20.5, 16.5),
        ],
        "create": [("circle", 12, 12, 9), ("seg", 12, 8, 12, 16), ("seg", 8, 12, 16, 12)],
        "practice": [
            ("seg", 8.5, 12, 15.5, 12), ("box", 5, 5.5, 8.5, 18.5, 1.4), ("box", 15.5, 5.5, 19, 18.5, 1.4),
            ("seg", 2.5, 9.5, 2.5, 14.5), ("seg", 21.5, 9.5, 21.5, 14.5),
        ],
        "stats": [("box", 3.5, 13, 8, 20.5, 1.5), ("box", 9.75, 8, 14.25, 20.5, 1.5), ("box", 16, 3.5, 20.5, 20.5, 1.5)],
        # The bubble sits a step lower than a centred square would, so its
        # body (not body plus tail) lines up with the word beside it.
        "feedback": [("box", 3, 5, 21, 16.5, 3), ("seg", 8, 16.5, 7.2, 20.5), ("seg", 7.2, 20.5, 12.5, 16.5)],
        "settings": [
            ("seg", 3.5, 8, 20.5, 8), ("seg", 3.5, 16, 20.5, 16), ("dot", 9, 8, 2.6), ("dot", 15, 16, 2.6),
        ],
        # Pages inside the hubs.
        "review": [("box", 3.5, 5, 20.5, 20, 2.5), ("seg", 3.5, 9.5, 20.5, 9.5), ("seg", 8, 3, 8, 6.5), ("seg", 16, 3, 16, 6.5)],
        # Quick 10: a stopwatch with the first ten minutes (a sixth of the
        # dial) marked off between its two hands.
        "focus": [
            ("circle", 12, 13.5, 7.5), ("seg", 10, 3, 14, 3), ("seg", 12, 3, 12, 6), ("seg", 18.1, 6.9, 19.4, 5.6),
            ("seg", 12, 13.5, 12, 9), ("seg", 12, 13.5, 15.9, 11.25),
        ],
        # Repetition path: runs that grow (one, two, three items) and loop
        # back to the start, rather than a stock shuffle arrow.
        "shuffle": [
            ("dot", 5, 6, 1.9), ("dot", 5, 12, 1.9), ("dot", 11, 12, 1.9), ("dot", 5, 18, 1.9), ("dot", 11, 18, 1.9), ("dot", 17, 18, 1.9),
            ("arc", 11, 12, 6, 270, 360), ("seg", 17, 12, 15, 9.8), ("seg", 17, 12, 19.2, 9.8),
        ],
        "quiz": [("circle", 12, 12, 9), ("seg", 9.5, 9.5, 9.6, 9.2), ("seg", 9.6, 9.2, 12, 7.6), ("seg", 12, 7.6, 14.4, 9.2), ("seg", 14.4, 9.2, 12.2, 12.4), ("seg", 12.2, 12.4, 12.2, 13.4), ("dot", 12.2, 16.6, 1.2)],
        "testing": [("box", 4, 3, 20, 21, 2.5), ("seg", 8, 12.5, 10.8, 15.3), ("seg", 10.8, 15.3, 16, 9)],
        "capture": [("box", 3.5, 3.5, 20.5, 20.5, 3), ("seg", 12, 8, 12, 16), ("seg", 8, 12, 16, 12)],
        "decks": [("box", 3, 9, 21, 20.5, 2), ("seg", 5.5, 5.5, 18.5, 5.5), ("seg", 8, 2.5, 16, 2.5)],
        "library": [("seg", 5.5, 4, 5.5, 20), ("seg", 10, 4, 10, 20), ("seg", 14, 4.5, 18.5, 19.5)],
        # Everyday memory: home, the people and routines in it.
        "elder": [
            ("seg", 3, 11.5, 12, 4), ("seg", 12, 4, 21, 11.5), ("seg", 5.5, 9.5, 5.5, 20), ("seg", 18.5, 9.5, 18.5, 20), ("seg", 5.5, 20, 18.5, 20),
            ("arc", 12, 14.5, 2.6, 180, 360), ("seg", 9.4, 14.5, 9.4, 20), ("seg", 14.6, 14.5, 14.6, 20),
        ],
        # Techniques: a memory palace, a row of arches with something left
        # in one of them. The arches echo the logo's "m".
        "tools": [("seg", 2.5, 5, 21.5, 5)] + [("arc", x, 12, 3, 180, 360) for x in (6, 12, 18)]
        + [("seg", x, 12, x, 19.5) for x in (3, 9, 15, 21)] + [("seg", 2.5, 19.5, 21.5, 19.5), ("dot", 12, 15.3, 1.5)],
        # Puzzles: four face-down tiles with a matched pair turned over.
        "games": [
            ("box", 3, 3, 10.75, 10.75, 2), ("box", 13.25, 3, 21, 10.75, 2), ("box", 3, 13.25, 10.75, 21, 2), ("box", 13.25, 13.25, 21, 21, 2),
            ("dot", 6.9, 6.9, 1.7), ("dot", 17.1, 17.1, 1.7),
        ],
        # Names and faces: one person, head and shoulders.
        "person": [("circle", 12, 8, 4), ("arc", 12, 21, 7.5, 180, 360)],
        # A study plan as a path: start here, wind through the steps, arrive.
        "route": [
            ("dot", 5.5, 18.5, 2), ("seg", 7.5, 18.5, 14.5, 18.5), ("arc", 14.5, 15, 3.5, 270, 450), ("seg", 14.5, 11.5, 9.5, 11.5),
            ("arc", 9.5, 8, 3.5, 90, 270), ("seg", 9.5, 4.5, 15.5, 4.5), ("circle", 18, 4.5, 2),
        ],
        # Header buttons. Drawn here rather than taken from an icon font so they
        # are the same size on every system (the font fallbacks off Windows
        # were much smaller than the Segoe glyphs).
        "search": [("circle", 10.5, 10.5, 6.5), ("seg", 15.3, 15.3, 20.5, 20.5)],
        # Window controls, the fullscreen corners and the tick in check boxes:
        # drawn antialiased like the other icons (Tk's canvas lines are jagged
        # on Windows).
        "close": [("seg", 6, 6, 18, 18), ("seg", 18, 6, 6, 18)],
        "minimize": [("seg", 5, 12, 19, 12)],
        "maximize": [("seg", 5.5, 5.5, 18.5, 5.5), ("seg", 18.5, 5.5, 18.5, 18.5), ("seg", 18.5, 18.5, 5.5, 18.5), ("seg", 5.5, 18.5, 5.5, 5.5)],
        "fullscreen": [
            seg for sx, sy, dx, dy in ((3.5, 3.5, 1, 1), (20.5, 3.5, -1, 1), (3.5, 20.5, 1, -1), (20.5, 20.5, -1, -1))
            for seg in (("seg", sx, sy, sx + 5 * dx, sy), ("seg", sx, sy, sx, sy + 5 * dy))
        ],
        "check": [("seg", 5, 12.5, 9.8, 17.3), ("seg", 9.8, 17.3, 19, 7)],
        "more": [("dot", 5.5, 12, 1.6), ("dot", 12, 12, 1.6), ("dot", 18.5, 12, 1.6)],
        "back": [("seg", 19.5, 12, 4.5, 12), ("seg", 4.5, 12, 10.5, 6), ("seg", 4.5, 12, 10.5, 18)],
        "chevron": [("seg", 9.5, 6, 15.5, 12), ("seg", 15.5, 12, 9.5, 18)],
        "chevron_down": [("seg", 6.5, 9.5, 12, 15), ("seg", 12, 15, 17.5, 9.5)],
        "award": [("circle", 12, 9, 5.5), ("seg", 8.6, 13.4, 7, 21), ("seg", 7, 21, 12, 18.6), ("seg", 12, 18.6, 17, 21), ("seg", 17, 21, 15.4, 13.4)],
        "help": [("circle", 12, 12, 9), ("arc", 12, 9.6, 2.6, 180, 405), ("seg", 13.84, 11.44, 12, 13.2), ("seg", 12, 13.2, 12, 14), ("dot", 12, 16.9, 1.2)],
        "moon": [("arc", 12, 12, 8.5, 7.07, 262.93), ("arc", 16.5, 7.5, 6.8, 54.64, 215.36)],
        "backup": [("seg", 12, 3.5, 12, 14.5), ("seg", 7.5, 10, 12, 14.5), ("seg", 16.5, 10, 12, 14.5), ("seg", 4, 15, 4, 20), ("seg", 4, 20, 20, 20), ("seg", 20, 20, 20, 15)],
        # Header status chips.
        "flame": [
            ("arc", 12, 15, 6, 0, 180), ("seg", 6, 15, 7.4, 10), ("seg", 7.4, 10, 9.6, 12), ("seg", 9.6, 12, 12, 3), ("seg", 18, 15, 16, 9.5), ("seg", 16, 9.5, 12, 3),
            ("arc", 12, 16.5, 2.4, 0, 180), ("seg", 9.6, 16.5, 12, 12.5), ("seg", 14.4, 16.5, 12, 12.5),
        ],
        "cloud": [("arc", 7, 14.5, 4, 90, 262.8), ("arc", 12, 10.5, 5.5, 179.7, 360), ("arc", 17.5, 14.5, 4, 270, 450), ("seg", 7, 18.5, 17.5, 18.5)],
        "syncing": [("arc", 12, 12, 7.5, 320, 625), ("seg", 13.9, 4.74, 10.6, 2), ("seg", 13.9, 4.74, 10.8, 7.8)],
        "warning": [("seg", 12, 3.5, 21, 19.5), ("seg", 21, 19.5, 3, 19.5), ("seg", 3, 19.5, 12, 3.5), ("seg", 12, 9.5, 12, 13.5), ("dot", 12, 16.5, 1.2)],
        # Read aloud and talk-back study.
        "speaker": [
            ("seg", 3.5, 9.5, 7.5, 9.5), ("seg", 7.5, 9.5, 12, 5), ("seg", 12, 5, 12, 19), ("seg", 12, 19, 7.5, 14.5),
            ("seg", 7.5, 14.5, 3.5, 14.5), ("seg", 3.5, 14.5, 3.5, 9.5),
            ("arc", 12, 12, 4.5, 315, 405), ("arc", 12, 12, 8.5, 310, 410),
        ],
        "stop": [("box", 6, 6, 18, 18, 2.5)],
        "pause": [("seg", 9, 6, 9, 18), ("seg", 15, 6, 15, 18)],
        "play": [("seg", 8, 5, 19, 12), ("seg", 19, 12, 8, 19), ("seg", 8, 19, 8, 5)],
        "skip": [("seg", 5, 5, 15, 12), ("seg", 15, 12, 5, 19), ("seg", 5, 19, 5, 5), ("seg", 19, 5, 19, 19)],
        "mic": [("box", 9, 3, 15, 14, 3), ("arc", 12, 11, 6.5, 0, 180), ("seg", 12, 17.5, 12, 21), ("seg", 8.5, 21, 15.5, 21)],
        "keyboard": [("box", 2.5, 6, 21.5, 18, 2.5), ("dot", 7, 10, 1), ("dot", 10.33, 10, 1), ("dot", 13.66, 10, 1), ("dot", 17, 10, 1), ("seg", 7.5, 14, 16.5, 14)],
    }
    # The light-theme switch keeps a plain sun.
    LINE_ICONS["sun"] = [("circle", 12, 12, 4.5)] + [
        ("seg", 12 + 7.5 * dx, 12 + 7.5 * dy, 12 + 9 * dx, 12 + 9 * dy)
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (0.7071, 0.7071), (-0.7071, 0.7071), (0.7071, -0.7071), (-0.7071, -0.7071))
    ]
    LINE_ICONS["repeat"] = LINE_ICONS["syncing"]
    LINE_ICONS["talkback"] = LINE_ICONS["mic"]
    LINE_ICONS["plan"] = LINE_ICONS["review"]

    # Icons drawn small get a slightly heavier stroke so they don't look faint.
    LINE_ICON_WEIGHT = {"check": 1.35}

    def icon_coverage(self, name, size):
        """Antialiased coverage (0-255 per pixel) of a line icon at this size."""
        cache = self.__dict__.get("_icon_coverage_cache")
        if cache is None:
            cache = self._icon_coverage_cache = iconcache.load(self.icon_cache_path(), self.icon_cache_key())
        key = (name, size)
        if key in cache:
            return cache[key]
        shapes = self.LINE_ICONS.get(name)
        if not shapes:
            return None
        unit = size / 24
        half = 0.9 * self.LINE_ICON_WEIGHT.get(name, 1)  # half the stroke, in grid units

        def distance(shape, x, y):
            kind = shape[0]
            if kind == "seg":
                x1, y1, x2, y2 = shape[1:]
                dx, dy = x2 - x1, y2 - y1
                length = dx * dx + dy * dy
                t = 0 if not length else max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / length))
                return math.hypot(x - x1 - t * dx, y - y1 - t * dy) - half
            if kind == "circle":
                cx, cy, r = shape[1:]
                return abs(math.hypot(x - cx, y - cy) - r) - half
            if kind == "arc":
                # Part of a circle from angle a0 to a1 in degrees, clockwise
                # on screen (y points down).
                cx, cy, r, a0, a1 = shape[1:]
                angle = math.degrees(math.atan2(y - cy, x - cx)) % 360
                if (angle - a0) % 360 <= (a1 - a0):
                    return abs(math.hypot(x - cx, y - cy) - r) - half
                ends = [(cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a))) for a in (a0, a1)]
                return min(math.hypot(x - ex, y - ey) for ex, ey in ends) - half
            if kind == "dot":
                cx, cy, r = shape[1:]
                return math.hypot(x - cx, y - cy) - r
            x0, y0, x1, y1, r = shape[1:]
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            qx = abs(x - cx) - ((x1 - x0) / 2 - r)
            qy = abs(y - cy) - ((y1 - y0) / 2 - r)
            outside = math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - r
            return abs(outside) - half

        samples = 4
        # Every distance above grows by at most 1 per unit moved, so a pixel
        # whose centre is further than half its diagonal from every edge is
        # wholly inside or outside: only pixels on an edge need the 16
        # samples. Most of an icon is empty, so this is most of the work
        # (it was about 1s of every start).
        reach = math.sqrt(0.5) / unit
        coverage = bytearray(size * size)
        # The same bound over 4x4 blocks: a block whose centre is far enough
        # from every edge is wholly empty (or wholly inside) without looking
        # at its pixels one by one.
        block = 4
        block_reach = reach + (block / 2) * math.sqrt(2) / unit
        todo = []
        for by in range(0, size, block):
            for bx in range(0, size, block):
                ys, xs = range(by, min(size, by + block)), range(bx, min(size, bx + block))
                middle = min(distance(shape, (bx + block / 2) / unit, (by + block / 2) / unit) for shape in shapes)
                if middle > block_reach:
                    continue
                if middle < -block_reach:
                    for py in ys:
                        for px in xs:
                            coverage[py * size + px] = 255
                    continue
                todo.extend((px, py) for py in ys for px in xs)
        for px, py in todo:
            gaps = [distance(shape, (px + 0.5) / unit, (py + 0.5) / unit) for shape in shapes]
            centre = min(gaps)
            if centre > reach:
                continue
            if centre < -reach:
                coverage[py * size + px] = 255
                continue
            # Only shapes that come within reach of the centre can cover a sample.
            near = [shape for shape, gap in zip(shapes, gaps) if gap <= reach]
            hits = 0
            for sy in range(samples):
                gy = (py + (sy + 0.5) / samples) / unit
                for sx in range(samples):
                    gx = (px + (sx + 0.5) / samples) / unit
                    if any(distance(shape, gx, gy) <= 0 for shape in near):
                        hits += 1
            coverage[py * size + px] = round(255 * hits / (samples * samples))
        cache[key] = coverage
        self.queue_icon_cache_save()
        return coverage

    def icon_cache_path(self):
        return app_paths.app_data_dir() / "icon-cache.bin"

    def icon_cache_key(self):
        # The stroke and sample count are part of the key: change them here
        # too if the drawing above changes, so saved icons are redrawn.
        return iconcache.shapes_key(sorted(self.LINE_ICONS.items()), sorted(self.LINE_ICON_WEIGHT.items()), 0.9, 4)

    def queue_icon_cache_save(self):
        # Save once things go quiet rather than after every new icon; a
        # page can draw several at once.
        if self.__dict__.get("_icon_save_after") is not None:
            return
        try:
            self._icon_save_after = self.after(2000, self.save_icon_cache)
        except tk.TclError:
            self._icon_save_after = None

    def save_icon_cache(self):
        self._icon_save_after = None
        cache = self.__dict__.get("_icon_coverage_cache")
        if cache:
            iconcache.save(self.icon_cache_path(), self.icon_cache_key(), cache)

    def line_icon(self, name, size, color):
        """A cached PhotoImage of a line icon in one colour, or None."""
        cache = self.__dict__.setdefault("_icon_photo_cache", {})
        key = (name, size, color)
        if key in cache:
            return cache[key]
        rgb = self.hex_to_rgb(color)
        coverage = self.icon_coverage(name, size) if rgb else None
        if coverage is None:
            return None
        pixels = bytearray()
        for alpha in coverage:
            pixels.extend((*rgb, alpha))
        photo = tk.PhotoImage(master=self, data=base64.b64encode(self.png_rgba(size, size, bytes(pixels))).decode("ascii"), format="png")
        cache[key] = photo
        return photo

    def line_icon_flush_left(self, name, size, color):
        """line_icon with its empty left columns cut off, so the drawn line
        starts on the same edge as the text under it (the icon's square has
        room around the glyph, which pushed the Today flame ~5px in)."""
        cache = self.__dict__.setdefault("_icon_photo_cache", {})
        key = ("flush_left", name, size, color)
        if key in cache:
            return cache[key]
        photo = self.line_icon(name, size, color)
        coverage = self.icon_coverage(name, size) if photo else None
        if not coverage:
            return photo
        inset = next((x for x in range(size) if any(coverage[y * size + x] > 40 for y in range(size))), 0)
        if not inset:
            return photo
        try:
            trimmed = tk.PhotoImage(master=self, width=size - inset, height=size)
            trimmed.tk.call(trimmed, "copy", photo, "-from", inset, 0, size, size)
        except tk.TclError:
            return photo
        cache[key] = trimmed
        return trimmed

    def tone_color(self, tone):
        """The text-strength colour of a tone ("pine", "amber", ...)."""
        return COLORS.get(TONE_KEYS.get(tone, "primary"), COLORS["primary"])

    def tone_tile(self, icon, tone=None, size=36, icon_size=20):
        """A line icon in its tone on a soft rounded tile of the same tone.

        One cached picture (tile and icon together, transparent outside the
        rounded corners, so a row's hover tint shows around it), so a list
        row still costs a single label.
        """
        tone = tone or ICON_TONES.get(icon, "pine")
        fg = self.tone_color(tone)
        tile_px, glyph_px = self.px(size), self.px(icon_size)
        tile = self.blend_hex(COLORS["surface"], fg, 0.13 if self.theme == "light" else 0.2)
        cache = self.__dict__.setdefault("_tone_tile_cache", {})
        key = (icon, tile_px, glyph_px, fg, tile)
        if key in cache:
            return cache[key]
        fg_rgb, tile_rgb = self.hex_to_rgb(fg), self.hex_to_rgb(tile)
        coverage = self.icon_coverage(icon, glyph_px) if fg_rgb and tile_rgb else None
        if coverage is None:
            return None
        offset = (tile_px - glyph_px) // 2
        mask = self.rounded_tile_mask(tile_px)
        pixels = bytearray()
        for y in range(tile_px):
            for x in range(tile_px):
                alpha = mask[y * tile_px + x]
                gx, gy = x - offset, y - offset
                ink = coverage[gy * glyph_px + gx] / 255 if 0 <= gx < glyph_px and 0 <= gy < glyph_px else 0
                pixels.extend(round(t + (f - t) * ink) for t, f in zip(tile_rgb, fg_rgb))
                pixels.append(alpha)
        photo = tk.PhotoImage(master=self, data=base64.b64encode(self.png_rgba(tile_px, tile_px, bytes(pixels))).decode("ascii"), format="png")
        cache[key] = photo
        return photo

    def rounded_tile_mask(self, tile_px):
        """Coverage (0-255 per pixel) of a rounded square, 4x4 supersampled.

        The same for every icon tile of a size, so worked out once: in Python
        it was about half of building Today the first time (four tiles)."""
        masks = self.__dict__.setdefault("_tile_mask_cache", {})
        if tile_px in masks:
            return masks[tile_px]
        radius = tile_px * 0.3
        samples = (0.125, 0.375, 0.625, 0.875)
        mask = bytearray()
        for y in range(tile_px):
            for x in range(tile_px):
                hits = 0
                for sy in samples:
                    for sx in samples:
                        px_, py_ = x + sx, y + sy
                        dx = max(radius - px_, 0, px_ - (tile_px - radius))
                        dy = max(radius - py_, 0, py_ - (tile_px - radius))
                        if dx * dx + dy * dy <= radius * radius:
                            hits += 1
                mask.append(hits * 255 // 16)
        masks[tile_px] = bytes(mask)
        return masks[tile_px]

    def hex_to_rgb(self, hex_color):
        raw = str(hex_color).lstrip("#")
        if len(raw) != 6:
            return None
        try:
            return tuple(int(raw[index:index + 2], 16) for index in (0, 2, 4))
        except ValueError:
            return None

    def png_rgba(self, width, height, rgba):
        def chunk(kind, data):
            payload = kind + data
            checksum = zlib.crc32(payload) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + payload + struct.pack(">I", checksum)

        rows = bytearray()
        stride = width * 4
        for y in range(height):
            rows.append(0)
            start = y * stride
            rows.extend(rgba[start:start + stride])
        header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b"")

    def pillow_modules(self):
        if self._pillow_modules is not None:
            return self._pillow_modules
        if self._pillow_unavailable:
            return None
        try:
            from PIL import Image, ImageDraw, ImageTk
        except ImportError:
            self._pillow_unavailable = True
            return None
        self._pillow_modules = (Image, ImageDraw, ImageTk)
        return self._pillow_modules

    def draw_memorypal_logo(self, canvas, size):
        """Render the generated MemoryPal icon into the navigation rail."""
        try:
            size = int(size)
            bg = canvas.cget("bg") or COLORS["rail"]
            source_png = self.logo_source_path
            source_mtime = source_png.stat().st_mtime_ns if source_png and source_png.exists() else None
            key = (size, bg, str(source_png) if source_png else "", source_mtime)
            photo = self.logo_photo_cache.get(key)
            if photo is None:
                if source_png and source_png.exists():
                    modules = self.pillow_modules()
                    if modules:
                        Image, _ImageDraw, ImageTk = modules
                        with Image.open(source_png) as source_image:
                            image = source_image.convert("RGBA")
                        if image.size != (size, size):
                            resampling = getattr(Image, "Resampling", Image)
                            lanczos = getattr(resampling, "LANCZOS", getattr(Image, "LANCZOS", 1))
                            image = image.resize((size, size), lanczos)
                        photo = ImageTk.PhotoImage(image)
                    else:
                        pixels = icon_pixels(size)
                        bg_rgb = [value // 256 for value in self.winfo_rgb(bg)]
                        rows = []
                        for row in pixels:
                            colors = []
                            for red, green, blue, alpha in row:
                                if alpha < 255:
                                    ratio = alpha / 255
                                    red = round(red * ratio + bg_rgb[0] * (1 - ratio))
                                    green = round(green * ratio + bg_rgb[1] * (1 - ratio))
                                    blue = round(blue * ratio + bg_rgb[2] * (1 - ratio))
                                colors.append(f"#{red:02x}{green:02x}{blue:02x}")
                            rows.append("{" + " ".join(colors) + "}")
                        photo = tk.PhotoImage(width=size, height=size)
                        photo.put(" ".join(rows))
                else:
                    pixels = icon_pixels(size)
                    bg_rgb = [value // 256 for value in self.winfo_rgb(bg)]
                    rows = []
                    for row in pixels:
                        colors = []
                        for red, green, blue, alpha in row:
                            if alpha < 255:
                                ratio = alpha / 255
                                red = round(red * ratio + bg_rgb[0] * (1 - ratio))
                                green = round(green * ratio + bg_rgb[1] * (1 - ratio))
                                blue = round(blue * ratio + bg_rgb[2] * (1 - ratio))
                            colors.append(f"#{red:02x}{green:02x}{blue:02x}")
                        rows.append("{" + " ".join(colors) + "}")
                    photo = tk.PhotoImage(width=size, height=size)
                    photo.put(" ".join(rows))
                if len(self.logo_photo_cache) > 12:
                    self.logo_photo_cache.clear()
                self.logo_photo_cache[key] = photo
            canvas.create_image(size // 2, size // 2, image=photo, anchor="center")
            canvas._memorypal_logo = photo
            return True
        except Exception:
            return False

    def apply_app_icon(self, window=None):
        target = window or self
        if self.app_icon_path is None:
            source_icon = bundled_resource_path("assets", "memorypal.ico")
            if source_icon and source_icon.exists():
                self.app_icon_path = source_icon
            for folder in (app_paths.DATA_DIR, Path(os.environ.get("TEMP", "."))):
                if self.app_icon_path:
                    break
                try:
                    self.app_icon_path = ensure_icon_file(folder / "memorypal.ico")
                    break
                except OSError:
                    self.app_icon_path = None
        if not self.app_icon_path:
            return
        try:
            if target is self:
                target.iconbitmap(default=str(self.app_icon_path))
            else:
                target.iconbitmap(str(self.app_icon_path))
        except tk.TclError:
            pass

    def exit_fullscreen(self):
        if self.is_fullscreen:
            self.toggle_true_fullscreen()

    def close_window(self, window=None):
        target = window or self
        try:
            target.destroy()
        except tk.TclError:
            pass

    # The rail holds five destinations, like the phone's tabs. Every other
    # page lives inside one of them (and stays reachable through the page
    # finder and Back). Today and Progress are existing pages; Study, Create
    # and Brain training are hub pages listing what they hold. The app has
    # two halves: Study is for learning your own material (review, memory
    # techniques, the repetition path, quizzes), Brain training keeps memory
    # sharp in general (puzzles, everyday memory). The Brain training hub's
    # key stays "practice" so saved page state and plan steps still find it.
    HUBS = (
        ("dashboard", "Today", "Td"),
        ("study", "Study", "St"),
        ("create", "Create", "Cr"),
        ("practice", "Brain training", "Bt"),
        ("stats", "Progress", "Pg"),
    )
    HUB_PAGES = {
        "dashboard": ("plan",),
        "study": ("review", "talkback", "quiz", "tools", "shuffle"),
        "create": ("capture", "decks", "library"),
        "practice": ("games", "elder"),
        "stats": (),
    }

    def rail_items(self):
        return list(self.HUBS)

    def hub_for(self, view):
        """The tab a page belongs to (pages outside the hubs map to themselves)."""
        for hub, pages in self.HUB_PAGES.items():
            if view == hub or view in pages:
                return hub
        # AI notes open from the set builder, so they sit under Create.
        return "create" if view == "ainotes" else view

    def default_nav_items(self):
        return [
            ("dashboard", "Today", "D"),
            ("elder", "Everyday Memory", "Em"),
            ("decks", "Sets", "De"),
            ("plan", "Study plan", "P"),
            ("capture", "New set", "C"),
            ("review", "Review", "R"),
            ("talkback", "Talk-back study", "Tb"),
            ("quiz", "Quiz", "Q"),
            ("tools", "Memory techniques", "A"),
            ("shuffle", "Repetition path", "Rp"),
            ("games", "Puzzles", "Pu"),
            ("library", "Library", "L"),
            ("stats", "Progress", "S"),
        ]

    def ordered_nav_items(self):
        defaults = self.default_nav_items()
        by_key = {key: item for key, *item in defaults}
        ordered = []
        for key in self.store.nav_order:
            if key in by_key:
                label, short = by_key.pop(key)
                ordered.append((key, label, short))
        ordered.extend((key, label, short) for key, label, short in defaults if key in by_key)
        return ordered

    def set_nav_order(self, keys):
        defaults = [key for key, _label, _short in self.default_nav_items()]
        valid = set(defaults)
        ordered = [key for key in keys if key in valid]
        for key in defaults:
            if key not in ordered:
                ordered.append(key)
        self.store.nav_order = ordered
        self.store.save()

    def destroy_transition_cover(self, cover):
        if not cover:
            return
        try:
            if cover.winfo_exists():
                cover.destroy()
        except tk.TclError:
            pass
        if getattr(self, "root_cover", None) is cover:
            self.root_cover = None

    def fade_frame_cover(self, cover, step=0):
        # Tk child widgets can't be partially transparent, so any animated
        # reveal (wipes, stipple "fades") shows as a sliding edge or popping
        # texture. Instead the cover hides the new page while it is built
        # and laid out, then is removed in a single step once geometry has
        # settled, which reads as a clean cut with no half-drawn frames.
        if not cover or not cover.winfo_exists():
            return
        try:
            self.update_idletasks()
        except tk.TclError:
            pass
        self.destroy_transition_cover(cover)

    def start_transition_cover(self, scope="content"):
        try:
            self.update_idletasks()
        except tk.TclError:
            return None
        parent = self if scope == "root" else getattr(self, scope, None)
        if parent is None or not parent.winfo_exists():
            return None
        color = COLORS["bg"]
        cover = tk.Canvas(parent, bg=color, highlightthickness=0, bd=0)
        cover.memorypal_scope = scope
        cover.memorypal_cover_color = color
        cover.place(relx=0, rely=0, relwidth=1, relheight=1)
        cover.bind("<Configure>", lambda _event, target=cover: self.paint_cover(target), add="+")
        self.paint_cover(cover)
        self.raise_widget(cover)
        cover.update_idletasks()
        return cover

    def rebuild_shell(self, view=None, refresh_styles=False, cover=None, use_cover=True):
        current = view or self.current_view
        if use_cover and cover is None:
            # Build the new shell under a snapshot of the old one, then swap
            # in one frame; the canvas cover is only the fallback.
            self.run_hidden_change(
                lambda: self.rebuild_shell(current, refresh_styles, use_cover=False),
                fallback=lambda: self._rebuild_shell_covered(current, refresh_styles),
            )
            return
        self._rebuild_shell_covered(current, refresh_styles, cover, use_cover)

    def _rebuild_shell_covered(self, current, refresh_styles=False, cover=None, use_cover=True):
        if use_cover:
            cover = cover or self.start_root_cover()
        self.kept_pages().clear()
        for child in self.winfo_children():
            if child is cover:
                continue
            child.destroy()
        self.configure(bg=COLORS["bg"])
        if cover and cover.winfo_exists():
            cover.memorypal_cover_color = COLORS["bg"]
            cover.configure(bg=COLORS["bg"])
            self.paint_cover(cover)
            self.raise_widget(cover)
            cover.update()
        if refresh_styles:
            self._styles()
        self._shell()
        self.after_idle(self.theme_title_bar)
        self.show_view(current, transition=False)
        if cover is None:
            return
        self.raise_widget(cover)
        self.after(70, lambda: self.fade_simple_cover(cover))

    def update_cover_geometry(self, cover):
        if not cover or not cover.winfo_exists():
            return
        try:
            cover.place_configure(relx=0, rely=0, relwidth=1, relheight=1)
            self.raise_widget(cover)
        except tk.TclError:
            pass

    def make_frame_cover(self, scope="root"):
        if scope == "root":
            parent = self
        elif scope == "main":
            parent = self.main
        elif scope == "rail":
            parent = self.rail
        else:
            parent = self.content
        if not parent.winfo_viewable():
            return None
        color = COLORS["bg"]
        cover = tk.Canvas(parent, bg=color, highlightthickness=0, bd=0)
        cover.memorypal_scope = scope
        cover.memorypal_cover_color = color
        cover.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.paint_cover(cover)
        cover.bind("<Configure>", lambda _event, target=cover: self.paint_cover(target), add="+")
        self.raise_widget(cover)
        cover.update()
        return cover

    def paint_cover(self, cover, stipple=None):
        if not cover or not cover.winfo_exists():
            return
        try:
            if stipple is None:
                stipple = getattr(cover, "memorypal_cover_stipple", "")
            cover.memorypal_cover_stipple = stipple
            cover.delete("all")
            color = getattr(cover, "memorypal_cover_color", COLORS["bg"])
            cover.configure(bg=color)
            width = max(1, cover.winfo_width())
            height = max(1, cover.winfo_height())
            cover.create_rectangle(0, 0, width, height, fill=color, outline="", stipple=stipple, tags="veil")
        except tk.TclError:
            pass

    def start_root_cover(self, prefer_fade=True):
        self.update_idletasks()
        if not self.winfo_viewable():
            return None
        self.destroy_transition_cover(self.root_cover)
        cover = self.start_transition_cover("root")
        self.root_cover = cover
        return cover

    def fade_simple_cover(self, cover, step=0):
        if not cover or not cover.winfo_exists():
            return
        self.raise_widget(cover)
        if getattr(self, "accessibility", {}).get("reduce_motion"):
            self.after(110, lambda target=cover: self.destroy_transition_cover(target))
            return
        self.fade_frame_cover(cover, step=step)

    def show_popup_window(self, top, owner, width=None, height=None, modal=True):
        # width/height are the preferred size; the popup still grows to fit
        # what it holds (a fixed size clipped buttons and text at the larger
        # text sizes) and is capped to, and kept on, the screen.
        try:
            if top.wm_overrideredirect():
                # A borderless popup on a same-coloured page needs an edge.
                top.configure(highlightthickness=max(1, self.px(1)), highlightbackground=COLORS["line"], highlightcolor=COLORS["line"])
        except tk.TclError:
            pass
        top.update_idletasks()
        popup_width = max(width or 0, top.winfo_reqwidth(), self.px(360))
        if width:
            # Wrapped labels asked for their width at the preferred size; let
            # them settle at the final width before measuring the height.
            top.geometry(f"{popup_width}x{max(1, top.winfo_reqheight())}")
            top.update_idletasks()
        popup_height = max(height or 0, top.winfo_reqheight(), self.px(120))
        left, s_top, right, bottom = self.screen_bounds(owner)
        margin = self.px(8)
        popup_width = min(popup_width, right - left - margin * 2)
        popup_height = min(popup_height, bottom - s_top - margin * 2)
        x = owner.winfo_rootx() + (owner.winfo_width() - popup_width) // 2
        y = owner.winfo_rooty() + max(0, (owner.winfo_height() - popup_height) // 3)
        x = max(left + margin, min(x, right - margin - popup_width))
        y = max(s_top + margin, min(y, bottom - margin - popup_height))
        top.geometry(f"{popup_width}x{popup_height}+{x}+{y}")
        self.reveal_window(top, owner)
        if not height:
            # Labels that wrap to their final width only once shown (names,
            # descriptions) can need fewer lines than were measured; fit the
            # height again so no empty band is left under the buttons.
            def refit():
                try:
                    wanted = min(max(top.winfo_reqheight(), self.px(120)), bottom - s_top - margin * 2)
                    if abs(wanted - top.winfo_height()) > self.px(2):
                        top.geometry(f"{top.winfo_width()}x{wanted}")
                except tk.TclError:
                    pass
            top.after(60, refit)
        previous_grab = None
        if modal:
            previous_grab = top.grab_current()
            top.grab_set()
        self.activate_popup(top, owner, previous_grab)

    def activate_popup(self, top, owner, previous_grab=None):
        """Make a popup the active window, and give focus back when it closes.

        Borderless (override-redirect) windows are shown without being
        activated, so Windows keeps sending keystrokes to the window
        underneath. Typing into a popup's box then only worked when Tk
        happened to pass the keys along. Activating the popup sends keys to
        it every time.
        """
        def activate():
            try:
                if not top.winfo_exists():
                    return
                top.focus_force()
                hwnd = self.window_handle(top)
                if hwnd and sys.platform.startswith("win"):
                    import ctypes

                    ctypes.windll.user32.SetForegroundWindow(hwnd)
            except (tk.TclError, AttributeError, OSError):
                pass

        activate()

        def give_back(event):
            if event.widget is not top:
                return

            def restore():
                try:
                    # A dialog opened from another popup (like Profiles) takes
                    # over its grab; hand it back so that popup stays modal.
                    if previous_grab is not None and previous_grab is not top and previous_grab.winfo_exists():
                        previous_grab.grab_set()
                    if owner is not None and owner.winfo_exists() and owner.winfo_ismapped():
                        owner.focus_force()
                except tk.TclError:
                    pass

            try:
                self.after_idle(restore)
            except tk.TclError:
                pass

        top.bind("<Destroy>", give_back, add="+")
        if sys.platform.startswith("win"):
            self.hand_back_on_close(top, owner)

    def hand_back_on_close(self, top, owner):
        """Make the owner the active window just before a popup closes.

        When the active window is destroyed, Windows activates whichever
        window is next in its list. After a trip to the browser (Drive or
        Google sign-in) that is the browser, so it flashed to the front for
        a moment before MemoryPal took focus back: the flicker seen when
        some dialogs close. Activating the owner first (the popup still
        sits above it, as owned windows do) leaves nothing to hand over.
        """
        def before_close():
            try:
                if owner is not None and owner.winfo_exists() and owner.winfo_ismapped() and top.winfo_exists():
                    hwnd = self.window_handle(owner)
                    if hwnd:
                        import ctypes

                        ctypes.windll.user32.SetForegroundWindow(hwnd)
            except (tk.TclError, AttributeError, OSError):
                pass

        top._before_close = before_close
        try:
            if not top.protocol("WM_DELETE_WINDOW"):
                # Without a handler Tk closes the window itself, past
                # Toplevel.destroy (see _destroy_toplevel).
                top.protocol("WM_DELETE_WINDOW", top.destroy)
        except tk.TclError:
            pass

    def window_handle(self, window):
        try:
            import ctypes
            from ctypes import wintypes

            get_ancestor = ctypes.windll.user32.GetAncestor
            get_ancestor.restype = wintypes.HWND
            get_ancestor.argtypes = (wintypes.HWND, ctypes.c_uint)
            return get_ancestor(window.winfo_id(), 2)  # GA_ROOT: the real top-level window
        except (AttributeError, OSError, tk.TclError):
            return None

    def own_window(self, top, owner):
        """Keep a borderless popup above the window it belongs to.

        On Windows, Tk turns a borderless window marked transient into a
        child window, and Windows never lets a child window be the active
        one, so it can't get keyboard focus (typing in it only worked by
        chance). Instead the owner is set directly when the popup is shown:
        it still stays above its owner, and it can be activated.
        """
        if sys.platform.startswith("win"):
            top._native_owner = owner
        else:
            top.transient(owner)

    def apply_native_owner(self, top):
        owner = getattr(top, "_native_owner", None)
        if owner is None:
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            setter = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
            setter.restype = ctypes.c_void_p
            setter.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p)
            hwnd, owner_hwnd = self.window_handle(top), self.window_handle(owner)
            if hwnd and owner_hwnd:
                setter(hwnd, -8, owner_hwnd)  # GWLP_HWNDPARENT: the owner window
        except (AttributeError, OSError, tk.TclError):
            pass

    def theme_title_bar(self, window=None):
        """Dark or light system title bar to match the theme (Windows 10/11
        through DWM, macOS through Tk's appearance style); a no-op elsewhere
        and on the borderless windows that draw their own bar."""
        window = window or self
        dark = self.theme == "dark"
        try:
            if IS_MAC:
                windowtheme.apply_mac(window, dark)
                return
            if not sys.platform.startswith("win") or window.wm_overrideredirect():
                return
            windowtheme.apply_windows(self.window_handle(window), dark, caption=COLORS["bg"], text=COLORS["ink"], border=COLORS["line"])
            windowtheme.set_background_brush(self.window_handle(window), COLORS["bg"])
            try:
                fill = window.cget("bg") if window is not self else COLORS["bg"]
                red, green, blue = (value // 257 for value in self.winfo_rgb(fill))
                fill = f"#{red:02x}{green:02x}{blue:02x}"
            except tk.TclError:
                fill = COLORS["bg"]
            if not os.environ.get("MEMORYPAL_PROBE_NO_ERASE"):
                windowtheme.fill_on_erase(window.winfo_id(), fill)
        except (tk.TclError, AttributeError):
            pass

    def reveal_window(self, top, owner=None):
        """Map a window invisibly, let it lay out and paint, then show it at once.

        No fade: the window stays out of sight (cloaked on Windows, fully
        transparent elsewhere) until every geometry and paint pass has run,
        so its first visible frame is the finished one.
        """
        cloaked = self.map_hidden(top)
        self.theme_title_bar(top)
        self.apply_native_owner(top)
        try:
            if top.wm_overrideredirect() and windowtheme.round_popup(self.window_handle(top), COLORS["line"]):
                # Windows 11 draws the rounded edge, border and shadow itself.
                top.configure(highlightthickness=0)
        except tk.TclError:
            pass
        if owner is not None:
            top.lift(owner)
        else:
            top.lift()
        for _ in range(4):
            top.update_idletasks()
            if not flush_pending_paint(top):
                break
        if cloaked:
            # Ask for every part to be drawn now, while still out of sight:
            # on some PCs a hidden window was not asked to draw until it was
            # shown, and then filled in piece by piece in view.
            try:
                import ctypes

                ctypes.windll.user32.RedrawWindow(top.winfo_id(), None, None, 0x0001 | 0x0080 | 0x0100)
            except (AttributeError, OSError, tk.TclError):
                pass
            for _ in range(4):
                top.update_idletasks()
                if not flush_pending_paint(top):
                    break
        try:
            import ctypes

            ctypes.windll.dwmapi.DwmFlush()
        except (AttributeError, OSError):
            pass
        hwnd = self.window_handle(top)
        if not (cloaked and windowtheme.cloak(hwnd, False)):
            try:
                top.attributes("-alpha", 1.0)
            except tk.TclError:
                pass
            windowtheme.drop_layered(hwnd)
        top._mp_cloaked = False
        if IS_WINDOWS and hwnd:
            # Minimise, maximise and restore animate as usual again once the
            # window is on screen (map_hidden left its opening one out).
            # On the app, not the dialog: Tkinter forgets a destroyed
            # window's pending callback but Tk still fires its name, and a
            # dialog closed within 600ms then called whatever new callback
            # reused that name (a page's key binding, with no event).
            self.after(600, lambda: top.winfo_exists() and winfullscreen.set_transitions(hwnd, True))

    def map_hidden(self, top):
        """Map a window without showing it yet. Returns True if it is cloaked.

        It is mapped fully transparent, then on Windows handed to the
        compositor's cloak and made an ordinary window again while out of
        sight: Tk leaves a once-transparent window layered, and a layered
        window let the desktop show through for a frame when it grew.
        """
        if getattr(top, "_mp_cloaked", False):
            return True
        try:
            top.attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        top.deiconify()
        hwnd = self.window_handle(top)
        cloaked = windowtheme.cloak(hwnd, True)
        if IS_WINDOWS and hwnd:
            # Before anything else touches the new window: its first surface
            # is erased with the class brush (none yet, so white), and making
            # it an ordinary window again below gives it a fresh surface.
            # Fill both with the page colour, and leave out Windows' own
            # opening animation, which could start from that white surface:
            # it showed as a white box for a moment on a first start.
            try:
                fill = top.cget("bg") if top is not self else COLORS["bg"]
                red, green, blue = (value // 257 for value in self.winfo_rgb(fill))
                fill = f"#{red:02x}{green:02x}{blue:02x}"
            except tk.TclError:
                fill = COLORS["bg"]
            windowtheme.set_background_brush(hwnd, COLORS["bg"])
            if not os.environ.get("MEMORYPAL_PROBE_NO_ERASE"):
                windowtheme.fill_on_erase(top.winfo_id(), fill)
            winfullscreen.set_transitions(hwnd, False)
        if cloaked:
            try:
                top.attributes("-alpha", 1.0)
            except tk.TclError:
                pass
            windowtheme.drop_layered(self.window_handle(top))
        top._mp_cloaked = cloaked
        return cloaked

    def _display_scales(self):
        try:
            dpi = float(self.winfo_fpixels("1i"))
        except tk.TclError:
            dpi = BASE_DPI
        dpi_scale = clamp(dpi / BASE_DPI, 1.0, 1.65)
        screen_w = max(1, self.winfo_screenwidth())
        screen_h = max(1, self.winfo_screenheight())
        size_scale = clamp(min(screen_w / 1536, screen_h / 960), 0.92, 1.14)
        return dpi_scale, size_scale

    def accessibility_multiplier(self):
        return {
            "Comfort": 1.0,
            "Large": 1.14,
            "Extra Large": 1.28,
        }.get(self.accessibility.get("text_size", "Comfort"), 1.0)

    def apply_accessibility_palette(self):
        if not self.accessibility.get("high_contrast"):
            return
        if self.theme == "light":
            COLORS.update({
                "bg": "#f1eee7",
                "surface": "#ffffff",
                "alt": "#e3ddd0",
                "muted": "#35322c",
                "line": "#9c9584",
                "soft_line": "#7d7767",
                "field_line": "#5c574e",
                "primary": "#0b5446",
                "primary_dark": "#073f34",
                "rail": "#0c0c0b",
                "rail_hover": "#211f1c",
            })
        else:
            COLORS.update({
                "bg": "#0b0b0a",
                "surface": "#151514",
                "alt": "#2a2926",
                "muted": "#dcd8cf",
                "line": "#838076",
                "soft_line": "#9c988d",
                "field_line": "#b4b0a5",
                "primary": "#8be0c8",
                "primary_dark": "#63c9ae",
                "rail": "#050505",
                "rail_hover": "#1d1d1b",
            })

    def apply_theme_palette(self):
        COLORS.clear()
        COLORS.update(DARK_COLORS if self.theme == "dark" else LIGHT_COLORS)
        self.apply_accessibility_palette()

    def apply_accessibility_preferences(self):
        self.accessibility = normalize_accessibility(self.accessibility)
        multiplier = self.accessibility_multiplier()
        self.font_scale = clamp(self.base_font_scale * multiplier, 0.96, 1.48)
        self.ui_scale = clamp(self.base_ui_scale * (1 + (multiplier - 1) * 0.55), 0.95, 1.55)
        self.apply_theme_palette()

    def update_accessibility_preference(self, key, value, rebuild=True):
        # Start from the saved copy, which may have just synced from another device.
        self.accessibility = dict(normalize_accessibility(self.store.accessibility))
        self.accessibility[key] = value
        self.accessibility = normalize_accessibility(self.accessibility)
        self.store.accessibility = dict(self.accessibility)
        self.store.save()
        if rebuild:
            self.save_current_draft()
            self.apply_accessibility_preferences()
            self.rebuild_shell(self.current_view, refresh_styles=True)

    def apply_senior_layout_defaults(self):
        self.accessibility.update({
            "text_size": "Large",
            "high_contrast": True,
            "reduce_motion": True,
            "simple_language": True,
            "caregiver_mode": True,
            "more_time": True,
        })
        self.store.accessibility = normalize_accessibility(self.accessibility)
        self.set_nav_order(["dashboard", "elder", "capture", "review", "games", "library", "stats", "settings"])
        self.apply_accessibility_preferences()
        self.rebuild_shell("settings", refresh_styles=True)
        self.toast_message("Senior-friendly layout applied.")

    def speak(self, text, quiet=False):
        """Read text aloud with the system voice (slower when More time is on)."""
        self._reset_speak_button()
        if not self.speaker.speak(text, slow=self.accessibility.get("more_time", False)):
            if normalize_space(text) and not quiet:
                self.toast_message("Read aloud isn't available on this computer.")
            return False
        return True

    def stop_speaking(self):
        self.speaker.stop()
        self._reset_speak_button()

    def _reset_speak_button(self):
        button = getattr(self, "_speaking_button", None)
        self._speaking_button = None
        if button is not None:
            try:
                if button.winfo_exists():
                    button._memorypal_set(False)
            except tk.TclError:
                pass

    def speak_button(self, parent, text, label="Read aloud", compact=False):
        """The read-aloud control used everywhere a card, note or answer is shown.

        A speaker icon (with "Read aloud" unless compact) that turns into Stop
        while reading. text may be a string or a function returning one, so
        it reads what is on screen at the moment it is pressed. It is a normal
        button: Tab reaches it, Space or Enter presses it, and changing page
        stops the voice.
        """
        source = text if callable(text) else (lambda: text)
        size = self.px(18)
        button = ttk.Button(parent, style="Link.TButton" if compact else "TButton", cursor="hand2", takefocus=1)

        def show(speaking):
            icon = self.line_icon("stop" if speaking else "speaker", size, COLORS["primary"] if compact else COLORS["ink"])
            words = "Stop" if speaking else label
            if icon is not None:
                button._memorypal_icon = icon
                button.configure(image=icon, compound="image" if compact else "left", text="" if compact else f" {words}")
            else:
                button.configure(text=words)

        def watch():
            if not button.winfo_exists() or getattr(self, "_speaking_button", None) is not button:
                return
            if self.speaker.speaking():
                button.after(250, watch)
            else:
                self._reset_speak_button()

        def press():
            if getattr(self, "_speaking_button", None) is button and self.speaker.speaking():
                self.stop_speaking()
                return
            if self.speak(source()):
                self._speaking_button = button
                show(True)
                button.after(250, watch)

        button._memorypal_set = show
        button.configure(command=press)
        button.bind("<Return>", lambda _event: (press(), "break")[1])
        show(False)
        self.add_tooltip(button, f"{label} with the computer's own voice. Works offline. Press again to stop.")
        return button

    def read_aloud_button(self, parent, text, label="Read aloud"):
        return self.speak_button(parent, text, label)

    def show_focus_outline(self):
        # Keyboard users must always see where focus is (WCAG 2.4.7), so the
        # ring is always on; the setting and high contrast make it thicker.
        return True

    def strong_focus_outline(self):
        return bool(self.accessibility.get("focus_outline") or self.accessibility.get("high_contrast"))

    def focus_thickness(self):
        return max(2, self.px(3 if self.strong_focus_outline() else 2))

    def focus_color(self):
        return COLORS.get("focus", "#f2c14e")

    def keyboard_link(self, widget, handler):
        """Make a clickable label reachable with Tab and work with Enter or Space.

        No inner padding: the focus ring already sits around the text, and
        the extra pixel put links to the right of the text above them."""
        widget.configure(
            takefocus=1,
            padx=0,
            highlightthickness=self.focus_thickness(),
            highlightbackground=widget.cget("bg"),
            highlightcolor=self.focus_color(),
        )
        for sequence in ("<Button-1>", "<Return>", "<KP_Enter>", "<space>"):
            widget.bind(sequence, handler)

    def pace(self, milliseconds):
        """Stretch timed displays when the More time preference is on."""
        return int(milliseconds * (2 if self.accessibility.get("more_time") else 1))

    def plain(self, normal, simple):
        return simple if self.accessibility.get("simple_language") else normal

    def describe_assessment(self, checked):
        if not self.accessibility.get("simple_language"):
            detail = checked["detail"].strip().rstrip(".")
            return f"{checked['label']}, a {checked['score']}% match." + (f" {detail}." if detail else "")
        message = {
            "Easy": "Well done, you remembered it.",
            "Good": "Nearly all there.",
            "Review": "You remembered part of it.",
            "Again": "Not quite yet. That's okay, it will come back soon.",
        }.get(checked["bucket"], checked["label"])
        if checked["detail"].startswith("Missing key cues:"):
            message += " Words that would help: " + checked["detail"].split(":", 1)[1].strip() + "."
        return message

    def rating_label(self, bucket):
        return self.plain(bucket, {"Again": "Not yet", "Review": "Hard", "Good": "Got it", "Easy": "Easy"}.get(bucket, bucket))

    def px(self, value):
        return max(1, int(round(value * self.ui_scale)))

    def font(self, family, size):
        size = max(8, int(round(size * self.font_scale)))
        if family in ("Segoe UI", "Segoe UI Semibold", "Segoe UI Bold"):
            system = self.system_ui_family()
            if system:
                # Off Windows, ask for the system's own UI font (San Francisco
                # on a Mac) instead of letting Tk swap Segoe for a lookalike,
                # which also dropped the Semibold weight from every heading.
                return (system, size) if family == "Segoe UI" else (system, size, "bold")
        if family == "Segoe UI Bold":
            # Page titles and card headings, bold as on the phone (700); the
            # smaller headings stay Semibold (600), as the phone's do.
            return ("Segoe UI", size, "bold")
        return (family, size)

    def system_ui_family(self):
        """The platform UI font to use instead of Segoe UI, or None to keep Segoe."""
        cached = getattr(self, "_system_ui_family", False)
        if cached is not False:
            return cached
        family = None
        if self.available_font("Segoe UI", fallback="") != "Segoe UI":
            try:
                # Read before _styles points TkDefaultFont at the body font.
                family = tkfont.nametofont("TkDefaultFont", root=self).actual("family") or None
            except (tk.TclError, TypeError):
                family = None
        self._system_ui_family = family
        return family

    def available_font(self, *families, fallback="Segoe UI Symbol"):
        if self._font_families is None:
            try:
                self._font_families = set(tkfont.families(self))
            except tk.TclError:
                self._font_families = set()
        for family in families:
            if family in self._font_families:
                return family
        return fallback

    def pad(self, *values):
        return tuple(self.px(value) for value in values)

    def text_lift(self, font):
        """Pixels to lift one line of text so it looks centred.

        Tk centres a label on its full line height (ascent + descent), but
        lowercase and capital letters sit above the descent, so text in a
        padded button looks low. Measured with Segoe UI on Windows: with no
        lift capitals are centred and lowercase sits 2px low; this lift (1px
        at 100% scale, 2px at 125-150%) sits between the two, since most
        labels are lowercase after a capital."""
        try:
            linespace = int(tkfont.Font(root=self, font=font).metrics("linespace"))
        except (tk.TclError, TypeError, ValueError):
            return 0
        return max(1, round(linespace * 0.06))

    def text_icon_drop(self, font):
        """Pixels to lower an icon set beside one line of text.

        Tk centres a picture on the text's whole line box, but the eye
        reads a word's middle at the middle of its capitals, which sit
        above the descent. With Segoe UI that left every tab icon and the
        Feedback bubble 1-2px above their words on Windows; fonts whose
        capitals already sit in the middle of the line get 0."""
        cache = self.__dict__.setdefault("_icon_drop_cache", {})
        key = str(font)
        if key in cache:
            return cache[key]
        try:
            measure = tkfont.Font(root=self, font=font)
            size = measure.actual("size")
            em = -size if size < 0 else size * float(self.tk.call("tk", "scaling"))
            metrics = measure.metrics()
            drop = max(0, round((metrics["ascent"] - metrics["descent"] - 0.7 * em) / 2))
        except (tk.TclError, TypeError, ValueError):
            drop = 0
        cache[key] = drop
        return drop

    def dropped_icon(self, image, drop):
        """The picture with 2*drop clear rows on top, so a label that
        centres it shows the drawing drop pixels lower."""
        if not drop or image is None:
            return image
        cache = self.__dict__.setdefault("_dropped_icon_cache", {})
        key = (str(image), drop)
        if key not in cache:
            try:
                taller = tk.PhotoImage(master=self, width=image.width(), height=image.height() + 2 * drop)
                self.tk.call(taller.name, "copy", image.name, "-to", 0, 2 * drop)
            except (tk.TclError, AttributeError):
                taller = image
            cache[key] = taller
        return cache[key]

    def text_pad(self, x, y, font, right=None):
        """Button padding (left, top, right, bottom) with the text centred."""
        lift = self.text_lift(font)
        left, top = self.px(x), self.px(y)
        end = left if right is None else self.px(right)
        return (left, max(0, top - lift), end, top + lift)

    def screen_work_area(self):
        """(left, top, width, height) of the screen minus the taskbar or Dock."""
        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()
        if sys.platform.startswith("win"):
            try:
                import ctypes
                from ctypes import wintypes

                rect = wintypes.RECT()
                if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
                    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
            except (AttributeError, OSError, ValueError):
                pass
        if IS_MAC:
            # The menu bar and a typical Dock.
            return 0, 25, screen_w, screen_h - 25 - 70
        return 0, 0, screen_w, screen_h - self.px(40)

    def _set_window_size(self):
        """Open at a size that suits the screen, centred a little above the
        middle, and let the window shrink well below that.

        The old minimum was the scaled design size: at 150% on a 1080p screen
        it matched the starting height, so the window couldn't be made any
        shorter and barely any narrower. Pages scroll, and the tabs fold to
        icons when narrow, so the minimum only has to keep the layout whole.
        """
        left, top, work_w, work_h = self.screen_work_area()
        # Leave room for the title bar and window frame around the client area.
        frame_w, frame_h = self.px(16), self.px(40)
        room_w, room_h = max(1, work_w - frame_w), max(1, work_h - frame_h)
        # Most of a laptop screen, but not every pixel of a large monitor.
        width = min(self.px(BASE_WINDOW[0]), max(min(self.px(980), room_w), round(room_w * 0.86)))
        height = min(self.px(BASE_WINDOW[1]), max(min(self.px(640), room_h), round(room_h * 0.9)))
        min_width = min(self.px(BASE_MIN_WINDOW[0]), width)
        min_height = min(self.px(BASE_MIN_WINDOW[1]), height)
        x = left + max(0, (work_w - width - frame_w) // 2)
        y = top + max(0, round((work_h - height - frame_h) * 0.4))
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.minsize(min_width, min_height)

    def _styles(self):
        self.style = ttk.Style(self)
        self.style.theme_use("clam")
        # A blanket "*Font" option gives every ttk widget its own -font, and a
        # widget font beats the style font: every Title, H2 and Stat label
        # was drawn as 12pt body text. Set the default only for classic Tk
        # widgets (and ttk inputs, which take their font per widget), and let
        # the named default fonts cover everything else.
        body = self.font("Segoe UI", 12)
        for widget_class in ("Label", "Button", "Entry", "Text", "Listbox", "Checkbutton", "Radiobutton", "Menubutton", "Menu", "Message", "Spinbox", "TEntry", "TCombobox", "TSpinbox"):
            self.option_add(f"*{widget_class}.Font", body)
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
            try:
                tkfont.nametofont(name, root=self).configure(family=body[0], size=body[1])
            except (tk.TclError, TypeError):
                pass
        self.style.configure("Root.TFrame", background=COLORS["bg"])
        self.style.configure("Rail.TFrame", background=COLORS["rail"])
        self.style.configure("Page.TFrame", background=COLORS["bg"])
        # The page header sits straight on the window, like a macOS/Windows
        # title area: no card around it, so the page content is the first box.
        self.style.configure("Header.TFrame", background=COLORS["bg"], relief="flat", borderwidth=0)
        self.style.configure("Card.TFrame", background=COLORS["surface"], relief="flat", borderwidth=0)
        self.style.configure("AltCard.TFrame", background=COLORS["alt"], relief="flat", borderwidth=0)
        # "Warm" callouts are now quiet neutral insets; the orange boxes
        # shouted louder than the content they introduced.
        self.style.configure("WarmCard.TFrame", background=COLORS["alt"], relief="flat", borderwidth=0)
        self.style.configure("TLabel", background=COLORS["bg"], foreground=COLORS["ink"], font=self.font("Segoe UI", 12))
        self.style.configure("Muted.TLabel", background=COLORS["bg"], foreground=COLORS["muted"], font=self.font("Segoe UI", 11))
        self.style.configure("Card.TLabel", background=COLORS["surface"], foreground=COLORS["ink"], font=self.font("Segoe UI", 12))
        self.style.configure("CardMuted.TLabel", background=COLORS["surface"], foreground=COLORS["muted"], font=self.font("Segoe UI", 11))
        self.style.configure("Header.TLabel", background=COLORS["bg"], foreground=COLORS["ink"], font=self.font("Segoe UI", 12))
        self.style.configure("HeaderMuted.TLabel", background=COLORS["bg"], foreground=COLORS["muted"], font=self.font("Segoe UI", 11))
        self.style.configure("PageTitle.TLabel", background=COLORS["bg"], foreground=COLORS["ink"], font=self.font("Segoe UI Bold", 25))
        self.style.configure("AltCard.TLabel", background=COLORS["alt"], foreground=COLORS["ink"], font=self.font("Segoe UI", 12))
        self.style.configure("AltMuted.TLabel", background=COLORS["alt"], foreground=COLORS["muted"], font=self.font("Segoe UI", 11))
        self.style.configure("WarmCard.TLabel", background=COLORS["alt"], foreground=COLORS["ink"], font=self.font("Segoe UI", 11))
        self.style.configure("WarmMuted.TLabel", background=COLORS["alt"], foreground=COLORS["muted"], font=self.font("Segoe UI", 11))
        self.style.configure("Title.TLabel", background=COLORS["surface"], foreground=COLORS["ink"], font=self.font("Segoe UI Bold", 28))
        self.style.configure("H2.TLabel", background=COLORS["surface"], foreground=COLORS["ink"], font=self.font("Segoe UI Bold", 18))
        # A list item's own heading: a step under a panel's heading.
        self.style.configure("ItemTitle.TLabel", background=COLORS["surface"], foreground=COLORS["ink"], font=self.font("Segoe UI Semibold", 14))
        self.style.configure("AltH2.TLabel", background=COLORS["alt"], foreground=COLORS["ink"], font=self.font("Segoe UI Bold", 18))
        self.style.configure("WarmH2.TLabel", background=COLORS["alt"], foreground=COLORS["ink"], font=self.font("Segoe UI Semibold", 13))
        self.style.configure("Stat.TLabel", background=COLORS["surface"], foreground=COLORS["ink"], font=self.font("Segoe UI Bold", 34))
        self.style.configure("RailTitle.TLabel", background=COLORS["rail"], foreground=COLORS["white"], font=self.font("Segoe UI Semibold", 20))
        self.style.configure("RailText.TLabel", background=COLORS["rail"], foreground=COLORS["rail_muted"], font=self.font("Segoe UI", 12))
        self.style.configure("TEntry", padding=self.px(11), background=COLORS["input"], fieldbackground=COLORS["input"], foreground=COLORS["ink"], insertcolor=COLORS["ink"], bordercolor=COLORS["input"], lightcolor=COLORS["input"], darkcolor=COLORS["input"], relief="flat")
        # user2 = text is highlighted: no blinking cursor (see install_caret_hiding).
        self.style.map("TEntry", bordercolor=[("focus", COLORS["primary"])], lightcolor=[("focus", COLORS["input"])], darkcolor=[("focus", COLORS["input"])],
                       insertcolor=[("user2", COLORS["input"])], insertwidth=[("user2", 0)])
        self.style.configure("TCombobox", padding=self.px(11), background=COLORS["input"], fieldbackground=COLORS["input"], foreground=COLORS["ink"], bordercolor=COLORS["input"], lightcolor=COLORS["input"], darkcolor=COLORS["input"], relief="flat")
        # Slim overlay-style scrollbars: a quiet thumb on the window colour,
        # no arrow buttons (they drew as small square caps at each end), and
        # a darker thumb only while it is being used.
        thumb = self.blend_hex(COLORS["bg"], COLORS["muted"], 0.45)
        for orient in ("Vertical", "Horizontal"):
            scrollbar_style = f"{orient}.TScrollbar"
            self.style.layout(scrollbar_style, [(f"{orient}.Scrollbar.trough", {
                "sticky": "ns" if orient == "Vertical" else "ew",
                "children": [(f"{orient}.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})],
            })])
            self.style.configure(
                scrollbar_style,
                gripcount=0,
                width=self.px(8),
                arrowsize=self.px(8),
                background=thumb,
                darkcolor=thumb,
                lightcolor=thumb,
                troughcolor=COLORS["bg"],
                bordercolor=COLORS["bg"],
                arrowcolor=COLORS["muted"],
                relief="flat",
            )
            self.style.map(
                scrollbar_style,
                background=[("pressed", COLORS["muted"]), ("active", COLORS["muted"])],
                darkcolor=[("pressed", COLORS["muted"]), ("active", COLORS["muted"])],
                lightcolor=[("pressed", COLORS["muted"]), ("active", COLORS["muted"])],
            )
        self.style.configure("Rail.Vertical.TScrollbar", gripcount=0, width=self.px(13), arrowsize=self.px(11), background=COLORS["muted"], darkcolor=COLORS["rail"], lightcolor=COLORS["rail"], troughcolor=COLORS["rail"], bordercolor=COLORS["rail"], arrowcolor=COLORS["muted"], relief="flat")
        self.style.configure("Horizontal.TProgressbar", troughcolor=COLORS["alt"], background=COLORS["primary"], bordercolor=COLORS["alt"], lightcolor=COLORS["primary"], darkcolor=COLORS["primary"])
        semibold = self.font("Segoe UI Semibold", 11)
        # The hero's buttons are its one call to action: body-size words and
        # more room, like the phone's full-size hero button.
        hero_font = self.font("Segoe UI Semibold", 12)
        self.style.configure("TButton", padding=self.text_pad(18, 11, semibold), foreground=COLORS["ink"], borderwidth=0, relief="flat", font=semibold)
        self.style.map("TButton", foreground=[("disabled", COLORS["muted"]), ("active", COLORS["primary"])])
        self.style.configure("Primary.TButton", padding=self.text_pad(18, 11, semibold), foreground=self.on_color(COLORS["primary"]), borderwidth=0, relief="flat", font=semibold)
        self.style.map("Primary.TButton", foreground=[("disabled", COLORS["muted"]), ("active", self.on_color(COLORS["primary_dark"]))])
        # Dropdowns: text, a fixed gap, then the chevron, with the same inset
        # on both ends. width=0 drops clam's 11-character minimum, which
        # stretched "More" and pushed its arrow against the right edge.
        self.style.configure("TMenubutton", padding=self.text_pad(16, 11, semibold, right=12), width=0, foreground=COLORS["ink"], borderwidth=0, arrowcolor=COLORS["muted"], relief="flat", font=semibold)
        self.style.map("TMenubutton", foreground=[("active", COLORS["primary"])])
        self.style.configure("Select.TMenubutton", padding=self.text_pad(14, 11, self.font("Segoe UI", 12), right=10), width=0, anchor="w", foreground=COLORS["ink"], borderwidth=0, arrowcolor=COLORS["muted"], relief="flat", font=self.font("Segoe UI", 12))
        self.style.configure("Danger.TButton", padding=self.text_pad(18, 11, semibold), foreground=self.on_color(COLORS["danger"]), borderwidth=0, relief="flat", font=semibold)
        self.style.configure("Hero.TButton", padding=self.text_pad(22, 12, hero_font), foreground=COLORS["hero_button_text"], borderwidth=0, relief="flat", font=hero_font)
        self.style.map("Hero.TButton", foreground=[("disabled", COLORS["muted"]), ("active", COLORS["hero_button_text"])])
        self.style.configure("HeroSoft.TButton", padding=self.text_pad(22, 12, hero_font), foreground=COLORS["hero_soft_text"], borderwidth=0, relief="flat", font=hero_font)
        self.style.map("HeroSoft.TButton", foreground=[("disabled", COLORS["hero_muted"]), ("active", COLORS["hero_soft_text"])])
        # A quiet text button ("More options", "Remove"): accent text on the
        # surface it sits on, a soft tile on hover, the usual focus ring.
        self.style.configure("Link.TButton", padding=self.text_pad(8, 6, semibold), foreground=COLORS["primary"], borderwidth=0, relief="flat", font=semibold)
        self.style.map("Link.TButton", foreground=[("disabled", COLORS["muted"]), ("active", COLORS["primary"])])
        # Segmented choices (Study Plan time, quiz modes): one pill per option.
        self.style.configure("Pill.TButton", padding=self.text_pad(14, 8, semibold), foreground=COLORS["muted"], borderwidth=0, relief="flat", font=semibold)
        self.style.map("Pill.TButton", foreground=[("active", COLORS["ink"])])
        self.style.configure("PillOn.TButton", padding=self.text_pad(14, 8, semibold), foreground=self.on_color(COLORS["primary"]), borderwidth=0, relief="flat", font=semibold)
        self.style.map("PillOn.TButton", foreground=[("active", self.on_color(COLORS["primary_dark"]))])
        self.style.configure("Choice.On.TButton", foreground=self.on_color(COLORS["primary"]), borderwidth=0, relief="flat")
        self.style.map("Choice.On.TButton", foreground=[("active", self.on_color(COLORS["primary_dark"]))])
        for name, fg in (("Again", "again_fg"), ("Review", "review_fg"), ("Good", "good_fg"), ("Easy", "easy_fg")):
            self.style.configure(f"{name}.TButton", padding=self.text_pad(18, 11, semibold), foreground=COLORS[fg], borderwidth=0, relief="flat", font=semibold)
            self.style.map(f"{name}.TButton", foreground=[("active", COLORS[fg])])
        # Compact rail items so every page fits without paging on a normal
        # laptop screen; the active page is a calm filled pill, not a bright
        # block (white on the old bright blue was only 2.3:1).
        self.style.configure("Nav.TButton", padding=self.text_pad(12, 9, self.font("Segoe UI", 12)), space=self.px(12), foreground=COLORS["rail_text"], anchor="w", borderwidth=0, relief="flat", font=self.font("Segoe UI", 12))
        self.style.map("Nav.TButton", foreground=[("disabled", self.tint(COLORS["rail_muted"], -50)), ("active", COLORS["white"])])
        self.style.configure("ActiveNav.TButton", padding=self.text_pad(12, 9, self.font("Segoe UI Semibold", 12)), space=self.px(12), foreground=COLORS["white"], anchor="w", borderwidth=0, relief="flat", font=self.font("Segoe UI Semibold", 12))
        self.style.map("ActiveNav.TButton", foreground=[("active", COLORS["white"])])
        # The top tab bar: quiet tabs on the window background, and the
        # current section as a soft tinted pill in the accent colour.
        self.style.configure("TabBar.TFrame", background=COLORS["bg"])
        self.style.configure("TabBar.TButton", padding=self.text_pad(self.TAB_PAD_X, 8, self.font("Segoe UI Semibold", 11)), space=self.px(8), foreground=COLORS["muted"], anchor="center", borderwidth=0, relief="flat", font=self.font("Segoe UI Semibold", 11))
        self.style.map("TabBar.TButton", foreground=[("active", COLORS["ink"])])
        self.style.configure("ActiveTabBar.TButton", padding=self.text_pad(self.TAB_PAD_X, 8, self.font("Segoe UI Semibold", 11)), space=self.px(8), foreground=COLORS["primary"], anchor="center", borderwidth=0, relief="flat", font=self.font("Segoe UI Semibold", 11))
        self.style.map("ActiveTabBar.TButton", foreground=[("active", COLORS["primary"])])

        self.style.configure("Keypad.TButton", anchor="center", padding=self.text_pad(18, 14, self.font("Segoe UI Semibold", 20)), font=self.font("Segoe UI Semibold", 20))
        for name in ("Choice.TButton", "Choice.On.TButton", "Choice.Good.TButton", "Choice.Again.TButton"):
            self.style.configure(name, anchor="w", padding=self.text_pad(18, 13, self.font("Segoe UI", 12)), font=self.font("Segoe UI", 12))

        # Keyboard focus is always visible (a ring inside the button).
        for name in ("Choice.TButton", "Choice.On.TButton", "Choice.Good.TButton", "Choice.Again.TButton", "TButton", "Keypad.TButton", "Primary.TButton", "Danger.TButton", "Again.TButton", "Review.TButton", "Good.TButton", "Easy.TButton", "Nav.TButton", "ActiveNav.TButton", "TabBar.TButton", "ActiveTabBar.TButton", "TMenubutton", "Select.TMenubutton", "Pill.TButton", "PillOn.TButton", "Link.TButton", "Hero.TButton", "HeroSoft.TButton"):
            self.style.configure(name, focuscolor=self.focus_color(), focusthickness=self.focus_thickness())
        self.install_rounded_controls()

    # ------------------------------------------------------------------
    # Rounded controls
    # ------------------------------------------------------------------
    def control_palettes(self):
        """(normal, hover, pressed) fills for each rounded button style."""
        soft, alt = COLORS["surface_soft"], COLORS["alt"]
        rating = lambda key: (COLORS[key], self.tint(COLORS[key], -12), self.tint(COLORS[key], -22))
        return {
            "TButton": ("TButton", (soft, alt, self.tint(alt, -14)), COLORS["surface"]),
            # The puzzles' number pad: big digits, easy to hit.
            "Keypad.TButton": ("TButton", (soft, alt, self.tint(alt, -14)), COLORS["surface"]),
            "Primary.TButton": ("TButton", (COLORS["primary"], COLORS["primary_dark"], self.tint(COLORS["primary_dark"], -14)), COLORS["surface"]),
            "Danger.TButton": ("TButton", (COLORS["danger"], self.tint(COLORS["danger"], -18), self.tint(COLORS["danger"], -30)), COLORS["surface"]),
            "Again.TButton": ("TButton", rating("again_bg"), COLORS["surface"]),
            "Review.TButton": ("TButton", rating("review_bg"), COLORS["surface"]),
            "Good.TButton": ("TButton", rating("good_bg"), COLORS["surface"]),
            "Easy.TButton": ("TButton", rating("easy_bg"), COLORS["surface"]),
            # Quiz answers: full-width rows that read left to right like a
            # list, instead of a label floating in the middle of a wide bar.
            "Choice.TButton": ("TButton", (COLORS["input"], soft, alt), COLORS["surface"]),
            "Choice.On.TButton": ("TButton", (COLORS["primary"], COLORS["primary_dark"], self.tint(COLORS["primary_dark"], -14)), COLORS["surface"]),
            "Choice.Good.TButton": ("TButton", rating("good_bg"), COLORS["surface"]),
            "Choice.Again.TButton": ("TButton", rating("again_bg"), COLORS["surface"]),
            "Nav.TButton": ("TButton", (COLORS["rail"], COLORS["rail_hover"], COLORS["rail_hover"], COLORS["rail"]), COLORS["rail"]),
            "ActiveNav.TButton": ("TButton", (COLORS["rail_active"],) * 3 + (COLORS["rail"],), COLORS["rail"]),
            "TabBar.TButton": ("TButton", (COLORS["bg"], COLORS["surface_soft"], COLORS["alt"]), COLORS["bg"]),
            "ActiveTabBar.TButton": ("TButton", (COLORS["alt"],) * 3, COLORS["bg"]),
            "TMenubutton": ("TMenubutton", (soft, alt, self.tint(alt, -14)), COLORS["surface"]),
            "Link.TButton": ("TButton", (COLORS["surface"], soft, alt), COLORS["surface"]),
            "Select.TMenubutton": ("TMenubutton", (COLORS["input"], alt, alt), COLORS["surface"]),
            # Unchosen options on the soft button fill: on the dark field
            # colour they read as empty text boxes, not choices.
            "Pill.TButton": ("TButton", (soft, alt, self.tint(alt, -14)), COLORS["surface"]),
            "PillOn.TButton": ("TButton", (COLORS["primary"], COLORS["primary_dark"], self.tint(COLORS["primary_dark"], -14)), COLORS["surface"]),
            # Buttons on the pine hero panel: paper (the main action) and a
            # lighter pine (the second one).
            "Hero.TButton": ("TButton", (COLORS["hero_button"], self.tint(COLORS["hero_button"], -14), self.tint(COLORS["hero_button"], -26)), COLORS["hero"]),
            "HeroSoft.TButton": ("TButton", (COLORS["hero_soft"], self.tint(COLORS["hero_soft"], 12), self.tint(COLORS["hero_soft"], 20)), COLORS["hero"]),
        }

    def rounded_tile(self, fill, bg, ring=None, ring_width=0, radius=None, size=None):
        """A small antialiased rounded square, stretched by ttk as a 9-slice.

        The tile is fully opaque: its corners are blended onto `bg`, the
        surface the control sits on. Tk on Windows draws photos with
        transparency by reading the screen back on every redraw, which made
        pages with many buttons take seconds to build and paint in pieces.
        With `size`, the square is returned at exactly that size instead
        (a tick box, say), not widened for stretching.
        """
        exact = size is not None
        radius = self.px(9) if radius is None else radius
        size = size if exact else radius * 2 + 4
        key = ("tile", size, radius, exact, fill, bg, ring, ring_width)
        photo = self._tile_cache.get(key)
        if photo is not None:
            return photo
        fill_rgb = self.hex_to_rgb(fill) or (128, 128, 128)
        bg_rgb = self.hex_to_rgb(bg) or fill_rgb
        ring_rgb = self.hex_to_rgb(ring) if ring else None
        half = size / 2

        def distance(px, py, inset):
            r = max(0.0, radius - inset)
            reach = half - inset - r
            qx, qy = abs(px - half) - reach, abs(py - half) - reach
            return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r

        # The tile is symmetric about both centre lines, so work out one
        # quarter and mirror it (a quarter of the per-pixel maths).
        quarter = (size + 1) // 2
        rows = []
        for y in range(quarter):
            row = []
            for x in range(quarter):
                px, py = x + 0.5, y + 0.5
                cover = max(0.0, min(1.0, 0.5 - distance(px, py, 0)))
                color = fill_rgb
                if ring_rgb and ring_width:
                    inner = max(0.0, min(1.0, 0.5 - distance(px, py, ring_width)))
                    color = tuple(ring_rgb[i] + (fill_rgb[i] - ring_rgb[i]) * inner for i in range(3))
                row.append(bytes((*(int(round(bg_rgb[i] + (color[i] - bg_rgb[i]) * cover)) for i in range(3)), 255)))
            row += row[: size - quarter][::-1]
            rows.append(b"".join(row))
        rows += rows[: size - quarter][::-1]
        pixels = b"".join(rows)
        data = base64.b64encode(self.png_rgba(size, size, bytes(pixels))).decode("ascii")
        small = tk.PhotoImage(master=self, data=data, format="png")
        photo = small if exact else self.widen_tile(small, radius, fill)
        self._tile_cache[key] = photo
        return photo

    def widen_tile(self, small, radius, fill):
        """Grow a corner tile to a large 9-slice tile, using Tk's own copy.

        ttk fills a stretched image element by repeating its middle, so a
        tile with a 4px middle needed thousands of draw calls for one wide
        button. A large middle needs a handful. Edges are a 1px strip of the
        small tile repeated along the side.
        """
        s, r = small.width(), radius
        width, height = 2 * r + 256, 2 * r + 96
        big = tk.PhotoImage(master=self, width=width, height=height)
        call = lambda *args: self.tk.call(big.name, "copy", small.name, *args)
        big.put(fill, to=(0, 0, width, height))
        for (fx, fy), (tx, ty) in (((0, 0), (0, 0)), ((s - r, 0), (width - r, 0)), ((0, s - r), (0, height - r)), ((s - r, s - r), (width - r, height - r))):
            call("-from", fx, fy, fx + r, fy + r, "-to", tx, ty)
        call("-from", r, 0, r + 1, r, "-to", r, 0, width - r, r)
        call("-from", r, s - r, r + 1, s, "-to", r, height - r, width - r, height)
        call("-from", 0, r, r, r + 1, "-to", 0, r, r, height - r)
        call("-from", s - r, r, s, r + 1, "-to", width - r, r, width, height - r)
        big._memorypal_source = small  # keep the small tile alive with it
        return big

    def rounded_element(self, normal, hover=None, pressed=None, disabled=None, focus=None, focus_hover=None, keyboard_only=False, border=None):
        """A ttk image element (cached by its tiles) with per-state tiles.

        Keyboard focus is a solid ring drawn into the tile (clam's own focus
        indicator is a faint dotted box that is easy to miss). With
        keyboard_only, the ring needs the "user1" state too, which
        track_focus_source sets only when focus arrived from the keyboard.
        """
        key = (str(normal), str(hover), str(pressed), str(disabled), str(focus), str(focus_hover), keyboard_only, border)
        name = self._rounded_elements.get(key)
        if name:
            return name
        name = f"mp{len(self._rounded_elements) + 1}x{self._style_generation}.surface"
        states = []
        if disabled:
            states.append(("disabled", disabled))
        if pressed:
            states.append(("pressed", pressed))
        focused = ("focus", "user1") if keyboard_only else ("focus",)
        if focus_hover:
            states.append((*focused, "active", focus_hover))
        if focus:
            states.append((*focused, focus))
        if hover:
            states.append(("active", hover))
        # The border is the 9-slice corner size (it must leave a middle strip
        # to stretch). An image element also uses its border as the inner
        # padding unless told otherwise, which made every button ~30px taller.
        # width/height set the element's minimum size; without them it asks
        # for the full (large) tile size and every button grows to match.
        border = self.px(9) if border is None else border
        self.style.element_create(name, "image", normal, *states, border=border, padding=0, width=2 * border + 2, height=2 * border + 2, sticky="nsew")
        self._rounded_elements[key] = name
        return name

    def round_style(self, style, widget_class, fills, bg):
        """Give `style` rounded tiles in these (normal, hover, pressed[, disabled])
        fills, with corners baked onto the surface colour `bg`."""
        if widget_class == "TEntry":
            self.round_entry_style(style, bg)
            return
        normal, hover, pressed = fills[:3]
        # Disabled controls fade into their surface; the nav rail is disabled
        # during first-run setup and must stay rail-coloured, not light boxes.
        disabled = fills[3] if len(fills) > 3 else self.tint(COLORS["surface_soft"], 4 if self.theme == "dark" else -4)
        ring, width = self.focus_color(), self.focus_thickness()
        if style.endswith("Select.TMenubutton"):
            # Drawn like a text field: input fill, hairline edge, darker edge
            # on hover, accent ring on keyboard focus.
            line = COLORS["field_line"]
            thin = max(1, self.px(1))
            element = self.rounded_element(
                self.rounded_tile(COLORS["input"], bg, ring=line, ring_width=thin),
                self.rounded_tile(COLORS["input"], bg, ring=COLORS["muted"], ring_width=thin),
                self.rounded_tile(COLORS["input"], bg, ring=COLORS["muted"], ring_width=thin),
                disabled=self.rounded_tile(disabled, bg),
                focus=self.rounded_tile(COLORS["input"], bg, ring=ring, ring_width=width),
                focus_hover=self.rounded_tile(COLORS["input"], bg, ring=ring, ring_width=width),
                keyboard_only=True,
            )
            self.style.layout(style, [(element, {"sticky": "nsew", "children": self.select_inner_layout()})])
            self.set_corner_background(style, bg)
            return
        if style.endswith(".Choice.TButton") or style == "Choice.TButton":
            # Quiz answers are outlined rows on the field colour, like the
            # phone's: a grey filled bar read as a button that was switched off.
            line = COLORS["field_line"]
            thin = max(1, self.px(1))
            element = self.rounded_element(
                self.rounded_tile(normal, bg, ring=line, ring_width=thin),
                self.rounded_tile(hover, bg, ring=COLORS["muted"], ring_width=thin),
                self.rounded_tile(pressed, bg, ring=COLORS["muted"], ring_width=thin),
                disabled=self.rounded_tile(normal, bg, ring=line, ring_width=thin),
                focus=self.rounded_tile(normal, bg, ring=ring, ring_width=width),
                focus_hover=self.rounded_tile(hover, bg, ring=ring, ring_width=width),
                keyboard_only=True,
            )
            self.style.layout(style, [(element, {"sticky": "nsew", "children": self.inner_layout(widget_class)})])
            self.set_corner_background(style, bg)
            return
        element = self.rounded_element(
            self.rounded_tile(normal, bg), self.rounded_tile(hover, bg), self.rounded_tile(pressed, bg),
            disabled=self.rounded_tile(disabled, bg),
            focus=self.rounded_tile(normal, bg, ring=ring, ring_width=width),
            focus_hover=self.rounded_tile(hover, bg, ring=ring, ring_width=width),
            keyboard_only=True,
        )
        children = self.select_inner_layout() if widget_class == "TMenubutton" else self.inner_layout(widget_class)
        self.style.layout(style, [(element, {"sticky": "nsew", "children": children})])
        self.set_corner_background(style, bg)

    def round_entry_style(self, style, bg):
        line = COLORS["field_line"]
        thin = max(1, self.px(1))
        element = self.rounded_element(
            self.rounded_tile(COLORS["input"], bg, ring=line, ring_width=thin),
            hover=self.rounded_tile(COLORS["input"], bg, ring=COLORS["muted"], ring_width=thin),
            focus=self.rounded_tile(COLORS["input"], bg, ring=COLORS["primary"], ring_width=max(2, self.px(2))),
        )
        self.style.layout(style, [(element, {"sticky": "nsew", "children": self.inner_layout("TEntry")})])
        self.set_corner_background(style, bg)

    def set_corner_background(self, style, color):
        """Keep the style background equal to the surface in every state.

        clam maps a button's background to near-white when hovered or
        pressed; with the tiles' corners baked onto the surface colour, any
        other background could only show as a fleck at the edges.
        """
        self.style.configure(style, background=color)
        self.style.map(style, background=[("disabled", color), ("pressed", color), ("active", color)])

    def inner_layout(self, widget_class):
        """What clam draws inside a control's border, minus its dotted focus box
        (the rounded tile draws a solid focus ring instead)."""
        layout = self._clam_layouts[widget_class]
        children = layout[0][1].get("children", []) if layout else []
        if len(children) == 1 and children[0][0].endswith(".focus"):
            children = children[0][1].get("children", [])
        return children

    def select_inner_layout(self):
        """A dropdown's insides with a line chevron in place of clam's small
        filled triangle, which looked borrowed from another toolkit. Every
        dropdown ("More" menus and pickers) shares it, so the gap between the
        text and the chevron is the same everywhere."""
        children = self.inner_layout("TMenubutton")
        name = f"SelectChevron{self._style_generation}"
        if name not in self._rounded_elements:
            image = self.line_icon("chevron_down", self.px(16), COLORS["muted"])
            if image is None:
                return children
            try:
                # An image element ignores its own padding when sizing, so
                # the gap before the chevron is extra width with the image
                # pinned right. The 16px chevron also has ~4px of empty space
                # on each side, so the gap (and the styles' right inset) look
                # about 4px larger on screen.
                self.style.element_create(name, "image", image, sticky="e", width=self.px(16) + self.px(8))
            except tk.TclError:
                return children
            self._rounded_elements[name] = image
        # clam puts its arrow outside the padding element, so the arrow sat
        # against the right edge however much padding the style asked for.
        # Here the padding wraps both: inset, text, gap, chevron, inset.
        return [("Menubutton.padding", {"sticky": "nswe", "children": [
            (name, {"side": "right", "sticky": ""}),
            ("Menubutton.label", {"side": "left", "sticky": ""}),
        ]})]

    def track_focus_source(self):
        """Show the focus ring on buttons only when focus came from the keyboard.

        ttk buttons take focus when clicked, so the amber ring used to stay on
        whatever was last clicked (a rail item, a tile's button) and read as a
        stuck selection. Like a Mac or a browser's :focus-visible, the ring
        now appears when someone moves with Tab or the arrow keys, and goes
        away once they use the mouse again. Text fields keep their ring
        always, since that shows where typing will go.
        """
        self._keyboard_focus = False

        def mark(widget):
            try:
                if isinstance(widget, (ttk.Button, ttk.Menubutton, ttk.Checkbutton, ttk.Radiobutton)):
                    widget.state(["user1" if self._keyboard_focus else "!user1"])
            except tk.TclError:
                pass

        def keyboard(_event=None):
            self._keyboard_focus = True
            self.after_idle(lambda: mark(self.focus_get()))

        def pointer(_event=None):
            self._keyboard_focus = False
            widget = self.focus_get()
            if widget is not None:
                mark(widget)

        # Tab moves focus through Tk's <<NextWindow>>/<<PrevWindow>> virtual
        # events; binding <Tab> itself on "all" would shadow them.
        for sequence in ("<<NextWindow>>", "<<PrevWindow>>", "<Up>", "<Down>", "<Left>", "<Right>"):
            try:
                self.bind_all(sequence, keyboard, add="+")
            except tk.TclError:
                pass
        # "<ButtonPress-1>" is listed on its own because a more specific
        # binding on the same tag (text selection uses one) hides the general one.
        for sequence in ("<ButtonPress>", "<ButtonPress-1>"):
            self.bind_all(sequence, pointer, add="+")
        for widget_class in ("TButton", "TMenubutton", "TCheckbutton", "TRadiobutton"):
            self.bind_class(widget_class, "<FocusIn>", lambda event: mark(event.widget), add="+")
            self.bind_class(widget_class, "<FocusOut>", lambda event: event.widget.state(["!user1"]) if hasattr(event.widget, "state") else None, add="+")

    def install_rounded_controls(self):
        if not hasattr(self, "_tile_cache"):
            self._tile_cache = {}
            self._style_generation = 0
            # Captured before any restyling: the rounded layouts replace only
            # the outer border element of these.
            self._clam_layouts = {name: self.style.layout(name) for name in ("TButton", "TMenubutton", "TEntry")}
            for widget_class in ("TButton", "TMenubutton", "TEntry"):
                self.bind_class(widget_class, "<Map>", self.fit_control_corners, add="+")
            self.bind_class("TFrame", "<Map>", self.fit_panel_corners, add="+")
        # Element names can't be deleted, so a theme change starts a new
        # generation of names; tiles are cached by colour and reused.
        self._style_generation += 1
        self._rounded_elements = {}
        self._corner_styles = {}
        self._accent_styles = {}
        # style -> (widget class, fills, default surface)
        self._round_specs = dict(self.control_palettes())
        self._round_specs["TEntry"] = ("TEntry", (), COLORS["surface"])
        try:
            for style, (widget_class, fills, bg) in self._round_specs.items():
                self.round_style(style, widget_class, fills, bg)
        except (tk.TclError, IndexError, KeyError):
            self._round_specs = {}  # an unusual Tk: keep the flat controls
            return
        # Panels: rounded corners and a hairline edge instead of flat
        # squares, and the multi-line fields drawn like the one-line ones.
        self._panel_specs = {
            "Card.TFrame": (COLORS["surface"], COLORS["bg"], False),
            "AltCard.TFrame": (COLORS["alt"], COLORS["surface"], False),
            "WarmCard.TFrame": (COLORS["alt"], COLORS["surface"], False),
            "Field.TFrame": (COLORS["input"], COLORS["surface"], True),
        }
        try:
            for style, (fill, bg, field) in self._panel_specs.items():
                self.round_panel(style, fill, bg, field)
        except tk.TclError:
            self._panel_specs = {}
        self.warm_corner_styles()

    def round_panel(self, style, fill, bg, field=False):
        """Rounded panel (or text field) tiles for a ttk.Frame style."""
        radius = self.px(9 if field else 12)
        line = COLORS["field_line"]
        thin = max(1, self.px(1))
        # Panels are set apart by their fill, like the rest of the app;
        # fields get a hairline edge so it's clear where to type.
        normal = self.rounded_tile(fill, bg, ring=line if field else None, ring_width=thin if field else 0, radius=radius)
        focus = self.rounded_tile(fill, bg, ring=COLORS["primary"], ring_width=max(2, self.px(2)), radius=radius) if field else None
        element = self.rounded_element(normal, focus=focus, border=radius)
        self.style.layout(style, [(element, {"sticky": "nsew"})])
        self.style.configure(style, background=fill)

    def fit_panel_corners(self, event):
        """Bake a panel's corners onto the surface it actually sits on."""
        widget = event.widget
        try:
            style = str(widget.cget("style"))
        except (tk.TclError, AttributeError):
            return
        base = style.split(".", 1)[1] if (style.startswith("on") or style.startswith("Flat.")) and "." in style else style
        spec = getattr(self, "_panel_specs", {}).get(base)
        if not spec:
            return
        fill, default_bg, field = spec
        behind = self.surface_behind(widget)
        if behind == fill.lower() and not field:
            # A plain container on a panel of its own colour (a row of
            # buttons in a card): no edge of its own.
            derived = f"Flat.{base}"
            if derived not in self._corner_styles:
                self.style.layout(derived, [("Frame.border", {"sticky": "nsew"})])
                self.style.configure(derived, background=fill, borderwidth=0, relief="flat")
                self._corner_styles[derived] = True
        elif behind == default_bg.lower():
            derived = base
        else:
            derived = f"on{behind.lstrip('#')}.{base}"
            if derived not in self._corner_styles:
                try:
                    self.round_panel(derived, fill, behind, field)
                except tk.TclError:
                    return
                self._corner_styles[derived] = True
        if derived != style:
            widget.configure(style=derived)

    def accent_button_style(self, color):
        """A rounded filled button style for any accent colour (green, violet...)."""
        if color == COLORS["primary"]:
            return "Primary.TButton"
        if color == COLORS["danger"]:
            return "Danger.TButton"
        style = self._accent_styles.get(color)
        if style:
            return style
        style = f"A{color.lstrip('#')}.Primary.TButton"
        hover = self.tint(color, -18)
        self.style.configure(style, foreground=self.on_color(color))
        self.style.map(style, foreground=[("disabled", COLORS["muted"]), ("active", self.on_color(hover))])
        fills = (color, hover, self.tint(color, -30))
        try:
            self.round_style(style, "TButton", fills, COLORS["surface"])
            self._round_specs[style] = ("TButton", fills, COLORS["surface"])
        except tk.TclError:
            self.style.configure(style, background=color)
        self._accent_styles[color] = style
        return style

    def surface_behind(self, widget):
        """The colour a control sits on (its nearest ancestor's background)."""
        parent = widget.master
        while parent is not None:
            try:
                if isinstance(parent, ttk.Widget):
                    style = str(parent.cget("style")) or parent.winfo_class()
                    color = self.style.lookup(style, "background")
                else:
                    color = parent.cget("bg")
                if color:
                    red, green, blue = (value // 257 for value in self.winfo_rgb(color))
                    return f"#{red:02x}{green:02x}{blue:02x}"
            except tk.TclError:
                pass
            parent = parent.master
        return COLORS["bg"]

    def fit_control_corners(self, event):
        """Give a rounded control tiles baked onto the surface it actually sits on."""
        widget = event.widget
        try:
            style = str(widget.cget("style")) or widget.winfo_class()
        except (tk.TclError, AttributeError):
            return
        base = style.split(".", 1)[1] if style.startswith("on") and "." in style else style
        spec = getattr(self, "_round_specs", {}).get(base)
        if not spec:
            return
        derived = self.corner_style(base, spec, self.surface_behind(widget))
        if derived != style:
            widget.configure(style=derived)

    def corner_style(self, base, spec, behind):
        """The style for a `base` control sitting on `behind`, made on first use."""
        widget_class, fills, default_bg = spec
        # A soft secondary button on a tinted card of almost the same colour
        # vanishes (e.g. surface_soft on alt); lift it to the card colour.
        # (Only the soft secondary styles; nav items match the rail on purpose.)
        liftable = base in ("TButton", "TMenubutton", "Select.TMenubutton", "Pill.TButton")
        blends_in = liftable and self.contrast(fills[0], behind) < 1.12
        if behind == default_bg.lower() and not blends_in:
            return base
        derived = f"on{behind.lstrip('#')}.{base}"
        if derived not in self._corner_styles:
            step = -10 if self.theme == "light" else 12
            if blends_in:
                lifted = COLORS["surface"] if self.contrast(COLORS["surface"], behind) >= 1.12 else COLORS["bg"]
                fills = (lifted, self.tint(lifted, step), self.tint(lifted, 2 * step))
            elif base == "Link.TButton":
                # Text buttons have no fill of their own: they take the surface.
                fills = (behind, self.tint(behind, step), self.tint(behind, 2 * step))
            try:
                self.round_style(derived, widget_class, fills, behind)
            except tk.TclError:
                self.set_corner_background(derived, behind)
            self._corner_styles[derived] = True
        return derived

    def warm_corner_styles(self):
        """Make the common control-on-card styles while the app is idle.

        Each one needs a few antialiased tiles worked out in Python, which
        the first visit to a page used to pay for (about half of opening
        Library the first time). One style per timer tick keeps it out of
        the way of clicks and typing.
        """
        generation = self._style_generation
        surfaces = [COLORS[name].lower() for name in ("alt", "bg", "surface", "warm") if name in COLORS]
        bases = ("TButton", "Primary.TButton", "Select.TMenubutton", "Pill.TButton", "PillOn.TButton", "TEntry")
        queue = [(base, behind) for behind in surfaces for base in bases if base in self._round_specs]

        def step():
            if generation != self._style_generation or not queue:
                return
            if time.perf_counter() - ScrollFrame.last_wheel_time < 0.5:
                # Each style takes about 10ms; wait until scrolling stops.
                self.after(200, step)
                return
            base, behind = queue.pop(0)
            try:
                self.corner_style(base, self._round_specs[base], behind)
            except (tk.TclError, KeyError):
                pass
            self.after(15, step)

        self.after(1200, step)

    def draw_chrome_icon(self, canvas, size):
        canvas.delete("all")
        if self.draw_memorypal_logo(canvas, size):
            return
        radius = max(4, size // 4)
        if not self.draw_antialiased_shape(canvas, size, size, COLORS["primary"], radius=radius, inset=1):
            canvas.create_rectangle(radius, 1, size - radius, size - 1, fill=COLORS["primary"], outline="")
            canvas.create_rectangle(1, radius, size - 1, size - radius, fill=COLORS["primary"], outline="")
            canvas.create_oval(1, 1, radius * 2, radius * 2, fill=COLORS["primary"], outline="")
            canvas.create_oval(size - radius * 2, 1, size - 1, radius * 2, fill=COLORS["primary"], outline="")
            canvas.create_oval(1, size - radius * 2, radius * 2, size - 1, fill=COLORS["primary"], outline="")
            canvas.create_oval(size - radius * 2, size - radius * 2, size - 1, size - 1, fill=COLORS["primary"], outline="")
        # The same lowercase "m" of two arches and amber dot as icon.py.
        ink = self.on_color(COLORS["primary"])
        stroke = max(2, int(size * 0.11))
        legs = [size * value for value in (0.27, 0.50, 0.73)]
        arch_y, bottom = size * 0.43, size * 0.71
        half = (legs[1] - legs[0]) / 2
        for leg in legs:
            canvas.create_line(leg, arch_y, leg, bottom, fill=ink, width=stroke, capstyle="round")
        for left in legs[:2]:
            canvas.create_arc(left, arch_y - half, left + 2 * half, arch_y + half, start=0, extent=180, style="arc", outline=ink, width=stroke)
        dot = size * 0.066
        canvas.create_oval(size * 0.775 - dot, size * 0.235 - dot, size * 0.775 + dot, size * 0.235 + dot, fill="#ffb020", outline="")

    def ensure_nav_item_visible(self, key):
        """Every tab always shows, so this only moves the selection."""
        self.refresh_nav_selection(key)

    TAB_PAD_X = 14

    def tab_text_pad(self):
        """The side padding inside a tab bar button (TabBar.TButton)."""
        return self.px(self.TAB_PAD_X)

    def tab_bar_height(self):
        return self.px(64)

    def render_navigation_rail(self, rail_width=None, preserve_cover=None):
        """The tab bar across the top of the window, like the phone's tabs.

        The logo sits on the left, the five sections in the middle, and
        Feedback on the right; Settings and the other tools stay in each
        page's header. (The method keeps its old name because every rebuild
        path calls it.)"""
        for child in self.rail.winfo_children():
            if child is preserve_cover:
                continue
            child.destroy()
        bar = self.rail
        bar.configure(style="TabBar.TFrame")
        self.layout_app_body()

        brand = tk.Frame(bar, bg=COLORS["bg"])
        # On the page's left edge: the logo, the page title and the cards
        # below it all start at the same gutter (PAGE_GUTTER), as on the phone.
        brand.place(x=self.px(self.PAGE_GUTTER), rely=0.5, anchor="w")
        mark_size = self.px(32)
        mark = tk.Canvas(brand, width=mark_size, height=mark_size, bg=COLORS["bg"], highlightthickness=0)
        mark.pack(side="left", padx=(0, self.px(10)))
        if not self.draw_memorypal_logo(mark, mark_size):
            self.draw_chrome_icon(mark, mark_size)
        self.tab_brand_label = tk.Label(brand, text="MemoryPal", bg=COLORS["bg"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 14))
        self.tab_brand_label.pack(side="left")

        tabs = tk.Frame(bar, bg=COLORS["bg"])
        tabs.place(relx=0.5, rely=0.5, anchor="center")
        self.nav_tabs_frame = tabs
        self.nav_buttons = {}
        for key, label, _short in self.rail_items():
            button = ttk.Button(tabs, text=label, style="TabBar.TButton", width=0, command=lambda view=key: self.show_view(view))
            self.set_nav_button_state(button, key, False)
            button.pack(side="left", padx=self.px(3))
            self.add_tooltip(button, self.nav_hint(key))
            self.nav_buttons[key] = button

        # Feedback sits apart from the sections while the app is in testing.
        # It opens a dialog over the current page, so it is never "selected".
        self.nav_feedback_button = ttk.Button(bar, text="Feedback", style="TabBar.TButton", width=0, command=self.open_feedback)
        self.set_nav_button_state(self.nav_feedback_button, "feedback", False)
        # Its words end where the page's header icons and cards end: the
        # button's own side padding sits in the gutter.
        self.nav_feedback_button.place(relx=1.0, x=-(self.px(self.PAGE_GUTTER) - self.tab_text_pad()), rely=0.5, anchor="e")
        self.add_tooltip(self.nav_feedback_button, self.nav_hint("feedback"))
        self.nav_settings_button = None

        # A hairline where the bar meets the page, like a toolbar's edge.
        tk.Frame(bar, bg=COLORS["line"], height=max(1, self.px(1))).place(x=0, rely=1.0, relwidth=1, anchor="sw")
        bar.bind("<Configure>", self.fit_tab_bar, add="+")
        self.refresh_nav_selection(getattr(self, "current_view", "dashboard"))
        self.after_idle(self.fit_tab_bar)

    def fit_tab_bar(self, _event=None):
        """On a narrow window the brand name goes first, then the tab labels, so the tabs never overlap."""
        tabs = getattr(self, "nav_tabs_frame", None)
        brand = getattr(self, "tab_brand_label", None)
        if tabs is None or not tabs.winfo_exists():
            return
        try:
            width = self.rail.winfo_width()
            if width <= 1:
                return
            feedback = self.nav_feedback_button.winfo_reqwidth()
            side = self.px(self.PAGE_GUTTER) * 2 + self.px(16)
            brand_w = self.px(32) + self.px(10) + (brand.winfo_reqwidth() if brand is not None else 0)
            compact = getattr(self, "_tabs_compact", False)
            full_tabs = getattr(self, "_tabs_full_width", 0) or tabs.winfo_reqwidth()
            if not compact:
                self._tabs_full_width = tabs.winfo_reqwidth()
                full_tabs = self._tabs_full_width
            # The tabs are centred, so each side needs room for the wider of
            # the brand and Feedback.
            room = width - 2 * (max(brand_w, feedback) + side)
            show_brand = room >= full_tabs
            if brand is not None and brand.winfo_exists():
                if show_brand and not brand.winfo_manager():
                    brand.pack(side="left")
                elif not show_brand and brand.winfo_manager():
                    brand.pack_forget()
            if not show_brand:
                room = width - 2 * (max(self.px(32), feedback) + side)
            want_compact = room < full_tabs
            if want_compact != compact:
                self._tabs_compact = want_compact
                for key, button in self.nav_buttons.items():
                    if button.winfo_exists():
                        # Icons only (with their names as tooltips) when even the
                        # brand-less bar can't fit the labels.
                        button.configure(compound="image" if want_compact else "left")
        except (AttributeError, tk.TclError):
            return

    def nav_icon_size(self):
        # A little taller than the 13pt label beside it, as in an Apple tab bar.
        return max(18, self.px(20))

    def set_nav_button_state(self, button, key, selected):
        """Selected/unselected look for a tab, icon included."""
        size = self.nav_icon_size()
        drop = self.text_icon_drop(self.font("Segoe UI Semibold", 11))
        on = self.dropped_icon(self.line_icon(key, size, COLORS["primary"]), drop)
        quiet = self.dropped_icon(self.line_icon(key, size, COLORS["muted"]), drop)
        hover = self.dropped_icon(self.line_icon(key, size, COLORS["ink"]), drop)
        options = {"style": "ActiveTabBar.TButton" if selected else "TabBar.TButton"}
        if on is not None and quiet is not None:
            # Hovering darkens the icon along with the label.
            options["image"] = (on,) if selected else (quiet, "active", hover)
            options["compound"] = "image" if getattr(self, "_tabs_compact", False) and key in getattr(self, "nav_buttons", {}) else "left"
        button.configure(**options)

    def refresh_nav_selection(self, current=None):
        if not hasattr(self, "nav_buttons"):
            return
        current = self.hub_for(current or self.current_view)
        buttons = dict(self.nav_buttons)
        for key in ("settings",):
            pinned_button = getattr(self, f"nav_{key}_button", None)
            if pinned_button is not None:
                buttons[key] = pinned_button
        for key, button in buttons.items():
            if not button.winfo_exists():
                continue
            self.set_nav_button_state(button, key, key == current)

    def active_profile_number(self):
        profiles = list_profiles()
        active = active_profile_name()
        try:
            return profiles.index(active) + 1
        except ValueError:
            return 1

    def header_icon_button(self, parent, icon, command, hint="", size=38, active=False):
        pixel_size = self.px(size)
        try:
            base = parent.cget("bg") or COLORS["surface"]
        except tk.TclError:
            base = COLORS["surface"]
        canvas = tk.Canvas(
            parent,
            width=pixel_size,
            height=pixel_size,
            bg=base,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        canvas._memorypal_active = active

        def draw_line_icon(name, icon_color):
            # About half the button, like a symbol in an Apple toolbar button.
            image = self.line_icon(name, self.px(round(size * 0.52)), icon_color)
            if image is not None:
                canvas.create_image(pixel_size / 2, pixel_size / 2, image=image, anchor="center")

        def draw(hover=False):
            canvas.delete("all")
            is_active = bool(getattr(canvas, "_memorypal_active", active))
            # Nothing behind the symbol at rest; a soft tile only on hover or
            # when the button is "on", like a native toolbar.
            if hover or is_active:
                fill = self.tint(base, -10 if self.theme == "light" else 16)
                if not self.draw_antialiased_shape(canvas, pixel_size, pixel_size, fill, radius=self.px(10), inset=1):
                    canvas.create_rectangle(0, 0, pixel_size, pixel_size, fill=fill, outline="")
            if getattr(canvas, "_memorypal_focused", False):
                edge = max(2, self.px(2))
                canvas.create_rectangle(edge / 2, edge / 2, pixel_size - edge / 2, pixel_size - edge / 2, outline=self.focus_color(), width=edge)
            ink = COLORS["primary"] if hover or is_active else COLORS["muted"]
            center = pixel_size / 2
            if icon == "theme":
                draw_line_icon("moon" if self.theme == "dark" else "sun", ink)
            elif icon in self.LINE_ICONS:
                draw_line_icon(icon, ink)
            else:
                self.create_centered_canvas_text(canvas, center, center, icon, fill=ink, font=self.font("Segoe UI Semibold", 13))

        draw()
        canvas.bind("<Button-1>", lambda _event: command())
        canvas.bind("<Enter>", lambda _event: draw(True), add="+")
        canvas.bind("<Leave>", lambda _event: draw(False), add="+")
        # Reachable with Tab like the other buttons: focus shows the hover
        # tile, and Enter or Space presses it.
        canvas.configure(takefocus=1)
        canvas.bind("<FocusIn>", lambda _event: (setattr(canvas, "_memorypal_focused", True), draw(True)), add="+")
        canvas.bind("<FocusOut>", lambda _event: (setattr(canvas, "_memorypal_focused", False), draw(False)), add="+")
        for key in ("<Return>", "<space>"):
            canvas.bind(key, lambda _event: (command(), "break")[1], add="+")
        if hint:
            self.add_tooltip(canvas, hint)
        canvas.redraw_icon = draw
        canvas.set_active = lambda value: (setattr(canvas, "_memorypal_active", bool(value)), draw(False))
        return canvas

    @staticmethod
    def profile_initials(name):
        # Initials read as "this is me" at a glance; "P1" read as a code.
        words = [word for word in re.split(r"[\s_-]+", name) if word]
        return "".join(word[0] for word in words[:2]).upper()

    def profile_avatar_button(self, parent):
        # A little smaller than the icon buttons' hover tiles, so the filled
        # circle sits level with the line icons instead of outweighing them.
        size = self.px(32)
        profile_number = str(min(self.active_profile_number(), 99))
        profile_label = self.profile_initials(active_profile_name()) or profile_number
        try:
            base = parent.cget("bg") or COLORS["surface"]
        except tk.TclError:
            base = COLORS["surface"]
        button = tk.Canvas(
            parent,
            width=size,
            height=size,
            bg=base,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )

        def draw(hover=False):
            button.delete("all")
            if self.theme == "light":
                fill = self.tint(base, -16 if hover else -9)
            else:
                fill = self.tint(base, 22 if hover else 14)
            ink = COLORS["primary"] if hover else COLORS["ink"]
            if not self.draw_antialiased_shape(button, size, size, fill, radius=size // 2, inset=1):
                button.create_rectangle(0, 0, size, size, fill=fill, outline="")
            label_font = self.font("Segoe UI Semibold", 10 if len(profile_label) <= 1 else 9)
            if not self.draw_badge_text(button, size, size, profile_label, ink, label_font):
                self.create_centered_canvas_text(button, size / 2, size / 2, profile_label, fill=ink, font=label_font)

        draw()
        button.bind("<Button-1>", lambda _event: self.open_profile_manager())
        button.bind("<Enter>", lambda _event: draw(True), add="+")
        button.bind("<Leave>", lambda _event: draw(False), add="+")
        self.add_tooltip(button, f"Profile {profile_number}: {active_profile_name()}. Click to switch or manage profiles.")
        return button

    def _shell(self):
        # The navigation rail stays expanded for a steadier desktop layout.
        root = ttk.Frame(self, style="Root.TFrame")
        root.pack(fill="both", expand=True)

        self.app_body = ttk.Frame(root, style="Root.TFrame")
        self.app_body.pack(fill="both", expand=True)
        self.app_body.bind("<Configure>", self.layout_app_body, add="+")

        # The section tabs run across the top, like the phone's tab bar.
        self.rail = ttk.Frame(self.app_body, style="TabBar.TFrame")
        self.rail.place(x=0, y=0, relwidth=1, height=self.tab_bar_height())
        self.rail.pack_propagate(False)
        self.render_navigation_rail()

        self.main = self.page_frame(self.app_body)
        self.main.place(x=0, y=self.tab_bar_height(), relwidth=1, height=1)
        top = ttk.Frame(self.main, style="Header.TFrame", padding=0)
        # The title's letters carry a few pixels of side bearing at this size,
        # so the header starts that much left of the gutter and the word
        # "Today" lines up with the logo above and the cards below.
        gutter = self.px(self.PAGE_GUTTER)
        top.pack(fill="x", padx=(gutter - self.px(self.TITLE_BEARING), gutter), pady=(self.px(22), self.px(16)))
        top.columnconfigure(0, weight=1)
        top.columnconfigure(1, weight=0)
        title_box = ttk.Frame(top, style="Header.TFrame")
        title_box.grid(row=0, column=0, sticky="ew")
        self.title_label = ttk.Label(title_box, text="Today", style="PageTitle.TLabel")
        self.title_label.pack(anchor="w", fill="x")
        header_bg = COLORS["bg"]
        action_strip = tk.Frame(top, bg=header_bg)
        action_strip.grid(row=0, column=1, sticky="e", padx=(self.px(18), 0))
        # Only where sync stands sits under the title: the streak and today's
        # count have their own cards on Today and Progress, and repeating
        # them on every page made each header say the same thing twice.
        status_row = tk.Frame(top, bg=header_bg)
        # Under the title and the icons both, so a narrow window doesn't cut
        # "Not signed in" short at the width of the title column.
        status_row.grid(row=1, column=0, columnspan=2, sticky="w", pady=(self.px(6), 0))
        status_font = self.font("Segoe UI", 11)
        # Where sync stands, at a glance; clicking it opens Account & sync in Settings.
        self.sync_chip = tk.Label(status_row, text="", bg=header_bg, fg=COLORS["muted"], padx=0, pady=self.px(2), font=status_font, cursor="hand2")
        self.keyboard_link(self.sync_chip, lambda _event: self.show_view("settings"))
        self.add_tooltip(self.sync_chip, "Account & sync settings")
        self.refresh_sync_chip()
        back_button = self.header_icon_button(action_strip, "back", self.go_back, f"Back to the previous page ({BACK_SHORTCUT}).")
        back_button.pack(side="left", padx=(0, self.px(4)))
        find_button = self.header_icon_button(action_strip, "search", self.open_page_finder, f"Go to any page or action ({shortcut('K')}).")
        find_button.pack(side="left", padx=(0, self.px(4)))
        # The tour, light or dark, and a backup are occasional, so they share
        # one menu instead of three more symbols beside every page title.
        more_button = self.header_icon_button(action_strip, "more", lambda: self.open_dropdown(more_button, self.header_menu_entries()), "Show me around, light or dark, and backups.")
        more_button.pack(side="left", padx=(0, self.px(4)))
        settings_button = self.header_icon_button(action_strip, "settings", lambda: self.show_view("settings"), "Open Settings.")
        settings_button.pack(side="left", padx=(0, self.px(10)))
        profile_avatar = self.profile_avatar_button(action_strip)
        profile_avatar.pack(side="left")

        self.content = self.page_frame(self.main)
        # Pages keep an 8px gap and an 8px scrollbar on their right (every
        # block packs with padx=(0, 8)); both sit in the right gutter, so card
        # edges line up with the header icons and Feedback above them.
        self.content.pack(fill="both", expand=True, padx=(gutter, max(0, gutter - self.px(16))), pady=(0, self.px(18)))
        self.toast_var = tk.StringVar()
        # A rounded message pill (drawn on a canvas so its corners blend into
        # whatever it floats over), like the rounded buttons and dialogs.
        self.toast = tk.Canvas(self, highlightthickness=0, bd=0, bg=COLORS["bg"])
        self.after_idle(self.layout_app_body)

    def header_menu_entries(self):
        return [
            ("Show me around", self.start_tour, False),
            ("Light mode" if self.theme == "dark" else "Dark mode", self.toggle_theme, False),
            ("Export a backup", self.export_data, False),
        ]

    def refresh_header_status(self):
        streak_chip = getattr(self, "streak_chip", None)
        if streak_chip is not None and streak_chip.winfo_exists():
            streak = self.store.current_streak()
            streak_chip.configure(text=f"{streak} day streak")
        chip = getattr(self, "goal_chip", None)
        if chip is None or not chip.winfo_exists():
            return
        today = self.store.today_count()
        met = today >= self.store.daily_goal
        chip.configure(
            text=f"{today} of {self.store.daily_goal} today",
            fg=COLORS["good_fg"] if met else COLORS["muted"],
        )

    def layout_app_body(self, event=None, size=None):
        if event is not None and getattr(self, "_live_resizing", False):
            return  # while an edge is dragged, the reflow waits (see _begin_live_resize)
        if not hasattr(self, "app_body") or not self.app_body.winfo_exists():
            return
        if not hasattr(self, "rail") or not hasattr(self, "main"):
            return
        if event is not None:
            width, height = event.width, event.height
        elif size:
            width, height = size
        else:
            width, height = self.app_body.winfo_width(), self.app_body.winfo_height()
        if width <= 1 or height <= 1:
            return
        bar = self.tab_bar_height()
        # place() adds relwidth/relheight to width/height, so clear the
        # relative sizes from the initial placement or both panels end up
        # larger than the window and their edges are clipped.
        self.rail.place_configure(x=0, y=0, width=width, height=bar, relwidth=0, relheight=0)
        self.main.place_configure(x=0, y=bar, width=width, height=max(1, height - bar), relwidth=0, relheight=0)

    def handle_window_resized(self, width, height):
        # Moving or sizing the window is use too: Windows runs those drags in
        # its own loop, which sends Tk no mouse events, and a page built
        # "while idle" would stall the window under the mouse.
        self.note_user_input()
        # An open dropdown list stays behind when the window moves: close it
        # on this first move, not on the next timed check.
        check = getattr(self, "_dropdown_check", None)
        if check is not None:
            check()
        width, height = int(width), int(height)
        if width <= 1 or height <= 1:
            return
        # <Configure> also fires when the window is only moved; relayout only
        # on a real size change, and let the existing widgets reflow in place
        # rather than hiding the whole app behind a cover.
        size = (width, height)
        if size == getattr(self, "_last_window_size", None):
            return
        previous = getattr(self, "_last_window_size", None) or size
        self._last_window_size = size
        # A drag moves the edge a little at a time. One big jump with the
        # button down is a double-click on the title bar (maximise or
        # restore), which should reflow straight away like any other.
        jumped = abs(width - previous[0]) > self.px(160) or abs(height - previous[1]) > self.px(160)
        if jumped and not getattr(self, "_live_resizing", False):
            pass
        elif IS_WINDOWS and (getattr(self, "_live_resizing", False) or mouse_button_down()):
            # An edge or corner is being dragged (the button is still held).
            if not getattr(self, "_live_resizing", False):
                self._begin_live_resize()
            self._schedule_live_reflow()
            return
        if getattr(self, "_resize_after", None) is None:
            self._resize_after = self.after_idle(self._relayout_after_resize)

    # Live resizing (Windows): dragging an edge or corner. Windows runs the
    # drag in its own loop and tells Tk nothing about it, so a size change
    # while a mouse button is held counts as a drag.
    #
    # Chrome, VS Code and the like lay the page out again for every step of
    # a drag, so the page follows the edge all the way. Tk lays a page out
    # as many native windows and one reflow takes 20-40ms, more than a
    # screen refresh, so it cannot be done for every step: Windows waits for
    # the app between steps, and the edge itself then lagged and jerked
    # behind the mouse. So the page reflows as often as it can afford to
    # while the edge moves: each reflow is timed, and the next one waits
    # until the app has been free for about as long as the last one took
    # (the edge keeps up with the mouse in that free time). Every reflow is
    # drawn in one go with painting paused, and there is always one for the
    # final size.

    LIVE_REFLOW_MIN_GAP_MS = 12
    LIVE_REFLOW_FREE_SHARE = 0.8  # free time after a reflow, as a share of what it cost

    # How the page behaves while an edge is dragged. Settings > Window used
    # to offer all three to compare (0.53.5 to 0.53.6). Measured on Windows
    # CI 2026-11-23 (scroll-probe resize_modes): the window edge updates
    # about 22 times a second in every mode, even "reveal" where nothing is
    # laid out during the drag, so the cap is in Tk's own sizing loop and
    # the choice made no visible difference. "follow" twice ended a drag at
    # the wrong size; "buffered" never did, so it is now the only behaviour.
    # MEMORYPAL_RESIZE_MODE still picks one for the render probes.
    #   follow   - reflow as often as it can afford, painting paused for each
    #              reflow (WM_SETREDRAW) and resumed in one go.
    #   buffered - reflow as often as it can afford, painting never paused;
    #              the whole window is double-buffered by Windows instead
    #              (WS_EX_COMPOSITED), so each frame shows up finished.
    #   reveal   - no reflow while the edge moves; the new layout is drawn
    #              hidden and shown in one step on letting go.
    RESIZE_MODES = ("follow", "buffered", "reveal")
    RESIZE_MODE_DEFAULT = "buffered"

    def resize_mode(self):
        mode = os.environ.get("MEMORYPAL_RESIZE_MODE", self.RESIZE_MODE_DEFAULT)
        return mode if mode in self.RESIZE_MODES else self.RESIZE_MODE_DEFAULT

    def _set_composited(self, on):
        if not IS_WINDOWS:
            return
        hwnd = self.window_handle(self)
        if hwnd:
            winfullscreen.set_composited(hwnd, on)

    def _begin_live_resize(self):
        self._live_resizing = True
        self._live_mode = self.resize_mode()
        if self._live_mode == "buffered":
            self._set_composited(True)
        self._live_laid_out = None
        self._live_cursor = current_cursor()
        self._live_reflow_done = 0.0
        self._live_reflow_cost = 0.0

    def _schedule_live_reflow(self):
        if getattr(self, "_live_mode", "follow") == "reveal":
            if getattr(self, "_live_reflow_after", None) is None:
                self._live_reflow_after = self.after(30, self._live_reflow)
            return
        if getattr(self, "_live_reflow_after", None) is not None and getattr(self, "_live_reflow_moving", False):
            return  # one is already on its way for this stretch of movement
        pending = getattr(self, "_live_reflow_after", None)
        if pending is not None:
            try:
                self.after_cancel(pending)
            except tk.TclError:
                pass
        gap = max(self.LIVE_REFLOW_MIN_GAP_MS, 1000 * self.LIVE_REFLOW_FREE_SHARE * getattr(self, "_live_reflow_cost", 0.0))
        since = 1000 * (time.perf_counter() - getattr(self, "_live_reflow_done", 0.0))
        self._live_reflow_moving = True
        self._live_reflow_after = self.after(int(max(1, gap - since)), self._live_reflow)

    def _live_reflow(self):
        self._live_reflow_after = None
        self._live_reflow_moving = False
        held = mouse_button_down()
        mode = getattr(self, "_live_mode", "follow")
        if not held:
            self._live_resizing = False  # let go: this is the final layout
            if mode == "buffered":
                self.after_idle(lambda: self._set_composited(False))
        elif mode == "reveal":
            # Nothing is drawn while the edge moves: wait for the release.
            self._live_reflow_after = self.after(30, self._live_reflow)
            return
        else:
            # Still held: look again shortly, so letting go without moving
            # further ends the drag too.
            self._live_reflow_after = self.after(120, self._live_reflow)
        size = getattr(self, "_last_window_size", None)
        if size == getattr(self, "_live_laid_out", None):
            return  # already laid out at this size
        self._live_laid_out = size
        began = time.perf_counter()
        # (Tried 2026-11-21: holding a still picture over the window during
        # each reflow. On Windows CI it halved how often the edge kept up
        # with the mouse and didn't cut half-drawn frames, so it was dropped.
        # WS_EX_COMPOSITED is the "buffered" mode, see RESIZE_MODES.)
        self._relayout_after_resize()
        self._live_reflow_done = time.perf_counter()
        self._live_reflow_cost = self._live_reflow_done - began
        if held:
            # Laying the page out moves widgets under the mouse, and Tk then
            # sets its own pointer for whichever one is there. Windows keeps
            # the resize arrow up itself for the whole drag and does not put
            # it back, so the pointer flipped between the two: put it back.
            restore_cursor(getattr(self, "_live_cursor", None))

    def _relayout_after_resize(self):
        """Reflow at the new size with painting paused, then paint once.

        Growing the window sets off a chain of layout passes (shell, page,
        scroll region, rewrapped text), and each pass used to be painted as
        it happened: the page visibly jumped through a few in-between
        layouts. Paused, the system keeps the old picture (and fills new
        space with the window's background) until the finished layout is
        drawn in one go. Several size changes before an idle moment share
        one reflow.
        """
        self._resize_after = None

        # The shell fills the window, but takes its new size in an idle pass
        # that may not have run yet when a timer brings us here: lay out for
        # the size the window reported. (No update_idletasks first: during
        # a drag that let Tk put the window back to a size it remembered.)
        size = getattr(self, "_last_window_size", None)
        if getattr(self, "_live_resizing", False) and getattr(self, "_live_mode", "follow") == "buffered":
            # Double-buffered by Windows for the drag: pausing painting on
            # top of that would show the page colour where Tk's windows are.
            self.layout_app_body(size=size)
        else:
            self.run_hidden_change(lambda: self.layout_app_body(size=size))
        if not getattr(self, "_live_resizing", False):
            self.layout_app_body()  # settled now: the shell's own size has the last word
        self.drop_resize_cover()

    def drop_resize_cover(self):
        """Take down the still picture that went up for a maximise, restore
        or snap (winfullscreen.watch_big_resizes), now the page is drawn."""
        if not IS_WINDOWS:
            return
        hwnd = self.window_handle(self)
        if not winfullscreen.resize_cover_up(hwnd):
            return
        flush_pending_paint(self)
        self.update_idletasks()
        winfullscreen.wait_for_compose(1, display_refresh_hz(self))
        winfullscreen.drop_resize_cover(hwnd)

    # The live tutor's circle: halo and core radius as a share of its canvas,
    # and how much both swell at full loudness. The swollen halo must stay
    # inside the canvas (0.39 x 1.22 = 0.476 of the width, under the 0.5
    # edge); at 0.42 it reached 0.51 and was cut off flat at the sides.
    ORB_HALO = 0.39
    ORB_CORE = 0.29
    ORB_SWELL = 0.22

    def nav_hint(self, key):
        return {
            "dashboard": "Today's steps from your study plan, your streak and level, and ways to study.",
            "talkback": "Talk with the AI tutor, or hear each question read aloud and type the answer.",
            "elder": "Large, calm memory support for routines, people, places, and caregiver-created prompts.",
            "decks": "Browse your sets, see how well you know each one, and study one set at a time.",
            "plan": "Answer a few questions and get a tailored study plan for today.",
            "stats": "Charts of your practice, what's coming up, card maturity, and achievements.",
            "capture": "Name a set, then type questions and answers, paste notes, or make cards with AI.",
            "ainotes": "Study notes the AI made from your notes, a PDF or a picture.",
            "review": "Answer each card from memory, let Smart Check compare, then rate how it went.",
            "quiz": "Varied questions from one set or all of them: multiple choice, fill in the blank, true or false, matching and more.",
            "tools": "Turn a list into an acronym, a story, a peg list or a memory palace route.",
            "shuffle": "Recall a set in growing runs: 5, 5-4, 5-4-3, then 3-2-1.",
            "games": "Short recall games for attention and memory.",
            "library": "Search, filter, import, export, and review saved material.",
            "feedback": "Rate the app, report a problem, or suggest an idea.",
            "settings": "Personalize appearance, profiles, storage, backups, and focus behavior.",
            "study": "Learn your own material: review on schedule, memory techniques, the repetition path, quizzes and talk-back.",
            "create": "Make sets, add cards, and find any card or saved notes.",
            "practice": "Keep your memory sharp: short puzzles for memory and attention, and gentle everyday memory practice.",
        }.get(key, "")

    def page_titles(self):
        """(section, title) shown above each page."""
        return {
            "dashboard": ("Today", "Today"),
            "elder": ("Brain training", "Everyday Memory"), "decks": ("Create", "Sets"),
            "plan": ("Today", "Study plan"), "stats": ("Progress", "Progress"),
            "capture": ("Create", "New set"), "review": ("Study", "Review"),
            "quiz": ("Study", "Quick quiz"), "talkback": ("Study", "Talk-back study"),
            "tools": ("Study", "Memory techniques"), "shuffle": ("Study", "Repetition path"),
            "games": ("Brain training", "Puzzles"), "library": ("Create", "Library"),
            "settings": ("Personalize", "Settings"),
            "welcome": ("Welcome", "Let's set things up"),
            "signin": ("Welcome", "Sign in"),
            "study": ("Study", "Study"), "create": ("Create", "Create"),
            "practice": ("Brain training", "Brain training"),
            "ainotes": ("Create", "AI notes"),
        }

    def show_view(self, view, transition=False):
        """Switch pages: the old page stays up until the new one is ready.

        The tab and title change at once, so the click answers straight
        away. The new page is then built out of sight with painting paused
        and the window repaints once, finished. (A placeholder "skeleton"
        used to go up first; on a page that builds in a fraction of a second
        that read as a grey flash on every click.)
        """
        if getattr(self, "_hidden_active", False) or getattr(self, "_building_view", False):
            self._show_view_now(view)
            return
        if view != getattr(self, "current_view", None) and view not in ("welcome", "signin") and hasattr(self, "title_label"):
            try:
                self.title_label.configure(text=self.page_titles().get(view, ("", ""))[1])
                self.refresh_nav_selection(view)
                flush_pending_paint(self)
            except (tk.TclError, AttributeError):
                pass
        self.run_hidden_change(lambda: self._show_view_now(view))

    def _show_view_now(self, view):
        # The small line above each title names the part of the app the page
        # belongs to (Today, Study, Create, Brain training, Progress), so people can
        # tell where they are without reading the rail.
        titles = self.page_titles()
        self.stop_talkback()
        self.stop_speaking()
        self.audio_player.stop()
        self.clear_text_selection()
        self.close_page_finder()
        if self.current_view != view:
            self.save_current_draft()
            previous = self.current_view
            history = self.__dict__.setdefault("view_history", [])
            if previous and previous not in ("welcome", "signin") and not getattr(self, "_going_back", False):
                history.append(previous)
                del history[:-40]
        self.clear_rating_hotkeys()
        self.route_token += 1
        token = self.route_token
        old_host = getattr(self, "view_host", None)
        # Rebuilding the page already on screen (a sync brought changes, a
        # setting changed) keeps its scroll position instead of jumping to the top.
        rebuilding = view == self.current_view
        keep_scroll = self.page_scroll_offset(old_host) if rebuilding else None
        leaving = self.current_view
        self.current_view = view
        self.refresh_nav_selection()

        kept = None if rebuilding else self.take_kept_page(view)
        if kept is not None:
            self.show_kept_page(kept, old_host, leaving, titles[view][1])
            return

        # Build the new page underneath the current one instead of blanking
        # the content area: the old page stays on screen (and the rail and
        # header never change) until the new page is fully laid out, then the
        # old one is removed to reveal it in a single step.
        new_host = self.page_frame(self.content)
        new_host.place(relx=0, rely=0, relwidth=1, relheight=1)
        if old_host is not None and old_host.winfo_exists():
            try:
                self.tk.call("lower", new_host._w, old_host._w)
            except tk.TclError:
                pass
        self.view_host = new_host
        try:
            self._building_view = True
            try:
                getattr(self, f"view_{view}")()
            finally:
                self._building_view = False
            # Fixed wrap widths clip text on narrow windows and at larger text
            # sizes; make every wrapped label on the page fit its real width.
            self.fit_wrap_tree(new_host)
            self.update_idletasks()
        except Exception:
            if new_host.winfo_exists():
                new_host.destroy()
            self.view_host = old_host
            raise
        if token != self.route_token:
            # The view redirected to another page while building; that newer
            # call has already swapped itself in.
            if new_host.winfo_exists():
                new_host.destroy()
            if old_host is not None and old_host.winfo_exists() and old_host is not self.view_host:
                old_host.destroy()
            return
        self.refresh_header_status()
        self.title_label.configure(text=titles[view][1])
        if keep_scroll:
            self.restore_page_scroll(new_host, keep_scroll)
        new_host._memorypal_page_key = self.page_state_key() if view in self.KEEP_ALIVE_PAGES else None
        if old_host is not None and old_host.winfo_exists() and old_host is not new_host:
            self.retire_page(old_host, leaving)
        self.update_idletasks()
        self.after_idle(self.layout_app_body)
        if getattr(self, "tour", None):
            self.render_tour_card()
        self.schedule_prebuild()

    # Pages built only from saved data. Like the tabs of a phone or desktop
    # app, a page that was built once stays alive out of sight and comes
    # straight back on the next visit, as long as nothing it shows has
    # changed since (page_state_key). Pages with a session in progress
    # (review, quiz, capture...) always start fresh.
    KEEP_ALIVE_PAGES = frozenset({"dashboard", "study", "create", "practice", "stats", "library", "decks", "plan", "games"})

    def page_state_key(self):
        """Everything a kept page depends on: when it changes, the page is rebuilt."""
        return (
            id(self.store), getattr(self.store, "revision", 0), today_iso(), datetime.now().hour < 12, datetime.now().hour < 18,
            self.theme, self.font_scale, self.ui_scale, self.deck_filter, getattr(self, "tour", None) is not None,
        )

    def kept_pages(self):
        return self.__dict__.setdefault("_kept_pages", {})

    def forget_kept_pages(self):
        for host in self.kept_pages().values():
            try:
                if host.winfo_exists():
                    host.destroy()
            except tk.TclError:
                pass
        self.kept_pages().clear()

    def retire_page(self, host, view):
        """Keep a page that's being left for its next visit, or remove it."""
        kept = self.kept_pages()
        key = getattr(host, "_memorypal_page_key", None)
        if view in self.KEEP_ALIVE_PAGES and key is not None and key == self.page_state_key():
            stale = kept.pop(view, None)
            if stale is not None and stale is not host and stale.winfo_exists():
                stale.destroy()
            host.place_forget()
            kept[view] = host
            return
        host.destroy()

    def take_kept_page(self, view):
        host = self.kept_pages().pop(view, None)
        if host is None:
            return None
        if not host.winfo_exists() or getattr(host, "_memorypal_page_key", None) != self.page_state_key():
            if host.winfo_exists():
                host.destroy()
            return None
        return host

    def clear_hover_states(self, host):
        """Undo the hover look on a kept page: it was hidden with the pointer
        over whatever was clicked to leave it."""
        stack = [host]
        while stack:
            widget = stack.pop()
            try:
                stack.extend(widget.winfo_children())
                unhover = getattr(widget, "_memorypal_unhover", None)
                if unhover is not None:
                    unhover()
                elif isinstance(widget, ttk.Widget) and widget.instate(["active"]):
                    widget.state(["!active", "!pressed"])
            except tk.TclError:
                continue

    # The rail's destinations, built ahead of the first visit while the app
    # sits idle, the way tab apps load their tabs in the background.
    PREBUILD_PAGES = ("dashboard", "study", "create", "practice", "stats")

    def note_user_input(self, _event=None):
        self._last_input = time.monotonic()

    def schedule_prebuild(self, delay=1500):
        if self.__dict__.get("_prebuild_after") is not None:
            return
        try:
            self._prebuild_after = self.after(delay, self.prebuild_next_page)
        except tk.TclError:
            self._prebuild_after = None

    def prebuild_next_page(self):
        """Build one rail page out of sight, once nothing has happened for a moment."""
        self._prebuild_after = None
        if (getattr(self, "_hidden_active", False) or getattr(self, "_building_view", False) or getattr(self, "tour", None)
                or self.current_view in ("welcome", "signin") or getattr(self, "view_host", None) is None):
            return
        try:
            ready = bool(self.content.winfo_exists() and self.view_host.winfo_exists())
        except (AttributeError, tk.TclError):
            ready = False
        if not ready:
            # The window is being rebuilt (a theme or text-size change) and
            # the page area isn't there for a moment: try again shortly.
            self.schedule_prebuild(500)
            return
        quiet = time.monotonic() - self.__dict__.get("_last_input", 0.0)
        if mouse_button_down():
            # A press on the title bar or an edge, before the window moves.
            quiet = 0.0
        if quiet < 1.0:
            # Someone is using the app: wait, so a click never queues behind a build.
            self.schedule_prebuild(int((1.0 - quiet) * 1000) + 200)
            return
        kept, key = self.kept_pages(), self.page_state_key()
        todo = [view for view in self.PREBUILD_PAGES
                if view != self.current_view and getattr(kept.get(view), "_memorypal_page_key", None) != key]
        if not todo:
            return
        self.prebuild_page(todo[0])
        if len(todo) > 1:
            self.schedule_prebuild(300)

    def prebuild_page(self, view):
        stale = self.kept_pages().pop(view, None)
        if stale is not None and stale.winfo_exists():
            stale.destroy()
        showing, token = self.view_host, self.route_token
        try:
            focus = self.focus_get()
        except (tk.TclError, KeyError):
            focus = None
        host = self.page_frame(self.content)
        host.place(relx=0, rely=0, relwidth=1, relheight=1)
        try:
            self.tk.call("lower", host._w, showing._w)
        except tk.TclError:
            pass
        self.view_host = host
        self._building_view = True
        try:
            getattr(self, f"view_{view}")()
            self.fit_wrap_tree(host)
            self.update_idletasks()
        except Exception:
            if host.winfo_exists():
                host.destroy()
            return
        finally:
            self._building_view = False
            if self.view_host is host:
                self.view_host = showing
        if self.route_token != token or not host.winfo_exists():
            # The page sent the app somewhere else while building: drop it.
            if host.winfo_exists():
                host.destroy()
            return
        try:
            if focus is not None and focus.winfo_exists() and self.focus_get() is not focus:
                focus.focus_set()
        except (tk.TclError, KeyError):
            pass
        host._memorypal_page_key = self.page_state_key()
        host.place_forget()
        self.kept_pages()[view] = host

    def show_kept_page(self, host, old_host, leaving, title):
        host.place(relx=0, rely=0, relwidth=1, relheight=1)
        if old_host is not None and old_host.winfo_exists():
            try:
                self.tk.call("lower", host._w, old_host._w)
            except tk.TclError:
                pass
        self.view_host = host
        self.clear_hover_states(host)
        # Lay it out at the window's current size before it shows.
        self.update_idletasks()
        self.refresh_header_status()
        self.title_label.configure(text=title)
        if old_host is not None and old_host.winfo_exists() and old_host is not host:
            self.retire_page(old_host, leaving)
        self.update_idletasks()
        self.after_idle(self.layout_app_body)
        self.schedule_prebuild()

    @staticmethod
    def page_scrollframe(host):
        """The main scrolling area of a page, or None."""
        queue = [host] if host is not None else []
        while queue:
            widget = queue.pop(0)
            if isinstance(widget, ScrollFrame):
                return widget
            try:
                queue.extend(widget.winfo_children())
            except tk.TclError:
                pass
        return None

    def page_scroll_offset(self, host):
        page = self.page_scrollframe(host)
        if page is None or not page.winfo_exists():
            return None
        position = page._scroll_position("y")
        return position[0] if position else None

    def restore_page_scroll(self, host, offset):
        page = self.page_scrollframe(host)
        if page is None:
            return
        try:
            page.refresh_scrollregion()
        except tk.TclError:
            return
        page.scroll_to_offsets(y=offset)

    def go_back(self):
        history = getattr(self, "view_history", [])
        while history:
            view = history.pop()
            if view != self.current_view and hasattr(self, f"view_{view}"):
                self._going_back = True
                try:
                    self.show_view(view)
                finally:
                    self._going_back = False
                return
        self.toast_message("You're at the start. Nothing to go back to.")

    def finder_entries(self):
        entries = [(label, self.nav_hint(key), lambda key=key: self.show_view(key)) for key, label, _short in self.rail_items()]
        entries += [(label, self.nav_hint(key), lambda key=key: self.show_view(key)) for key, label, _short in self.ordered_nav_items()]
        entries.append(("Settings", self.nav_hint("settings"), lambda: self.show_view("settings")))
        entries += [
            ("Quick 10", "Due cards first, then shaky ones. About five minutes.", self.quick_session),
            ("Start today's review", "Go through the cards that are due now.", lambda: self.show_view("review")),
            ("Practice weak cards", "Cards you have missed, found hard or not studied yet, hardest first.", lambda: self.start_review("weak")),
            ("Learn new cards", "Cards you haven't studied yet, up to 20.", lambda: self.start_review("new")),
            ("Send feedback", self.nav_hint("feedback"), self.open_feedback),
            ("Make a study plan", "Choose your time and goal and get a step-by-step path.", lambda: self.show_view("plan")),
            ("Take the guided tour", "A short walk through the pages you use most.", self.start_tour),
            ("Switch light / dark", "Change the app's appearance.", self.toggle_theme),
            ("Go back", f"Return to the page you were on before ({BACK_SHORTCUT}).", self.go_back),
        ]
        return entries

    def close_page_finder(self):
        finder = getattr(self, "_finder", None)
        self._finder = None
        if finder is None:
            return
        try:
            finder.grab_release()
            finder.destroy()
        except tk.TclError:
            pass

    def open_page_finder(self, _event=None):
        """Ctrl+K (Command-K on a Mac): type part of a page or action name and press Enter."""
        self.close_dropdown()
        if getattr(self, "_finder", None) is not None:
            self.close_page_finder()
            return "break"
        entries = self.finder_entries()
        top = tk.Toplevel(self)
        top.withdraw()
        top.overrideredirect(True)
        top.configure(bg=COLORS["surface_soft"])
        self.own_window(top, self)
        self._finder = top
        box = tk.Frame(top, bg=COLORS["surface_soft"], padx=self.px(16), pady=self.px(14))
        box.pack(fill="both", expand=True)
        tk.Label(box, text="Go to a page or action", bg=COLORS["surface_soft"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10)).pack(anchor="w", pady=(0, self.px(6)))
        query = tk.StringVar()
        entry = ttk.Entry(box, textvariable=query, font=self.font("Segoe UI", 13))
        entry.pack(fill="x")
        listbox = tk.Listbox(
            box, height=9, bg=COLORS["surface_soft"], fg=COLORS["ink"], selectbackground=COLORS["primary"], selectforeground=self.on_color(COLORS["primary"]),
            relief="flat", bd=0, highlightthickness=0, activestyle="none", font=self.font("Segoe UI", 12), exportselection=False, cursor="hand2",
        )
        listbox.pack(fill="both", expand=True, pady=(self.px(10), self.px(6)))
        detail = tk.Label(box, text="", bg=COLORS["surface_soft"], fg=COLORS["muted"], font=self.font("Segoe UI", 10), anchor="w", justify="left", wraplength=self.px(520))
        self.fit_wrap(detail)
        tk.Label(box, text="\u2191 \u2193 to move  \u2022  Enter to open  \u2022  Esc to close", bg=COLORS["surface_soft"], fg=COLORS["muted"], font=self.font("Segoe UI", 9)).pack(anchor="w", pady=(self.px(8), 0))
        shown = []

        def select(index):
            if not shown:
                detail.configure(text="No match. Try another word.")
                return
            index = max(0, min(len(shown) - 1, index))
            listbox.selection_clear(0, "end")
            listbox.selection_set(index)
            listbox.see(index)
            detail.configure(text=shown[index][1])

        def refresh(*_args):
            words = query.get().lower().split()
            shown[:] = [item for item in entries if all(word in f"{item[0]} {item[1]}".lower() for word in words)]
            listbox.delete(0, "end")
            for label, _hint, _action in shown:
                listbox.insert("end", f"  {label}")
            select(0)

        def current():
            picked = listbox.curselection()
            return picked[0] if picked else 0

        def choose(_event=None):
            if not shown:
                return "break"
            action = shown[current()][2]
            self.close_page_finder()
            action()
            return "break"

        def press(event):
            inside = 0 <= event.x_root - top.winfo_rootx() < top.winfo_width() and 0 <= event.y_root - top.winfo_rooty() < top.winfo_height()
            if not inside:
                self.close_page_finder()
                return "break"
            return None

        query.trace_add("write", refresh)
        entry.bind("<Down>", lambda _event: (select(current() + 1), "break")[1])
        entry.bind("<Up>", lambda _event: (select(current() - 1), "break")[1])
        entry.bind("<Return>", choose)
        top.bind("<Escape>", lambda _event: (self.close_page_finder(), "break")[1])
        listbox.bind("<Motion>", lambda event: select(listbox.nearest(event.y)))
        listbox.bind("<ButtonRelease-1>", choose)
        top.bind("<ButtonPress-1>", press)
        refresh()

        measure = tkfont.Font(root=self, font=self.font("Segoe UI", 12))
        longest = max((measure.measure(f"  {label}") for label, _hint, _action in entries), default=0)
        width = max(self.px(600), longest + self.px(32) + self.px(24))
        top.update_idletasks()
        height = top.winfo_reqheight()
        anchor = getattr(self, "main", self)
        left, s_top, right, bottom = self.screen_bounds(anchor)
        margin = self.px(8)
        width = min(width, right - left - margin * 2)
        height = min(height, bottom - s_top - margin * 2)
        x = anchor.winfo_rootx() + (anchor.winfo_width() - width) // 2
        y = anchor.winfo_rooty() + self.px(70)
        x = max(left + margin, min(x, right - margin - width))
        y = max(s_top + margin, min(y, bottom - margin - height))
        top.geometry(f"{width}x{height}+{x}+{y}")
        self.reveal_window(top)
        entry.focus_force()
        try:
            top.grab_set()
        except tk.TclError:
            pass
        return "break"

    def register_draft_saver(self, view, saver):
        self.draft_savers[view] = saver

    def save_current_draft(self):
        saver = self.draft_savers.get(self.current_view)
        if not saver:
            return
        try:
            self.view_drafts[self.current_view] = saver()
        except tk.TclError:
            pass

    def edit_daily_goal(self):
        goal = self.dialog_integer("Daily goal", "Cards to review per day:", initial=self.store.daily_goal, minvalue=1, maxvalue=500)
        if goal:
            self.store.daily_goal = goal
            self.store.save()
            self.refresh_header_status()
            self.show_view(self.current_view)

    def switch_profile(self, name, force=False):
        if not force and name == active_profile_name():
            return
        self.save_current_draft()
        switch_active_profile_paths(name)
        self.store = MemoryStore()
        self.init_cloud()  # each profile has its own account link
        self.accessibility = normalize_accessibility(self.store.accessibility)
        self.apply_accessibility_preferences()
        self.deck_filter = None
        self.view_drafts = {}
        self.title(f"{APP_NAME} \u2014 {active_profile_name()}")
        self.tour = None
        self.rebuild_shell(self.start_view())
        self.toast_message(f"Switched to {name}.")
        self.refresh_notifications(force=True)

    def open_profile_manager(self):
        top = tk.Toplevel(self)
        top.withdraw()
        top.title("Profiles")
        top.configure(bg=COLORS["surface"])
        self.apply_app_icon(top)
        self.own_window(top, self)
        top.minsize(self.px(400), self.px(280))

        # The same surface as the other dialogs, so its buttons look the same.
        wrap = tk.Frame(top, bg=COLORS["surface"], padx=self.px(24), pady=self.px(20))
        wrap.pack(fill="both", expand=True)
        tk.Label(wrap, text="Profiles", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Bold", 18), anchor="w").pack(fill="x")
        self.fit_wrap(tk.Label(wrap, text="Each profile keeps its own sets, stats, and streak. Sign each one in to a different account to keep them apart in the cloud too.", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11), wraplength=self.px(440), justify="left", anchor="w"), pady=(self.px(4), self.px(16)))

        # One list between hairlines, like a Settings page: every row's name
        # and buttons on the same lines as the others.
        divider = self.blend_hex(COLORS["surface"], COLORS["line"], 0.35)
        rows = tk.Frame(wrap, bg=COLORS["surface"], highlightthickness=0)
        rows.pack(fill="x")
        rows.columnconfigure(1, weight=1)

        @self.smooth
        def render_list():
            for child in rows.winfo_children():
                child.destroy()
            active = active_profile_name()
            names = list_profiles()
            for index, name in enumerate(names + [None]):
                line = index * 2
                tk.Frame(rows, bg=divider, height=max(1, self.px(1))).grid(row=line, column=0, columnspan=4, sticky="ew")
                if name is None:
                    break
                line += 1
                current = name == active
                size = self.px(32)
                avatar = tk.Canvas(rows, width=size, height=size, bg=COLORS["surface"], highlightthickness=0, bd=0)
                fill = COLORS["primary"] if current else self.tint(COLORS["surface"], -9 if self.theme == "light" else 14)
                if not self.draw_antialiased_shape(avatar, size, size, fill, radius=size // 2, inset=1):
                    avatar.create_oval(0, 0, size, size, fill=fill, outline="")
                initials = self.profile_initials(name) or "?"
                initials_ink = self.on_color(fill) if current else COLORS["ink"]
                initials_font = self.font("Segoe UI Semibold", 10 if len(initials) <= 1 else 9)
                if not self.draw_badge_text(avatar, size, size, initials, initials_ink, initials_font):
                    self.create_centered_canvas_text(avatar, size / 2, size / 2, initials, fill=initials_ink, font=initials_font)
                # Every row has the same shape whichever profile is in use:
                # avatar, a one-line name, then the Switch column and More.
                # The profile in use shows "In use" where Switch would be,
                # instead of a second line under its name, which made its
                # row sit differently from the others.
                avatar.grid(row=line, column=0, padx=(0, self.px(12)), pady=self.px(10))
                lines = [(name, self.font("Segoe UI Semibold", 12), COLORS["ink"])]
                self.text_stack(rows, lines, max_width=self.px(220)).grid(row=line, column=1, sticky="ew")
                if current:
                    tk.Label(rows, text="In use", bg=COLORS["surface"], fg=COLORS["primary"], font=self.font("Segoe UI Semibold", 11), anchor="center").grid(row=line, column=2, sticky="ew", padx=(self.px(12), 0))
                else:
                    ttk.Button(rows, text="Switch", style="Primary.TButton", cursor="hand2", width=-7, command=lambda n=name: (top.destroy(), self.switch_profile(n))).grid(row=line, column=2, sticky="ew", padx=(self.px(12), 0))
                actions = [("Rename…", lambda n=name: do_rename(n))]
                if len(names) > 1:
                    actions.append(("Delete…", lambda n=name: do_delete(n)))
                more = self.cue_menu_button(rows, "More", actions, hint=f"Rename or delete {name}.")
                more.configure(width=0)
                more.grid(row=line, column=3, sticky="e", padx=(self.px(8), 0), pady=self.px(10))

        def do_rename(name):
            new_name = self.dialog_text("Rename profile", f"New name for \"{name}\":", initial=name, parent=top)
            if new_name is None:
                return
            was_active = name == active_profile_name()
            ok, error = rename_profile(name, new_name)
            if not ok:
                self.dialog_alert("Rename failed", error, "error", parent=top)
                return
            if was_active:
                switch_active_profile_paths(new_name)
                top.destroy()
                self.title(f"{APP_NAME} \u2014 {new_name}")
                self.rebuild_shell(self.current_view)
                return
            render_list()

        def do_delete(name):
            if not self.dialog_confirm("Delete profile", f"Delete \"{name}\" and everything in it? This can't be undone.", "Delete profile", parent=top, destructive=True):
                return
            was_active = name == active_profile_name()
            leaving = self.account if was_active else cloud.Account(app_paths.profile_dir(name))
            ok, error = delete_profile(name)
            if not ok:
                self.dialog_alert("Delete failed", error, "error", parent=top)
                return
            if leaving.signed_in:
                # End its sign-in on the server too, not just the copy on disk.
                self.run_in_background(leaving.sign_out, lambda _result, _error: None)
            render_list()
            if was_active:
                top.destroy()
                self.switch_profile(active_profile_name(), force=True)

        def do_create():
            new_name = self.dialog_text("New profile", "Profile name:", parent=top)
            if new_name is None:
                return
            ok, error = create_profile(new_name)
            if not ok:
                self.dialog_alert("Couldn't create profile", error, "error", parent=top)
                return
            # Open the new profile right away so its welcome page can set it up.
            top.destroy()
            self.switch_profile(normalize_profile_name(new_name))

        render_list()
        # Buttons at the width of their words, as in the other dialogs: the
        # way to add on the left, the way out on the right.
        footer = tk.Frame(wrap, bg=COLORS["surface"])
        footer.pack(fill="x", pady=(self.px(20), 0))
        ttk.Button(footer, text="New profile…", cursor="hand2", command=do_create).pack(side="left")
        done = ttk.Button(footer, text="Done", style="Primary.TButton", cursor="hand2", width=-8, command=top.destroy)
        done.pack(side="right")
        top.bind("<Escape>", lambda _event: top.destroy())
        self.show_popup_window(top, self, self.px(520))
        done.focus_set()

    def toggle_theme(self):
        self.save_current_draft()
        self.theme = "dark" if self.theme == "light" else "light"
        self.apply_theme_palette()
        self.rebuild_shell(self.current_view, refresh_styles=True)

    def clear_rating_hotkeys(self):
        if not self._hotkeys_bound:
            return
        for seq in ("1", "2", "3", "4", f"<{MOD}-z>", f"<{MOD}-Z>"):
            try:
                self.unbind(f"<Key-{seq}>" if len(seq) == 1 else seq)
            except tk.TclError:
                pass
        self._hotkeys_bound = False

    def bind_rating_hotkeys(self, handler, undo_handler=None):
        self.clear_rating_hotkeys()
        mapping = {"1": 1, "2": 3, "3": 4, "4": 5}
        for seq, quality in mapping.items():
            self.bind(f"<Key-{seq}>", lambda _event, value=quality: handler(value))
        if undo_handler:
            self.bind(f"<{MOD}-z>", lambda _event: undo_handler())
            self.bind(f"<{MOD}-Z>", lambda _event: undo_handler())
        self._hotkeys_bound = True

    def surface_at(self, x, y):
        """The background colour on screen at root coordinates (x, y)."""
        try:
            widget = self.winfo_containing(x, y)
        except (KeyError, tk.TclError):
            widget = None
        while widget is not None and widget is not self.toast:
            try:
                if isinstance(widget, ttk.Widget):
                    color = self.style.lookup(str(widget.cget("style")) or widget.winfo_class(), "background")
                else:
                    color = widget.cget("bg")
                if color:
                    red, green, blue = (value // 257 for value in self.winfo_rgb(color))
                    return f"#{red:02x}{green:02x}{blue:02x}"
            except tk.TclError:
                pass
            widget = widget.master
        return COLORS["bg"]

    def toast_message(self, text):
        """A short confirmation at the bottom centre of the window, like a
        Windows 11 or macOS in-app notice: a raised panel in the app's own
        surface colour with a hairline edge (not a black slab in a corner),
        rising a few pixels into place and leaving after a moment."""
        self.toast_var.set(text)
        pending = getattr(self, "_toast_after", None)
        if pending is not None:
            try:
                self.after_cancel(pending)
            except tk.TclError:
                pass
        FrameClock.of(self).remove("toast")
        if self.toast_popup(text):
            return
        room = max(self.px(200), self.winfo_width() - self.px(96))
        wrap = min(self.px(560), room)
        pad_x, pad_y = self.px(18), self.px(11)
        canvas = self.toast
        canvas.place_forget()
        canvas.delete("all")
        font = self.font("Segoe UI", 11)
        label = canvas.create_text(0, 0, text=text, anchor="nw", font=font, width=wrap, justify="left")
        x0, y0, x1, y1 = canvas.bbox(label) or (0, 0, wrap, self.px(20))
        canvas.delete("all")
        width, height = (x1 - x0) + pad_x * 2, (y1 - y0) + pad_y * 2
        margin = self.px(28)
        under = self.surface_at(self.winfo_rootx() + self.winfo_width() // 2, self.winfo_rooty() + self.winfo_height() - margin - height // 2)
        canvas.configure(width=width, height=height, bg=under)
        fill = COLORS["surface_soft"] if self.theme == "dark" else COLORS["surface"]
        edge = COLORS["line"]
        radius = self.px(10)
        if not (self.draw_antialiased_shape(canvas, width, height, edge, radius=radius)
                and self.draw_antialiased_shape(canvas, width, height, fill, radius=radius - 1, inset=1)):
            canvas.create_rectangle(0, 0, width - 1, height - 1, fill=fill, outline=edge)
        canvas.create_text(pad_x - self.px(1), pad_y - self.text_lift(font), text=text, anchor="nw", fill=COLORS["ink"], font=font, width=wrap, justify="left")
        rise = 0 if self.accessibility.get("reduce_motion") else self.px(8)

        began = time.perf_counter()

        def place(now=None):
            # A theme change rebuilds the window, toast included, while a
            # rise or hide is still queued for the old one.
            if not canvas.winfo_exists():
                return False
            offset = self.toast_rise_offset(rise, began, now)
            canvas.place(relx=0.5, rely=1, anchor="s", y=-margin + offset)
            self.tk.call("raise", canvas._w)
            return bool(offset)

        if place():
            FrameClock.of(self).add("toast", place)
        self._toast_after = self.after(self.pace(2800), lambda: canvas.winfo_exists() and canvas.place_forget())

    TOAST_RISE_S = 0.11

    def toast_rise_offset(self, rise, began, now=None):
        """How far below its resting place the toast still is (eases out)."""
        done = min(1.0, ((now or time.perf_counter()) - began) / self.TOAST_RISE_S)
        return round(rise * (1 - done) ** 2)

    def hide_toast_popup(self):
        popup = getattr(self, "_toast_popup", None)
        self._toast_popup = None
        if popup is not None:
            try:
                popup.destroy()
            except tk.TclError:
                pass

    def toast_popup(self, text):
        """Windows 11: the toast as a small borderless window that the system
        rounds, edges and shadows like its own tooltips and menus. A pill
        drawn on a canvas inside the page had to guess the colour behind its
        corners and showed a mismatched ring wherever it overlapped a card
        or the scrollbar. Returns False where the system can't round it, so
        the drawn pill is used instead."""
        self.hide_toast_popup()
        if not IS_WINDOWS or not self.winfo_viewable():
            return False
        try:
            popup = tk.Toplevel(self)
            popup.withdraw()
            popup.wm_overrideredirect(True)
            popup.transient(self)
            fill = COLORS["surface_soft"] if self.theme == "dark" else COLORS["surface"]
            popup.configure(bg=fill)
            room = max(self.px(200), self.winfo_width() - self.px(96))
            toast_font = self.font("Segoe UI", 11)
            lift = self.text_lift(toast_font)
            # Letters sit above the font's descent, and Segoe UI glyphs carry
            # a little left bearing, so the even 18/11 padding looked low
            # and right. Shift both so the text reads as centred.
            tk.Label(popup, text=text, bg=fill, fg=COLORS["ink"], font=toast_font,
                     wraplength=min(self.px(560), room), justify="left",
                     padx=0, pady=0).pack(padx=(self.px(17), self.px(19)),
                                          pady=(max(0, self.px(11) - lift), self.px(11) + lift))
            popup.update_idletasks()
            width, height = popup.winfo_reqwidth(), popup.winfo_reqheight()
            x = self.winfo_rootx() + (self.winfo_width() - width) // 2
            bottom = self.winfo_rooty() + self.winfo_height() - self.px(28)
            popup.wm_geometry(f"+{x}+{bottom - height}")
            popup.attributes("-alpha", 0.0)
            popup.deiconify()
            if not windowtheme.round_popup(self.window_handle(popup), COLORS["line"]):
                popup.destroy()
                return False
            popup.update_idletasks()
            popup.attributes("-alpha", 1.0)
        except tk.TclError:
            return False
        self._toast_popup = popup
        self.toast.place_forget()
        rise = 0 if self.accessibility.get("reduce_motion") else self.px(8)

        began = time.perf_counter()

        def move(now=None):
            if self._toast_popup is not popup or not popup.winfo_exists():
                return False
            offset = self.toast_rise_offset(rise, began, now)
            popup.wm_geometry(f"+{x}+{bottom - height + offset}")
            return bool(offset)

        if move():
            FrameClock.of(self).add("toast", move)
        self._toast_after = self.after(self.pace(2800), lambda: self._toast_popup is popup and self.hide_toast_popup())
        return True

    def dialog_window(self, title, body="", parent=None, width=480, resizable=False):
        # MemoryPal uses its own small modal surface so prompts, warnings, and
        # confirmations do not fall back to old stock Tk dialog boxes.
        owner = parent or self
        top = tk.Toplevel(owner)
        top.withdraw()
        # The question is the heading inside; the title bar names the app,
        # as system message boxes do, instead of saying it twice.
        top.title("MemoryPal")
        top.configure(bg=COLORS["bg"])
        self.apply_app_icon(top)
        self.own_window(top, owner)
        # Short questions keep their size, like system message boxes; long
        # reading and editing dialogs can be dragged bigger, and their main
        # text box grows with them.
        top.resizable(resizable, resizable)
        top.configure(bg=COLORS["surface"])
        shell = tk.Frame(top, bg=COLORS["surface"], padx=self.px(24), pady=self.px(20))
        shell.pack(fill="both", expand=True)
        heading = tk.Label(shell, text=title, bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 15), wraplength=self.px(width - 70), justify="left", anchor="w")
        self.fit_wrap(heading, pady=(0, self.px(6) if body else self.px(10)))
        if body:
            body_label = tk.Label(shell, text=body, bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI", 11), wraplength=self.px(width - 70), justify="left", anchor="w")
            self.fit_wrap(body_label, pady=(0, self.px(12)))
        content = ttk.Frame(shell, style="Card.TFrame")
        content.pack(fill="both", expand=True) if resizable else content.pack(fill="x")
        actions = ttk.Frame(shell, style="Card.TFrame")
        actions.pack(fill="x", pady=(self.px(20), self.px(2)))
        top.dialog_owner = owner
        top.dialog_width = self.px(width)
        top.dialog_actions = actions
        top.dialog_resizable = resizable
        return top, content, actions

    def present_dialog(self, top):
        # Shown only once its fields and buttons exist, so the height fits them.
        self.tidy_dialog_actions(top.dialog_actions)
        # A text box asks for 80 characters of width by default, which made
        # editing dialogs nearly as wide as the main window; let the
        # dialog's own width decide instead (the boxes fill it).
        stack = list(top.winfo_children())
        while stack:
            widget = stack.pop()
            stack.extend(widget.winfo_children())
            if isinstance(widget, tk.Text):
                try:
                    widget.configure(width=20)
                except tk.TclError:
                    pass
        # The buttons claim their place first, so on a short screen the
        # text runs out of room, never the way to answer or close.
        try:
            actions = top.dialog_actions
            first = actions.master.pack_slaves()[0]
            if first is not actions:
                actions.pack_configure(side="bottom", before=first)
        except (tk.TclError, IndexError):
            pass
        self.show_popup_window(top, top.dialog_owner, top.dialog_width, modal=True)
        if getattr(top, "dialog_resizable", False):
            try:
                top.update_idletasks()
                top.minsize(self.px(360), min(top.winfo_height(), self.px(320)))
            except tk.TclError:
                pass

    def tidy_dialog_actions(self, actions):
        """Lay a dialog's buttons out as system dialogs do: one row at the
        width of their labels, lined up on the right, with a destructive
        action (Delete) or a side tool (Read aloud) kept apart on the left.
        Buttons stretched edge to edge read as banners, not choices. A
        stacked list of answers (dialog_choice) is left as it is."""
        try:
            if actions.pack_slaves():
                buttons = actions.pack_slaves()
                if len(buttons) != 1:
                    return
                buttons[0].pack_forget()
                buttons[0].grid(row=0, column=0)
            items = actions.grid_slaves()
        except tk.TclError:
            return
        if not items:
            return
        items.sort(key=lambda w: (int(w.grid_info().get("row", 0)), int(w.grid_info().get("column", 0))))
        for column in range(len(items) + 2):
            actions.columnconfigure(column, weight=0, uniform="", minsize=0)

        def apart(widget):
            try:
                return "Danger" in str(widget.cget("style")) or not isinstance(widget, ttk.Button)
            except tk.TclError:
                return False

        left = [w for w in items[:-1] if apart(w)]
        right = [w for w in items if w not in left]
        gap = self.px(8)
        column = 0
        for widget in left:
            widget.grid(row=0, column=column, columnspan=1, sticky="w", padx=(0, gap), pady=0)
            column += 1
        actions.columnconfigure(column, weight=1)
        column += 1
        for index, widget in enumerate(right):
            if isinstance(widget, ttk.Button):
                widget.configure(width=-10)
            widget.grid(row=0, column=column, columnspan=1, sticky="e", padx=(gap if index else 0, 0), pady=0)
            column += 1

    def dialog_alert(self, title, body, kind="info", parent=None):
        top, _content, actions = self.dialog_window(title, body, parent=parent)
        # OK only closes the message, so it is the usual default button even
        # for an error: red is kept for buttons that destroy something.
        ok = self.solid_button(actions, "OK", top.destroy, COLORS["primary"])
        ok.pack()
        self.present_dialog(top)
        top.bind("<Return>", lambda _event: top.destroy())
        top.bind("<Escape>", lambda _event: top.destroy())
        ok.focus_set()
        top.wait_window()

    def dialog_confirm(self, title, body, confirm_text="Continue", parent=None, destructive=False):
        result = {"value": False}
        top, _content, actions = self.dialog_window(title, body, parent=parent)

        def finish(value):
            result["value"] = value
            top.destroy()

        cancel = ttk.Button(actions, text="Cancel", command=lambda: finish(False))
        cancel.grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        confirm = self.solid_button(actions, confirm_text, lambda: finish(True), COLORS["danger"] if destructive else COLORS["primary"])
        confirm.grid(row=0, column=1, sticky="ew")
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        self.present_dialog(top)
        top.bind("<Escape>", lambda _event: finish(False))
        confirm.focus_set()
        top.wait_window()
        return result["value"]

    def dialog_choice(self, title, body, options, parent=None):
        """Ask with several answers, stacked: options are (value, label); the
        first is the main one and the last is the way out (also Escape)."""
        result = {"value": options[-1][0]}
        top, _content, actions = self.dialog_window(title, body, parent=parent, width=520)

        def finish(value):
            result["value"] = value
            top.destroy()

        first = None
        for index, (value, label) in enumerate(options):
            if index == 0:
                button = self.solid_button(actions, label, lambda v=value: finish(v), COLORS["primary"])
                first = button
            else:
                button = ttk.Button(actions, text=label, command=lambda v=value: finish(v))
            button.pack(fill="x", pady=(0 if index == 0 else self.px(8), 0))
        self.present_dialog(top)
        top.bind("<Escape>", lambda _event: finish(options[-1][0]))
        if first is not None:
            first.focus_set()
        top.wait_window()
        return result["value"]

    def dialog_text(self, title, body, initial="", parent=None, required=True):
        result = {"value": None}
        top, content, actions = self.dialog_window(title, body, parent=parent)
        entry = ttk.Entry(content)
        entry.insert(0, initial or "")
        entry.pack(fill="x")
        error = FormMessage(content, after=entry, pady=(self.px(6), 0), text="", bg=COLORS["surface"], fg=COLORS["again_fg"], font=self.font("Segoe UI", 10), anchor="w")

        def submit():
            value = normalize_space(entry.get())
            if required and not value:
                error.configure(text="This field cannot be empty.")
                return
            result["value"] = value
            top.destroy()

        cancel = ttk.Button(actions, text="Cancel", command=top.destroy)
        cancel.grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        save = self.solid_button(actions, "Save", submit, COLORS["primary"])
        save.grid(row=0, column=1, sticky="ew")
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        self.present_dialog(top)
        top.bind("<Return>", lambda _event: submit())
        top.bind("<Escape>", lambda _event: top.destroy())
        entry.focus_set()
        entry.selection_range(0, "end")
        top.wait_window()
        return result["value"]

    def open_card_editor(self, card, on_done=None):
        """Edit a card's words, deck and memory hook, or delete it.

        Fixing a confusing card is the main cure for a card that keeps being
        missed (a "leech"), so this is reachable from every card in Library.
        """
        top, content, actions = self.dialog_window("Edit card", "Change the words on this card. Its review schedule stays the same.", width=620, resizable=True)
        fields = {}

        def field(label, name, value, lines=1):
            tk.Label(content, text=label, bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10), anchor="w").pack(fill="x", pady=(self.px(8), self.px(4)))
            if lines == 1:
                widget = ttk.Entry(content)
                widget.insert(0, value or "")
            else:
                widget = self.text_box(content, height=lines, font_size=11)
                widget.insert("1.0", value or "")
            # Text boxes share the extra room when the window is made bigger.
            widget.pack(fill="x") if lines == 1 else widget.pack(fill="both", expand=True)
            fields[name] = widget

        field("Set", "deck", card.deck)
        field("Question or prompt", "front", card.front, lines=2)
        field("Answer (leave empty for a self-check card)", "back", card.back, lines=3)
        field("Memory hook (optional)", "association", card.association, lines=2)
        self.card_cue_tools(content, card, fields, lambda name: value(name))
        source, bit = self.store.source_notes(card) if quiz_questions.is_ai_card(card) else (None, -1)
        if source is not None:
            # An AI card made from saved notes opens them at the bit it came from.
            link = ttk.Button(content, text=f"Open \u201c{source.title[:60]}\u201d, where this card came from", command=lambda: self.open_notes(source, bit))
            link.pack(anchor="w", pady=(self.px(10), 0))
        error = FormMessage(content, pady=(self.px(6), 0), text="", bg=COLORS["surface"], fg=COLORS["again_fg"], font=self.font("Segoe UI", 10), anchor="w")

        def value(name):
            widget = fields[name]
            return widget.get().strip() if isinstance(widget, ttk.Entry) else widget.get("1.0", "end").strip()

        def save():
            if not value("front"):
                error.configure(text="A card needs a question or prompt.")
                return
            self.store.update_card(card, **{name: value(name) for name in fields})
            top.destroy()
            self.toast_message("Card saved.")
            if on_done:
                on_done()

        def delete():
            if not self.dialog_confirm("Delete this card?", f"“{card.front[:80]}” and its review history will be removed. This can't be undone.", "Delete card", parent=top, destructive=True):
                return
            self.store.delete_cards([card.id])
            top.destroy()
            self.toast_message("Card deleted.")
            if on_done:
                on_done()

        def start_over():
            self.store.reset_progress([card.id])
            top.destroy()
            self.toast_message("This card is new again and due today.")
            if on_done:
                on_done()

        ttk.Button(actions, text="Delete", style="Danger.TButton", command=delete).grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        reset = ttk.Button(actions, text="Learn again", command=start_over)
        reset.grid(row=0, column=1, sticky="ew", padx=(0, self.px(8)))
        self.add_tooltip(reset, "Reset this card's progress so it comes back as a new card today.")
        ttk.Button(actions, text="Cancel", command=top.destroy).grid(row=0, column=2, sticky="ew", padx=(0, self.px(8)))
        self.solid_button(actions, "Save", save).grid(row=0, column=3, sticky="ew")
        for column, weight in enumerate((1, 1, 1, 2)):
            actions.columnconfigure(column, weight=weight)
        self.present_dialog(top)
        top.bind("<Escape>", lambda _event: top.destroy())
        top.bind(f"<{MOD}-Return>", lambda _event: save())
        fields["front"].focus_set()
        top.wait_window()

    def card_cue_tools(self, parent, card, fields, value):
        """Cues in the card editor: hint ideas that go into the memory hook,
        and a picture, sound or video attached to the card. (They used to be
        on a Cue Lab page, away from the card they were for.)"""
        surface = COLORS["surface"]

        def caption(text):
            tk.Label(parent, text=text, bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10), anchor="w").pack(fill="x", pady=(self.px(10), self.px(4)))

        def add_to_hook(text):
            text = normalize_space(text)
            if not text:
                self.toast_message("Add an answer first, then try a hint.")
                return
            box = fields["association"]
            current = box.get("1.0", "end").strip()
            box.delete("1.0", "end")
            box.insert("1.0", f"{current}\n{text}" if current else text)

        def keyword_hint():
            words = salient_keywords(value("back"))
            return "Key ideas: " + ", ".join(words) if words else ""

        caption("Add a hint to the memory hook")
        hints = tk.Frame(parent, bg=surface)
        hints.pack(fill="x")
        for column, (label, make) in enumerate((
            ("First letters", lambda: hangman_hint(value("back")) if value("back") else ""),
            ("Key words", keyword_hint),
            ("Memory sentence", lambda: mnemonic_sentence(value("front"), value("back")) if value("back") else ""),
        )):
            ttk.Button(hints, text=label, command=lambda run=make: add_to_hook(run())).grid(row=0, column=column, sticky="ew", padx=self.even_padx(column, 3, self.px(8)))
            hints.columnconfigure(column, weight=1, uniform="cue-hints")

        caption("Picture, sound or video")
        status = tk.Label(parent, bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 10), anchor="w", justify="left")

        def refresh():
            status.configure(text=self.media_summary(card) if any(getattr(card, kind, "") for kind in ("image", "audio", "video")) else "Nothing attached yet.")

        def attach(kind):
            self.attach_file_to_card(card, kind, refresh)

        def remove(kind):
            if getattr(card, kind, ""):
                setattr(card, kind, "")
                self.store.save()
                self.toast_message(f"{self.MEDIA_NAMES.get(kind, kind).capitalize()} removed from the card.")
            refresh()

        media = tk.Frame(parent, bg=surface)
        media.pack(fill="x")
        menus = (
            ("Picture", [("Choose a picture", lambda: attach("image")), ("Find one online", lambda: self.open_image_search(value("front"))), ("Remove picture", lambda: remove("image"))]),
            ("Sound", [("Make a spoken cue", lambda: self.generate_tts_cue(card, f"{value('front')}. {value('back')}", refresh))]
                + ([] if IS_MAC else [("Record your voice", lambda: self.record_audio_file(lambda path: self.set_card_media(card, "audio", path, refresh)))])
                + [("Choose a sound file", lambda: attach("audio")), ("Remove sound", lambda: remove("audio"))]),
            ("Video", ([] if IS_MAC else [("Record with the camera", lambda: self.record_video_file(lambda path: self.set_card_media(card, "video", path, refresh)))])
                + [("Choose a video file", lambda: attach("video")), ("Remove video", lambda: remove("video"))]),
        )
        for column, (label, actions) in enumerate(menus):
            self.cue_menu_button(media, label, actions).grid(row=0, column=column, sticky="ew", padx=self.even_padx(column, len(menus), self.px(8)))
            media.columnconfigure(column, weight=1, uniform="cue-media")
        status.pack(fill="x", pady=(self.px(6), 0))
        refresh()

    def dialog_integer(self, title, body, initial=10, minvalue=1, maxvalue=120, parent=None):
        result = {"value": None}
        top, content, actions = self.dialog_window(title, body, parent=parent)
        entry = ttk.Entry(content)
        entry.insert(0, str(initial))
        entry.pack(fill="x")
        error = tk.Label(content, text=f"Enter a number from {minvalue} to {maxvalue}.", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 10), anchor="w")
        error.pack(fill="x", pady=(self.px(6), 0))

        def submit():
            try:
                value = int(entry.get().strip())
            except ValueError:
                error.configure(text="Please enter a whole number.", fg=COLORS["again_fg"])
                return
            if value < minvalue or value > maxvalue:
                error.configure(text=f"Choose between {minvalue} and {maxvalue}.", fg=COLORS["again_fg"])
                return
            result["value"] = value
            top.destroy()

        cancel = ttk.Button(actions, text="Cancel", command=top.destroy)
        cancel.grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        start = self.solid_button(actions, "Continue", submit, COLORS["primary"])
        start.grid(row=0, column=1, sticky="ew")
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        self.present_dialog(top)
        top.bind("<Return>", lambda _event: submit())
        top.bind("<Escape>", lambda _event: top.destroy())
        entry.focus_set()
        entry.selection_range(0, "end")
        top.wait_window()
        return result["value"]

    # One spacing scale for every page (desktop; the phone's theme.ts uses the
    # same steps): cards are 22 inside, 16 apart in rows and columns, a
    # panel's title sits 4 above its description, and a section heading sits
    # 22 below what came before it and 10 above what it introduces.
    CARD_PAD = 22
    CARD_GAP = 16
    TITLE_GAP = 4
    # One left and right edge for the whole window (the phone's gutter): the
    # tab bar's logo and Feedback, the page title and its icons, and the cards.
    PAGE_GUTTER = 32
    # Side bearing of the page title's first letter at its size.
    TITLE_BEARING = 2

    def card_gap(self):
        return self.px(self.CARD_GAP)

    def card(self, parent, style="Card.TFrame", padding=22):
        """A rounded panel: a classic Tk frame with four corner pictures.

        Not a ttk.Frame with a rounded image element: ttk repaints its whole
        size for every exposed strip, so a tall card (the whole Testing or
        Review page is one) cost its full area on every scroll step.
        """
        fill = self.style.lookup(style, "background") or COLORS["surface"]
        pad = self.px(padding)
        frame = tk.Frame(parent, bg=fill, padx=pad, pady=pad, bd=0, highlightthickness=0)
        return self.round_tk_panel(frame)

    @staticmethod
    def page_frame(parent):
        """A plain container on the page background.

        A classic Tk frame rather than ttk.Frame: ttk repaints its whole
        size off screen for every exposed strip (see ScrollFrame.inner), and
        these containers span the page, so scrolling paid for all of them.
        """
        return tk.Frame(parent, bg=COLORS["bg"], bd=0, highlightthickness=0)

    def field_frame(self, parent):
        """The rounded frame a multi-line box sits in, drawn like the one-line
        fields: input fill, hairline edge, accent ring while typing."""
        return ttk.Frame(parent, style="Field.TFrame", padding=self.px(4))

    def follow_focus(self, field, control):
        control.bind("<FocusIn>", lambda _event: field.state(["focus"]), add="+")
        control.bind("<FocusOut>", lambda _event: field.state(["!focus"]), add="+")

    def text_box(self, parent, height=4, font_size=12):
        field = self.field_frame(parent)
        box = FieldText(field, height=height, wrap="word", bg=COLORS["input"], fg=COLORS["ink"], bd=0, relief="flat", highlightthickness=0, padx=self.px(8), pady=self.px(6), font=self.font("Segoe UI", font_size), insertbackground=COLORS["primary"], selectbackground=COLORS["alt"], selectforeground=COLORS["ink"])
        tk.Text.pack_configure(box, fill="both", expand=True)
        self.follow_focus(field, box)
        return box

    # Bold, italics and highlighting (memorypal/richtext.py). Notes keep the
    # marks as plain text; these tags show them in tk.Text boxes.
    RICH_FONT_TAGS = {(True, False): "rt_b", (False, True): "rt_i", (True, True): "rt_bi"}

    def rich_tags(self, box, font_size=12):
        base = self.font("Segoe UI", font_size)
        bold = self.font("Segoe UI Semibold", font_size)
        box.tag_configure("rt_b", font=bold)
        box.tag_configure("rt_i", font=(*base, "italic"))
        box.tag_configure("rt_bi", font=(*bold, "italic"))
        box.tag_configure("rt_hl", background=COLORS["mark"], foreground=COLORS["ink"])
        box.tag_configure("rt_mark", foreground=COLORS["muted"])
        # Highlight shows over the "source" band, marks stay faint inside it,
        # and a selection still shows over both.
        for tag in ("rt_hl", "rt_mark", "sel"):
            box.tag_raise(tag)

    def insert_rich(self, box, text, *tags):
        """Insert text at the end of a tk.Text with its marks shown as formatting."""
        for span in richtext.spans(text):
            span_tags = list(tags)
            font_tag = self.RICH_FONT_TAGS.get((span["bold"], span["italic"]))
            if font_tag:
                span_tags.append(font_tag)
            if span["highlight"]:
                span_tags.append("rt_hl")
            box.insert("end", span["text"], tuple(span_tags))

    def restyle_rich(self, box):
        """Show the marks in an editable box as formatting, with the marks faint."""
        text = box.get("1.0", "end-1c")
        for tag in ("rt_b", "rt_i", "rt_bi", "rt_hl", "rt_mark"):
            box.tag_remove(tag, "1.0", "end")
        if not richtext.has_marks(text):
            return
        active = {richtext.BOLD: False, richtext.ITALIC: False, richtext.HIGHLIGHT: False}
        for start, end, kind, _raw in richtext.tokens(text):
            first, last = f"1.0+{start}c", f"1.0+{end}c"
            if kind != "text":
                active[kind] = not active[kind]
                box.tag_add("rt_mark", first, last)
                continue
            font_tag = self.RICH_FONT_TAGS.get((active[richtext.BOLD], active[richtext.ITALIC]))
            if font_tag:
                box.tag_add(font_tag, first, last)
            if active[richtext.HIGHLIGHT]:
                box.tag_add("rt_hl", first, last)

    def toggle_rich(self, box, style):
        """The B / I / Highlight buttons: add or remove the style on the selection."""
        text = box.get("1.0", "end-1c")
        offset = lambda index: int((box.count("1.0", index, "chars") or (0,))[0])
        if box.tag_ranges("sel"):
            start, end = offset("sel.first"), offset("sel.last")
        else:
            start = end = offset("insert")
        new, new_start, new_end = richtext.toggle(text, start, end, style)
        # Replace only the part that changed, so the view and undo stay put.
        head = 0
        while head < min(len(text), len(new)) and text[head] == new[head]:
            head += 1
        tail = 0
        while tail < min(len(text), len(new)) - head and text[-1 - tail] == new[-1 - tail]:
            tail += 1
        box.delete(f"1.0+{head}c", f"1.0+{len(text) - tail}c")
        box.insert(f"1.0+{head}c", new[head:len(new) - tail])
        box.tag_remove("sel", "1.0", "end")
        if new_start != new_end:
            box.tag_add("sel", f"1.0+{new_start}c", f"1.0+{new_end}c")
        box.mark_set("insert", f"1.0+{new_end}c")
        box.focus_set()
        self.restyle_rich(box)
        return "break"

    def format_bar(self, parent, box, bg=None, font_size=12):
        """B, I and Highlight buttons for a notes box, with Ctrl/Cmd+B, I and Shift+H.

        The box shows the formatting as you type; the marks (**, _ and ==)
        stay in the text, faint, so what is saved is plain text.
        """
        bg = bg or COLORS["surface"]
        self.rich_tags(box, font_size)
        bar = tk.Frame(parent, bg=bg)
        buttons = (
            ("B", richtext.BOLD, self.font("Segoe UI Semibold", 11), "Bold", shortcut("B")),
            ("I", richtext.ITALIC, (*self.font("Segoe UI", 11), "italic"), "Italics", shortcut("I")),
            ("Highlight", richtext.HIGHLIGHT, self.font("Segoe UI", 10), "Highlight", shortcut("Shift+H")),
        )
        for index, (label, style, font, name, keys) in enumerate(buttons):
            button = tk.Label(bar, text=label, font=font, bg=COLORS["mark"] if style == richtext.HIGHLIGHT else COLORS["alt"], fg=COLORS["ink"], padx=self.px(10), pady=self.px(2), cursor="hand2", takefocus=1)
            button.pack(side="left", padx=(0 if index == 0 else self.px(6), 0))
            button.bind("<Button-1>", lambda _event, style=style: self.toggle_rich(box, style))
            button.bind("<KeyPress-space>", lambda _event, style=style: self.toggle_rich(box, style))
            button.bind("<Return>", lambda _event, style=style: self.toggle_rich(box, style))
            hint = "Highlight the words that matter most." if style == richtext.HIGHLIGHT else f"{name} for the selected words."
            self.add_tooltip(button, f"{hint} ({keys}) Bold or highlighted words become the blank when questions are made from these notes." if style != richtext.ITALIC else f"{hint} ({keys})")
        tk.Label(bar, text="Select words, then choose a style.", bg=bg, fg=COLORS["muted"], font=self.font("Segoe UI", 10)).pack(side="left", padx=(self.px(12), 0))
        # The box's own bindings run first, so these win over Tk's Ctrl+I (tab) and Ctrl+H (backspace).
        box.bind(f"<{MOD}-b>", lambda _event: self.toggle_rich(box, richtext.BOLD))
        box.bind(f"<{MOD}-B>", lambda _event: self.toggle_rich(box, richtext.BOLD))
        box.bind(f"<{MOD}-i>", lambda _event: self.toggle_rich(box, richtext.ITALIC))
        box.bind(f"<{MOD}-I>", lambda _event: self.toggle_rich(box, richtext.ITALIC))
        box.bind(f"<{MOD}-H>", lambda _event: self.toggle_rich(box, richtext.HIGHLIGHT))

        def changed(_event):
            if box.edit_modified():
                self.restyle_rich(box)
                box.edit_modified(False)

        box.bind("<<Modified>>", changed, add="+")
        self.restyle_rich(box)
        return bar

    def answer_area(self, parent, title="Your answer", hint="", height=4):
        """A labelled text box sitting straight on its card: a field label
        and the box, no grey panel around it (no box inside a box)."""
        ttk.Label(parent, text=title, style="Card.TLabel", font=self.font("Segoe UI Semibold", 12)).pack(anchor="w", pady=(self.px(4), self.px(2) if hint else self.px(6)))
        if hint:
            ttk.Label(parent, text=hint, style="CardMuted.TLabel", wraplength=self.px(980)).pack(anchor="w", pady=(0, self.px(6)))
        box = self.text_box(parent, height, 12)
        box.pack(fill="x", pady=(0, self.px(12)))
        return box

    def bucket_style(self, bucket):
        return {
            "Again": "Again.TButton",
            "Review": "Review.TButton",
            "Good": "Good.TButton",
            "Easy": "Easy.TButton",
        }.get(bucket, "TButton")

    def render_bucket_highlight(self, parent, bucket):
        colors = {
            "Again": (COLORS["again_bg"], COLORS["again_fg"]),
            "Review": (COLORS["review_bg"], COLORS["review_fg"]),
            "Good": (COLORS["good_bg"], COLORS["good_fg"]),
            "Easy": (COLORS["easy_bg"], COLORS["easy_fg"]),
        }
        row = tk.Frame(parent, bg=COLORS["surface"])
        row.pack(fill="x", pady=(0, self.px(12)))
        for label in ("Again", "Review", "Good", "Easy"):
            bg, fg = colors[label] if label == bucket else (COLORS["bg"], COLORS["muted"])
            badge = tk.Label(row, text=label, bg=bg, fg=fg, font=self.font("Segoe UI Semibold", 11), padx=self.px(14), pady=self.px(8))
            badge.pack(side="left", padx=(0, self.px(8)))

    def solid_button(self, parent, text, command, color=None):
        """A filled, rounded call-to-action in any accent colour."""
        button = ttk.Button(parent, text=text, command=command, style=self.accent_button_style(color or COLORS["primary"]), cursor="hand2")
        button.bind("<Return>", lambda _event: button.invoke(), add="+")
        self.add_tooltip(button, self.action_hint(text))
        return button

    def tint(self, hex_color, amount):
        raw = hex_color.lstrip("#")
        if len(raw) != 6:
            return hex_color
        values = [int(raw[index:index + 2], 16) for index in (0, 2, 4)]
        shifted = [max(0, min(255, value + amount)) for value in values]
        return "#" + "".join(f"{value:02x}" for value in shifted)

    @staticmethod
    def luminance(hex_color):
        raw = str(hex_color).lstrip("#")
        if len(raw) != 6:
            return 0.0
        channels = [int(raw[index:index + 2], 16) / 255 for index in (0, 2, 4)]
        channels = [value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

    def contrast(self, first, second):
        high, low = sorted((self.luminance(first), self.luminance(second)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    def on_color(self, fill):
        """Text colour for a filled button or chip: white when it reads clearly
        (WCAG AA, 4.5:1), otherwise dark ink. Bright dark-theme accents such as
        #65afff fail with white (2.3:1), so they get dark text instead."""
        if self.contrast(COLORS["white"], fill) >= 4.5:
            return COLORS["white"]
        dark = COLORS.get("on_light", "#14130f")
        return dark if self.contrast(dark, fill) > self.contrast(COLORS["white"], fill) else COLORS["white"]

    def row_button(self, parent, label, command, style_name):
        button = ttk.Button(parent, text=label, command=command, style=style_name, cursor="hand2")
        button.bind("<Return>", lambda _event: button.invoke(), add="+")
        self.add_tooltip(button, self.action_hint(label))
        return button

    def tk_corner_photos(self, radius, fill, under):
        """The four antialiased corners of a rounded panel, cut from one tile."""
        cache = self.__dict__.setdefault("_tk_corner_cache", {})
        key = (radius, fill, under)
        if key not in cache:
            size = 2 * radius + 2
            tile = self.rounded_tile(fill, under, radius=radius, size=size)
            corners = {}
            for corner, (x, y) in (("nw", (0, 0)), ("ne", (size - radius, 0)), ("sw", (0, size - radius)), ("se", (size - radius, size - radius))):
                piece = tk.PhotoImage(master=self, width=radius, height=radius)
                self.tk.call(piece.name, "copy", tile.name, "-from", x, y, x + radius, y + radius)
                corners[corner] = piece
            cache[key] = corners
        return cache[key]

    def round_tk_panel(self, frame, radius=None, force=False, behind=False):
        """Round a plain tk.Frame panel's corners onto what it sits on.

        Four small corner pictures are placed over the frame's corners, which
        are always padding; the panel stays one native window, so it costs
        nothing extra to scroll. With force, corners go on even while the
        panel matches what's under it (a list row that only shows its shape
        once it is tinted on hover).
        """
        rounded = getattr(frame, "_mp_corners", None)
        if rounded and all(label.winfo_exists() for _corner, label in rounded[2]):
            return frame
        if not radius:
            # Cards and groups round at 16, the phone's radiusLarge. A panel
            # with tighter padding keeps 12 so its corners stay clear of what
            # sits inside it.
            try:
                room = min(int(frame.cget("padx")), int(frame.cget("pady")))
            except (tk.TclError, ValueError):
                room = 0
            radius = self.px(16) if room >= self.px(14) else self.px(12)
        try:
            fill = frame.cget("bg")
            under = self.surface_behind(frame)
        except tk.TclError:
            return frame
        if under == fill.lower() and not force:
            return frame
        photos = self.tk_corner_photos(radius, fill, under)
        corners = []
        # place() measures from inside the frame's padding, so step back out
        # by it to reach the real corners.
        px, py = int(frame.cget("padx")), int(frame.cget("pady"))
        for corner, place in (("nw", {"x": -px, "y": -py}), ("ne", {"relx": 1, "x": px, "y": -py}),
                              ("sw", {"x": -px, "rely": 1, "y": py}), ("se", {"relx": 1, "x": px, "rely": 1, "y": py})):
            label = tk.Label(frame, image=photos[corner], bd=0, highlightthickness=0, padx=0, pady=0, bg=under)
            label.place(anchor=corner, **place)
            corners.append((corner, label))
        frame._mp_corners = (radius, under, corners)

        # A page that redraws a panel by destroying all its children (Quiz,
        # Talk-back, the puzzles) took the corner pictures with them, and the
        # panel turned square. Put them back once the redraw is done.
        def restore(_event=None):
            def again():
                if frame.winfo_exists() and getattr(frame, "_mp_corners", None) is not None:
                    self.round_tk_panel(frame, radius=radius, force=force, behind=behind)
            self.after_idle(again)

        for _corner, label in corners:
            label.bind("<Destroy>", restore, add="+")
        # Scheduled on the window, not the frame: Tkinter deletes a destroyed
        # frame's pending callback but Tk still runs its name at idle, so a
        # frame rebuilt before then could call whatever reused that name.
        # behind: under the panel's children, for a panel whose children
        # paint their own rounded shapes into its corners (list rows).
        self.after_idle(lambda: [label.winfo_exists() and (label.lower() if behind else label.lift()) for _corner, label in corners])
        return frame

    def recolor_panel(self, frame, fill):
        """Give a tk panel (and its children of the same colour) a new fill."""
        try:
            old = frame.cget("bg")
        except tk.TclError:
            return
        if old == fill:
            return
        stack = [frame]
        while stack:
            widget = stack.pop()
            try:
                if isinstance(widget, (tk.Frame, tk.Label, tk.Canvas)) and widget.cget("bg") == old:
                    widget.configure(bg=fill)
            except tk.TclError:
                continue
            stack.extend(widget.winfo_children())
        rounded = getattr(frame, "_mp_corners", None)
        if rounded:
            radius, under, corners = rounded
            photos = self.tk_corner_photos(radius, fill, under)
            for corner, label in corners:
                try:
                    label.configure(image=photos[corner], bg=under)
                except tk.TclError:
                    pass

    def hover_card(self, frame, normal=None, hover=None, command=None):
        """Border a card; if it has a command, make the whole card clickable.

        Only clickable cards highlight on hover, so a glowing border always
        means "you can click this". Static information cards keep a plain
        border. Clicking anywhere on a clickable card (its text included)
        runs the command, which also gives a much larger target than the
        small button inside it.
        """
        # Cards are set apart by their fill and rounded corners, like the
        # ttk panels; a clickable card lightens a step while hovered.
        try:
            normal = frame.cget("bg")
        except tk.TclError:
            normal = normal or COLORS["surface"]
        frame.configure(highlightthickness=0)
        self.round_tk_panel(frame)
        if command is None:
            return frame
        hover = self.tint(normal, -5 if self.theme == "light" else 7)

        def paint(fill):
            self.recolor_panel(frame, fill)

        def pointer_inside():
            try:
                widget = frame.winfo_containing(*frame.winfo_pointerxy())
            except (KeyError, tk.TclError):
                return False
            while widget is not None:
                if widget is frame:
                    return True
                widget = widget.master
            return False

        def leave(_event):
            # Tk sends <Leave> when the pointer moves onto a child (the card's
            # text); only clear the highlight once it is really outside.
            if not pointer_inside():
                paint(normal)

        # A kept page comes back without the pointer having left it.
        frame._memorypal_unhover = lambda: None if pointer_inside() else paint(normal)

        def wire(widget):
            # Buttons and inputs inside keep their own behaviour.
            if isinstance(widget, (tk.Button, ttk.Button, tk.Entry, ttk.Entry, tk.Text, ttk.Menubutton)):
                return
            widget.bind("<Button-1>", lambda _event: command(), add="+")
            try:
                widget.configure(cursor="hand2")
            except tk.TclError:
                pass
            for child in widget.winfo_children():
                wire(child)

        frame.bind("<Enter>", lambda _event: paint(hover), add="+")
        frame.bind("<Leave>", leave, add="+")
        # Children are added after this call, so wire them once built.
        self.after_idle(lambda: frame.winfo_exists() and wire(frame))
        return frame
    def button_row(self, parent, buttons, style="Card.TFrame"):
        """Buttons side by side at the width of their labels, lined up from
        the left as in system dialogs, wrapping only when the card is too
        narrow for them all (stretched across a card they read as banners)."""
        row = ttk.Frame(parent, style=style)
        row.pack(fill="x")
        made = []
        for label, command, button_style in buttons:
            button = self.row_button(row, label, command, button_style)
            # No minimum width: a padded short label ("Reset") sat in a
            # wide box next to snug ones, so the row's gaps looked uneven.
            made.append(button)
        gap = self.px(10)
        placed = {"layout": None}

        def flow(_event=None):
            width = row.winfo_width()
            if width <= 1:
                width = 10 ** 6
            layout, x, line, column = [], 0, 0, 0
            for button in made:
                need = button.winfo_reqwidth() + (gap if column else 0)
                if column and x + need > width:
                    line, column, x = line + 1, 0, 0
                    need = button.winfo_reqwidth()
                layout.append((line, column))
                x += need
                column += 1
            if layout == placed["layout"]:
                return
            placed["layout"] = layout
            for button, (line, column) in zip(made, layout):
                button.grid(row=line, column=column, sticky="w",
                            padx=(0 if column == 0 else gap, 0), pady=(0 if line == 0 else gap, 0))

        flow()
        row.bind("<Configure>", flow, add="+")
        return row

    def cue_menu_button(self, parent, text, actions, hint=""):
        button = ttk.Menubutton(parent, text=text)
        self.bind_dropdown(button, lambda: [(label, command, False) for label, command in actions])
        self.add_tooltip(button, hint or self.action_hint(text))
        return button

    def select_button(self, parent, variable, options, on_change=None, width=None):
        button = ttk.Menubutton(parent, text=variable.get(), style="Select.TMenubutton")
        if width:
            button.configure(width=width)

        def choose(value):
            variable.set(value)
            button.configure(text=value)
            if on_change:
                on_change(value)

        self.bind_dropdown(button, lambda: [(option, lambda value=option: choose(value), option == variable.get()) for option in options])
        return button

    def bind_dropdown(self, button, entries):
        # Native Tk menus get a light system border on Windows; this opens
        # MemoryPal's own borderless list instead.
        def open_list(_event=None):
            # The dropdown's own press binding hides Tooltip's general one,
            # so put the tip away here; a tip window closing just after the
            # list opened could take focus away and shut the list.
            tip = getattr(button, "_memorypal_tooltip", None)
            if tip is not None:
                tip.hide()
            if str(button.cget("state")) != "disabled":
                self.open_dropdown(button, entries())
            return "break"

        for sequence in ("<ButtonPress-1>", "<Key-space>", "<Return>", "<Key-Down>"):
            button.bind(sequence, open_list)

    def close_dropdown(self):
        dropdown = getattr(self, "_dropdown", None)
        self._dropdown = None
        self._dropdown_anchor = None
        self._dropdown_check = None
        if dropdown is None:
            return
        top, previous_grab = dropdown
        try:
            top.grab_release()
            top.destroy()
        except tk.TclError:
            pass
        if previous_grab is not None:
            try:
                if previous_grab.winfo_exists():
                    previous_grab.grab_set()
            except tk.TclError:
                pass

    def screen_bounds(self, widget=None):
        """(left, top, right, bottom) of the screen area a popup may use."""
        widget = widget or self
        try:
            return 0, 0, widget.winfo_screenwidth(), widget.winfo_screenheight()
        except tk.TclError:
            return 0, 0, self.winfo_screenwidth(), self.winfo_screenheight()

    def fit_popup_rect(self, width, height, anchor_rect, gap=0):
        """(x, y, width, height) for a popup beside anchor_rect, kept on screen."""
        return popup_geometry.fit_popup_rect(width, height, anchor_rect, self.screen_bounds(), gap, self.px(8))

    def place_centered(self, top, owner, width, height):
        """Centre top over owner at width x height, capped to and kept on the screen."""
        try:
            owner_rect = (owner.winfo_rootx(), owner.winfo_rooty(),
                          owner.winfo_rootx() + owner.winfo_width(), owner.winfo_rooty() + owner.winfo_height())
        except tk.TclError:
            owner_rect = self.screen_bounds()
        x, y, width, height = popup_geometry.centered_rect(width, height, owner_rect, self.screen_bounds(), self.px(8))
        top.geometry(f"{width}x{height}+{x}+{y}")
        return width, height

    def open_dropdown(self, anchor, entries):
        self.close_dropdown()
        if not entries:
            return
        previous_grab = self.grab_current()
        top = tk.Toplevel(self)
        top.withdraw()
        top.overrideredirect(True)
        # Same surface and hairline edge as the dialogs and tooltips.
        top.configure(bg=COLORS["surface"], highlightthickness=max(1, self.px(1)), highlightbackground=COLORS["line"], highlightcolor=COLORS["line"])
        self.own_window(top, anchor.winfo_toplevel())
        inset = self.px(6)
        font_spec = self.font("Segoe UI", 11)
        measure = tkfont.Font(root=self, font=font_spec)
        # Rows as tall as a menu row on Windows 11 / macOS, with the text
        # inset from the edge, instead of a Listbox's tightly packed lines.
        row_height = measure.metrics("linespace") + self.px(14)
        side = self.px(12)
        bold = tkfont.Font(root=self, font=self.font("Segoe UI Semibold", 11))
        anchor.update_idletasks()
        anchor_rect = (
            anchor.winfo_rootx(), anchor.winfo_rooty(),
            anchor.winfo_rootx() + anchor.winfo_width(), anchor.winfo_rooty() + anchor.winfo_height(),
        )
        x, y, width, height, rows, shown = popup_geometry.dropdown_layout(
            [label for label, _command, _selected in entries], bold.measure, anchor_rect, self.screen_bounds(),
            row_height, inset, side=side, gap=self.px(4), margin=self.px(8))
        edge = max(1, self.px(1))  # the window's hairline border
        list_width = width - inset * 2 - edge * 2
        canvas = tk.Canvas(top, width=list_width, height=rows * row_height, bg=COLORS["surface"],
                           highlightthickness=0, bd=0, cursor="hand2", yscrollincrement=1,
                           scrollregion=(0, 0, list_width, len(entries) * row_height))
        canvas.pack(fill="both", expand=True, padx=inset, pady=inset)
        hover_fill = COLORS["surface_soft"] if self.contrast(COLORS["surface_soft"], COLORS["surface"]) >= 1.08 else COLORS["alt"]
        radius = self.px(6)
        highlight = canvas.create_polygon(0, 0, 0, 0, fill=hover_fill, outline="", smooth=True, state="hidden")
        current = 0
        for index, (_label, _command, selected) in enumerate(entries):
            if selected:
                current = index
            canvas.create_text(side, index * row_height + row_height // 2, text=shown[index], anchor="w",
                               font=bold if selected else font_spec, fill=COLORS["primary"] if selected else COLORS["ink"])
        state = {"index": None}
        self._dropdown = (top, previous_grab)
        self._dropdown_anchor = anchor

        def mark(index):
            if index is None or not 0 <= index < len(entries):
                return
            state["index"] = index
            top_y, bottom_y = index * row_height + 1, (index + 1) * row_height - 1
            r = min(radius, (bottom_y - top_y) // 2)
            right = list_width - 1
            # A rounded rectangle as a smoothed polygon (corner points doubled).
            canvas.coords(highlight,
                          r, top_y, r, top_y, right - r, top_y, right - r, top_y, right, top_y,
                          right, top_y + r, right, top_y + r, right, bottom_y - r, right, bottom_y - r, right, bottom_y,
                          right - r, bottom_y, right - r, bottom_y, r, bottom_y, r, bottom_y, 0, bottom_y,
                          0, bottom_y - r, 0, bottom_y - r, 0, top_y + r, 0, top_y + r, 0, top_y)
            canvas.itemconfigure(highlight, state="normal")
            canvas.tag_lower(highlight)
            # Keep the marked row in view when moving with the keyboard.
            view_top = canvas.canvasy(0)
            view_bottom = view_top + canvas.winfo_height()
            if top_y < view_top or bottom_y > view_bottom:
                canvas.yview_moveto(max(0.0, (index * row_height - (rows // 2) * row_height) / max(1, len(entries) * row_height)))

        def row_at(event_y):
            index = int(canvas.canvasy(event_y) // row_height)
            return index if 0 <= index < len(entries) else None

        def choose(_event=None):
            picked = state["index"]
            self.close_dropdown()
            if picked is not None:
                entries[picked][1]()
            return "break"

        def release(event):
            if row_at(event.y) is None:
                return "break"
            mark(row_at(event.y))
            return choose()

        def move(step):
            index = state["index"] if state["index"] is not None else current
            mark(max(0, min(len(entries) - 1, index + step)))
            return "break"

        opened_at = time.perf_counter()

        def settling():
            # The click that opened the list is still finishing (its release,
            # and on Windows the window activation that follows it).
            return time.perf_counter() - opened_at < 0.4

        def press(event):
            # With the grab set, clicks anywhere in the app arrive here.
            if settling():
                return "break"
            inside = 0 <= event.x_root - top.winfo_rootx() < top.winfo_width() and 0 <= event.y_root - top.winfo_rooty() < top.winfo_height()
            if not inside:
                self.close_dropdown()
                return "break"
            return None

        def wheel(event):
            self._box_wheel(event)
            return "break"

        canvas.bind("<Motion>", lambda event: mark(row_at(event.y)))
        canvas.bind("<ButtonRelease-1>", release)
        canvas.bind("<Return>", choose)
        canvas.bind("<space>", choose)
        canvas.bind("<Up>", lambda _event: move(-1))
        canvas.bind("<Down>", lambda _event: move(1))
        canvas.bind("<Home>", lambda _event: (mark(0), "break")[1])
        canvas.bind("<End>", lambda _event: (mark(len(entries) - 1), "break")[1])
        canvas.bind("<Escape>", lambda _event: (self.close_dropdown(), "break")[1])
        canvas.bind("<MouseWheel>", wheel)
        canvas.bind("<Button-4>", wheel)
        canvas.bind("<Button-5>", wheel)
        top.bind("<ButtonPress-1>", press)
        canvas.bind("<ButtonPress-1>", press, add="+")
        def focus_left(_event=None):
            # Close when MemoryPal itself loses focus (another app came
            # forward), not when focus only wobbles while the list opens.
            if getattr(self, "_dropdown", None) is None or self._dropdown[0] is not top:
                return
            if self.focus_get() is not None:
                return
            if settling():
                try:
                    canvas.focus_force()
                except tk.TclError:
                    pass
                return
            self.close_dropdown()

        canvas.bind("<FocusOut>", lambda _event: self.after(150, focus_left))

        x, y, width, height = self.fit_popup_rect(width, rows * row_height + inset * 2 + edge * 2, anchor_rect, gap=self.px(4))
        top.geometry(f"{width}x{height}+{x}+{y}")
        self.reveal_window(top)
        top.update_idletasks()
        mark(current)
        canvas.focus_force()
        try:
            top.grab_set()
        except tk.TclError:
            pass

        # The list is its own window, so it stayed where it opened when the
        # field under it moved (the window dragged, resized or snapped, the
        # page scrolled or reflowed). Close it then, as Windows and Mac menus
        # do.
        def where():
            try:
                return (anchor.winfo_rootx(), anchor.winfo_rooty(), anchor.winfo_width(), anchor.winfo_viewable())
            except tk.TclError:
                return None

        # Scrolling closes it straight away (ScrollFrame._close_dropdown_here,
        # before the page takes its first step) and so does moving or sizing
        # the window (handle_window_resized runs check). This slower check is
        # only for the rest, such as the page reflowing under it.
        anchored_at = where()

        def check():
            if getattr(self, "_dropdown", None) is None or self._dropdown[0] is not top:
                return False
            if where() != anchored_at:
                self.close_dropdown()
                return False
            return True

        self._dropdown_check = check

        def follow():
            if check():
                top.after(50, follow)

        top.after(50, follow)

    def set_control_style(self, widget, style):
        """Switch a rounded control's style and refit its corners to its surface."""
        widget.configure(style=style)
        self.fit_control_corners(type("MapEvent", (), {"widget": widget})())

    def pill_group(self, parent, variable, options, on_change=None, max_columns=None, bg=None):
        bg = bg or COLORS["surface"]
        row = tk.Frame(parent, bg=bg)
        buttons = {}

        def refresh():
            for value, btn in buttons.items():
                self.set_control_style(btn, "PillOn.TButton" if value == variable.get() else "Pill.TButton")

        def choose(value):
            variable.set(value)
            refresh()
            if on_change:
                on_change(value)

        columns = max_columns or len(options) or 1
        for index, option in enumerate(options):
            btn = ttk.Button(row, text=option, style="Pill.TButton", cursor="hand2", command=lambda value=option: choose(value))
            grid_row, grid_col = divmod(index, columns)
            btn.grid(row=grid_row, column=grid_col, sticky="ew", padx=(0 if grid_col == 0 else self.px(6), 0), pady=(0 if grid_row == 0 else self.px(6), 0))
            row.columnconfigure(grid_col, weight=1)
            buttons[option] = btn
        refresh()
        # Follow the variable too, so a selection made elsewhere (e.g. clicking
        # a chart bar) moves the highlighted pill.
        trace = variable.trace_add("write", lambda *_args: row.winfo_exists() and refresh())
        row.bind("<Destroy>", lambda event: event.widget is row and variable.trace_remove("write", trace), add="+")
        return row

    def fit_wrap(self, label, **pack_options):
        """Pack a label so its text wraps to the width it is actually given.

        A fixed pixel wraplength wider than a narrow card/column clips the
        right side of the text instead of wrapping it. The label must fill
        its row horizontally so its allocated width is known.
        """
        pack_options.setdefault("anchor", "w")
        label.pack(fill="x", **pack_options)
        try:
            label.configure(justify="left", anchor="w")
        except tk.TclError:
            pass
        self.bind_rewrap(label)
        return label

    def fit_wrap_tree(self, container):
        """Make every wrapped, pack-managed label under container fit its width."""
        stack = [container]
        while stack:
            widget = stack.pop()
            stack.extend(widget.winfo_children())
            if not isinstance(widget, (tk.Label, ttk.Label)) or getattr(widget, "_memorypal_fit", False):
                continue
            try:
                wrap = int(float(str(widget.cget("wraplength")) or 0))
                if wrap <= 0 or widget.winfo_manager() != "pack":
                    continue
                widget.pack_configure(fill="x")
                widget.configure(justify="left", anchor="w")
            except (ValueError, tk.TclError):
                continue
            widget._memorypal_fit = True
            self.bind_rewrap(widget)

    def bind_rewrap(self, label):
        def rewrap(event):
            width = max(1, event.width - 2)
            try:
                current = int(float(str(label.cget("wraplength")) or 0))
            except (ValueError, tk.TclError):
                current = 0
            if abs(current - width) > 1:
                label.configure(wraplength=width)

        label.bind("<Configure>", rewrap, add="+")

    def text_stack(self, parent, lines, bg=None, max_width=None, align="w"):
        """A title with a line or two under it, set the way the phone (and
        iOS list rows) set them: each line's baseline 1.33 of its own size
        below the one above, and the block's height running from the first
        line's capitals to the last line's baseline with the same room
        above and below.

        Stacked Labels can't do this: each Label is as tall as the font's
        full line box plus its border and padding, so Segoe UI's tall line
        box left a wide gap between the lines, and the empty leading above
        the capitals made the block's letters sit lower than the avatar or
        buttons beside it.

        lines: (text, font, colour). Wraps to the width it is given, and
        asks for no more than max_width. align "e" sets it flush right.
        """
        bg = bg or COLORS["surface"]
        canvas = tk.Canvas(parent, bg=bg, highlightthickness=0, bd=0, width=1, height=1)
        fonts = []
        for _text, font, _fill in lines:
            measure = tkfont.Font(root=self, font=font)
            size = measure.actual("size")
            em = -size if size < 0 else size * float(self.tk.call("tk", "scaling"))
            metrics = measure.metrics()
            fonts.append((em, metrics["ascent"], metrics["descent"]))
        state = {"width": None}

        def layout(width):
            if width == state["width"]:
                return
            state["width"] = width
            canvas.delete("all")
            em0, ascent0, _ = fonts[0]
            pad = max(1, round(fonts[-1][2]))
            baseline = pad + round(em0 * 0.7)  # capital height in UI fonts
            for index, ((text, font, fill), (em, ascent, descent)) in enumerate(zip(lines, fonts)):
                if index:
                    baseline += round(em * 1.33)
                right = align == "e"
                item = canvas.create_text(width if right else 0, baseline - ascent, text=text, font=font, fill=fill,
                                          anchor="ne" if right else "nw", justify="right" if right else "left", width=max(1, width))
                box = canvas.bbox(item)
                if box:
                    # A wrapped line: carry on from its last row's baseline.
                    baseline = box[3] - descent
            canvas.configure(height=baseline + pad)

        def first_width():
            widest = max(tkfont.Font(root=self, font=font).measure(text) for text, font, _fill in lines)
            width = widest + 1 if max_width is None else min(widest + 1, max_width)
            canvas.configure(width=width)
            layout(width)

        first_width()
        canvas.bind("<Configure>", lambda event: layout(max(1, event.width)), add="+")
        return canvas

    def check_toggle(self, parent, variable, text, on_change=None, bg=None, wraplength=520, fit=False):
        bg = bg or COLORS["surface"]
        # Reachable with Tab and ticked with Space, with a visible focus ring.
        row = tk.Frame(parent, bg=bg, cursor="hand2", takefocus=1, highlightthickness=max(1, self.px(2)),
                       highlightbackground=bg, highlightcolor=self.focus_color())
        size = self.px(19)
        box = tk.Canvas(row, width=size, height=size, highlightthickness=0, bg=bg, cursor="hand2")
        font = self.font("Segoe UI", 11)
        # Centred on the first line's capitals, not on the whole label: a
        # Label's line box keeps room for descenders below the words, which
        # left the box ~2px high on Windows, and more beside wrapped text.
        try:
            linespace = int(tkfont.Font(root=self, font=font).metrics("linespace"))
        except (tk.TclError, TypeError, ValueError):
            linespace = size
        # (+1 for the Label's own 1px pady above its text.)
        top = max(0, round((linespace - size) / 2) + self.text_icon_drop(font) + 1)
        box.pack(side="left", anchor="n", padx=(0, self.px(9)), pady=(top, 0))
        label = tk.Label(row, text=text, bg=bg, fg=COLORS["ink"], font=font, cursor="hand2", justify="left", wraplength=self.px(wraplength), anchor="w")
        label.pack(side="left", fill="x", expand=True)
        # Always follow the real width: a fixed wrap clipped long labels in
        # narrow columns and at the larger text sizes.
        self.bind_rewrap(label)

        def draw():
            box.delete("all")
            # A rounded square like the fields and buttons, not a hard-edged box.
            radius, thin = self.px(5), max(1, self.px(1))
            if variable.get():
                square = self.rounded_tile(COLORS["primary"], bg, radius=radius, size=size)
                tick = self.line_icon("check", size, self.on_color(COLORS["primary"]))
            else:
                square = self.rounded_tile(COLORS["input"], bg, ring=COLORS["muted"], ring_width=thin, radius=radius, size=size)
                tick = None
            box.create_image(0, 0, image=square, anchor="nw")
            if tick is not None:
                box.create_image(size / 2, size / 2, image=tick, anchor="center")
            box._memorypal_icon = (square, tick)

        def toggle(_event=None):
            variable.set(not variable.get())
            draw()
            if on_change:
                on_change(variable.get())

        for widget in (row, box, label):
            widget.bind("<Button-1>", toggle)
        row.bind("<space>", toggle)
        draw()
        return row

    # ------------------------------------------------------------------
    # Selectable text
    # ------------------------------------------------------------------
    def keep_flat_buttons_still(self):
        """Stop flat buttons nudging their text when pressed.

        Tk shows a press by sinking the button, and on Windows a sunken
        button draws its label one pixel lower and to the right, so the words
        jump under the pointer. Flat buttons here show presses with colour
        instead, so they stay flat; buttons with a real border keep sinking.
        """
        try:
            self.tk.eval(
                "if {[info procs ::tk::_mpButtonDown] eq {}} {"
                " rename ::tk::ButtonDown ::tk::_mpButtonDown;"
                " rename ::tk::ButtonEnter ::tk::_mpButtonEnter;"
                " proc ::tk::_mpStayFlat w {"
                "  variable ::tk::Priv;"
                "  if {[info exists Priv($w,relief)] && $Priv($w,relief) eq {flat} && [$w cget -relief] eq {sunken}} {"
                "   $w configure -relief flat; set Priv($w,prelief) flat } };"
                " proc ::tk::ButtonDown w { ::tk::_mpButtonDown $w; ::tk::_mpStayFlat $w };"
                " proc ::tk::ButtonEnter w { ::tk::_mpButtonEnter $w; ::tk::_mpStayFlat $w } }"
            )
        except tk.TclError:
            pass  # an unusual Tk: presses just sink as before

    def install_smooth_box_scrolling(self):
        """Text boxes and lists (in pages, dialogs and dropdowns) glide on the
        wheel like pages do, instead of jumping four lines per notch."""
        for widget_class in ("Text", "Listbox"):
            for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.bind_class(widget_class, sequence, self._box_wheel)

    def _wheel_closes_dropdown(self, event):
        dropdown = getattr(self, "_dropdown", None)
        if dropdown is None:
            return None
        top = dropdown[0]
        try:
            inside = (0 <= event.x_root - top.winfo_rootx() < top.winfo_width()
                      and 0 <= event.y_root - top.winfo_rooty() < top.winfo_height())
        except tk.TclError:
            inside = False
        if not inside:
            self.close_dropdown()
        return None  # the page under the pointer still scrolls

    def _box_wheel(self, event):
        widget = event.widget
        try:
            first, last = widget.yview()
        except (tk.TclError, ValueError, AttributeError):
            return None
        if first <= 0.0 and last >= 1.0:
            return None  # nothing to scroll: let the page under it scroll
        state = getattr(widget, "_mp_glide", None)
        if state is None:
            state = {"target": 0.0, "lines": 0, "after": None, "last": 0.0, "event": 0.0, "touch": -1.0, "tau": scrolling.NOTCH_TAU_MS}
            widget._mp_glide = state
        number = getattr(event, "num", None)
        button = number if number in (4, 5) else None
        delta = float(getattr(event, "delta", 0) or 0)
        now = time.perf_counter()
        gap, state["event"] = now - state["event"], now
        if scrolling.is_touchpad_delta(delta, IS_MAC, button):
            state["touch"] = now
        try:
            line = max(8, tkfont.Font(root=self, font=widget.cget("font")).metrics("linespace"))
        except (tk.TclError, TypeError):
            line = self.px(20)
        # Three lines a notch, the platform's usual wheel step.
        pixels, tau = scrolling.wheel_motion(delta, line * 3, mac=IS_MAC, button=button, gap_s=gap,
                                             since_touchpad_s=now - state["touch"],
                                             reduce_motion=bool(self.accessibility.get("reduce_motion")))
        if not pixels:
            return "break"
        if isinstance(widget, tk.Listbox):
            # Lists only move by whole rows: spread a notch's rows over frames.
            state["remainder"] = state.get("remainder", 0.0) + pixels / line
            rows = int(state["remainder"])
            state["remainder"] -= rows
            if tau <= 0:
                widget.yview_scroll(rows, "units")
                return "break"
            state["lines"] += rows
        elif tau <= 0:
            state["target"] = 0.0
            whole = int(round(pixels))
            if whole:
                widget.yview_scroll(whole, "pixels")
            return "break"
        else:
            state["target"] += pixels
            state["tau"] = tau
        if state["after"] is None:
            clock = FrameClock.of(self)
            state["last"] = now - clock.frame_ms / 1000
            state["after"] = ("box-glide", str(widget))
            if self._box_glide(widget, now):
                clock.add(state["after"], lambda when: self._box_glide(widget, when))
            else:
                state["after"] = None
        return "break"

    def _box_glide(self, widget, now=None):
        """One frame of a text box or list's wheel glide (on the FrameClock)."""
        state = getattr(widget, "_mp_glide", None)
        if state is None:
            return False
        try:
            if not widget.winfo_exists():
                state["after"] = None
                return False
        except tk.TclError:
            state["after"] = None
            return False
        now = now or time.perf_counter()
        elapsed = min(50.0, max(1.0, (now - state["last"]) * 1000))
        state["last"] = now
        busy = False
        try:
            if isinstance(widget, tk.Listbox):
                rows, state["lines"] = scrolling.take_lines(state["lines"])
                if rows:
                    widget.yview_scroll(rows, "units")
                busy = bool(state["lines"])
            else:
                step, done = scrolling.glide_step(state["target"], elapsed, state["tau"])
                whole = int(round(step))
                if whole:
                    widget.yview_scroll(whole, "pixels")
                state["target"] = 0.0 if done else state["target"] - whole
                busy = not done
        except tk.TclError:
            busy = False
        if not busy:
            state["after"] = None
        return busy

    def install_text_selection(self):
        """Let people highlight and copy any text shown in a label.

        Tk labels can't be selected, and swapping every label for a text box
        would change how pages lay out. Instead, pressing on a label's text
        lays a read-only text box with the same font, colours and wrapping
        exactly over it; the drag carries on in that box, so the highlight
        appears where the words are. It goes away on the next click elsewhere.
        Buttons and clickable cards (hand cursor) are left alone.

        Like a web page, a drag that runs out of the label it started in
        carries on into the labels below (or above): each one it passes is
        highlighted whole and the one under the pointer up to the pointer.
        """
        self._select_overlay = None
        self._select_extra = {}
        self._select_candidates = None
        for widget_class in ("Label", "TLabel"):
            self.bind_class(widget_class, "<ButtonPress-1>", self._label_press, add="+")
            self.bind_class(widget_class, "<B1-Motion>", self._label_drag, add="+")
            self.bind_class(widget_class, "<Double-Button-1>", lambda event: self._label_multi_click(event, "word"), add="+")
            self.bind_class(widget_class, "<Triple-Button-1>", lambda event: self._label_multi_click(event, "line"), add="+")
            for button in CONTEXT_CLICKS:
                self.bind_class(widget_class, button, self._label_copy_all, add="+")
            self.bind_class(widget_class, "<Enter>", self._label_hover_cursor, add="+")
        self.bind_all("<ButtonPress-1>", self._maybe_clear_selection, add="+")
        self.install_caret_hiding()

    def install_caret_hiding(self):
        """Hide the blinking text cursor in typing boxes while text is highlighted.

        Tk keeps the cursor blinking at the moving end of a drag, so it runs
        along with the highlight. Word, browsers and Mac apps show either a
        highlight or a cursor, never both; once the highlight is gone (a click
        or a key) the cursor comes back where it belongs.
        """
        self.bind_class("Text", "<<Selection>>", lambda event: self.sync_caret(event.widget), add="+")
        later = lambda event: self.after_idle(lambda: self.sync_caret(event.widget))
        for sequence in ("<ButtonPress-1>", "<B1-Motion>", "<ButtonRelease-1>", "<Double-Button-1>", "<Triple-Button-1>",
                         "<KeyPress>", "<KeyRelease>", "<FocusIn>", "<<Paste>>", "<<Cut>>"):
            self.bind_class("TEntry", sequence, later, add="+")
        # Steady while typing, blinking only when idle (as in Word, browsers
        # and Windows' own boxes): every key restarts the blink with the
        # cursor showing.
        kick = lambda event: self.after_idle(lambda: self.steady_caret(event.widget))
        for widget_class in ("Text", "TEntry", "Entry", "TCombobox", "TSpinbox"):
            self.bind_class(widget_class, "<KeyPress>", kick, add="+")
            self.bind_class(widget_class, "<<Paste>>", kick, add="+")

    @staticmethod
    def steady_caret(widget):
        """Show the text cursor now and start its blink over.

        Tk blinks the cursor on its own timer whatever you do; only gaining
        the focus restarts it (cursor on). So the widget is told it lost and
        got the focus again, with its bindings set aside for that moment so
        nothing in the app reacts; the focus itself never moves.
        """
        try:
            if not widget.winfo_exists() or widget.focus_get() is not widget:
                return
            tags = widget.bindtags()
            widget.bindtags(("MemoryPalCaretKick",))
            try:
                widget.tk.call("event", "generate", widget, "<FocusOut>", "-detail", "NotifyNonlinear")
                widget.tk.call("event", "generate", widget, "<FocusIn>", "-detail", "NotifyNonlinear")
            finally:
                widget.bindtags(tags)
        except (tk.TclError, KeyError):
            pass

    @staticmethod
    def sync_caret(widget):
        try:
            if isinstance(widget, tk.Text):
                selected = bool(widget.tag_ranges("sel"))
                if selected and not hasattr(widget, "_caret_width"):
                    widget._caret_width = widget.cget("insertwidth")
                    widget.configure(insertwidth=0)
                elif not selected and hasattr(widget, "_caret_width"):
                    widget.configure(insertwidth=widget._caret_width)
                    del widget._caret_width
            elif isinstance(widget, ttk.Entry):
                # "user2" is mapped to an invisible cursor in the TEntry style.
                widget.state(["user2" if widget.selection_present() else "!user2"])
        except tk.TclError:
            pass

    def _selectable_label(self, widget):
        if not isinstance(widget, (tk.Label, ttk.Label)) or not widget.winfo_exists():
            return False
        try:
            text = str(widget.cget("text"))
            if len(text.strip()) < 2 or str(widget.cget("image")):
                return False
            if str(widget.cget("cursor")) not in ("", "xterm"):
                return False  # clickable (hand) labels keep their click
        except tk.TclError:
            return False
        if widget is getattr(self, "toast", None):
            return False
        # Navigation rail and tooltips aren't content.
        rail = getattr(self, "rail", None)
        parent = widget
        while parent is not None:
            if parent is rail:
                return False
            if isinstance(parent, tk.Toplevel) and parent.overrideredirect() and not hasattr(parent, "dialog_owner") and parent is not getattr(self, "_finder", None):
                return False  # tooltips and dropdown lists
            parent = parent.master
        return True

    def _label_hover_cursor(self, event):
        widget = event.widget
        if self._selectable_label(widget) and not str(widget.cget("cursor")):
            try:
                widget.configure(cursor="xterm")
            except tk.TclError:
                pass

    def _label_style(self, label):
        """Font, colours and layout of a tk or ttk label, as a text box needs them."""
        if isinstance(label, ttk.Label):
            style = str(label.cget("style")) or "TLabel"

            def look(option, fallback):
                value = str(label.cget(option)) if option in label.keys() else ""
                return value or self.style.lookup(style, option) or fallback

            padding = str(label.cget("padding") or self.style.lookup(style, "padding") or "0").split()
            # The clam Label layout wraps the text in a 1px border element and
            # a 1px padding element before any padding of its own.
            pad = [int(float(value)) + 2 for value in padding] or [2]
            return {
                "font": look("font", "TkDefaultFont"),
                "fg": look("foreground", COLORS["ink"]),
                "bg": self.style.lookup(style, "background") or COLORS["surface"],
                "padx": pad[0], "pady": pad[1] if len(pad) > 1 else pad[0],
                "anchor": look("anchor", "w"), "justify": look("justify", "left"),
                "wrap": int(float(str(label.cget("wraplength") or 0) or 0)),
            }
        return {
            "font": label.cget("font"), "fg": label.cget("fg"), "bg": label.cget("bg"),
            "padx": int(float(label.cget("padx"))) + int(float(label.cget("bd"))),
            "pady": int(float(label.cget("pady"))) + int(float(label.cget("bd"))),
            "anchor": str(label.cget("anchor")), "justify": str(label.cget("justify")),
            "wrap": int(float(str(label.cget("wraplength")) or 0)),
        }

    def _select_boxes(self):
        """Every overlay of the current highlight: the one the drag began in first."""
        boxes = [] if getattr(self, "_select_overlay", None) is None else [self._select_overlay]
        return boxes + [box for box in getattr(self, "_select_extra", {}).values() if box is not None]

    def clear_text_selection(self, keep=None):
        boxes = self._select_boxes()
        self._select_overlay = keep
        self._select_extra = {}
        self._select_candidates = None
        for box in boxes:
            if box is keep:
                continue
            try:
                box.destroy()
            except tk.TclError:
                pass

    def _maybe_clear_selection(self, event):
        boxes = self._select_boxes()
        if boxes and not any(event.widget in (box, getattr(box, "owner", None)) for box in boxes):
            self.clear_text_selection()

    def _overlay_for(self, label):
        overlay = getattr(self, "_select_overlay", None)
        if overlay is not None and getattr(overlay, "owner", None) is label and overlay.winfo_exists():
            return overlay
        extra = getattr(self, "_select_extra", {}).get(label)
        if extra is not None and extra.winfo_exists():
            # Pressing on a label an earlier drag ran into: start afresh there.
            self.clear_text_selection(keep=extra)
            return extra
        self.clear_text_selection()
        box = self._build_overlay(label)
        self._select_overlay = box
        return box

    def _build_overlay(self, label):
        look = self._label_style(label)
        text = str(label.cget("text"))
        box = tk.Text(
            label.master, font=look["font"], fg=look["fg"], bg=look["bg"], bd=0, highlightthickness=0,
            padx=0, pady=0, wrap="none", cursor="xterm", insertwidth=0,
            selectbackground=COLORS["primary"], selectforeground=self.on_color(COLORS["primary"]), inactiveselectbackground=COLORS["primary"],
            # Not exported: Tk lets only one exporting widget hold a highlight,
            # and a drag across labels highlights several at once.
            exportselection=False, takefocus=0, undo=False,
        )
        box.owner = label
        # Break the lines exactly where the label does. Letting the text box
        # wrap by itself can put a word on a different line (the two measure
        # the end of a line slightly differently), which makes the text jump
        # as soon as it is clicked. The added breaks are "soft": copying
        # turns them back into spaces.
        for number, line in enumerate(self.label_lines(look["font"], text, look["wrap"])):
            if number:
                box.insert("end", "\n", ("soft",) if line[1] else ())
            box.insert("end", line[0])
        # Only our own bindings: no typing, no text-box scrolling (the wheel
        # still scrolls the page through the "all" bindings).
        box.bindtags((str(box), str(label.winfo_toplevel()), "all"))
        # place(in_=...) measures from inside the label's border; step back
        # over it so the text box covers the whole label, pixel for pixel.
        border = 0
        if isinstance(label, tk.Label):
            border = int(float(label.cget("bd"))) + int(float(label.cget("highlightthickness")))
        box.place(in_=label, x=-border, y=-border, relwidth=1, relheight=1, width=2 * border, height=2 * border)
        box.update_idletasks()
        width, height = label.winfo_width(), label.winfo_height()
        inner_w = max(1, width - 2 * look["padx"])
        box.tag_configure("all", justify=look["justify"] if look["justify"] in ("left", "center", "right") else "left")
        box.tag_add("all", "1.0", "end")
        # Lay the lines out, then measure the block they make.
        box.tag_configure("all", lmargin1=look["padx"], lmargin2=look["padx"], rmargin=0)
        box.update_idletasks()
        lines = []
        index = "1.0"
        while True:
            info = box.dlineinfo(index)
            if info is None:
                break
            lines.append(info)
            nxt = box.index(f"{index} +1 display lines")
            if box.compare(nxt, "<=", index):
                break
            index = nxt
        block_h = (lines[-1][1] + lines[-1][3] - lines[0][1]) if lines else 0
        block_w = max((info[2] for info in lines), default=0)
        anchor = look["anchor"]
        left = look["padx"]
        if anchor in ("center", "n", "s"):
            left = look["padx"] + max(0, (inner_w - block_w) // 2)
        elif anchor in ("e", "ne", "se"):
            left = look["padx"] + max(0, inner_w - block_w)
        # The label places its text block by anchor and aligns lines inside
        # that block by justify; make the text box area exactly the block.
        slack = 2  # spare room for rounding in centred and right-aligned text
        shift = {"center": slack // 2, "right": slack}.get(look["justify"], 0)
        top = look["pady"]
        if anchor in ("w", "center", "e"):
            top = max(0, (height - block_h) // 2)
        elif anchor in ("sw", "s", "se"):
            top = max(0, height - look["pady"] - block_h)
        # Cover only the block of words, not the whole label. A text box
        # paints its selection colour over its margins and over any space
        # above the first line too, so a label-sized box with margins put the
        # highlight above and beside the words (worst on short labels, which
        # are centred in a taller row) and it jumped as the drag crossed them.
        box.tag_configure("all", lmargin1=0, lmargin2=0, rmargin=0)
        box.configure(pady=0)
        box.place_configure(x=left - shift - border, y=top - border, relwidth=0, relheight=0,
                            width=max(block_w, 1) + slack, height=max(block_h, 1) + 1)
        box.update_idletasks()
        box.yview_moveto(0)
        box.xview_moveto(0)
        box.bind("<ButtonPress-1>", lambda event: self._overlay_press(box, event))
        box.bind("<B1-Motion>", lambda event: self._overlay_drag(box, event))
        box.bind("<Double-Button-1>", lambda event: self._overlay_select_unit(box, event, "word"))
        box.bind("<Triple-Button-1>", lambda event: self._overlay_select_unit(box, event, "line"))
        for button in CONTEXT_CLICKS:
            box.bind(button, lambda _event: self._copy_overlay(box, whole_if_empty=True))
        for sequence in (("<Command-c>", "<Command-C>") if IS_MAC else ("<Control-c>", "<Control-C>", "<Control-Insert>")):
            box.bind(sequence, lambda _event: (self._copy_overlay(box), "break")[1])
        for sequence in (f"<{MOD}-a>", f"<{MOD}-A>"):
            box.bind(sequence, lambda _event: (box.tag_add("sel", "1.0", "end-1c"), "break")[1])
        box.bind("<Escape>", lambda _event: self.clear_text_selection())
        return box

    def label_lines(self, font, text, wrap):
        """[(line, soft_break_before)] as a Tk label with this wraplength shows them.

        Tk doesn't report where a label wrapped its text, so ask it: a hidden
        probe label with the same font says whether a stretch of text fits on
        one line (its requested height is one line tall). The longest stretch
        that fits, with the space after it, is the line, just as Tk decides it,
        including a very long word being split when nothing else fits.
        """
        paragraphs = str(text).split("\n")
        if wrap <= 0:
            return [(line, False) for line in paragraphs]
        probe = getattr(self, "_wrap_probe", None)
        if probe is None or not probe.winfo_exists():
            probe = self._wrap_probe = tk.Label(self, bd=0, padx=0, pady=0, highlightthickness=0, justify="left")
        probe.configure(font=font, wraplength=wrap, text="x")
        one_line = probe.winfo_reqheight()

        def fits(chunk):
            probe.configure(text=chunk)
            return probe.winfo_reqheight() <= one_line

        lines = []
        for paragraph in paragraphs:
            rest = paragraph
            soft = False
            while True:
                if not rest or fits(rest):
                    lines.append((rest, soft))
                    break
                breaks = [index for index, char in enumerate(rest) if char == " " and index and rest[index - 1] != " "]
                low, high, best = 0, len(breaks) - 1, 0
                while low <= high:
                    middle = (low + high) // 2
                    # Tk counts the space after a word when deciding whether it fits.
                    if fits(rest[:breaks[middle] + 1]):
                        best = breaks[middle]
                        low = middle + 1
                    else:
                        high = middle - 1
                if not best:
                    # The first word alone is too wide: Tk splits it where it runs out of room.
                    low, high, best = 1, (breaks[0] if breaks else len(rest)) - 1, 1
                    while low <= high:
                        middle = (low + high) // 2
                        if fits(rest[:middle]):
                            best = middle
                            low = middle + 1
                        else:
                            high = middle - 1
                lines.append((rest[:best], soft))
                rest = rest[best:].lstrip(" ")
                soft = True
        return lines

    def _overlay_text(self, box, first, last):
        """Text between two indices, with the added line breaks put back as spaces."""
        parts = []
        cursor = first
        ranges = box.tag_ranges("soft")
        for start, end in zip(ranges[0::2], ranges[1::2]):
            if box.compare(end, "<=", first) or box.compare(start, ">=", last):
                continue
            parts.append(box.get(cursor, start))
            parts.append(" ")
            cursor = end
        parts.append(box.get(cursor, last))
        return "".join(parts)

    def _overlay_press(self, box, event):
        if box is not getattr(self, "_select_overlay", None):
            self.clear_text_selection(keep=box)  # a label an earlier drag ran into
        box.tag_remove("sel", "1.0", "end")
        box._anchor = box.index(self._overlay_point(box, event))
        box.mark_set("insert", box._anchor)
        try:
            box.focus_set()
        except tk.TclError:
            pass
        return "break"

    def _overlay_drag(self, _box, event):
        anchor_box = getattr(self, "_select_overlay", None)
        anchor = getattr(anchor_box, "_anchor", None)
        if anchor is None:
            return "break"
        label, here = self._select_target(anchor_box, event.x_root, event.y_root)
        if label is None or label is anchor_box.owner:
            for box in self._select_extra.values():
                box.tag_remove("sel", "1.0", "end")
            here = here or anchor_box.index(self._overlay_point(anchor_box, event))
            anchor_box.tag_remove("sel", "1.0", "end")
            first, last = (anchor, here) if anchor_box.compare(anchor, "<=", here) else (here, anchor)
            anchor_box.tag_add("sel", first, last)
            return "break"
        order = self._select_candidates
        a, b = order.index(anchor_box.owner), order.index(label)
        forward = b > a
        low, high = min(a, b), max(a, b)
        anchor_box.tag_remove("sel", "1.0", "end")
        if forward:
            anchor_box.tag_add("sel", anchor, "end-1c")
        else:
            anchor_box.tag_add("sel", "1.0", anchor)
        for number, other in enumerate(order):
            if other is anchor_box.owner:
                continue
            box = self._select_extra.get(other)
            if not low <= number <= high:
                if box is not None:
                    box.tag_remove("sel", "1.0", "end")
                continue
            if box is None:
                try:
                    box = self._select_extra[other] = self._build_overlay(other)
                except tk.TclError:
                    continue
            box.tag_remove("sel", "1.0", "end")
            if other is label:
                point = here or box.index(f"@{event.x_root - box.winfo_rootx()},{event.y_root - box.winfo_rooty()}")
                box.tag_add("sel", point, "end-1c") if not forward else box.tag_add("sel", "1.0", point)
            else:
                box.tag_add("sel", "1.0", "end-1c")
        return "break"

    def _selection_scope(self, label):
        """The page a drag selects across: the scrolling area the label is in, else its window."""
        widget = label.master
        while widget is not None and not isinstance(widget, (tk.Canvas, tk.Toplevel, tk.Tk)):
            widget = widget.master
        return widget or label.winfo_toplevel()

    def _select_target(self, anchor_box, x, y):
        """(label, index or None) the pointer is on. None for the label means
        the label the drag began in; an index of None means "under the pointer"."""
        owner = anchor_box.owner
        under = self.winfo_containing(x, y)
        under = getattr(under, "owner", under)
        if under is owner:
            return None, None
        if self._select_candidates is None:
            scope = self._selection_scope(owner)
            left, top = scope.winfo_rootx(), scope.winfo_rooty()
            right, bottom = left + scope.winfo_width(), top + scope.winfo_height()
            found = []

            def walk(widget):
                for child in widget.winfo_children():
                    try:
                        if not child.winfo_ismapped():
                            continue
                    except tk.TclError:
                        continue
                    if child is owner or (isinstance(child, (tk.Label, ttk.Label)) and self._selectable_label(child)):
                        cx, cy = child.winfo_rootx(), child.winfo_rooty()
                        if child is owner or (cx < right and cx + child.winfo_width() > left and cy < bottom and cy + child.winfo_height() > top):
                            found.append(child)
                    walk(child)

            walk(scope)
            # Reading order on screen, top to bottom then left to right, so a
            # drag that only moves down only ever adds to the highlight (side
            # by side panels were built in an order that would jump about).
            found.sort(key=lambda widget: (widget.winfo_rooty(), widget.winfo_rootx()))
            self._select_candidates = found
        candidates = self._select_candidates
        if under in candidates:
            label = under
        else:
            def distance(widget):
                wx, wy = widget.winfo_rootx(), widget.winfo_rooty()
                dy = max(wy - y, 0, y - (wy + widget.winfo_height()))
                dx = max(wx - x, 0, x - (wx + widget.winfo_width()))
                return (dy, dx)

            try:
                label = min(candidates, key=distance)
            except (ValueError, tk.TclError):
                return None, None
        if label is owner:
            top = owner.winfo_rooty()
            if y < top:
                return None, "1.0"
            if y >= top + owner.winfo_height():
                return None, "end-1c"
            return None, None
        top = label.winfo_rooty()
        if y < top:
            return label, "1.0"
        if y >= top + label.winfo_height():
            return label, "end-1c"
        return label, None

    @staticmethod
    def _overlay_point(box, event):
        """The text index under the pointer. The event may come from the label
        under the box (the press started there), so go by screen position."""
        return f"@{event.x_root - box.winfo_rootx()},{event.y_root - box.winfo_rooty()}"

    def _overlay_select_unit(self, box, event, unit):
        if box is not getattr(self, "_select_overlay", None):
            self.clear_text_selection(keep=box)
        here = self._overlay_point(box, event)
        box.tag_remove("sel", "1.0", "end")
        if unit == "word":
            box.tag_add("sel", f"{here} wordstart", f"{here} wordend")
        else:
            box.tag_add("sel", f"{here} display linestart", f"{here} display lineend")
        return "break"

    def selected_label_text(self):
        """The highlighted words, in reading order, one label per line."""
        boxes = [self._select_overlay] if getattr(self, "_select_overlay", None) is not None else []
        order = self._select_candidates or []
        boxes += [self._select_extra[label] for label in order if label in self._select_extra]
        if boxes:
            boxes.sort(key=lambda box: order.index(box.owner) if box.owner in order else 0)
        parts = []
        for box in boxes:
            try:
                parts.append(self._overlay_text(box, box.index("sel.first"), box.index("sel.last")))
            except tk.TclError:
                continue
        return "\n".join(part for part in parts if part)

    def _copy_overlay(self, box, whole_if_empty=False):
        text = self.selected_label_text()
        if not text and whole_if_empty:
            text = self._overlay_text(box, "1.0", box.index("end-1c"))
        if text:
            self.clipboard_clear()
            self.clipboard_append(text)
            self.toast_message("Copied.")

    def _label_press(self, event):
        if not self._selectable_label(event.widget):
            return None
        box = self._overlay_for(event.widget)
        return self._overlay_press(box, event)

    def _label_drag(self, event):
        overlay = getattr(self, "_select_overlay", None)
        if overlay is not None and getattr(overlay, "owner", None) is event.widget:
            return self._overlay_drag(overlay, event)
        return None

    def _label_multi_click(self, event, unit):
        overlay = getattr(self, "_select_overlay", None)
        if overlay is not None and getattr(overlay, "owner", None) is event.widget:
            return self._overlay_select_unit(overlay, event, unit)
        return None

    def _label_copy_all(self, event):
        if not self._selectable_label(event.widget):
            return None
        self.clipboard_clear()
        self.clipboard_append(str(event.widget.cget("text")))
        self.toast_message("Copied.")
        return "break"

    def add_tooltip(self, widget, text):
        if text:
            Tooltip(widget, text)

    def action_hint(self, label):
        hints = self._action_hints()
        if label in hints:
            return hints[label]
        folded = {key.casefold(): value for key, value in hints.items()}
        return folded.get(str(label).casefold(), "")

    def _action_hints(self):
        return {
            "Smart Check": "Compare your response with the saved answer and highlight the suggested bucket.",
            "Reveal / Hide Answer": "Show or hide the saved answer without rating the card.",
            "Reveal Only": "Show the answer without using Smart Check.",
            "Use Smart Rating": "Schedule the card using the latest Smart Check result.",
            "Use suggested rating": "Schedule the card using the latest Smart Check result.",
            "Reveal answer": "Show or hide the saved answer without rating the card.",
            "Next card": "Move to the next self-check card.",
            "Again": "Bring this card back soon.",
            "Good": "You remembered enough; schedule it a little later.",
            "Easy": "You knew it well; schedule it further out.",
            "Add Q/A": "Stage one prompt-answer card from the question and answer fields.",
            "Remove Last": "Remove the most recently staged item.",
            "Make Q/A Cards": "Create flashcards from staged Q/A items and pasted Q/A lines.",
            "Split Paste": "Turn pasted notes, /n markers, and numbered lists into separate study bits.",
            "Add Audio": "Choose whether to import an audio file or record one.",
            "Add Video": "Choose whether to import a video file or record one.",
            "TXT": "Import a text file or save the current note as a text cue.",
            "IMG": "Attach an image cue.",
            "AUD": "Import or record an audio cue.",
            "VID": "Import or record a video cue.",
            "NOTE": "Import a note, PDF, or Word document, or save the current text as a note.",
            "Use Captures": "Load saved capture bits into this practice mode.",
            "Use Cards": "Load saved cards into this practice mode.",
            "Self Check": "Answer each card yourself, then reveal it and say how it went.",
            "Multiple Choice": "Pick from answer options for a faster quiz game.",
            "Play Again": "Restart this quiz mode with a fresh set of cards.",
            "Skip / Next": "Move to the next self-check card.",
            "Start": "Begin this puzzle round.",
            "Check": "Check your answer.",
            "Show Words": "Briefly show the word list, then hide it.",
            "New Pair Set": "Make a small prompt-answer matching set.",
            "Reveal Cue": "Show one side of the next pair.",
            "Make Gap": "Create a missing-item challenge.",
            "Peg List": "Map ideas onto a simple numbered peg list.",
            "Memory Palace": "Place ideas along a familiar route.",
            "Chunk Map": "Group ideas into smaller study clusters.",
            "Link Chain": "Connect each idea to the next with a tiny scene.",
            "Mini Story": "Auto-generate an ordered memory story from your ideas.",
            "Export": "Save your MemoryPal data as a JSON backup.",
            "Import": "Load a MemoryPal JSON backup.",
            "Export backup": "Save this profile's cards and progress as a file you can keep or move to another computer.",
            "Import backup": "Replace this profile with a saved backup file. You'll be asked first, and a copy of the current data is kept.",
            "Add cards": "Type questions and answers, paste notes, or import a document to make new cards.",
            "Reset": "Clear local data and restore sample cards.",
            "Open": "Open this section.",
            "Start Due Review": "Move due cards into Test Lab.",
            "Build Repetition Path": "Create a recall sequence from saved or pasted material.",
            "Practice": "Open this item in Test Lab.",
            "Open Technique": "Open the matching MemoryPal tool for this technique.",
            "Build Technique Plan": "Turn the notes into a practical memory strategy plan.",
            "Visual Search": "Practice selective attention by finding target tiles.",
            "N-Back Lite": "Practice working memory by judging whether the item matches the previous one.",
            "Same as Last": "Mark the current item as matching the previous item.",
            "Different": "Mark the current item as different from the previous item.",
            "New Round": "Start a fresh short puzzle round.",
            "Build Sort": "Turn saved or pasted items into a simple category-sorting exercise.",
            "Use Sample": "Load a small everyday sample to practice with.",
            "Show Routine": "Briefly show the routine steps before recall.",
            "Check Routine": "Compare the typed routine with the shown steps.",
            "Move Up": "Move the selected page earlier in its section.",
            "Move Down": "Move the selected page later in its section.",
            "Apply Order": "Save this page order and refresh the sections.",
            "Reset Order": "Return the pages to the default MemoryPal order.",
            "Save Feedback": "Save this note on this computer.",
            "Export Feedback": "Save your notes and ratings as a CSV file.",
            "Open Feedback": "Rate the app, report a problem, or suggest an idea.",
            "Back": "Return to the previous section.",
            "Settings": "Personalize MemoryPal's appearance, profiles, storage, and window behavior.",
            "Everyday Memory": "Open the calm older-adult memory support area.",
            "Start Gentle Review": "Review one familiar prompt at a time in Test Lab.",
            "Add Person Card": "Create a simple name, relationship, and reminder card.",
            "Add Routine Card": "Create a step-by-step everyday routine card.",
            "Add Place Card": "Create a card for where an item belongs or where something happens.",
            "Add Reminder Card": "Create a calm daily reminder card.",
            "Create Starter Set": "Add a few sample Everyday Memory cards.",
            "Use Senior Layout": "Turn on larger text, higher contrast, reduced motion, and a simpler page order.",
            "Open Puzzles": "Open short attention and recall games.",
            "Open Caregiver Notes": "Open capture so a helper can add notes, images, audio, or video.",
            "Edit Daily Goal": "Change how many cards count as a completed study day.",
            "Manage Profiles": "Create, rename, delete, or switch separate study profiles.",
            "Open Data Folder": "Open the folder where MemoryPal stores profiles, data, and attachments.",
            "Export Backup": "Save a portable JSON copy of the active profile.",
            "Import Backup": "Load a JSON backup into the active profile.",
        }

    def mastery_summary(self):
        total = len(self.store.cards)
        if not total:
            return 0, 0, 0
        mastered = len([card for card in self.store.cards if card.last_score >= 82 or card.last_result == "Strong match"])
        learning = len([card for card in self.store.cards if 42 <= card.last_score < 82])
        return round(mastered / total * 100), mastered, learning

    def render_status_chip(self, parent, text, color, fg=None):
        chip = tk.Label(parent, text=text, bg=color, fg=fg or self.on_color(color), font=self.font("Segoe UI Semibold", 10), padx=self.px(12), pady=self.px(6))
        chip.pack(side="left", padx=(0, self.px(8)))
        return chip

    def start_view(self):
        # A new install opens on sign-in, then the setup questions, then Today.
        if self.needs_sign_in_prompt():
            return "signin"
        return "dashboard" if self.store.onboarding.get("done") else "welcome"

    def needs_sign_in_prompt(self):
        """Until someone signs in or chooses to go on without an account."""
        if self.account.uses_drive():
            # The account comes first, then Google Drive (as on the phone).
            if self.account.state.account_prompted:
                return False
            return (cloud.configured() and not self.account.signed_in) or not self.account.drive.linked
        return cloud.configured() and not self.account.signed_in and not self.account.state.account_prompted

    def mark_sign_in_prompted(self):
        state = self.account.state
        if not state.account_prompted:
            state.account_prompted = True
            state.save()

    def continue_without_account(self):
        self.mark_sign_in_prompted()
        self.show_view(self.start_view())

    def view_signin(self):
        """First launch: sign in or create an account, or go on without one."""
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        holder = tk.Frame(page.inner, bg=COLORS["bg"])
        holder.pack(fill="x", pady=(self.px(24), 0))
        card = tk.Frame(holder, bg=COLORS["surface"], padx=self.px(40), pady=self.px(36), highlightthickness=1, highlightbackground=COLORS["line"])
        card.pack(anchor="center")
        mark_size = self.px(72)
        mark = tk.Canvas(card, width=mark_size, height=mark_size, bg=COLORS["surface"], highlightthickness=0)
        mark.pack(pady=(0, self.px(14)))
        if not self.draw_memorypal_logo(mark, mark_size):
            self.draw_chrome_icon(mark, mark_size)
        tk.Label(card, text="Welcome to MemoryPal", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Bold", 22)).pack()
        uses_drive = self.account.uses_drive()
        # With Drive sync: the account first, then Google Drive, in the same
        # order as the phone (Drive used to be asked for before any account).
        drive_step = uses_drive and (self.account.signed_in or not cloud.configured())
        if drive_step:
            intro = (
                (f"Signed in as {self.account.email}. " if self.account.signed_in and self.account.email else "")
                + "Now connect Google Drive to keep your cards, progress and settings on all your devices: this computer, your phone and more. "
                "They're kept in your own Google Drive, in a private folder only MemoryPal can open."
            )
        elif uses_drive:
            intro = "Sign in or create your account first. Next you can connect Google Drive to keep your cards on all your devices."
        else:
            intro = "Sign in to keep your cards, progress and settings on all your devices: this computer, your phone and more."
        tk.Label(
            card,
            text=intro,
            bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 12), wraplength=self.px(440), justify="center",
        ).pack(pady=(self.px(6), self.px(22)))
        buttons = tk.Frame(card, bg=COLORS["surface"])
        buttons.pack(fill="x")
        buttons.columnconfigure(0, weight=1)
        choices = (
            (("Connect Google Drive", self.connect_drive, "Primary.TButton"),) if drive_step else
            (("Sign in", lambda: self.open_account_dialog("sign_in"), "Primary.TButton"),
             ("Create an account", lambda: self.open_account_dialog("create"), "TButton"))
        )
        for row, (label, command, style_name) in enumerate(choices):
            self.row_button(buttons, label, command, style_name).grid(row=row, column=0, sticky="ew", pady=(0, self.px(10)))
        skip = tk.Label(card, text="Skip for now" if drive_step else "Continue without an account", bg=COLORS["surface"], fg=COLORS["primary"], font=self.font("Segoe UI Semibold", 11), cursor="hand2", takefocus=1)
        skip.pack(pady=(self.px(8), 0))
        self.keyboard_link(skip, lambda _event: self.continue_without_account())
        self.add_tooltip(skip, "Your cards stay on this computer. You can connect Google Drive later from Settings." if drive_step else "Your cards stay on this computer. You can sign in later from Settings.")
        tk.Label(card, text="You can connect or disconnect any time in Settings." if drive_step else "You can sign in or out any time in Settings.", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 10)).pack(pady=(self.px(10), 0))

    def view_welcome(self):
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        state = {"persona": self.store.onboarding.get("persona") or "", "size_touched": False}
        text_size = tk.StringVar(value=self.accessibility.get("text_size", "Comfort"))
        read_aloud = tk.BooleanVar(value=bool(self.accessibility.get("read_aloud")))

        hero = self.hover_card(tk.Frame(page.inner, bg=COLORS["surface"], padx=self.px(30), pady=self.px(28)))
        hero.pack(fill="x", padx=(0, 8), pady=(0, 16))
        tk.Label(hero, text=f"Welcome to MemoryPal, {active_profile_name()}", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Bold", 24)).pack(anchor="w")
        tk.Label(hero, text="Three quick questions so the app fits you. You can change any of this later in Settings.", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 12), wraplength=self.px(1000), justify="left").pack(anchor="w", pady=(6, 0))

        who = self.card(page.inner, "Card.TFrame", 22)
        who.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(who, text="1. Who will be using MemoryPal?", style="H2.TLabel").pack(anchor="w", pady=(0, 12))
        choices = ttk.Frame(who, style="Card.TFrame")
        choices.pack(fill="x")
        for column in range(2):
            choices.columnconfigure(column, weight=1, uniform="persona")
        colors = {"student": COLORS["primary"], "everyday": COLORS["cyan"], "caregiver": COLORS["violet"], "general": COLORS["green"]}

        @self.smooth
        def render_choices():
            for child in choices.winfo_children():
                child.destroy()
            for index, key in enumerate(onboarding.PERSONA_ORDER):
                data = onboarding.PERSONAS[key]
                selected = state["persona"] == key
                tile = self.hover_card(
                    tk.Frame(choices, bg=COLORS["surface"], padx=self.px(20), pady=self.px(18)),
                    normal=colors[key] if selected else None,
                    hover=colors[key],
                    command=lambda value=key: choose(value),
                )
                # Without explicit colours Tk draws this outline in the system
                # colour (white on Windows), so give it the theme's line colour,
                # or the persona's colour once picked.
                edge = colors[key] if selected else COLORS["line"]
                tile.configure(highlightthickness=max(2, self.px(3)) if selected else max(1, self.px(1)),
                               highlightbackground=edge, highlightcolor=edge)
                row, column = divmod(index, 2)
                tile.grid(row=row, column=column, sticky="nsew", padx=self.even_padx(column, 2, self.card_gap()), pady=(0, self.card_gap()))
                tk.Frame(tile, bg=colors[key], width=self.px(36), height=self.px(4)).pack(anchor="w", pady=(0, self.px(10)))
                heading = ("\u2713  " if selected else "") + data["title"]
                tk.Label(tile, text=heading, bg=COLORS["surface"], fg=colors[key] if selected else COLORS["ink"], font=self.font("Segoe UI Semibold", 15), anchor="w").pack(fill="x")
                body = tk.Label(tile, text=data["body"], bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11), justify="left", anchor="w", wraplength=self.px(420))
                body.pack(fill="x", pady=(self.px(5), 0))
                self.bind_rewrap(body)

        def choose(key):
            state["persona"] = key
            if not state["size_touched"]:
                text_size.set(onboarding.persona(key)["accessibility"].get("text_size", "Comfort"))
            render_choices()

        render_choices()

        comfort = self.card(page.inner, "Card.TFrame", 22)
        comfort.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(comfort, text="2. How big should the text be?", style="H2.TLabel").pack(anchor="w", pady=(0, 10))
        sizes = {"Comfort": 12, "Large": 14, "Extra Large": 16}
        preview = tk.Label(comfort, text="This is how easy the text will be to read.", bg=COLORS["surface"], fg=COLORS["ink"], anchor="w")

        def show_preview(*_args):
            preview.configure(font=self.font("Segoe UI", sizes.get(text_size.get(), 12)))

        def size_chosen(_value):
            state["size_touched"] = True

        self.pill_group(comfort, text_size, list(sizes), on_change=size_chosen, max_columns=3).pack(fill="x")
        show_preview()
        preview.pack(fill="x", pady=(self.px(12), 0))
        text_size.trace_add("write", show_preview)

        voice = self.card(page.inner, "Card.TFrame", 22)
        voice.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(voice, text="3. Would you like questions read aloud?", style="H2.TLabel").pack(anchor="w", pady=(0, 10))
        self.check_toggle(voice, read_aloud, "Yes, read questions and answers aloud to me", fit=True).pack(fill="x", pady=(0, self.px(10)))
        self.button_row(voice, [("Test the Voice", lambda: self.speak("Hello. This is how MemoryPal sounds when it reads to you."), "TButton")])


        finish = self.card(page.inner, "AltCard.TFrame", 22)
        finish.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(finish, text="All set?", style="AltH2.TLabel").pack(anchor="w")
        ttk.Label(finish, text="The tour shows the few pages you'll use most, one at a time. It takes about a minute.", style="AltMuted.TLabel", wraplength=self.px(1000)).pack(anchor="w", pady=(4, 12))
        self.button_row(
            finish,
            [
                ("Start the Tour", lambda: self.finish_welcome(state["persona"], text_size.get(), read_aloud.get(), True), "Primary.TButton"),
                ("Skip the Tour", lambda: self.finish_welcome(state["persona"], text_size.get(), read_aloud.get(), False), "TButton"),
            ],
            "AltCard.TFrame",
        )

    def finish_welcome(self, persona_key, text_size, read_aloud, take_tour):
        persona_key = persona_key if persona_key in onboarding.PERSONAS else "general"
        data = onboarding.persona(persona_key)
        prefs = dict(self.accessibility)
        # Redoing the welcome with a different answer shouldn't keep the old
        # answer's comfort settings, so reset every persona-managed option.
        defaults = default_accessibility()
        prefs.update({key: defaults[key] for key in onboarding.MANAGED_SETTINGS})
        prefs.update(data["accessibility"])
        prefs.update({"text_size": text_size, "read_aloud": bool(read_aloud)})
        self.accessibility = normalize_accessibility(prefs)
        self.store.accessibility = dict(self.accessibility)
        self.store.onboarding = {"done": True, "persona": persona_key}
        self.set_nav_order(data["nav"])  # saves the profile
        self.tour = {"persona": persona_key, "index": 0} if take_tour else None
        first_view = onboarding.tour_steps(persona_key)[0][0] if take_tour else "dashboard"

        def rebuild(hidden):
            # New text size, palette, nav order and first page all change at
            # once; build them out of sight so no white or unstyled frame shows.
            self.apply_accessibility_preferences()
            self.configure(bg=COLORS["bg"])
            self.rebuild_shell(first_view, refresh_styles=True, use_cover=not hidden)

        self.run_hidden_change(lambda: rebuild(True), fallback=lambda: rebuild(False))
        if not take_tour:
            self.toast_message("All set. Press ? at the top any time for a quick tour.")

    def show_tour_view(self, view):
        """Switch pages for a tour step with the new page and tour card built out of sight."""
        self.run_hidden_change(lambda: self.show_view(view))

    def start_tour(self):
        persona_key = self.store.onboarding.get("persona") or "general"
        self.tour = {"persona": persona_key, "index": 0}
        self.show_tour_view(onboarding.tour_steps(persona_key)[0][0])

    def move_tour(self, step):
        if not self.tour:
            return
        steps = onboarding.tour_steps(self.tour["persona"])
        index = self.tour["index"] + step
        if index >= len(steps):
            self.end_tour("That's the tour. Press ? at the top any time to see it again.")
            return
        self.tour["index"] = max(0, index)
        self.show_tour_view(steps[self.tour["index"]][0])

    def end_tour(self, message="Tour closed. Press ? at the top any time to see it again."):
        self.tour = None
        card = getattr(self, "tour_card", None)
        if card is not None and card.winfo_exists():
            card.destroy()
        self.tour_card = None
        self.toast_message(message)

    def render_tour_card(self):
        old = getattr(self, "tour_card", None)
        if old is not None and old.winfo_exists():
            old.destroy()
        self.tour_card = None
        if not self.tour or not hasattr(self, "main") or not self.main.winfo_exists():
            return
        steps = onboarding.tour_steps(self.tour["persona"])
        index = min(self.tour["index"], len(steps) - 1)
        _view, title, body = steps[index]
        last = index == len(steps) - 1
        card = tk.Frame(self.main, bg=COLORS["alt"], padx=self.px(22), pady=self.px(18))
        card.place(relx=1.0, rely=1.0, anchor="se", x=-self.px(52), y=-self.px(34), width=self.px(460))
        tk.Label(card, text=f"Guided tour  \u2022  step {index + 1} of {len(steps)}", bg=COLORS["alt"], fg=COLORS["primary"], font=self.font("Segoe UI Semibold", 10), anchor="w").pack(fill="x")
        self.fit_wrap(tk.Label(card, text=title, bg=COLORS["alt"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 16), anchor="w", justify="left", wraplength=self.px(410)), pady=(self.px(4), 0))
        body = platform_text(body)
        text = tk.Label(card, text=body, bg=COLORS["alt"], fg=COLORS["muted"], font=self.font("Segoe UI", 12), anchor="w", justify="left", wraplength=self.px(410))
        self.fit_wrap(text, pady=(self.px(6), self.px(14)))
        buttons = [("Back", lambda: self.move_tour(-1), "TButton")] if index else []
        buttons += [("Finish" if last else "Next", lambda: self.move_tour(1), "Primary.TButton"), ("End tour", self.end_tour, "TButton")]
        row = tk.Frame(card, bg=COLORS["alt"])
        row.pack(fill="x")
        for column, (label, command, style_name) in enumerate(buttons):
            button = self.row_button(row, label, command, style_name)
            button.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else self.px(8), 0))
            row.columnconfigure(column, weight=2 if style_name == "Primary.TButton" else 1)
        self.raise_widget(card)
        self.tour_card = card
        if self.accessibility.get("read_aloud"):
            self.speak(f"{title}. {body}")

    HUB_INTROS = {
        "study": "Answer from memory first, then rate how it went. Easy cards come back later; hard ones sooner.",
    }

    def hub_heading(self, parent, text, top=0):
        tk.Label(parent, text=text, bg=COLORS["bg"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 16), anchor="w").pack(fill="x", padx=(0, 8), pady=(top, self.px(10)))

    def view_study(self):
        """Study, the half of the app for learning your own material, laid
        out as on the phone: what's due and one Start button, then the ways
        through the cards in the order they work together. Recall on a
        schedule, give hard things a hook and drill them, test yourself in
        new ways, and let a plan put it on the calendar. Weak and new cards
        are Review modes rather than pages of their own."""
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        store = self.store
        due = len(store.due_cards())
        weak = len(store.weak_cards())
        fresh = len([card for card in store.cards if card.repetitions == 0 and card.lapses == 0])

        # The tab's main action on the pine hero, as on Today.
        bg = COLORS["hero"]
        hero = tk.Frame(page.inner, bg=bg, padx=self.px(26), pady=self.px(22), bd=0, highlightthickness=0)
        self.round_tk_panel(hero)
        hero.pack(fill="x", padx=(0, 8), pady=(0, self.px(22)))
        self.hero_eyebrow(hero, "Review", bg).pack(fill="x", pady=(0, self.px(4)))
        title = f"{due} card{'s' if due != 1 else ''} due" if due else "Nothing due right now"
        tk.Label(hero, text=title, bg=bg, fg=COLORS["hero_ink"], font=self.font("Segoe UI Bold", 22), anchor="w").pack(fill="x")
        tk.Label(hero, text=self.plain(self.HUB_INTROS["study"], "Try to remember each answer, then say how it went."), bg=bg, fg=COLORS["hero_muted"], font=self.font("Segoe UI", 12), anchor="w", justify="left", wraplength=self.px(900)).pack(fill="x", pady=(self.px(4), self.px(16)))
        if store.cards:
            self.hero_button(hero, "Start review" if due else "Practice anyway", lambda: self.start_review("due") if due else self.quick_session()).pack(anchor="w")
        else:
            self.hero_button(hero, "Make a set", lambda: self.start_new_set()).pack(anchor="w")

        def count(number):
            return str(number) if number else ""

        groups = [
            ("Recall on schedule", "Answering from memory before you look builds recall far better than rereading. A miss still helps: the card simply comes back sooner.", [
                ("focus", "Quick 10", "Due cards first, then shaky ones. About five minutes.", "", self.quick_session),
                ("testing", self.plain("Weak cards", "Cards to practice more"), "Cards you have missed, found hard or not studied yet, hardest first.", count(weak), lambda: self.start_review("weak")),
                ("capture", "New cards", "Cards you haven't studied yet, up to 20.", count(fresh), lambda: self.start_review("new")),
            ]),
            ("Make it stick", "Hooks you save show up on the cards when you review them, and your study plan learns which kind works best for you.", [
                ("tools", "Memory techniques", "Acronyms, stories, peg lists, memory palaces, chunk maps and link chains.", "", lambda: self.show_view("tools")),
                ("shuffle", "Repetition path", self.nav_hint("shuffle"), "", lambda: self.open_repetition()),
            ]),
            ("Test yourself", "", [
                ("quiz", "Quick quiz", self.nav_hint("quiz"), "", lambda: self.show_view("quiz")),
                ("talkback", "Talk-back study", self.nav_hint("talkback"), self.hub_page_note("talkback"), lambda: self.show_view("talkback")),
            ]),
            ("Plan it", "", [
                ("plan", "Study plan", "Your time and goal become steps for each day, using all of the above.", "", lambda: self.show_view("plan")),
            ]),
        ]
        for index, (heading, footer, rows) in enumerate(groups):
            self.hub_heading(page.inner, heading, top=self.px(22) if index else 0)
            self.link_list(page.inner, rows).pack(fill="x", padx=(0, 8))
            if footer:
                self.hub_footer(page.inner, footer)
        self.hub_heading(page.inner, "Why these work", top=self.px(22))
        self.hub_science(page.inner, [
            ("Spaced practice", "Reviewing just as something starts to fade makes it last much longer than cramming."),
            ("Retrieval practice", "Trying to recall, especially when it is hard, is what builds memory."),
            ("Elaboration", "Ask why and how. Linking a fact to what you know gives it more hooks."),
            ("Dual coding", "Pair words with a picture or a sound (in Edit card) for a second route back."),
        ])

    def hub_footer(self, parent, text):
        """A quiet line under a hub list, as the phone's list footers."""
        tk.Label(parent, text=text, bg=COLORS["bg"], fg=COLORS["muted"], font=self.font("Segoe UI", 10), anchor="w", justify="left", wraplength=self.px(900)).pack(fill="x", padx=(self.px(6), 8), pady=(self.px(10), 0))

    def hub_science(self, parent, notes):
        """Short "why this works" notes on one panel."""
        panel = tk.Frame(parent, bg=COLORS["surface"], padx=self.px(20), pady=self.px(14), bd=0, highlightthickness=0)
        self.round_tk_panel(panel)
        panel.pack(fill="x", padx=(0, 8))
        for index, (title, body) in enumerate(notes):
            tk.Label(panel, text=title, bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 12), anchor="w").pack(fill="x", pady=(self.px(10) if index else 0, 0))
            tk.Label(panel, text=body, bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11), anchor="w", justify="left", wraplength=self.px(900)).pack(fill="x")

    def view_create(self):
        """Create, as on the phone: the ways to add cards first, then where
        they are kept. Cues (hints, pictures, sounds) are added in Edit card,
        next to the words they help with, instead of on a page of their own."""
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        actions = self.page_frame(page.inner)
        actions.pack(fill="x", padx=(0, 8), pady=(0, self.px(22)))
        for column, (label, command, style) in enumerate((
            ("New set", lambda: self.start_new_set(), "Primary.TButton"),
            ("Paste notes", lambda: self.start_new_set(mode="Paste notes"), "TButton"),
            ("Make with AI", lambda: self.open_ai_builder(), "TButton"),
        )):
            # Sized to their words and side by side, as on Sets: stretched to
            # thirds of the page, the two soft buttons read as loose text.
            button = ttk.Button(actions, text=label, style=style, cursor="hand2", command=command)
            button.pack(side="left", padx=(0 if column == 0 else self.px(10), 0))
        self.hub_heading(page.inner, "Your cards")
        rows = [(key, self.page_titles()[key][1], self.nav_hint(key), self.hub_page_note(key), lambda view=key: self.show_view(view)) for key in ("decks", "library")]
        self.link_list(page.inner, rows).pack(fill="x", padx=(0, 8))

    # What each group of puzzles works on, in plain words (as on the phone).
    PUZZLE_SKILL_GROUPS = (
        ("memory", "Short-term memory", "Holding a few things in mind at once, the way you keep a phone number until you dial it."),
        ("everyday", "Everyday memory", "Names, where things are and what you just read: the memory most people notice slipping first."),
        ("attention", "Attention", "Noticing and keeping track. Good attention is the first step of remembering anything."),
        ("thinking", "Thinking and order", "Putting things in groups and in order, which makes them easier to find again later."),
    )

    def view_practice(self):
        """Brain training, the half of the app for keeping memory sharp in
        general, apart from any one subject: today's puzzles, every puzzle
        grouped by what it trains, and calm everyday-memory practice. The
        same page as the phone's Train tab."""
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        everyday = self.puzzle_everyday()
        results = self.puzzle_results()
        today = today_iso()
        mix = puzzles.todays_puzzles(results, today, everyday)

        bg = COLORS["hero"]
        hero = tk.Frame(page.inner, bg=bg, padx=self.px(26), pady=self.px(22), bd=0, highlightthickness=0)
        self.round_tk_panel(hero)
        hero.pack(fill="x", padx=(0, 8), pady=(0, self.px(22)))
        self.hero_eyebrow(hero, "About 5 minutes", bg, dot=True).pack(fill="x", pady=(0, self.px(4)))
        tk.Label(hero, text="Today's puzzles", bg=bg, fg=COLORS["hero_ink"], font=self.font("Segoe UI Bold", 22), anchor="w").pack(fill="x")
        line = " · ".join(puzzles.puzzle(kind)["title"] for kind in mix) + "\n" + puzzles.streak_text(results, today)
        tk.Label(hero, text=line, bg=bg, fg=COLORS["hero_muted"], font=self.font("Segoe UI", 12), anchor="w", justify="left", wraplength=self.px(900)).pack(fill="x", pady=(self.px(4), self.px(16)))
        self.hero_button(hero, "Start today's puzzles", lambda: self.open_puzzle("daily")).pack(anchor="w")

        groups = list(self.PUZZLE_SKILL_GROUPS)
        if everyday:
            # People who came for everyday memory see those puzzles first.
            groups.insert(0, groups.pop(1))
        for skill, heading, footer in groups:
            rows = []
            for info in puzzles.PUZZLES:
                if info["skill"] != skill:
                    continue
                kind = info["kind"]
                saved = results["kinds"].get(kind)
                rows.append((self.PUZZLE_ICONS.get(kind, "games"), info["title"], info["body"], f"Level {saved['level']}" if saved else "", lambda k=kind: self.open_puzzle(k)))
            self.hub_heading(page.inner, heading, top=self.px(22) if skill != groups[0][0] else 0)
            self.link_list(page.inner, rows).pack(fill="x", padx=(0, 8))
            self.hub_footer(page.inner, footer)

        if self.store.decks():
            # A bridge to the Study half: the same puzzles, built from a set.
            self.hub_heading(page.inner, "With your own cards", top=self.px(22))
            self.link_list(page.inner, [
                ("games", "Puzzles from a set", "Pair recall, word recall, what's missing and more, using one of your sets' answers.", "", lambda: self.show_view("games")),
            ]).pack(fill="x", padx=(0, 8))
        gentle = len([card for card in self.store.due_cards() if card.deck == "Everyday Memory"])
        self.hub_heading(page.inner, "Remember your day", top=self.px(22))
        self.link_list(page.inner, [
            ("elder", "Everyday Memory", "Cards for people, routines, places and reminders, with a starter set.", "", lambda: self.show_view("elder")),
            ("review", "Gentle review", "People, routines and places, a few at a time.", str(gentle) if gentle else "", lambda: self.start_review("gentle", "")),
        ]).pack(fill="x", padx=(0, 8))
        self.hub_footer(page.inner, "Practiced gently at a calm pace. Good to set up together with family or a carer.")
        self.hub_heading(page.inner, "Why these help", top=self.px(22))
        self.hub_science(page.inner, [
            ("Little and often", "A few minutes most days does more than a long session once a week."),
            ("Just hard enough", "Each puzzle gets harder when you do well and easier when you miss, so it stays a stretch without being a strain."),
            ("Strategies carry over", "The tips in each puzzle, like grouping numbers or picturing a scene, work on real shopping lists and names too."),
        ])

    def icon_badge(self, parent, icon, size=40, tone=None):
        """A page symbol on a soft tile in that page's tone."""
        bg = parent.cget("bg")
        badge_size = self.px(size)
        color = self.tone_color(tone or ICON_TONES.get(icon, "pine"))
        badge = tk.Canvas(parent, width=badge_size, height=badge_size, bg=bg, highlightthickness=0)
        self.draw_antialiased_shape(badge, badge_size, badge_size, self.blend_hex(bg, color, 0.13 if self.theme == "light" else 0.2), radius=self.px(10))
        image = self.line_icon(icon, self.px(round(size * 0.58)), color)
        if image is not None:
            badge.create_image(badge_size // 2, badge_size // 2, image=image, anchor="center")
            badge._memorypal_icon = image
        return badge

    def hub_page_note(self, view):
        """A short live count for a hub tile, or "" when there's nothing to count."""
        store = self.store
        if view == "review":
            due = len(store.due_cards())
            return f"{due} card{'s' if due != 1 else ''} due now" if due else "Nothing due right now"
        if view == "talkback":
            if self.live_tutor_possible():
                return "Talk it through with the AI tutor"
            return "Answer out loud" if listen.platform_supported() else "Read aloud, answer by typing"
        if view == "library":
            count = len(store.cards)
            return f"{count} card{'s' if count != 1 else ''} saved"
        if view == "decks":
            count = len(store.decks())
            return f"{count} set{'s' if count != 1 else ''}"
        return ""

    def link_list(self, parent, rows):
        """Pages to go to, as one rounded panel of rows (icon, name, a line
        about it, an optional live count, a chevron), the way system settings
        list their panes. The whole row is the click and keyboard target.

        rows: (icon, title, body, note, command). Each icon sits on a soft
        tile in its own tone (ICON_TONES), the same tone the phone uses for
        that page. This replaced grids of
        identical icon cards with an Open button in each: a wall of
        same-size boxes is the look of a generated template, and a list
        reads faster and keeps every name on one left edge.
        """
        panel = tk.Frame(parent, bg=COLORS["surface"], padx=self.px(6), pady=self.px(6), bd=0, highlightthickness=0)
        # The panel's rounded corners go under the rows: on top, the corner
        # pictures (panel colour) cut a square notch out of the first and
        # last rows' hover tint.
        self.round_tk_panel(panel, behind=True)
        panel.columnconfigure(0, weight=1)
        hover = self.tint(COLORS["surface"], -5 if self.theme == "light" else 7)
        dividers, first_text = [], []
        for index, (icon, title, body, note, command) in enumerate(rows):
            if index:
                divider = tk.Frame(panel, bg=COLORS["line"], height=1, bd=0, highlightthickness=0)
                divider.grid(row=index * 2 - 1, column=0, sticky="ew", padx=(self.px(66), self.px(14)))
                dividers.append(divider)
            row = tk.Frame(panel, bg=COLORS["surface"], padx=self.px(14), pady=self.px(12), bd=0, highlightthickness=0, takefocus=1)
            row.grid(row=index * 2, column=0, sticky="ew")
            row.columnconfigure(1, weight=1)
            image = self.tone_tile(icon)
            if image is not None:
                glyph = tk.Label(row, image=image, bg=COLORS["surface"], bd=0, padx=0, pady=0)
                glyph.image = image
                glyph.grid(row=0, column=0, rowspan=2, sticky="w", padx=(0, self.px(16)))
            # Name and line as one tight block centred on the icon tile.
            lines = [(title, self.font("Segoe UI Semibold", 13), COLORS["ink"])]
            if body:
                lines.append((body, self.font("Segoe UI", 11), COLORS["muted"]))
            stack = self.text_stack(row, lines, max_width=self.px(760))
            stack.grid(row=0, column=1, rowspan=2, sticky="ew")
            first_text.append(stack)
            if note:
                # A quiet count or state, as the phone's list rows show it.
                # Set like the name beside it (capitals centred), not as a
                # Label, whose line box put the words ~2px low.
                self.text_stack(row, [(note, self.font("Segoe UI", 11), COLORS["muted"])], align="e").grid(row=0, column=2, rowspan=2, sticky="e", padx=(self.px(16), 0))
            chevron = self.line_icon("chevron", self.px(16), COLORS["muted"])
            if chevron is not None:
                mark = tk.Label(row, image=chevron, bg=COLORS["surface"], bd=0, padx=0, pady=0)
                mark.image = chevron
                mark.grid(row=0, column=3, rowspan=2, sticky="e", padx=(self.px(12), 0))
            self.round_tk_panel(row, radius=self.px(8), force=True)
            self.hover_card(row, command=command)
            row.bind("<Return>", lambda _event, run=command: run(), add="+")
            row.bind("<space>", lambda _event, run=command: run(), add="+")
            row.bind("<FocusIn>", lambda _event, widget=row: self.recolor_panel(widget, hover), add="+")
            row.bind("<FocusOut>", lambda _event, widget=row: self.recolor_panel(widget, COLORS["surface"]), add="+")

        def align_dividers(_event=None):
            # Each line starts exactly under the names, wherever the icon
            # column and its padding put them at this scale.
            try:
                left = first_text[0].winfo_rootx() - panel.winfo_rootx() - int(panel.cget("padx"))
            except (IndexError, tk.TclError, ValueError):
                return
            if left > 0:
                for divider in dividers:
                    divider.grid_configure(padx=(left, self.px(14)))

        if dividers and first_text:
            first_text[0].bind("<Configure>", align_dividers, add="+")
        return panel

    def view_elder(self):
        draft = self.view_drafts.get("elder", {})
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        simple = self.accessibility.get("simple_language", False)

        # The header already names the page, so no hero title here: the page
        # opens on today's date and the one thing to do.
        today_card = self.card(page.inner, "Card.TFrame", 22)
        today_card.pack(fill="x", padx=(0, 8), pady=(0, 16))
        tk.Label(today_card, text=date.today().strftime("%A, %B %d").replace(" 0", " "), bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Bold", 20)).pack(anchor="w")
        due_now = len(self.store.due_cards())
        tk.Label(today_card, text=f"{due_now} {'card' if due_now == 1 else 'cards'} to review", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 13)).pack(anchor="w", pady=(self.px(4), self.px(16)))
        self.button_row(
            today_card,
            [
                ("Start gentle review", lambda: self.start_everyday_review(), "Primary.TButton"),
                ("Use senior layout", self.apply_senior_layout_defaults, "TButton"),
                ("Open puzzles", lambda: self.show_view("games"), "Link.TButton"),
            ],
        )

        builder = self.card(page.inner, "Card.TFrame", 22)
        builder.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(builder, text="Caregiver card builder", style="H2.TLabel").pack(anchor="w")
        ttk.Frame(builder, style="Card.TFrame", height=self.px(10)).pack(fill="x")
        kind_var = tk.StringVar(value=draft.get("elder_kind", "Person"))
        self.select_button(builder, kind_var, ["Person", "Routine", "Place", "Reminder"]).pack(fill="x", pady=(0, self.px(10)))
        prompt_var = tk.StringVar(value=draft.get("elder_prompt", "Who is this person?"))
        prompt_entry = ttk.Entry(builder, textvariable=prompt_var)
        prompt_entry.pack(fill="x", pady=(0, self.px(10)))
        answer_box = self.answer_area(builder, "Answer or helpful cue", "Example: This is Maya, your granddaughter. She visits on Sundays.", 4)
        answer_box.insert("1.0", draft.get("elder_answer", ""))
        notes_box = self.answer_area(builder, "Gentle note (optional)", "Example: Show a family photo, play a familiar voice note, or use a short routine.", 3)
        notes_box.insert("1.0", draft.get("elder_notes", ""))

        def apply_kind_prompt(*_args):
            if normalize_space(prompt_var.get()) and prompt_var.get() not in {
                "Who is this person?",
                "What are the steps?",
                "Where does this belong?",
                "What should I remember?",
            }:
                return
            prompt_var.set({
                "Person": "Who is this person?",
                "Routine": "What are the steps?",
                "Place": "Where does this belong?",
                "Reminder": "What should I remember?",
            }.get(kind_var.get(), "What should I remember?"))

        kind_var.trace_add("write", apply_kind_prompt)

        def add_everyday_card():
            prompt = normalize_space(prompt_var.get())
            answer = normalize_space(answer_box.get("1.0", "end"))
            note = normalize_space(notes_box.get("1.0", "end"))
            if not prompt or not answer:
                self.toast_message("Add a prompt and answer first.")
                return
            kind = kind_var.get()
            card = Card(
                deck="Everyday Memory",
                front=prompt,
                back=answer,
                pathway=f"Everyday Memory > {kind}",
                association=note or f"Use one familiar cue for this {kind.lower()} card.",
            )
            self.store.add_card(card)
            answer_box.delete("1.0", "end")
            notes_box.delete("1.0", "end")
            self.toast_message(f"{kind} card added.")

        def load_everyday_starters():
            starters = [
                ("Who is a family member I want to remember?", "Say the person's name, relationship, and one familiar detail."),
                ("What are my morning steps?", "Check the date, drink water, take medicine if prescribed, and put keys in the usual place."),
                ("Where do my keys belong?", "The keys belong in the same bowl or hook near the door."),
                ("What appointment should I ask about?", "Look at today's calendar or ask a caregiver to confirm the next appointment."),
                ("What helps me feel calm?", "Pause, breathe slowly, look at a familiar photo, and ask for help if needed."),
            ]
            existing = {(card.front, card.back) for card in self.store.cards}
            added = 0
            for front, back in starters:
                if (front, back) in existing:
                    continue
                self.store.cards.insert(0, Card(deck="Everyday Memory", front=front, back=back, pathway="Everyday Memory > Starter", association="Keep the wording short and familiar."))
                added += 1
            if added:
                self.store.save()
                self.toast_message(f"Added {added} starter cards.")
            else:
                self.toast_message("Starter cards already exist.")

        self.button_row(
            builder,
            [
                # The kind dropdown above already says Person / Routine /
                # Place / Reminder, so one Add button instead of four.
                ("Add card", add_everyday_card, "TButton"),
                ("Add starter cards", load_everyday_starters, "Link.TButton"),
                ("Add photos or audio", lambda: self.show_view("capture"), "Link.TButton"),
            ],
        )

        grid = self.page_frame(page.inner)
        grid.pack(fill="x", padx=(0, 8), pady=(0, 16))
        idea_columns = 1 if self.accessibility_multiplier() > 1.1 else 2
        for column in range(idea_columns):
            grid.columnconfigure(column, weight=1, uniform="elder")
        ideas = [
            ("People & names", "Use one photo, one name, one relationship, and one warm detail. Keep the answer short.", "elder"),
            ("Routine practice", "Use Routine Recall for two to four steps. Missing a step means the routine needs another calm pass.", "games"),
            ("Where things belong", "Practice common places: keys, glasses, medicine list, phone charger, appointment card.", "decks"),
            ("Caregiver support", "Add cues with a familiar voice, a real photo, or plain words (Edit card in Library). Avoid surprise sounds or clutter.", "capture"),
        ]
        # Plain tips in one list: no icon tiles or hover cards for text
        # that isn't clickable.
        for index, (title, body, _icon) in enumerate(ideas):
            tile = tk.Frame(grid, bg=COLORS["surface"], padx=self.px(22), pady=self.px(18))
            row, column = divmod(index, idea_columns)
            tile.grid(row=row, column=column, sticky="nsew", padx=self.even_padx(column, idea_columns, self.card_gap()), pady=(0, self.card_gap()))
            tk.Label(tile, text=title, bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 13)).pack(anchor="w")
            tk.Label(tile, text=body, bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 12), wraplength=self.px(820 if idea_columns == 1 else 430), justify="left").pack(anchor="w", pady=(self.px(4), 0))

        safety = self.card(page.inner, "AltCard.TFrame")
        safety.pack(fill="x", padx=(0, 8))
        ttk.Label(safety, text="Care note", style="AltH2.TLabel").pack(anchor="w")
        ttk.Label(safety, text="MemoryPal can support practice and reminders, but it is not a medical device, emergency tool, or replacement for professional care. For urgent safety concerns, use the person's normal care plan or emergency contacts.", style="AltCard.TLabel", wraplength=self.px(900), justify="left").pack(anchor="w", pady=(4, 0))
        self.register_draft_saver("elder", lambda: {
            "elder_kind": kind_var.get(),
            "elder_prompt": prompt_var.get(),
            "elder_answer": answer_box.get("1.0", "end").strip(),
            "elder_notes": notes_box.get("1.0", "end").strip(),
        })

    def start_everyday_review(self):
        """Gentle review: due Everyday Memory cards first; with none due, a calm
        practice pass over the Everyday Memory cards."""
        mode = "gentle" if self.review_queue("gentle", "") else "everyday"
        if not self.review_queue(mode, ""):
            self.toast_message("Add an Everyday Memory card first.")
            return
        self.start_review(mode, "", return_view="elder")

    # ------------------------------------------------------------------
    # Small chart kit (plain Tk canvases that redraw when resized)
    # ------------------------------------------------------------------
    def blend_hex(self, first, second, ratio):
        a = self.hex_to_rgb(first)
        b = self.hex_to_rgb(second)
        if a is None or b is None:
            return first
        return "#" + "".join(f"{round(x + (y - x) * ratio):02x}" for x, y in zip(a, b))

    @staticmethod
    def short_number(value):
        if isinstance(value, float) and not value.is_integer():
            return f"{value:.1f}"
        value = int(value)
        return f"{value / 1000:.1f}k" if value >= 1000 else str(value)

    def rounded_bar(self, canvas, x0, y0, x1, y1, fill, radius=None):
        """A bar with soft round corners, like the phone's charts and meters.

        The straight middle is a plain rectangle; only two small rounded caps
        are pictures (the same picture for every bar of one width and colour),
        so a 30-bar chart stays cheap to redraw while the window resizes."""
        x0, x1 = int(round(x0)), int(round(x1))
        y0, y1 = int(round(y0)), int(round(y1))
        width, height = x1 - x0, y1 - y0
        if width < 1 or height < 1:
            return
        radius = int(min(radius if radius is not None else self.px(4), width / 2, height / 2))
        if radius < 2:
            canvas.create_rectangle(x0, y0, x1, y1, fill=fill, outline="")
            return
        cap = 2 * radius
        if height <= cap + 1:
            if not self.draw_antialiased_shape(canvas, width, height, fill, radius=radius, at=(x0, y0)):
                canvas.create_rectangle(x0, y0, x1, y1, fill=fill, outline="")
            return
        canvas.create_rectangle(x0, y0 + radius, x1, y1 - radius, fill=fill, outline="")
        for top in (y0, y1 - cap):
            if not self.draw_antialiased_shape(canvas, width, cap, fill, radius=radius, at=(x0, top)):
                canvas.create_rectangle(x0, top, x1, top + cap, fill=fill, outline="")

    def chart_canvas(self, parent, height, draw, bg=None):
        """A canvas that fills its width and redraws its chart whenever resized."""
        bg = bg or COLORS["surface"]
        pixel_height = self.px(height)
        canvas = tk.Canvas(parent, width=1, height=pixel_height, bg=bg, highlightthickness=0, bd=0)
        state = {"width": 0}

        def redraw(event=None):
            width = event.width if event is not None else canvas.winfo_width()
            if width <= 1 or width == state["width"]:
                return
            state["width"] = width
            canvas.delete("all")
            draw(canvas, width, pixel_height)

        canvas.bind("<Configure>", redraw, add="+")
        return canvas

    def bar_chart(self, parent, values, labels, color, height=150, highlight=None, tips=None, on_click=None, bg=None):
        bg = bg or COLORS["surface"]
        values = list(values)
        small = self.font("Segoe UI", 9)
        bold = self.font("Segoe UI Semibold", 9)

        def draw(canvas, width, h):
            count = max(1, len(values))
            top, bottom = self.px(20), self.px(22)
            plot = max(1, h - top - bottom)
            peak = max(values) if values and max(values) > 0 else 1
            slot = width / count
            bar_w = max(self.px(4), min(self.px(44), slot * 0.62))
            soft = self.blend_hex(color, bg, 0.5)
            longest = max((len(str(label)) for label in labels), default=1) if labels else 1
            every = max(1, math.ceil(count * self.px(10 + 7 * longest) / max(1, width)))
            show_values = count <= 16
            baseline = top + plot
            canvas.create_line(0, baseline, width, baseline, fill=COLORS["line"])
            for index, value in enumerate(values):
                cx = slot * index + slot / 2
                bar_h = plot * value / peak
                fill = color if highlight is None or index == highlight else soft
                if value > 0:
                    self.rounded_bar(canvas, cx - bar_w / 2, baseline - max(self.px(2), bar_h), cx + bar_w / 2, baseline, fill)
                    if show_values:
                        canvas.create_text(cx, baseline - bar_h - self.px(3), text=self.short_number(value), anchor="s", fill=COLORS["muted"], font=bold)
                # Label every Nth bar, always the highlighted one, and never a
                # neighbour close enough to collide with the highlighted label.
                near_highlight = highlight is not None and index != highlight and abs(index - highlight) < every
                if labels and (index == highlight or (index % every == 0 and not near_highlight)):
                    item = canvas.create_text(cx, baseline + self.px(5), text=labels[index], anchor="n", fill=COLORS["ink"] if index == highlight else COLORS["muted"], font=bold if index == highlight else small)
                    x0, _y0, x1, _y1 = canvas.bbox(item)
                    if x0 < 0:
                        canvas.move(item, -x0, 0)
                    elif x1 > width:
                        canvas.move(item, width - x1, 0)

            def index_at(x):
                return min(count - 1, max(0, int(x // slot)))

            def hover(event):
                canvas.delete("tip")
                if not tips:
                    return
                index = index_at(event.x)
                cx = slot * index + slot / 2
                text = canvas.create_text(0, 0, text=tips[index], anchor="n", fill=COLORS["white"], font=bold, tags="tip")
                x0, y0, x1, y1 = canvas.bbox(text)
                half = (x1 - x0) / 2 + self.px(8)
                cx = min(max(cx, half), width - half)
                canvas.coords(text, cx, self.px(4))
                x0, y0, x1, y1 = canvas.bbox(text)
                pad = self.px(6)
                box = canvas.create_rectangle(x0 - pad, y0 - self.px(3), x1 + pad, y1 + self.px(3), fill=COLORS["rail"], outline="", tags="tip")
                canvas.tag_raise(text, box)

            canvas.bind("<Motion>", hover)
            canvas.bind("<Leave>", lambda _event: canvas.delete("tip"))
            if on_click:
                canvas.configure(cursor="hand2")
                canvas.bind("<Button-1>", lambda event: on_click(index_at(event.x)))

        return self.chart_canvas(parent, height, draw, bg)

    def stacked_bar(self, parent, segments, height=28, bg=None):
        total = sum(value for _label, value, _color in segments)

        def draw(canvas, width, h):
            canvas.create_rectangle(0, 0, width, h, fill=COLORS["line"], outline="")
            if not total:
                return
            x = 0
            for _label, value, color in segments:
                if value <= 0:
                    continue
                span = width * value / total
                canvas.create_rectangle(x, 0, x + span, h, fill=color, outline="")
                if span > self.px(34):
                    canvas.create_text(x + span / 2, h / 2, text=str(value), fill=self.on_color(color), font=self.font("Segoe UI Semibold", 10))
                x += span

        return self.chart_canvas(parent, height, draw, bg)

    def chart_legend(self, parent, items, bg=None):
        bg = bg or COLORS["surface"]
        row = tk.Frame(parent, bg=bg)
        for label, color in items:
            tk.Frame(row, bg=color, width=self.px(10), height=self.px(10)).pack(side="left", padx=(0, self.px(6)))
            tk.Label(row, text=label, bg=bg, fg=COLORS["muted"], font=self.font("Segoe UI", 10)).pack(side="left", padx=(0, self.px(14)))
        return row

    def meter(self, parent, fraction, color, height=10, bg=None, track=None):
        fraction = clamp(fraction, 0, 1)
        if track is None:
            # Higher contrast makes the line colour loud enough that an empty
            # track read as a full bar; keep the track a quiet step off the
            # card there.
            track = COLORS["line"]
            if self.accessibility.get("high_contrast"):
                track = self.blend_hex(bg or COLORS["surface"], COLORS["ink"], 0.16)

        def draw(canvas, width, h):
            # A rounded track and fill, like the phone's progress bars.
            self.rounded_bar(canvas, 0, 0, width, h, track, radius=h / 2)
            if fraction > 0:
                self.rounded_bar(canvas, 0, 0, max(h, width * fraction), h, color, radius=h / 2)

        return self.chart_canvas(parent, height, draw, bg)

    def meter_rows(self, parent, rows, bg=None):
        """Label | bar | note rows; rows are (label, value, maximum, color, note)."""
        bg = bg or COLORS["surface"]
        table = tk.Frame(parent, bg=bg)
        table.columnconfigure(1, weight=1)
        for index, (label, value, maximum, color, note) in enumerate(rows):
            tk.Label(table, text=label, bg=bg, fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 11), anchor="w").grid(row=index, column=0, sticky="w", padx=(0, self.px(12)), pady=self.px(5))
            self.meter(table, 0 if maximum <= 0 else value / maximum, color, 12, bg).grid(row=index, column=1, sticky="ew")
            tk.Label(table, text=note, bg=bg, fg=COLORS["muted"], font=self.font("Segoe UI", 10), anchor="e").grid(row=index, column=2, sticky="e", padx=(self.px(12), 0))
        return table

    def panel_row(self, parent, count, per_row=None):
        """A row of plain surface panels that stacks for large text."""
        per_row = per_row or count
        if self.accessibility_multiplier() > 1.1:
            per_row = min(per_row, 2 if count >= 4 else 1)
        row = tk.Frame(parent, bg=COLORS["bg"])
        row.pack(fill="x", padx=(0, 8), pady=(0, self.px(16)))
        cells = []
        for _index in range(count):
            cell = tk.Frame(row, bg=COLORS["surface"], padx=self.px(22), pady=self.px(20))
            self.round_tk_panel(cell)
            cells.append(cell)
        # Four panels in a row need room; on a narrow window they go two by
        # two, as the phone stacks its cards, instead of cutting off "Level 13".
        self.reflow_grid(row, cells, per_row, min(per_row, 2), self.px(230), f"panels{count}")
        return cells

    @staticmethod
    def even_padx(column, columns, gap):
        """Grid padding that splits each gap between the two cells beside
        it, so cells in `uniform` columns come out the same width. Putting
        the whole gap on one side made that cell narrower than the others
        (Today's stat cards were 343 / 327 / 327 / 327 px): grid counts the
        padding as part of the column, and uniform columns share out the
        whole width equally."""
        if columns <= 1:
            return (0, 0)
        return (round(gap * column / columns), round(gap * (columns - 1 - column) / columns))

    def reflow_grid(self, container, cells, wide, narrow, min_cell, uniform):
        """Lay cells out `wide` per row, or `narrow` per row while the
        container is too thin for each cell to get min_cell pixels; re-laid
        only when the window crosses that width."""
        gap = self.card_gap()
        state = {"per_row": None}

        def place(per_row):
            if per_row == state["per_row"]:
                return
            state["per_row"] = per_row
            for c in range(max(wide, narrow)):
                container.columnconfigure(c, weight=0, uniform="", minsize=0)
            for index, cell in enumerate(cells):
                r, c = divmod(index, per_row)
                cell.grid(row=r, column=c, sticky="nsew", padx=self.even_padx(c, per_row, gap), pady=(0 if r == 0 else gap, 0))
            for c in range(per_row):
                container.columnconfigure(c, weight=1, uniform=f"{uniform}-{per_row}")

        def fit(event=None):
            width = event.width if event is not None else container.winfo_width()
            if width <= 1:
                return
            place(wide if width >= wide * min_cell + (wide - 1) * gap else narrow)

        width = getattr(self, "content", None) and self.content.winfo_width()
        place(narrow if width and width > 1 and width < wide * min_cell + (wide - 1) * gap else wide)
        if narrow != wide:
            container.bind("<Configure>", fit, add="+")

    def panel_title(self, panel, title, subtitle=None):
        tk.Label(panel, text=title, bg=panel.cget("bg"), fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 15), anchor="w").pack(fill="x")
        if subtitle:
            tk.Label(panel, text=subtitle, bg=panel.cget("bg"), fg=COLORS["muted"], font=self.font("Segoe UI", 10), wraplength=self.px(600), justify="left").pack(anchor="w", pady=(self.px(self.TITLE_GAP), 0))
        tk.Frame(panel, bg=panel.cget("bg"), height=self.px(12)).pack(fill="x")

    # ------------------------------------------------------------------
    # Dashboard: today's path, a fun progress strip, modes, next badge
    # ------------------------------------------------------------------
    def view_dashboard(self):
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        path = tk.Frame(page.inner, bg=COLORS["surface"], padx=self.px(26), pady=self.px(22))
        path.pack(fill="x", padx=(0, 8), pady=(0, self.card_gap()))
        self.render_today_path(path)
        self.render_progress_strip(page.inner)
        self.render_study_modes(page.inner)
        self.render_next_badge(page.inner)

    def greeting(self):
        hour = datetime.now().hour
        return "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"

    def best_next_action(self):
        due = self.store.due_cards()
        weak = self.store.weak_cards()
        if due:
            return "Start today's review", f"{len(due)} card{'s' if len(due) != 1 else ''} are ready for you." if len(due) != 1 else "1 card is ready for you.", lambda: self.show_view("review"), COLORS["primary"]
        if weak:
            return "Strengthen shaky cards", f"{len(weak)} card{'s' if len(weak) != 1 else ''} could use a confidence pass.", lambda: self.start_review("weak"), COLORS["pink"]
        if not self.store.captures:
            return "Add something to learn", "Paste notes or type questions and answers to build your first set.", lambda: self.show_view("capture"), COLORS["orange"]
        return "Try a quick quiz", "Everything is up to date. A short quiz keeps recall fresh.", lambda: self.show_view("quiz"), COLORS["green"]

    def render_today_path(self, box):
        for child in box.winfo_children():
            child.destroy()
        box._mp_corners = None
        # The day's first panel is the logo's pine tile (with its amber dot
        # by the greeting), so Today opens on something with colour instead
        # of one more paper card.
        bg = COLORS["hero"]
        box.configure(bg=bg)
        self.round_tk_panel(box)
        ink, muted = COLORS["hero_ink"], COLORS["hero_muted"]
        today = plan_for_today(self.store)
        head = tk.Frame(box, bg=bg)
        head.pack(fill="x")
        head.columnconfigure(0, weight=1)
        text = tk.Frame(head, bg=bg)
        text.grid(row=0, column=0, sticky="nsew")
        self.hero_eyebrow(text, self.greeting(), bg, dot=True).pack(fill="x")
        buttons = tk.Frame(head, bg=bg)
        buttons.grid(row=0, column=1, sticky="ne", padx=(self.px(16), 0))

        if not today:
            title, body, action, _color = self.best_next_action()
            tk.Label(text, text=title, bg=bg, fg=ink, font=self.font("Segoe UI Bold", 22), anchor="w").pack(fill="x", pady=(self.px(2), 0))
            tk.Label(text, text=body, bg=bg, fg=muted, font=self.font("Segoe UI", 12), wraplength=self.px(620), justify="left").pack(anchor="w", pady=(self.px(6), 0))
            self.hero_button(buttons, title, action).pack(fill="x")
            self.hero_button(buttons, "Make a study plan", lambda: self.show_view("plan"), soft=True).pack(fill="x", pady=(self.px(8), 0))
            return

        if today["finished"]:
            tk.Label(text, text="You finished your plan", bg=bg, fg=ink, font=self.font("Segoe UI Bold", 22), anchor="w").pack(fill="x", pady=(self.px(4), 0))
            tk.Label(text, text=f"{today['title']}. Make a new plan to keep the momentum going, or just keep reviewing what's due.", bg=bg, fg=muted, font=self.font("Segoe UI", 12), wraplength=self.px(620), justify="left").pack(anchor="w", pady=(self.px(6), 0))
            self.hero_button(buttons, "Make a new plan", lambda: self.show_view("plan")).pack(fill="x")
            self.hero_button(buttons, "Review due cards", lambda: self.show_view("review"), soft=True).pack(fill="x", pady=(self.px(8), 0))
            return

        steps = self.store.plan_day_steps(today["steps"])
        done = {index for index in self.store.plan_steps_done() if index < len(steps)}
        remaining = [index for index in range(len(steps)) if index not in done]
        heading = "Your plan is done for today" if not remaining else "Your study plan for today"
        tk.Label(text, text=heading, bg=bg, fg=ink, font=self.font("Segoe UI Bold", 22), anchor="w").pack(fill="x", pady=(self.px(4), 0))
        tk.Label(text, text=today["title"], bg=bg, fg=muted, font=self.font("Segoe UI", 12), wraplength=self.px(620), justify="left").pack(anchor="w", pady=(self.px(4), 0))
        if remaining:
            step = steps[remaining[0]]
            self.hero_button(buttons, f"Continue: {step['title']}", lambda s=step: self.start_plan_step(s)).pack(fill="x")
        else:
            self.hero_button(buttons, "Keep going: quick quiz", lambda: self.show_view("quiz")).pack(fill="x")
        self.hero_button(buttons, "Edit plan", lambda: self.show_view("plan"), soft=True).pack(fill="x", pady=(self.px(8), 0))

        progress_row = tk.Frame(box, bg=bg)
        progress_row.pack(fill="x", pady=(self.px(16), self.px(12)))
        progress_row.columnconfigure(0, weight=1)
        self.meter(progress_row, len(done) / max(1, len(steps)), COLORS["dot"], 10, bg, track=COLORS["hero_soft"]).grid(row=0, column=0, sticky="ew")
        tk.Label(progress_row, text=f"{len(done)} of {len(steps)} steps", bg=bg, fg=muted, font=self.font("Segoe UI Semibold", 10)).grid(row=0, column=1, padx=(self.px(12), 0))

        @self.smooth
        def toggle(index):
            now_done = self.store.toggle_plan_step(index, steps=steps)
            if now_done and len(self.store.plan_steps_done()) >= len(steps):
                self.toast_message("Plan done for today. Nice work! \U0001F389")
            self.render_today_path(box)
            self.fit_wrap_tree(box)

        for index, step in enumerate(steps):
            self.plan_step_row(box, index, step, index in done, toggle, on_hero=True)
        tk.Label(box, text="Tick each step when you finish it.", bg=bg, fg=muted, font=self.font("Segoe UI", 10)).pack(anchor="w", pady=(self.px(2), 0))

    def hero_eyebrow(self, parent, text, bg, dot=False):
        """A short line over a hero title. Only Today's greeting gets the
        logo's amber dot, so it stays a brand mark rather than a bullet."""
        row = tk.Frame(parent, bg=bg)
        if dot:
            size = self.px(9)
            mark = tk.Canvas(row, width=size, height=size, bg=bg, highlightthickness=0, bd=0)
            if not self.draw_antialiased_shape(mark, size, size, COLORS["dot"], shape="oval"):
                mark.create_oval(0, 0, size - 1, size - 1, fill=COLORS["dot"], outline="")
            mark.pack(side="left", padx=(0, self.px(8)))
        tk.Label(row, text=text, bg=bg, fg=COLORS["hero_muted"], font=self.font("Segoe UI Semibold", 12), anchor="w").pack(side="left")
        return row

    def hero_button(self, parent, text, command, soft=False):
        """A button on the pine hero: paper for the main action, light pine
        for the second."""
        button = ttk.Button(parent, text=text, command=command, style="HeroSoft.TButton" if soft else "Hero.TButton", cursor="hand2")
        button.bind("<Return>", lambda _event: button.invoke(), add="+")
        self.add_tooltip(button, self.action_hint(text))
        return button

    def plan_step_row(self, parent, index, step, done, on_toggle, on_hero=False):
        bg = COLORS["hero_step"] if on_hero else COLORS["alt"]
        ink = COLORS["hero_ink"] if on_hero else COLORS["ink"]
        muted = COLORS["hero_muted"] if on_hero else COLORS["muted"]
        row = tk.Frame(parent, bg=bg, padx=self.px(14), pady=self.px(10))
        row.pack(fill="x", pady=(0, self.px(8)))
        if on_hero:
            self.round_tk_panel(row, radius=self.px(10))
        mark = tk.Label(
            row,
            text="\u2713" if done else str(index + 1),
            width=3,
            bg=(COLORS["dot"] if on_hero else COLORS["primary"]) if done else COLORS["surface"],
            fg=(COLORS["on_light"] if on_hero else self.on_color(COLORS["primary"])) if done else COLORS["primary"],
            font=self.font("Segoe UI Semibold", 12),
            cursor="hand2",
            pady=self.px(4),
        )
        mark.pack(side="left", padx=(0, self.px(14)))
        self.keyboard_link(mark, lambda _event: on_toggle(index))
        self.add_tooltip(mark, "Mark as not done yet." if done else "Tick this step as done.")
        action = "Rest" if step.get("view") == "break" else "Start"
        start = ttk.Button(row, text=action, style="Hero.TButton" if on_hero else "TButton", cursor="hand2", command=lambda s=step: self.start_plan_step(s))
        start.pack(side="right", padx=(self.px(12), 0))
        self.text_stack(row, [
            (step["title"], self.font("Segoe UI Semibold", 13), muted if done else ink),
            (f"~{step['minutes']} min", self.font("Segoe UI", 10), muted),
        ], bg=bg).pack(side="left", fill="x", expand=True)
        return row

    def render_progress_strip(self, parent):
        streak = self.store.current_streak()
        best = max(streak, progress.best_streak(self.store.activity))
        today = self.store.today_count()
        goal = self.store.daily_goal
        level = progress.level_info(self.store.practiced)
        week = progress.daily_series(self.store.activity, 7)
        streak_panel, goal_panel, level_panel, week_panel = self.panel_row(parent, 4)

        tk.Label(streak_panel, text=f" {streak}", image=self.line_icon_flush_left("flame", self.px(34), COLORS["warm_text"]) or "", compound="left", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Bold", 28), anchor="w", padx=0).pack(fill="x")
        tk.Label(streak_panel, text="day in a row" if streak == 1 else "days in a row", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 13), anchor="w").pack(fill="x")
        message = "Practice today to start one." if streak == 0 else ("Practice today to keep it going." if today == 0 else "Kept alive today.")
        tk.Label(streak_panel, text=f"{message} Best: {best} day{'s' if best != 1 else ''}." if best else message, bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11), wraplength=self.px(220), justify="left").pack(anchor="w", pady=(self.px(8), 0))

        tk.Label(goal_panel, text="Daily goal", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 15), anchor="w").pack(fill="x")
        ring = tk.Frame(goal_panel, bg=COLORS["surface"])
        ring.pack(anchor="w", pady=(self.px(6), 0))
        self.render_goal_ring(ring, today, goal, size=96, color=COLORS["primary"]).pack()
        left = max(0, goal - today)
        # In the ring's own frame, so the line sits centred under the ring.
        tk.Label(ring, text="Goal reached" if not left else f"{left} more to go", bg=COLORS["surface"], fg=COLORS["primary"] if not left else COLORS["muted"], font=self.font("Segoe UI Semibold", 10)).pack(pady=(self.px(6), 0))

        tk.Label(level_panel, text=f"Level {level['level']}", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Bold", 26), anchor="w").pack(fill="x")
        tk.Label(level_panel, text=f"{level['xp']} / {level['need']} XP", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10), anchor="w").pack(fill="x", pady=(self.px(2), self.px(8)))
        self.meter(level_panel, level["pct"], COLORS["primary"], 10).pack(fill="x")
        tk.Label(level_panel, text=f"+{progress.XP_PER_REVIEW} XP for every review.", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11), wraplength=self.px(220), justify="left").pack(anchor="w", pady=(self.px(8), 0))

        total = sum(count for _day, count in week)
        tk.Label(week_panel, text="This week", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 15), anchor="w").pack(fill="x")
        tk.Label(week_panel, text=f"{total} review{'s' if total != 1 else ''} in 7 days", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11), anchor="w").pack(fill="x", pady=(self.px(self.TITLE_GAP), 0))
        chart = self.bar_chart(
            week_panel,
            [count for _day, count in week],
            [day.strftime("%a")[:2] for day, _count in week],
            COLORS["primary"],
            height=108,
            highlight=len(week) - 1,
            tips=[f"{day.strftime('%a %d %b')}: {count}" for day, count in week],
            on_click=lambda _index: self.show_view("stats"),
        )
        chart.pack(fill="x", pady=(self.px(6), 0))

    def study_modes(self):
        persona_key = self.store.onboarding.get("persona") or "general"
        quick = ("focus", "Quick 10", "Ten focused minutes on whatever matters most right now.", self.quick_session, COLORS["primary"])
        modes = {
            "student": ("Picked for studying", [
                quick,
                ("study", "Deep study", "A full hour: review, new cards, drills, and a self-test.", lambda: self.open_plan_preset(60, "Long-term retention"), COLORS["violet"]),
                ("testing", "Exam cram", "45 minutes aimed at the test: weak cards first.", lambda: self.open_plan_preset(45, "Cram"), COLORS["pink"]),
                ("capture", "Add notes", "Turn today's notes into cards.", lambda: self.show_view("capture"), COLORS["orange"]),
            ]),
            "everyday": ("Picked for everyday memory", [
                ("elder", "Gentle review", "People, routines, and places at a calm pace.", lambda: self.show_view("elder"), COLORS["cyan"]),
                ("games", "Daily puzzles", "Short, friendly memory games.", lambda: self.show_view("games"), COLORS["pink"]),
                quick,
                ("talkback", "Talk-back study", "Hear each question, answer out loud, and move on.", lambda: self.show_view("talkback"), COLORS["green"]),
            ]),
            "caregiver": ("Picked for caregivers", [
                ("decks", "Add a memory card", "A person, routine, place, or reminder in plain words.", lambda: self.show_view("elder"), COLORS["cyan"]),
                ("review", "Practice together", "Sit together for a short review.", lambda: self.show_view("review"), COLORS["primary"]),
                ("capture", "Photos and voices", "Open a card in Library and add a familiar photo or recording.", lambda: self.show_view("library"), COLORS["orange"]),
                ("stats", "Check progress", "See how practice is going this week.", lambda: self.show_view("stats"), COLORS["green"]),
            ]),
            "general": ("Pick a way to practice", [
                quick,
                ("tools", "Try a technique", "Memory palaces, stories, peg lists and more.", lambda: self.show_view("tools"), COLORS["violet"]),
                ("games", "Play a puzzle", "A quick recall game for a warm-up or break.", lambda: self.show_view("games"), COLORS["pink"]),
                ("route", "Build a plan", "Tell MemoryPal your time and goal; get a path.", lambda: self.show_view("plan"), COLORS["green"]),
            ]),
        }
        return modes.get(persona_key, modes["general"])

    def render_study_modes(self, parent):
        _subtitle, modes = self.study_modes()
        head = tk.Frame(parent, bg=COLORS["bg"])
        head.pack(fill="x", padx=(0, 8), pady=(self.px(22) - self.card_gap(), self.px(10)))
        tk.Label(head, text="Study modes", bg=COLORS["bg"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 16)).pack(side="left")
        # Two short lists side by side, like the hub pages, rather than a
        # fourth row of same-size cards under the stat cards.
        columns = self.page_frame(parent)
        columns.pack(fill="x", padx=(0, 8), pady=(0, self.card_gap()))
        half = (len(modes) + 1) // 2
        lists = []
        for chunk in (modes[:half], modes[half:]):
            if chunk:
                rows = [(icon, title, body, "", action) for icon, title, body, action, _color in chunk]
                lists.append(self.link_list(columns, rows))
        # One list under the other on a narrow window, so each line has room.
        self.reflow_grid(columns, lists, len(lists), 1, self.px(420), "modes")

    def render_next_badge(self, parent):
        badges = progress.achievements(self.store)
        earned = [badge for badge in badges if badge["done"]]
        upcoming = next((badge for badge in badges if not badge["done"]), None)
        (panel,) = self.panel_row(parent, 1)
        card = self.hover_card(panel, command=lambda: self.show_view("stats"))
        card.columnconfigure(1, weight=1)
        award = self.line_icon("award", self.px(30), COLORS["flame"])
        if upcoming:
            if award is not None:
                mark = tk.Label(card, image=award, bg=COLORS["surface"], bd=0)
                mark.image = award
                # Centred on the whole block, like a list row's icon.
                mark.grid(row=0, column=0, rowspan=3, sticky="w", padx=(0, self.px(16)))
            self.text_stack(card, [
                (f"Next badge: {upcoming['title']}", self.font("Segoe UI Semibold", 14), COLORS["ink"]),
                (f"{upcoming['body']}  {upcoming['current']} / {upcoming['target']}", self.font("Segoe UI", 11), COLORS["muted"]),
            ]).grid(row=0, column=1, sticky="ew", pady=(0, self.px(8)))
            self.meter(card, upcoming["current"] / upcoming["target"], COLORS["primary"], 10).grid(row=2, column=1, sticky="ew")
        else:
            tk.Label(card, text="Every badge earned", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 14)).grid(row=0, column=1, sticky="w")
        # A plain count and a link; the row of emoji that used to sit here
        # looked pasted in next to the app's own line icons.
        self.text_stack(card, [
            (f"{len(earned)} of {len(badges)}", self.font("Segoe UI Semibold", 16), COLORS["ink"]),
            ("badges \u00b7 see all", self.font("Segoe UI Semibold", 10), COLORS["primary"]),
        ], align="e").grid(row=0, column=2, rowspan=3, sticky="e", padx=(self.px(24), 0))

    def quick_session(self):
        """Quick 10: due cards first, then shaky ones; a fast quiz when there are none."""
        if self.review_queue("quick", self.deck_filter):
            self.start_review("quick")
        else:
            self.quiz_mode = "choices"
            self.view_drafts["quiz"] = {}
            self.toast_message("Quick 10: nothing due, so here's a fast quiz.")
            self.show_view("quiz")

    def read_aloud_review(self):
        if not self.accessibility.get("read_aloud"):
            self.update_accessibility_preference("read_aloud", True, rebuild=False)
            self.toast_message("Read aloud is on. Turn it off any time in Settings.")
        self.show_view("review")

    def open_plan_preset(self, minutes, goal_label):
        draft = dict(self.view_drafts.get("plan") or {})
        draft.update({"unit": "minutes", "amount": str(minutes), "goal_label": goal_label})
        draft.setdefault("deck", "All decks")
        draft.setdefault("habits", [])
        self.view_drafts["plan"] = draft
        self.show_view("plan")

    def render_goal_ring(self, parent, done, goal, size=132, color=None):
        color = color or COLORS["primary"]
        pixel_size = self.px(size)
        canvas = tk.Canvas(parent, width=pixel_size, height=pixel_size, bg=COLORS["surface"], highlightthickness=0)
        pct = 0 if goal <= 0 else clamp(done / goal, 0, 1)
        pad = self.px(10)
        stroke = self.px(10)
        if not self.draw_antialiased_ring(canvas, pixel_size, COLORS["line"], color, pct, stroke):
            box = pixel_size - pad
            canvas.create_oval(pad, pad, box, box, outline=COLORS["line"], width=stroke)
            if pct > 0:
                canvas.create_arc(pad, pad, box, box, start=90, extent=-360 * pct, style="arc", outline=color, width=stroke)
        self.create_centered_canvas_text(canvas, pixel_size / 2, pixel_size / 2 - self.px(6), text=str(done), fill=COLORS["ink"], font=self.font("Segoe UI Bold", 22))
        # The small ring has room for "of 15" but not "of 15 goal".
        caption = f"of {goal}" if size < 120 else f"of {goal} goal"
        self.create_centered_canvas_text(canvas, pixel_size / 2, pixel_size / 2 + self.px(16), text=caption, fill=COLORS["muted"], font=self.font("Segoe UI", 10))
        return canvas

    def render_heatmap(self, parent, weeks=18):
        columns = self.store.heatmap_weeks(weeks)
        wrap = tk.Frame(parent, bg=COLORS["surface"])
        wrap.pack(anchor="w", pady=(4, 0))
        cell = self.px(14)
        gap = self.px(3)
        levels = {0: "heat_0", 1: "heat_1", 2: "heat_2", 3: "heat_3", 4: "heat_4"}

        def level_for(count):
            if count <= 0:
                return 0
            if count < 3:
                return 1
            if count < 6:
                return 2
            if count < 12:
                return 3
            return 4

        canvas = tk.Canvas(wrap, width=len(columns) * (cell + gap), height=7 * (cell + gap), bg=COLORS["surface"], highlightthickness=0)
        canvas.pack()
        for col_index, column in enumerate(columns):
            for row_index, (iso_day, count) in enumerate(column):
                x0 = col_index * (cell + gap)
                y0 = row_index * (cell + gap)
                color = COLORS["surface"] if count < 0 else COLORS[levels[level_for(count)]]
                rect = canvas.create_rectangle(x0, y0, x0 + cell, y0 + cell, fill=color, outline="")
                if count >= 0:
                    label = f"{iso_day}: {count} review{'s' if count != 1 else ''}"
                    canvas.tag_bind(rect, "<Enter>", lambda _event, text=label: self.toast_message(text))
        legend = tk.Frame(parent, bg=COLORS["surface"])
        legend.pack(anchor="w", pady=(self.px(8), 0))
        tk.Label(legend, text="Less", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 9)).pack(side="left")
        for level in range(5):
            tk.Frame(legend, bg=COLORS[levels[level]], width=self.px(12), height=self.px(12)).pack(side="left", padx=self.px(3))
        tk.Label(legend, text="More", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 9)).pack(side="left")

    # ------------------------------------------------------------------
    # Stats: every number with a picture
    # ------------------------------------------------------------------
    def view_stats(self):
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        store = self.store
        streak = store.current_streak()
        best = max(streak, progress.best_streak(store.activity))
        today = store.today_count()
        level = progress.level_info(store.practiced)
        mastery, mastered, learning = self.mastery_summary()

        streak_panel, level_panel, goal_panel, mastery_panel = self.panel_row(page.inner, 4)
        tk.Label(streak_panel, text=f" {streak}", image=self.line_icon_flush_left("flame", self.px(34), COLORS["warm_text"]) or "", compound="left", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Bold", 28), anchor="w", padx=0).pack(fill="x")
        tk.Label(streak_panel, text=f"current streak  \u2022  best {best}", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 11), anchor="w").pack(fill="x")
        tk.Label(level_panel, text=f"Level {level['level']}", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Bold", 26), anchor="w").pack(fill="x")
        tk.Label(level_panel, text=f"{level['xp']} / {level['need']} XP  \u2022  {store.practiced} reviews", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11), anchor="w").pack(fill="x", pady=(self.px(2), self.px(8)))
        self.meter(level_panel, level["pct"], COLORS["primary"], 10).pack(fill="x")
        goal_head = tk.Frame(goal_panel, bg=COLORS["surface"])
        goal_head.pack(fill="x")
        tk.Label(goal_head, text="Today's goal", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 13)).pack(side="left")
        change = tk.Label(goal_head, text="Change", bg=COLORS["surface"], fg=COLORS["primary"], font=self.font("Segoe UI Semibold", 10), cursor="hand2")
        change.pack(side="right")
        self.keyboard_link(change, lambda _event: self.edit_daily_goal())
        self.render_goal_ring(goal_panel, today, store.daily_goal, size=96, color=COLORS["primary"]).pack(anchor="w", pady=(self.px(6), 0))
        tk.Label(mastery_panel, text=f"{mastery}%", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Bold", 30), anchor="w").pack(fill="x")
        tk.Label(mastery_panel, text=f"mastered  \u2022  {mastered} of {len(store.cards)} cards", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11), anchor="w").pack(fill="x", pady=(self.px(2), self.px(8)))
        self.meter(mastery_panel, mastery / 100, COLORS["primary"], 10).pack(fill="x")

        (month_panel,) = self.panel_row(page.inner, 1)
        month = progress.daily_series(store.activity, 30)
        month_total = sum(count for _day, count in month)
        active = [count for _day, count in month if count > 0]
        self.panel_title(month_panel, "Last 30 days", f"{month_total} reviews on {len(active)} days" + (f"  \u2022  about {round(month_total / len(active))} on a day you practice" if active else "  \u2022  your practice will show up here"))
        self.bar_chart(
            month_panel, [count for _day, count in month], [day.strftime("%d %b").lstrip("0") for day, _count in month], COLORS["primary"],
            height=170, highlight=len(month) - 1, tips=[f"{day.strftime('%a %d %b')}: {count} review{'s' if count != 1 else ''}" for day, count in month],
        ).pack(fill="x")

        forecast_panel, maturity_panel = self.panel_row(page.inner, 2)
        forecast = progress.due_forecast(store.cards, 14)
        tomorrow = forecast[1][1] if len(forecast) > 1 else 0
        self.panel_title(forecast_panel, "Coming up", f"Cards due over the next two weeks  \u2022  {tomorrow} tomorrow")
        self.bar_chart(
            forecast_panel, [count for _day, count in forecast], ["Today" if index == 0 else day.strftime("%a")[:2] for index, (day, _count) in enumerate(forecast)], COLORS["primary"],
            height=150, highlight=0, tips=[f"{'Today (incl. overdue)' if index == 0 else day.strftime('%a %d %b')}: {count} due" for index, (day, count) in enumerate(forecast)],
        ).pack(fill="x")
        groups = progress.maturity_breakdown(store.cards)
        # One hue, light to full pine: maturity is an order, not four kinds.
        ramp = [self.blend_hex(COLORS["primary"], COLORS["surface"], share) for share in (0.72, 0.48, 0.24, 0.0)]
        segments = [("New", groups["new"], ramp[0]), ("Learning", groups["learning"], ramp[1]), ("Young", groups["young"], ramp[2]), ("Mature", groups["mature"], ramp[3])]
        self.panel_title(maturity_panel, "Card maturity", "Mature cards come back 3+ weeks apart.")
        self.stacked_bar(maturity_panel, segments, height=30).pack(fill="x", pady=(self.px(8), self.px(12)))
        self.chart_legend(maturity_panel, [(f"{label} {value}", color) for label, value, color in segments]).pack(anchor="w")

        answers_panel, rhythm_panel = self.panel_row(page.inner, 2)
        mix = progress.rating_mix(store.cards)
        answered = sum(mix.values())
        self.panel_title(answers_panel, "How your answers went", "Each card's most recent result.")
        if answered:
            colors = {"Again": COLORS["pink"], "Hard": COLORS["orange"], "Good": COLORS["primary"], "Easy": COLORS["green"]}
            rows = [(self.rating_label(name), value, answered, colors[name], f"{round(value / answered * 100)}%") for name, value in mix.items()]
            self.meter_rows(answers_panel, rows).pack(fill="x")
        else:
            tk.Label(answers_panel, text="Review a few cards to see this.", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11)).pack(anchor="w")
        rhythm = progress.weekday_rhythm(store.activity)
        busiest = max(rhythm, key=lambda item: item[1])
        self.panel_title(rhythm_panel, "Your weekly rhythm", f"Average reviews by weekday (last 12 weeks)" + (f"  \u2022  busiest: {busiest[0]}" if busiest[1] > 0 else ""))
        self.bar_chart(
            rhythm_panel, [round(value, 1) for _day, value in rhythm], [name for name, _value in rhythm], COLORS["cyan"],
            height=150, highlight=date.today().weekday(), tips=[f"{name}: {value:.1f} a day" for name, value in rhythm],
        ).pack(fill="x")

        (heat_panel,) = self.panel_row(page.inner, 1)
        self.panel_title(heat_panel, "Activity calendar", "Each square is one day. Darker squares mean more reviews.")
        self.render_heatmap(heat_panel)

        (deck_panel,) = self.panel_row(page.inner, 1)
        summary = store.deck_summary()
        self.panel_title(deck_panel, "Sets", "How much of each set you know well.")
        if summary:
            palette = [COLORS["primary"], COLORS["green"], COLORS["orange"], COLORS["violet"], COLORS["pink"], COLORS["cyan"]]
            rows = [(deck, info["mastery"], 100, palette[index % len(palette)], f"{info['mastery']}%  \u2022  {info['due']} due  \u2022  {info['total']} cards") for index, (deck, info) in enumerate(summary.items())]
            self.meter_rows(deck_panel, rows).pack(fill="x")
        else:
            tk.Label(deck_panel, text="Add cards to see per-deck stats.", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11)).pack(anchor="w")

        badges = progress.achievements(store)
        earned = sum(1 for badge in badges if badge["done"])
        head = tk.Frame(page.inner, bg=COLORS["bg"])
        head.pack(fill="x", padx=(0, 8), pady=(self.px(4), self.px(10)))
        tk.Label(head, text="Achievements", bg=COLORS["bg"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 16)).pack(side="left")
        tk.Label(head, text=f"{earned} of {len(badges)} earned", bg=COLORS["bg"], fg=COLORS["muted"], font=self.font("Segoe UI", 10)).pack(side="left", padx=(self.px(12), 0), pady=(self.px(4), 0))
        per_row = 4
        for start in range(0, len(badges), per_row):
            chunk = badges[start:start + per_row]
            panels = self.panel_row(page.inner, per_row)
            for panel, badge in zip(panels, chunk):
                done = badge["done"]
                panel.configure(bg=COLORS["surface"] if done else COLORS["alt"])
                bg = panel.cget("bg")
                top = tk.Frame(panel, bg=bg)
                top.pack(fill="x")
                tk.Label(top, text=badge["icon"], bg=bg, font=self.font("Segoe UI Emoji", 20)).pack(side="left")
                if done:
                    tk.Label(top, text="Earned", bg=COLORS["good_bg"], fg=COLORS["good_fg"], font=self.font("Segoe UI Semibold", 9), padx=self.px(8), pady=self.px(2)).pack(side="right")
                tk.Label(panel, text=badge["title"], bg=bg, fg=COLORS["ink"] if done else COLORS["muted"], font=self.font("Segoe UI Semibold", 12), anchor="w").pack(fill="x", pady=(self.px(6), 0))
                tk.Label(panel, text=badge["body"], bg=bg, fg=COLORS["muted"], font=self.font("Segoe UI", 10), wraplength=self.px(220), justify="left").pack(anchor="w")
                if not done:
                    tk.Label(panel, text=f"{badge['current']} / {badge['target']}", bg=bg, fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 9), anchor="w").pack(fill="x", pady=(self.px(6), self.px(4)))
                    self.meter(panel, badge["current"] / badge["target"], COLORS["orange"], 6, bg).pack(fill="x")
            for panel in panels[len(chunk):]:
                panel.configure(bg=COLORS["bg"])

    def new_set_dialog(self):
        name = self.dialog_text("New set", "Name your set. Every card you add to it goes into this set.")
        if name is None:
            return
        name = setbuilder.clean_set_name(name)
        if not name:
            return
        self.start_new_set(name)

    def rename_set_dialog(self, deck):
        new_name = self.dialog_text("Rename set", f"New name for \"{deck}\". Every card in it moves to the new name.", initial=deck)
        if new_name is None:
            return
        new_name = setbuilder.clean_set_name(new_name)
        if not new_name or new_name == deck:
            return
        if new_name in self.store.decks() and not self.dialog_confirm("Merge sets?", f"You already have a set called \"{new_name}\". Move the cards from \"{deck}\" into it?", "Merge sets"):
            return
        moved = self.store.rename_deck(deck, new_name)
        if self.deck_filter == deck:
            self.deck_filter = new_name
        self.toast_message(f"Renamed to {new_name} ({moved} card{'s' if moved != 1 else ''}).")
        self.show_view("decks")

    def view_decks(self):
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        summary = self.store.deck_summary()
        toolbar = self.page_frame(page.inner)
        toolbar.pack(fill="x", padx=(0, self.px(8)), pady=(0, self.px(12)))
        ttk.Button(toolbar, text="New set", style="Primary.TButton", cursor="hand2", command=self.new_set_dialog).pack(side="left")
        make_ai = ttk.Button(toolbar, text="Make with AI", cursor="hand2", command=lambda: self.open_ai_builder())
        make_ai.pack(side="left", padx=(self.px(10), 0))
        self.add_tooltip(make_ai, "Make study notes or practice questions from your notes, a PDF or a picture.")
        if self.deck_filter:
            banner = self.card(page.inner, "AltCard.TFrame", 16)
            banner.pack(fill="x", padx=(0, 8), pady=(0, 16))
            ttk.Label(banner, text=f"Showing only {self.deck_filter}", style="AltH2.TLabel").pack(side="left")
            ttk.Button(banner, text="Clear filter", command=self.clear_deck_filter).pack(side="right")
        if not summary:
            empty = self.card(page.inner)
            empty.pack(fill="x", padx=(0, 8))
            ttk.Label(empty, text="No sets yet", style="H2.TLabel").pack(anchor="w")
            ttk.Label(empty, text="Make a set to hold your first cards.", style="CardMuted.TLabel").pack(anchor="w", pady=(6, 12))
            ttk.Button(empty, text="Make a study set", style="Primary.TButton", command=lambda: self.start_new_set()).pack(fill="x")
            return
        grid = self.page_frame(page.inner)
        grid.pack(fill="x", padx=(0, 8))
        for index, (deck, info) in enumerate(summary.items()):
            tile = self.hover_card(tk.Frame(grid, bg=COLORS["surface"], padx=self.px(22), pady=self.px(20)))
            tile.grid(row=index // 2, column=index % 2, sticky="nsew", padx=self.even_padx(index % 2, 2, self.card_gap()), pady=(0, self.card_gap()))
            grid.columnconfigure(index % 2, weight=1, uniform="decks")
            self.icon_badge(tile, "decks", 36, tone=set_tone(deck)).pack(anchor="w", pady=(0, self.px(10)))
            tk.Label(tile, text=deck, bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 16)).pack(anchor="w")
            # New cards count as "weak" in the summary; show them on their own.
            new = len([card for card in self.store.cards if (card.deck or "General") == deck and card.repetitions == 0])
            counts = [f"{info['total']} card{'s' if info['total'] != 1 else ''}", f"{info['due']} due" if info["due"] else "", f"{new} new" if new else "", f"{info['weak'] - new} need focus" if info["weak"] > new else ""]
            tk.Label(tile, text="  \u2022  ".join(part for part in counts if part), bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11)).pack(anchor="w", pady=(4, 4))
            details = self.store.deck_info(deck)
            notes_count = len(self.store.notes_for_deck(deck))
            extra = [part for part in (exam_countdown(details.exam_date), f"{notes_count} saved note{'s' if notes_count != 1 else ''}" if notes_count else "") if part]
            if details.about:
                self.fit_wrap(tk.Label(tile, text=details.about, bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI", 11), justify="left", anchor="w"), pady=(0, 2))
            if extra:
                tk.Label(tile, text="  \u2022  ".join(extra), bg=COLORS["surface"], fg=COLORS["primary"], font=self.font("Segoe UI Semibold", 11)).pack(anchor="w", pady=(0, 2))
            tk.Frame(tile, bg=COLORS["surface"], height=self.px(6)).pack(fill="x")
            # Each set's own tone on its badge, so the sets don't read as one
            # card repeated; the bar keeps the one accent colour.
            self.meter(tile, info["mastery"] / 100, COLORS["primary"], 8).pack(fill="x", pady=(0, 6))
            tk.Label(tile, text=f"{info['mastery']}% mastered", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 11)).pack(anchor="w", pady=(0, 12))
            actions = tk.Frame(tile, bg=COLORS["surface"])
            actions.pack(fill="x")
            # New set is the page's one main button; four green buttons in a
            # grid would compete with it and with each other.
            ttk.Button(actions, text="Study this set", cursor="hand2", command=lambda name=deck: self.study_deck(name)).pack(side="left", fill="x", expand=True, padx=(0, 8))
            ttk.Button(actions, text="Add cards", command=lambda name=deck: self.start_new_set(name)).pack(side="left", padx=(0, 8))
            # Make with AI sits in More: four buttons don't fit a half-width tile.
            menu = [("Make with AI", lambda name=deck: self.open_ai_builder(name)), ("Set details", lambda name=deck: self.set_details_dialog(name)), ("Rename", lambda name=deck: self.rename_set_dialog(name)), ("Open in Library", lambda name=deck: self.open_deck_library(name))]
            if notes_count:
                menu.append(("Saved notes", lambda name=deck: self.open_deck_library(name, "Captures")))
            menu += [("Quiz this set", lambda name=deck: self.quiz_set(name)), ("Puzzles with these cards", lambda name=deck: self.puzzle_set(name))]
            days_left = days_until(details.exam_date)
            if days_left and days_left > 0:
                menu.append(("Plan for the exam", lambda name=deck, days=days_left: self.plan_for_exam(name, days)))
            menu.append(("Delete set", lambda name=deck: self.delete_set_dialog(name)))
            more = self.cue_menu_button(actions, "More", menu, hint=f"Make with AI, details, notes, rename or delete {deck}.")
            more.pack(side="left")

    def set_details_dialog(self, deck):
        """About, exam date, and Make with AI's style and teacher's questions for one set (synced)."""
        info = self.store.deck_info(deck)
        top, content, actions = self.dialog_window(f"About {deck}", "Saved with the set and synced to your other devices.", width=620, resizable=True)
        fields = {}

        def field(label, name, value, lines=1, hint=""):
            tk.Label(content, text=label, bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10), anchor="w").pack(fill="x", pady=(self.px(8), self.px(4)))
            if lines == 1:
                widget = ttk.Entry(content)
                widget.insert(0, value or "")
            else:
                widget = self.text_box(content, height=lines, font_size=11)
                widget.insert("1.0", value or "")
            # Text boxes share the extra room when the window is made bigger.
            widget.pack(fill="x") if lines == 1 else widget.pack(fill="both", expand=True)
            if hint:
                self.fit_wrap(tk.Label(content, text=hint, bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 10), anchor="w", justify="left", wraplength=self.px(560)), pady=(self.px(4), 0))
            fields[name] = widget

        field("About (optional)", "about", info.about)
        field("Exam date (optional)", "exam_date", info.exam_date, hint="Year-month-day, for example 2026-12-05. The set shows a countdown and can plan up to it.")
        field("How should AI notes look? (optional)", "ai_style", info.ai_style)
        field("Questions your teacher has asked (optional, one per line)", "ai_examples", info.ai_examples, lines=4, hint="Make with AI writes new questions in the same style and level.")
        error = FormMessage(content, pady=(self.px(6), 0), text="", bg=COLORS["surface"], fg=COLORS["again_fg"], font=self.font("Segoe UI", 10), anchor="w")

        def value(name):
            widget = fields[name]
            return widget.get().strip() if isinstance(widget, ttk.Entry) else widget.get("1.0", "end").strip()

        def save():
            if value("exam_date") and not iso_day(value("exam_date")):
                error.configure(text="Type the exam date as year-month-day, for example 2026-12-05.")
                return
            self.store.set_deck_info(deck, **{name: value(name) for name in fields})
            top.destroy()
            self.toast_message(f"Saved the details for {deck}.")
            if self.current_view == "decks":
                self.show_view("decks")

        ttk.Button(actions, text="Cancel", command=top.destroy).grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        self.solid_button(actions, "Save", save).grid(row=0, column=1, sticky="ew")
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=2)
        self.present_dialog(top)
        top.bind("<Escape>", lambda _event: top.destroy())
        fields["about"].focus_set()
        top.wait_window()

    def delete_set_dialog(self, deck):
        count = len([card for card in self.store.cards if (card.deck or "General") == deck])
        notes = len(self.store.notes_for_deck(deck))
        kept = f" Its {notes} saved note{'s' if notes != 1 else ''} will stay in the Library." if notes else ""
        if not self.dialog_confirm(f"Delete \u201c{deck}\u201d?", f"All {count} card{'s' if count != 1 else ''} in this set and their review history will be removed. This can't be undone.{kept}", "Delete set", destructive=True):
            return
        self.store.delete_deck(deck)
        if self.deck_filter == deck:
            self.deck_filter = None
        self.toast_message(f"Deleted {deck}.")
        self.show_view("decks")

    def plan_for_exam(self, deck, days):
        self.view_drafts["plan"] = dict(self.view_drafts.get("plan", {}), unit="days", amount=str(days), exam_days=days, deck=deck, goal_label="Exam prep")
        self.show_view("plan")

    def quiz_set(self, deck):
        self.view_drafts["quiz"] = {}
        self.store.preferences = dict(self.store.preferences, quiz_deck=deck)
        self.show_view("quiz")

    def study_deck(self, deck):
        self.deck_filter = deck
        if not self.store.due_cards(deck):
            self.toast_message(f"No cards due in {deck} today.")
            self.show_view("decks")
            return
        self.start_review("due", deck, return_view="decks")

    def open_deck_library(self, deck, show="All"):
        self.deck_filter = deck
        self.library_show = show
        self.show_view("library")

    def clear_deck_filter(self):
        self.deck_filter = None
        self.show_view(self.current_view)

    def view_plan(self):
        # This page stays stacked instead of column-heavy so it survives larger
        # Windows scaling, laptop screens, and fullscreen/non-fullscreen changes.
        draft = self.view_drafts.get("plan", {})
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        self.render_resource_strip(page.inner, "Available notes and cues")

        form = self.card(page.inner)
        form.pack(fill="x", padx=(0, 8), pady=(0, 16))
        grid = ttk.Frame(form, style="Card.TFrame")
        grid.pack(fill="x")

        # Each question sits straight on the card under a small heading; grey
        # boxes inside the white card made the page a box in a box in a box.
        time_section = ttk.Frame(grid, style="Card.TFrame")
        time_section.pack(fill="x", pady=(0, self.px(18)))
        tk.Label(time_section, text="How much time do you have?", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 12)).pack(anchor="w", pady=(0, self.px(8)))
        unit_var = tk.StringVar(value=draft.get("unit", "minutes") if draft.get("unit", "minutes") in TIME_UNIT_ORDER else "minutes")
        amount_var = tk.StringVar(value=draft.get("amount", "30"))
        # A set's "Plan for the exam" asks for exactly the days left.
        exam_amount = draft.get("exam_days") and unit_var.get() == "days" and amount_var.get().isdigit()
        if amount_var.get() not in TIME_UNIT_OPTIONS[unit_var.get()] and not exam_amount:
            amount_var.set(TIME_UNIT_OPTIONS[unit_var.get()][0])
        amount_host = tk.Frame(time_section, bg=COLORS["surface"])
        amount_host.pack(fill="x", pady=(0, 4))

        def render_amount_pills():
            for child in amount_host.winfo_children():
                child.destroy()
            options = list(TIME_UNIT_OPTIONS[unit_var.get()])
            if amount_var.get() not in options and unit_var.get() == "days" and amount_var.get().isdigit():
                options.append(amount_var.get())
            self.pill_group(amount_host, amount_var, options, max_columns=6, bg=COLORS["surface"]).pack(fill="x")

        @self.smooth
        def cycle_unit(_event=None):
            current_index = TIME_UNIT_ORDER.index(unit_var.get())
            new_unit = TIME_UNIT_ORDER[(current_index + 1) % len(TIME_UNIT_ORDER)]
            unit_var.set(new_unit)
            amount_var.set(TIME_UNIT_OPTIONS[new_unit][0])
            render_amount_pills()
            unit_label.configure(text=unit_display())

        def unit_display():
            return f"{unit_var.get()}  \u2022  change unit"

        render_amount_pills()
        unit_label = tk.Label(time_section, text=unit_display(), bg=COLORS["surface"], fg=COLORS["primary"], font=self.font("Segoe UI Semibold", 10), cursor="hand2")
        unit_label.pack(anchor="w", pady=(2, 0))
        self.keyboard_link(unit_label, cycle_unit)
        self.add_tooltip(unit_label, "Switch between minutes, hours, days, and weeks.")

        deck_section = ttk.Frame(grid, style="Card.TFrame")
        deck_section.pack(fill="x", pady=(0, self.px(18)))
        tk.Label(deck_section, text="What material?", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 12)).pack(anchor="w", pady=(0, self.px(8)))
        # Plans store "All decks"; people see "All sets", the app's word for decks.
        deck_values = ["All sets"] + self.store.decks() + ["New material"]
        saved_deck = "All sets" if draft.get("deck", "All decks") == "All decks" else draft.get("deck")
        deck_var = tk.StringVar(value=saved_deck if saved_deck in deck_values else "All sets")
        self.select_button(deck_section, deck_var, deck_values).pack(fill="x")

        goal_section = ttk.Frame(grid, style="Card.TFrame")
        goal_section.pack(fill="x", pady=(0, self.px(18)))
        tk.Label(goal_section, text="What's the goal?", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 12)).pack(anchor="w", pady=(0, self.px(8)))
        goal_labels = {"cram": "Cram", "exam_prep": "Exam prep", "long_term": "Long-term retention"}
        goal_var = tk.StringVar(value=draft.get("goal_label", goal_labels["long_term"]))
        old_goal_labels = {
            "Cram before a test soon": "Cram",
            "Steady prep for an exam": "Exam prep",
            "Build long-term retention": "Long-term retention",
        }
        if goal_var.get() in old_goal_labels:
            goal_var.set(old_goal_labels[goal_var.get()])
        if goal_var.get() not in goal_labels.values():
            goal_var.set(goal_labels["long_term"])
        self.pill_group(goal_section, goal_var, list(goal_labels.values()), max_columns=3, bg=COLORS["surface"]).pack(fill="x")

        tk.Label(form, text="How do you study best? Pick any.", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 12)).pack(anchor="w", pady=(0, self.px(8)))
        habit_vars = {}
        habit_row = ttk.Frame(form, style="Card.TFrame")
        habit_row.pack(fill="x", pady=(0, 14))
        saved_habits = set(draft.get("habits", []))
        for index, (key, label) in enumerate(STUDY_HABIT_OPTIONS):
            var = tk.BooleanVar(value=key in saved_habits)
            habit_vars[key] = var
            toggle = self.check_toggle(habit_row, var, label, wraplength=900)
            toggle.pack(fill="x", pady=(0, 6))

        result_holder = self.page_frame(page.inner)
        result_holder.pack(fill="both", expand=True, padx=(0, 8))

        def goal_key_for(label):
            for key, value in goal_labels.items():
                if value == label:
                    return key
            return "long_term"

        def render_steps_list(container, steps):
            for index, step in enumerate(steps, 1):
                row = self.card(container, "Card.TFrame", 18)
                row.pack(fill="x", pady=(0, 10))
                head = tk.Frame(row, bg=COLORS["surface"])
                head.pack(fill="x")
                tk.Label(head, text=f"{index}", bg=COLORS["primary"], fg=self.on_color(COLORS["primary"]), font=self.font("Segoe UI Semibold", 12), width=3).pack(side="left", padx=(0, 12))
                title_box = tk.Frame(head, bg=COLORS["surface"])
                title_box.pack(side="left", fill="x", expand=True)
                tk.Label(title_box, text=step["title"], bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 14)).pack(anchor="w")
                tk.Label(title_box, text=f"~{step['minutes']} min", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 10)).pack(anchor="w")
                ttk.Label(row, text=step["blurb"], style="Card.TLabel", wraplength=900).pack(anchor="w", pady=(8, 10))
                is_break = step.get("view") == "break"
                start_button = ttk.Button(row, text=f"Start {step['minutes']}-min break" if is_break else "Start this step", style="TButton" if is_break else "Primary.TButton", command=lambda s=step: self.start_plan_step(s))
                start_button.pack(fill="x")
                self.add_tooltip(start_button, "Start a rest timer." if is_break else "Open the app section for this plan step.")

        def render_follow_row(container):
            settings = self.view_drafts.get("plan", {})
            saved = self.store.study_plan.get("settings") if self.store.study_plan else None
            row = tk.Frame(container, bg=COLORS["alt"])
            row.pack(fill="x", pady=(self.px(10), 0))
            if saved == settings:
                tk.Label(row, text="\u2713 This is your plan. The Dashboard shows today's steps.", bg=COLORS["alt"], fg=COLORS["green"], font=self.font("Segoe UI Semibold", 11)).pack(side="left")
                ttk.Button(row, text="Stop following", command=lambda: (self.store.set_study_plan(None), self.toast_message("Plan cleared."), render_plan())).pack(side="right")
            else:
                def follow():
                    self.store.set_study_plan(settings)
                    self.toast_message("Saved. Your Dashboard now follows this plan.")
                    render_plan()
                self.solid_button(row, "Make this my plan", follow, COLORS["primary"]).pack(side="left")
                tk.Label(row, text="Your Dashboard will show these steps each day, ready to tick off.", bg=COLORS["alt"], fg=COLORS["muted"], font=self.font("Segoe UI", 10)).pack(side="left", padx=(self.px(12), 0))

        def render_insights(container):
            # What the practice log has taught the plan about this person.
            lines = plan_insights(self.store)
            if lines:
                tk.Label(container, text="Fitted to you: " + " ".join(lines), bg=COLORS["alt"], fg=COLORS["muted"], font=self.font("Segoe UI", 10), justify="left", anchor="w", wraplength=self.px(1000)).pack(fill="x", pady=(self.px(8), 0))

        @self.smooth
        def render_plan():
            for child in result_holder.winfo_children():
                child.destroy()
            unit = unit_var.get()
            amount = int(amount_var.get())
            deck_choice = "All decks" if deck_var.get() == "All sets" else deck_var.get()
            goal_key = goal_key_for(goal_var.get())
            habits = {key for key, var in habit_vars.items() if var.get()}
            self.view_drafts["plan"] = {
                "unit": unit,
                "amount": amount_var.get(),
                "deck": deck_choice,
                "goal_label": goal_var.get(),
                "habits": list(habits),
            }

            if unit in ("minutes", "hours"):
                minutes = amount * (60 if unit == "hours" else 1)
                steps = build_study_plan(self.store, minutes, deck_choice, habits, goal_key)
                summary = self.card(result_holder, "AltCard.TFrame", 16)
                summary.pack(fill="x", pady=(0, 12))
                ttk.Label(summary, text=f"Your {amount} {unit} plan", style="AltH2.TLabel").pack(anchor="w")
                study_steps = [step for step in steps if step.get("view") != "break"]
                rests = len(steps) - len(study_steps)
                parts = [f"{len(study_steps)} step{'s' if len(study_steps) != 1 else ''}", deck_choice, goal_var.get()]
                if rests:
                    parts.append(f"{rests} rest break{'s' if rests != 1 else ''}")
                ttk.Label(summary, text=" \u2022 ".join(parts), style="AltMuted.TLabel").pack(anchor="w", pady=(2, 0))
                render_follow_row(summary)
                render_insights(summary)
                render_steps_list(result_holder, steps)
                self.fit_wrap_tree(result_holder)
            else:
                total_days = amount * (7 if unit == "weeks" else 1)
                days = build_multi_day_plan(self.store, total_days, deck_choice, habits, goal_key)
                summary = self.card(result_holder, "AltCard.TFrame", 16)
                summary.pack(fill="x", pady=(0, 12))
                ttk.Label(summary, text=f"Your {total_days}-day plan", style="AltH2.TLabel").pack(anchor="w")
                total_minutes = sum(day["minutes"] for day in days)
                ttk.Label(summary, text=f"Learn early, reinforce in the middle, sharpen near the end \u2022 {deck_choice} \u2022 {goal_var.get()} \u2022 about {round(total_minutes / 60, 1):g} hours in total", style="AltMuted.TLabel", wraplength=1000).pack(anchor="w", pady=(2, 0))
                render_follow_row(summary)
                render_insights(summary)
                chart_host = tk.Frame(result_holder, bg=COLORS["surface"], padx=self.px(20), pady=self.px(16))
                chart_host.pack(fill="x", pady=(0, 12))
                tab_host = tk.Frame(result_holder, bg=COLORS["bg"])
                tab_host.pack(fill="x", pady=(0, 12))
                tk.Label(tab_host, text="Jump to day:", bg=COLORS["bg"], fg=COLORS["muted"], font=self.font("Segoe UI", 10)).pack(anchor="w", pady=(0, 6))
                day_steps_host = self.page_frame(result_holder)
                day_steps_host.pack(fill="both", expand=True)
                day_var = tk.StringVar(value="1")

                def render_day_chart(selected):
                    for child in chart_host.winfo_children():
                        child.destroy()
                    tk.Label(chart_host, text="Minutes each day  \u2022  click a bar to open that day", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10)).pack(anchor="w")
                    self.bar_chart(
                        chart_host, [d["minutes"] for d in days], [str(d["day"]) for d in days], COLORS["primary"], height=120,
                        highlight=selected, tips=[f"Day {d['day']}: {d['minutes']} min, {d.get('due', 0)} due" for d in days],
                        on_click=lambda index: (day_var.set(str(days[index]["day"])), show_day(str(days[index]["day"]))),
                    ).pack(fill="x", pady=(self.px(6), 0))

                @self.smooth
                def show_day(value):
                    for child in day_steps_host.winfo_children():
                        child.destroy()
                    day = next((d for d in days if str(d["day"]) == value), days[0])
                    render_day_chart(days.index(day))
                    kind_labels = {"learn": "Learn day", "review": "Spaced review day", "maintenance": "Short maintenance day", "light": "Light day before the test", "study": "Study day"}
                    try:
                        when = datetime.strptime(day["date"], "%Y-%m-%d").strftime("%a %d %b")
                    except (KeyError, ValueError):
                        when = ""
                    parts = [f"Day {day['day']}", when, kind_labels.get(day.get("kind"), "Study day"), f"{day.get('due', 0)} due", f"{day['minutes']} min"]
                    tk.Label(day_steps_host, text="  \u2022  ".join(part for part in parts if part), bg=COLORS["bg"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 11)).pack(anchor="w", pady=(0, 8))
                    render_steps_list(day_steps_host, day["steps"])
                    self.fit_wrap_tree(day_steps_host)

                self.pill_group(tab_host, day_var, [str(d["day"]) for d in days], on_change=show_day, max_columns=14).pack(anchor="w")
                show_day("1")

        self.button_row(form, [("Build my plan", render_plan, "Primary.TButton")])
        if draft.get("habits") is not None or self.view_drafts.get("plan"):
            render_plan()
        self.register_draft_saver("plan", lambda: self.view_drafts.get("plan", {}))

    def start_plan_step(self, step):
        if step.get("view") == "break":
            self.start_break(step.get("minutes", 5))
            return
        self.deck_filter = step.get("deck")
        if "quiz_mode" in step:
            self.quiz_mode = step["quiz_mode"]
            self.view_drafts["quiz"] = {}
        view = step["view"]
        if view == "review" and step.get("review_mode"):
            if not self.start_review(step["review_mode"], self.deck_filter):
                self.show_view("review")
            return
        if view == "tools" and step.get("technique"):
            # Open the techniques page with the set loaded and the chosen technique made.
            self.view_drafts["tools"] = {"preset": {"deck": step.get("deck") or "", "technique": step["technique"]}}
            kept = self.kept_pages().pop("tools", None)
            if kept is not None and kept.winfo_exists():
                kept.destroy()
        if view == "games" and step.get("puzzle_kind") in (["daily"] + puzzles.KINDS):
            # Open the Puzzles page straight into the step's game: today's mix,
            # or one puzzle made from the step's set.
            self.open_puzzle(step["puzzle_kind"], step.get("deck"))
            return
        if view == "notes":
            capture = self.store.find_capture(step.get("capture_id", ""))
            if capture is not None:
                self.open_notes(capture, step.get("bit", -1) if isinstance(step.get("bit"), int) else -1)
            else:
                self.show_view("capture")
            return
        if view == "shuffle":
            # Repetition drilling runs the path on the weakest cards.
            self.open_repetition("weak", self.deck_filter)
            return
        if view in ("focus", "testing"):
            # Weak-card practice, now a Review mode (plans saved before the
            # Focus and Test Lab pages went still name them).
            if not self.start_review("weak", self.deck_filter):
                self.show_view("review")
            return
        self.show_view(view)

    def start_break(self, minutes):
        pending = getattr(self, "_break_after", None)
        if pending is not None:
            try:
                self.after_cancel(pending)
            except tk.TclError:
                pass
        self.toast_message(f"Break started. I'll let you know in {minutes} minutes.")
        self._break_after = self.after(int(minutes * 60_000), lambda: (self.bell(), self.toast_message("Break's over. Ready for the next step?")))

    MEDIA_NAMES = {"text_file": "note or document", "image": "image", "audio": "audio clip", "video": "video"}
    MEDIA_SUFFIXES = {"text_file": media.TEXT_TYPES, "image": media.IMAGE_TYPES, "audio": media.AUDIO_TYPES, "video": media.VIDEO_TYPES}

    def import_media_file(self, kind):
        """Ask for a file of this kind and copy it into the profile. Returns the new path or None."""
        import shutil
        from tkinter import filedialog

        name = self.MEDIA_NAMES.get(kind, kind)
        selected = filedialog.askopenfilename(parent=self, title=f"Choose a {name}", filetypes=media.FILETYPES.get(kind, []) + [("All files", "*.*")])
        if not selected:
            return None
        source = Path(selected)
        if media.is_program(source):
            self.dialog_alert("Programs can't be attached", f"\"{source.name}\" is a program or script. Attach notes, documents, pictures, audio or video instead.", "error")
            return None
        if source.suffix.lower() not in self.MEDIA_SUFFIXES.get(kind, ()):
            if not self.dialog_confirm(f"Attach this {name}?", f"\"{source.name}\" doesn't look like a {name} MemoryPal knows. Attach it anyway? It will open in whatever app your computer uses for it.", "Attach anyway"):
                return None
        self.store.attachment_dir.mkdir(parents=True, exist_ok=True)
        suffix = source.suffix.lower() if re.fullmatch(r"\.[a-z0-9]{1,10}", source.suffix.lower()) else ""
        target = self.store.attachment_dir / f"{uuid4().hex}{suffix}"
        try:
            shutil.copy2(source, target)
        except OSError as exc:
            self.dialog_alert("Couldn't copy the file", f"{source.name} could not be copied into MemoryPal: {exc}", "error")
            return None
        if kind == "image" and self.image_photo(target) is None:
            self.toast_message("Image attached. No preview could be made, but it will still open in your photo viewer.")
        return target

    def set_pending_media(self, kind, path, labels):
        self.pending_media[kind] = str(path) if path else ""
        if kind in labels and labels[kind].winfo_exists():
            labels[kind].configure(text=Path(path).name if path else f"No {self.MEDIA_NAMES.get(kind, kind)} selected")

    def attach_media(self, kind, labels, text_target=None):
        target = self.import_media_file(kind)
        if target is None:
            return
        self.set_pending_media(kind, target, labels)
        if kind != "text_file" or text_target is None:
            self.toast_message(f"{self.MEDIA_NAMES.get(kind, kind).capitalize()} attached. It is saved with this capture.")
            return
        try:
            text = extract_document_text(target)
        except Exception as exc:
            self.toast_message(f"Note attached, but its text couldn't be read: {exc}")
            return
        if not normalize_space(text):
            self.toast_message("Note attached, but no readable text was found in it.")
            return
        text_target.delete("1.0", "end")
        text_target.insert("1.0", text)
        self.toast_message("Note imported. Its text is in the study bit box, ready to split into cards.")

    def record_text_note(self, labels, text_target):
        text = normalize_space(text_target.get("1.0", "end"))
        if not text:
            self.toast_message("Type or dictate text first, then save it as a note.")
            return
        self.store.attachment_dir.mkdir(parents=True, exist_ok=True)
        target = self.store.attachment_dir / f"text-note-{datetime.now().strftime('%Y%m%d-%H%M%S')}.txt"
        target.write_text(text + "\n", encoding="utf-8")
        self.pending_media["text_file"] = str(target)
        labels["text_file"].configure(text=target.name)
        self.toast_message("Text note saved as an attached file.")

    def record_audio(self, labels):
        self.record_audio_file(lambda path: (self.set_pending_media("audio", path, labels), self.toast_message(f"Voice recording attached ({media.wav_duration(path):.0f} s).")))

    def record_audio_file(self, on_saved, max_seconds=300):
        """A small recorder window: live timer and level, Stop to save, Cancel to discard."""
        recorder = media.AudioRecorder()
        top, content, actions = self.dialog_window("Record audio", "Press Start, speak clearly, then press Stop and save. Recordings can be up to 5 minutes.")
        status = tk.Label(content, text="Ready", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Bold", 22), anchor="w")
        status.pack(fill="x")
        note = tk.Label(content, text="Your microphone is only used while recording.", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 10), anchor="w")
        note.pack(fill="x", pady=(self.px(2), self.px(10)))
        level = tk.Canvas(content, height=self.px(10), bg=COLORS["surface"], highlightthickness=0)
        level.pack(fill="x")
        state = {"after": None, "saved": None}

        def draw_level(amount):
            level.delete("all")
            width = max(1, level.winfo_width())
            level.create_rectangle(0, 0, width, self.px(10), fill=COLORS["line"], outline="")
            if amount > 0:
                level.create_rectangle(0, 0, width * min(1.0, amount * 1.6), self.px(10), fill=COLORS["green"], outline="")

        def tick():
            if not top.winfo_exists():
                return
            seconds = recorder.elapsed()
            status.configure(text=f"\u25cf  Recording  {int(seconds // 60)}:{int(seconds % 60):02d}", fg=COLORS["again_fg"])
            draw_level(recorder.level())
            if seconds >= max_seconds:
                finish()
                return
            state["after"] = self.after(100, tick)

        def start():
            ok, message = recorder.start()
            if not ok:
                status.configure(text="Microphone unavailable", fg=COLORS["again_fg"])
                note.configure(text=f"{message} Check Settings > Privacy & security > Microphone, or import an audio file instead.")
                return
            start_button.configure(text="Stop and save", command=finish, style="Danger.TButton")
            note.configure(text="Speak now. Press Stop and save when you're done.")
            tick()

        def finish():
            if state["after"]:
                self.after_cancel(state["after"])
                state["after"] = None
            self.store.attachment_dir.mkdir(parents=True, exist_ok=True)
            target = self.store.attachment_dir / f"audio-recording-{datetime.now().strftime('%Y%m%d-%H%M%S')}.wav"
            ok, message = recorder.stop(target)
            if not ok:
                status.configure(text="Nothing was saved", fg=COLORS["again_fg"])
                note.configure(text=message)
                start_button.configure(text="Try again", command=start, style="Primary.TButton")
                return
            state["saved"] = target
            top.destroy()

        def cancel():
            if state["after"]:
                self.after_cancel(state["after"])
            recorder.cancel()
            top.destroy()

        cancel_button = ttk.Button(actions, text="Cancel", command=cancel)
        cancel_button.grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        start_button = self.solid_button(actions, "Start recording", start, COLORS["primary"])
        start_button.grid(row=0, column=1, sticky="ew")
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        self.present_dialog(top)
        top.protocol("WM_DELETE_WINDOW", cancel)
        top.bind("<Escape>", lambda _event: cancel())
        # On the app, for the same reason as in present_dialog.
        self.after(50, lambda: top.winfo_exists() and draw_level(0))
        top.wait_window()
        if state["saved"] is not None:
            on_saved(state["saved"])

    def record_video(self, labels):
        self.record_video_file(lambda path: (self.set_pending_media("video", path, labels), self.toast_message("Video attached.")))

    def record_video_file(self, on_saved):
        """Record with the Windows Camera app, then bring the new video into MemoryPal."""
        import shutil
        import time as time_module

        started = {"at": time_module.time()}
        top, content, actions = self.dialog_window(
            "Record a video",
            "1. Press Open camera. In the Camera app, switch to Video and record.\n2. Stop recording, then come back here and press Use my recording.",
        )
        status = tk.Label(content, text="", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 10), anchor="w", justify="left", wraplength=self.px(420))
        status.pack(fill="x")
        result = {"path": None}

        def open_camera():
            started["at"] = time_module.time()
            if media.open_camera_app():
                status.configure(text="Camera opened. Record your video, then press Use my recording.", fg=COLORS["muted"])
            else:
                status.configure(text="The Camera app couldn't be opened. Use Import video instead.", fg=COLORS["again_fg"])

        def use_recording():
            found = media.newest_video_since(started["at"])
            if found is None:
                folders = ", ".join(str(folder) for folder in media.camera_folders()) or "your Pictures\\Camera Roll folder"
                status.configure(text=f"No new video yet. Finish recording in the Camera app first. (Looked in {folders}.)", fg=COLORS["again_fg"])
                return
            self.store.attachment_dir.mkdir(parents=True, exist_ok=True)
            target = self.store.attachment_dir / f"video-recording-{datetime.now().strftime('%Y%m%d-%H%M%S')}{found.suffix.lower()}"
            try:
                shutil.copy2(found, target)
            except OSError as exc:
                status.configure(text=f"The video couldn't be copied: {exc}", fg=COLORS["again_fg"])
                return
            result["path"] = target
            top.destroy()

        ttk.Button(actions, text="Open camera", command=open_camera).grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, self.px(8)))
        ttk.Button(actions, text="Cancel", command=top.destroy).grid(row=1, column=0, sticky="ew", padx=(0, self.px(8)))
        self.solid_button(actions, "Use my recording", use_recording, COLORS["primary"]).grid(row=1, column=1, sticky="ew")
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        self.present_dialog(top)
        top.bind("<Escape>", lambda _event: top.destroy())
        top.wait_window()
        if result["path"] is not None:
            on_saved(result["path"])

    def attach_file_to_card(self, card, kind, refresh=None):
        target = self.import_media_file(kind)
        if target is None:
            return
        self.set_card_media(card, kind, target, refresh)

    def set_card_media(self, card, kind, path, refresh=None):
        setattr(card, kind, str(path))
        self.store.save()
        self.toast_message(f"{self.MEDIA_NAMES.get(kind, kind).capitalize()} cue attached to the card.")
        if refresh:
            refresh()

    def open_image_search(self, query):
        if not query:
            self.toast_message("Add a card first.")
            return
        try:
            import webbrowser
            from urllib.parse import quote_plus

            webbrowser.open(f"https://www.google.com/search?tbm=isch&q={quote_plus(query)}")
            self.toast_message("Opened an image search in your browser. Save an image, then use Attach Image below.")
        except Exception as exc:
            self.dialog_alert("Could not open browser", str(exc), "error")

    def generate_tts_cue(self, card, text, refresh=None):
        text = normalize_space(text)
        if not text:
            self.toast_message("Nothing to speak yet.")
            return
        self.store.attachment_dir.mkdir(parents=True, exist_ok=True)
        target = self.store.attachment_dir / f"voice-cue-{uuid4().hex}.wav"
        self.toast_message("Creating the spoken cue...")
        self.update_idletasks()
        ok, message = media.speech_to_wav(text, target)
        if not ok:
            self.dialog_alert("Voice generation failed", f"The computer's voice couldn't create the audio: {message}", "error")
            return
        card.audio = str(target)
        self.store.save()
        self.toast_message("Spoken cue created and attached. Press Play to hear it.")
        if refresh:
            refresh()

    def capture_draft(self):
        """The set builder's draft, reading the older capture draft keys too."""
        draft = dict(self.view_drafts.get("capture", {}))
        if "items" not in draft:
            items = [setbuilder.typed_item(item.get("prompt", ""), item.get("answer", "")) for item in draft.get("qa_items", [])]
            items = [item for item in items if item]
            if draft.get("chunks"):
                items += setbuilder.notes_to_items("\n".join(draft["chunks"]), draft.get("prompt") or setbuilder.DEFAULT_PROMPT)
            draft["items"] = items
        draft.setdefault("name", draft.get("title", ""))
        draft.setdefault("question", draft.get("qa_prompt", ""))
        draft.setdefault("answer", draft.get("qa_answer", ""))
        draft.setdefault("notes", draft.get("entry", ""))
        return draft

    def start_new_set(self, name="", mode=None):
        """Open the set builder for a new set, optionally already named (and on one tab)."""
        if self.current_view == "capture":
            self.save_current_draft()
        pending = self.capture_draft().get("items", [])
        if pending:
            unsaved = setbuilder.clean_set_name(self.capture_draft().get("name")) or "an untitled set"
            if not self.dialog_confirm("Discard unsaved cards?", f"You have {len(pending)} unsaved card{'s' if len(pending) != 1 else ''} in {unsaved}. Start a new set without them?", "Discard and start"):
                self.show_view("capture")
                return
        self.view_drafts["capture"] = {"name": setbuilder.clean_set_name(name), "items": []}
        if mode:
            self.view_drafts["capture"]["mode"] = mode
        self.pending_media = {"text_file": "", "image": "", "audio": "", "video": ""}
        if self.current_view == "capture":
            self.draft_savers.pop("capture", None)
        self.show_view("capture")

    def open_ai_builder(self, deck=None, choose_file=False):
        """The set builder on its Make with AI tab, for `deck` when given."""
        if self.current_view == "capture":
            self.save_current_draft()
        draft = self.capture_draft()
        current = setbuilder.clean_set_name(draft.get("name"))
        if deck and current != deck:
            self._ai_choose_file = choose_file
            self.start_new_set(deck, mode="Make with AI")
            return
        draft["mode"] = "Make with AI"
        self.view_drafts["capture"] = draft
        self._ai_choose_file = choose_file
        if self.current_view == "capture":
            self.draft_savers.pop("capture", None)
        self.show_view("capture")

    def view_capture(self):
        """Make a study set: name it, add cards, save. Everything else is under More options."""
        draft = self.capture_draft()
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        wrapper = self.page_frame(page.inner)
        wrapper.pack(fill="both", expand=True, padx=(0, self.px(8)))
        wrapper.columnconfigure(0, weight=3, uniform="capture")
        wrapper.columnconfigure(1, weight=2, uniform="capture")
        wrapper.rowconfigure(0, weight=1)
        form = self.card(wrapper)
        form.grid(row=0, column=0, sticky="nsew", padx=(0, self.card_gap()))
        side = self.card(wrapper)
        side.grid(row=0, column=1, sticky="nsew")
        surface = COLORS["surface"]
        items = [dict(item) for item in draft.get("items", []) if item]
        self.pending_media = dict(draft.get("pending_media", {"text_file": "", "image": "", "audio": "", "video": ""}))

        # 1. The set's name: it becomes the deck of every card made here.
        ttk.Label(form, text="Name your set", style="H2.TLabel").pack(anchor="w")
        self.fit_wrap(ttk.Label(form, text="Every card you add goes into this set. You can rename it later on the Sets page.", style="CardMuted.TLabel", wraplength=self.px(560)), pady=(self.px(4), self.px(10)))
        name_row = ttk.Frame(form, style="Card.TFrame")
        name_row.pack(fill="x")
        name_var = tk.StringVar(value=draft.get("name", ""))
        name_entry = ttk.Entry(name_row, textvariable=name_var, font=self.font("Segoe UI", 13))
        name_entry.pack(side="left", fill="x", expand=True)
        existing = self.store.decks()
        if existing:
            pick = tk.StringVar(value="Existing sets")
            chooser = self.select_button(name_row, pick, existing, on_change=lambda value: (name_var.set(value), pick.set("Existing sets")))
            chooser.configure(text="Existing sets")
            chooser.pack(side="left", fill="y", padx=(self.px(10), 0))  # as tall as the name field beside it
            self.add_tooltip(chooser, "Add these cards to a set you already have.")

        # 2. Cards: typed one at a time, or pasted notes split into cards.
        ttk.Label(form, text="Add cards", style="H2.TLabel").pack(anchor="w", pady=(self.px(28), self.px(10)))
        mode = tk.StringVar(value=draft.get("mode", "Type questions"))
        tabs = self.pill_group(form, mode, ["Type questions", "Paste notes", "Make with AI"], on_change=lambda _value: show_mode(), bg=surface)
        tabs.pack(fill="x", pady=(0, self.px(14)))
        typed_panel = ttk.Frame(form, style="Card.TFrame")
        paste_panel = ttk.Frame(form, style="Card.TFrame")
        ai_panel = ttk.Frame(form, style="Card.TFrame")
        modes_host_marker = ttk.Frame(form, style="Card.TFrame")
        modes_host_marker.pack(fill="x")

        ttk.Label(typed_panel, text="Question", style="CardMuted.TLabel").pack(anchor="w")
        question = ttk.Entry(typed_panel, font=self.font("Segoe UI", 12))
        question.insert(0, draft.get("question", ""))
        question.pack(fill="x", pady=(self.px(4), self.px(12)))
        ttk.Label(typed_panel, text="Answer", style="CardMuted.TLabel").pack(anchor="w")
        answer = self.text_box(typed_panel, 3, 12)
        answer.insert("1.0", draft.get("answer", ""))
        answer.pack(fill="x", pady=(self.px(4), self.px(6)))
        self.fit_wrap(ttk.Label(typed_panel, text="Enter adds the card (Shift+Enter for a new line). Leave the answer empty for a self-check card.", style="CardMuted.TLabel", wraplength=self.px(560)), pady=(0, self.px(12)))
        typed_actions = ttk.Frame(typed_panel, style="Card.TFrame")
        typed_actions.pack(fill="x")

        self.fit_wrap(ttk.Label(paste_panel, text="Paste or type notes. Lines like \"Question => Answer\" (or tab-separated, as spreadsheets and Quizlet export) become that card; every other line or sentence becomes a recall card.", style="CardMuted.TLabel", wraplength=self.px(560)), pady=(0, self.px(8)))
        notes = self.text_box(paste_panel, 8, 12)
        notes.insert("1.0", draft.get("notes", ""))
        self.format_bar(paste_panel, notes, bg=surface).pack(fill="x", pady=(0, self.px(8)))
        notes.pack(fill="x", pady=(0, self.px(12)))
        paste_actions = ttk.Frame(paste_panel, style="Card.TFrame")
        paste_actions.pack(fill="x")

        # Make with AI: notes or a file in, AI notes or question rows out.
        self.fit_wrap(ttk.Label(ai_panel, text="Make study notes or practice questions from your notes, a PDF or a picture. Questions arrive as cards on the right for you to check, edit or remove before saving.", style="CardMuted.TLabel", wraplength=self.px(560)), pady=(0, self.px(10)))
        ai_source = tk.StringVar(value=draft.get("ai_source", "My notes"))
        ai_file = {"path": draft.get("ai_file", "")}
        if ai_file["path"] and not Path(ai_file["path"]).exists():
            ai_file["path"] = ""
        source_tabs = self.pill_group(ai_panel, ai_source, ["My notes", "A PDF or picture"], on_change=lambda _value: show_ai_source(), bg=surface)
        source_tabs.pack(fill="x", pady=(0, self.px(10)))
        ai_text_holder = ttk.Frame(ai_panel, style="Card.TFrame")
        ai_text = self.text_box(ai_text_holder, 7, 12)
        ai_text.insert("1.0", draft.get("ai_text", ""))
        prefill = getattr(self, "_ai_prefill_text", "")
        if prefill:
            # Saved notes sent here from the Library ("Make questions from these notes").
            self._ai_prefill_text = ""
            ai_text.delete("1.0", "end")
            ai_text.insert("1.0", prefill)
            ai_source.set("My notes")
        ai_text.pack(fill="x")
        ai_file_holder = tk.Frame(ai_panel, bg=surface)
        ai_file_label = tk.Label(ai_file_holder, text="", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11), anchor="w", justify="left")
        ai_source_marker = ttk.Frame(ai_panel, style="Card.TFrame")
        ai_source_marker.pack(fill="x")

        def show_ai_file():
            path = ai_file["path"]
            if path and Path(path).exists():
                kind = "PDF" if aiflow.source_kind(path) == "pdf" else "Picture"
                size = max(1, round(Path(path).stat().st_size / 1024))
                ai_file_label.configure(text=f"{kind} ready ({size} KB). Choose another to replace it.")
            else:
                ai_file_label.configure(text="No file chosen yet. PDFs and PNG, JPEG or WEBP pictures up to 8 MB.")

        def choose_ai_file():
            ai_source.set("A PDF or picture")
            show_ai_source()
            path = self.choose_ai_source_file()
            if path:
                ai_file["path"] = path
                show_ai_file()

        choose_file_button = ttk.Button(ai_file_holder, text="Choose a file", cursor="hand2", command=choose_ai_file)
        choose_file_button.pack(side="left")
        ai_file_label.pack(side="left", fill="x", expand=True, padx=(self.px(12), 0))

        def show_ai_source():
            ai_text_holder.pack_forget()
            ai_file_holder.pack_forget()
            if ai_source.get() == "My notes":
                ai_text_holder.pack(fill="x", before=ai_source_marker)
            else:
                ai_file_holder.pack(fill="x", before=ai_source_marker)
                show_ai_file()

        # Optional: the learner's own pattern or focus, in their words, and
        # questions their teacher has asked. Both are remembered per set.
        saved_style = self.store.deck_info(draft.get("name", ""))
        ttk.Label(ai_panel, text="How should it look? (optional)", style="CardMuted.TLabel").pack(anchor="w", pady=(self.px(12), 0))
        ai_style_var = tk.StringVar(value=draft.get("ai_style", saved_style.ai_style))
        ai_style = ttk.Entry(ai_panel, textvariable=ai_style_var, font=self.font("Segoe UI", 12))
        ai_style.pack(fill="x", pady=(self.px(4), self.px(4)))
        self.fit_wrap(ttk.Label(ai_panel, text='For example "one line per date: the year, then what happened", "word, meaning, then an example", "only the case boxes and tables", or "my professor asks short clinical cases from the chapter summaries".', style="CardMuted.TLabel", wraplength=self.px(560)))
        ttk.Label(ai_panel, text="Questions your teacher has asked (optional, one per line)", style="CardMuted.TLabel").pack(anchor="w", pady=(self.px(10), 0))
        ai_examples = self.text_box(ai_panel, 3, 11)
        ai_examples.insert("1.0", draft.get("ai_examples", saved_style.ai_examples))
        ai_examples.pack(fill="x", pady=(self.px(4), self.px(4)))
        self.fit_wrap(ttk.Label(ai_panel, text="New questions follow their style and level. Leave both empty and questions follow the ones already in this set. Both are saved with the set.", style="CardMuted.TLabel", wraplength=self.px(560)))

        def load_saved_style(*_args):
            # Picking another set brings back that set's saved style, unless something is typed already.
            saved = self.store.deck_info(setbuilder.clean_set_name(name_var.get()))
            if not ai_style_var.get().strip() and not ai_examples.get("1.0", "end").strip():
                ai_style_var.set(saved.ai_style)
                ai_examples.insert("1.0", saved.ai_examples)

        name_var.trace_add("write", load_saved_style)
        ai_count = tk.StringVar(value=draft.get("ai_count", "10 questions"))
        ai_actions = ttk.Frame(ai_panel, style="Card.TFrame")
        ai_actions.pack(fill="x", pady=(self.px(12), 0))
        make_questions_button = ttk.Button(ai_actions, text="Make questions", style="Primary.TButton", cursor="hand2")
        make_questions_button.pack(side="left")
        make_notes_button = ttk.Button(ai_actions, text="Make notes", cursor="hand2")
        make_notes_button.pack(side="left", padx=(self.px(8), 0))
        self.select_button(ai_actions, ai_count, ["5 questions", "10 questions", "15 questions", "20 questions"]).pack(side="left", padx=(self.px(8), 0))
        privacy = "Only this text or file, what you wrote in the two optional boxes, and your existing questions in this set are sent, to Google's Gemini API through MemoryPal's server. Don't include private or sensitive information."
        privacy_label = self.fit_wrap(ttk.Label(ai_panel, text=privacy, style="CardMuted.TLabel", wraplength=self.px(560)), pady=(self.px(10), 0))
        ai_status = self.ai_status_bar(ai_panel, before=privacy_label)
        ai_footer = tk.Frame(ai_panel, bg=surface)
        ai_footer.pack(fill="x", pady=(self.px(6), 0))
        ai_remaining = tk.Label(ai_footer, text=self.ai_remaining_text(), bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10))
        ai_remaining.pack(side="left")
        if self.ai_notes:
            ttk.Button(ai_footer, text="Open the last AI notes", style="Link.TButton", cursor="hand2", width=0, command=lambda: self.show_view("ainotes")).pack(side="right")

        def ai_input():
            if ai_source.get() == "My notes":
                return {"text": ai_text.get("1.0", "end").strip(), "file_path": ""}
            return {"text": "", "file_path": ai_file["path"] or ""}

        def ai_make(action):
            source = ai_input()
            if not source["text"] and not source["file_path"]:
                self.toast_message("Type or paste some notes first." if ai_source.get() == "My notes" else "Choose a PDF or picture first.")
                return
            name = setbuilder.clean_set_name(name_var.get())
            if action == "questions" and not name:
                self.toast_message("Name your set first. The questions go into it.")
                name_entry.focus_set()
                return

            def done(result):
                builder_alive = ai_panel.winfo_exists() and self.current_view == "capture"
                if builder_alive:
                    ai_remaining.configure(text=self.ai_remaining_text())
                if action == "notes":
                    self.show_ai_notes(result["notes"], name, source["file_path"])
                    return
                rows = result.get("rows", [])
                if not rows:
                    self.dialog_alert("No questions this time", "The AI couldn't make questions from this. Try more notes, a clearer picture or a smaller PDF.")
                    return
                message = f"Made {len(rows)} question{'s' if len(rows) != 1 else ''}. Check them on the right, edit or remove any, then save."
                if builder_alive:
                    items.extend(rows)
                    refresh()
                    self.toast_message(message)
                else:
                    self.add_rows_to_set_draft(rows, name)
                    if self.current_view == "capture":
                        self.show_view("capture")
                    self.toast_message(message + " They're in the set builder.")

            count = safe_int(ai_count.get().split(" ", 1)[0], 10)
            examples = ai_examples.get("1.0", "end").strip()
            if name:
                self.store.set_deck_info(name, ai_style=ai_style_var.get(), ai_examples=examples)
            self.run_ai_request(action, ai_status, done, text=source["text"], file_path=source["file_path"], deck=name, count=count, style=ai_style_var.get(), examples=examples)

        make_questions_button.configure(command=lambda: ai_make("questions"))
        make_notes_button.configure(command=lambda: ai_make("notes"))
        self.add_tooltip(make_questions_button, "Practice questions from this text or file, as cards you check before saving. Uses one AI request.")
        self.add_tooltip(make_notes_button, "Readable study notes from this text or file, to read, hear or save in the set. Uses one AI request.")

        def show_mode():
            typed_panel.pack_forget()
            paste_panel.pack_forget()
            ai_panel.pack_forget()
            panel = {"Type questions": typed_panel, "Make with AI": ai_panel}.get(mode.get(), paste_panel)
            panel.pack(fill="x", before=modes_host_marker)
            if panel is ai_panel:
                show_ai_source()
                if ai_source.get() == "My notes":
                    ai_text.focus_set()
            else:
                (question if panel is typed_panel else notes).focus_set()

        # 3. More options, folded away: card prompt, question starters, cues.
        more_open = tk.BooleanVar(value=bool(draft.get("more_open")))
        more_toggle = ttk.Button(form, style="Link.TButton", cursor="hand2")
        more_toggle.pack(anchor="w", pady=(self.px(24), 0))
        more = ttk.Frame(form, style="Card.TFrame")
        ttk.Label(more, text="Prompt for recall cards", style="CardMuted.TLabel").pack(anchor="w", pady=(self.px(12), 0))
        prompt = ttk.Entry(more)
        prompt.insert(0, draft.get("prompt", setbuilder.DEFAULT_PROMPT))
        prompt.pack(fill="x", pady=(self.px(4), self.px(4)))
        self.fit_wrap(ttk.Label(more, text="Used on the front of cards made from notes without a question. {n} is the card's number.", style="CardMuted.TLabel", wraplength=self.px(560)), pady=(0, self.px(14)))
        ttk.Label(more, text="Question starters", style="CardMuted.TLabel").pack(anchor="w", pady=(0, self.px(6)))
        starters = ttk.Frame(more, style="Card.TFrame")
        starters.pack(fill="x", pady=(0, self.px(14)))

        def use_starter(text):
            mode.set("Type questions")
            show_mode()
            question.delete(0, "end")
            question.insert(0, text)
            question.focus_set()
            question.icursor("end")

        for index, starter in enumerate(["Who is this person?", "What is this appointment?", "Where is this item kept?", "What should happen next?"]):
            chip = ttk.Button(starters, text=starter, style="Pill.TButton", cursor="hand2", command=lambda t=starter: use_starter(t))
            row, column = divmod(index, 2)
            chip.grid(row=row, column=column, sticky="ew", padx=self.even_padx(column, 2, self.px(8)), pady=(0, self.px(8)))
            starters.columnconfigure(column, weight=1, uniform="starters")
        ttk.Label(more, text="Attach a cue to every card in this set", style="CardMuted.TLabel").pack(anchor="w", pady=(0, self.px(6)))
        cue_rows = ttk.Frame(more, style="Card.TFrame")
        cue_rows.pack(fill="x")
        labels = {}
        cue_actions = [
            ("text_file", "Note", [("Import note, PDF, Word or RTF", lambda: self.attach_media("text_file", labels, notes)), ("Make notes or questions from a PDF or picture with AI", lambda: (mode.set("Make with AI"), show_mode(), choose_ai_file())), ("Save the pasted notes as a note", lambda: self.record_text_note(labels, notes)), ("Remove note", lambda: self.set_pending_media("text_file", "", labels))]),
            ("image", "Image", [("Import image", lambda: self.attach_media("image", labels)), ("Remove image", lambda: self.set_pending_media("image", "", labels))]),
            # Recording uses Windows' own recorder and Camera app, so the Mac
            # offers importing only.
            ("audio", "Audio", ([] if IS_MAC else [("Record audio", lambda: self.record_audio(labels))]) + [("Import audio", lambda: self.attach_media("audio", labels)), ("Remove audio", lambda: self.set_pending_media("audio", "", labels))]),
            ("video", "Video", ([] if IS_MAC else [("Record video (Camera app)", lambda: self.record_video(labels))]) + [("Import video", lambda: self.attach_media("video", labels)), ("Remove video", lambda: self.set_pending_media("video", "", labels))]),
        ]
        for row_index, (kind, cue_label, actions) in enumerate(cue_actions):
            button = self.cue_menu_button(cue_rows, cue_label, actions, hint=f"Attach or remove the {self.MEDIA_NAMES.get(kind, kind)} for this set.")
            button.grid(row=row_index, column=0, sticky="ew", pady=(0, self.px(8)))
            path = self.pending_media.get(kind)
            labels[kind] = ttk.Label(cue_rows, text=Path(path).name if path else f"No {self.MEDIA_NAMES.get(kind, kind)} selected", style="CardMuted.TLabel")
            labels[kind].grid(row=row_index, column=1, sticky="w", padx=(self.px(12), 0), pady=(0, self.px(8)))
        cue_rows.columnconfigure(0, minsize=self.px(130))
        cue_rows.columnconfigure(1, weight=1)

        def show_more():
            more_toggle.configure(text=("Hide options" if more_open.get() else "More options") + ("  ▴" if more_open.get() else "  ▾"))
            if more_open.get():
                more.pack(fill="x", after=more_toggle)
            else:
                more.pack_forget()

        more_toggle.configure(command=lambda: (more_open.set(not more_open.get()), self.smooth(show_more)()))

        # The set so far, on the right, with Save at the bottom.
        set_title = ttk.Label(side, text="", style="H2.TLabel")
        set_title.pack(anchor="w")
        set_count = ttk.Label(side, text="", style="CardMuted.TLabel")
        set_count.pack(anchor="w", pady=(self.px(4), self.px(14)))
        listing = tk.Frame(side, bg=surface)
        listing.pack(fill="x")
        save_button = ttk.Button(side, text="Save set", style="Primary.TButton", cursor="hand2")
        save_button.pack(fill="x", pady=(self.px(16), 0))
        clear_button = ttk.Button(side, text="Clear cards", cursor="hand2")
        clear_button.pack(fill="x", pady=(self.px(8), 0))
        after_save = tk.Frame(side, bg=surface)
        after_save.pack(fill="x", pady=(self.px(16), 0))

        def update_heading(*_args):
            name = setbuilder.clean_set_name(name_var.get())
            set_title.configure(text=name or "Untitled set")
            count = len(items)
            set_count.configure(text=f"{count} card{'s' if count != 1 else ''}" + ("" if name else ". Give the set a name to save it."))
            save_button.configure(text=f"Save {count} card{'s' if count != 1 else ''}" if count else "Save set")

        @self.smooth
        def refresh():
            for child in listing.winfo_children():
                child.destroy()
            if items:
                for child in after_save.winfo_children():
                    child.destroy()
            if not items:
                self.fit_wrap(tk.Label(listing, text="Cards you add appear here. Check them, remove any you don't want, then save.", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11), wraplength=self.px(360), justify="left"))
            for index, item in enumerate(items):
                row = tk.Frame(listing, bg=surface)
                row.pack(fill="x", pady=(0 if index == 0 else self.px(10), 0))
                if index:
                    tk.Frame(row, bg=COLORS["line"], height=1).pack(fill="x", pady=(0, self.px(10)))
                body = tk.Frame(row, bg=surface)
                body.pack(fill="x")
                remove = ttk.Button(body, text="Remove", style="Link.TButton", cursor="hand2", width=0, command=lambda i=index: remove_item(i))
                remove.pack(side="right", anchor="n", padx=(self.px(2), 0))
                edit = ttk.Button(body, text="Edit", style="Link.TButton", cursor="hand2", width=0, command=lambda i=index: edit_item(i))
                edit.pack(side="right", anchor="n", padx=(self.px(2), 0))
                self.speak_button(body, f"{item['prompt']}. {item['answer'] or ''}", compact=True).pack(side="right", anchor="n", padx=(self.px(8), 0))
                text = tk.Frame(body, bg=surface)
                text.pack(side="left", fill="x", expand=True)
                self.fit_wrap(tk.Label(text, text=item["prompt"], bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 12), wraplength=self.px(300), justify="left"))
                self.fit_wrap(tk.Label(text, text=item["answer"] or "Self-check (no saved answer)", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11), wraplength=self.px(300), justify="left"), pady=(self.px(2), 0))
                if aiflow.is_ai_item(item):
                    self.ai_tag(text, "", report=False).pack(anchor="w", pady=(self.px(6), 0))
                    cue = "Picture attached" if item.get("image") else (f"From page {item['page']} of the PDF" if item.get("page") else "")
                    if cue:
                        tk.Label(text, text=cue, bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 10)).pack(anchor="w", pady=(self.px(4), 0))
            update_heading()

        def remove_item(index):
            if 0 <= index < len(items):
                items.pop(index)
                refresh()

        def edit_item(index):
            if 0 <= index < len(items) and self.edit_staged_item(items[index]):
                refresh()

        def add_typed(_event=None):
            item = setbuilder.typed_item(question.get(), answer.get("1.0", "end"))
            if item is None:
                self.toast_message("Type a question first.")
                question.focus_set()
                return "break"
            items.append(item)
            question.delete(0, "end")
            answer.delete("1.0", "end")
            refresh()
            question.focus_set()
            return "break"

        def split_notes():
            new_items = setbuilder.notes_to_items(notes.get("1.0", "end"), prompt.get(), make_questions=normalize_space(prompt.get()) in ("", setbuilder.DEFAULT_PROMPT))
            if not new_items:
                self.toast_message("Paste a few lines or facts first.")
                notes.focus_set()
                return
            items.extend(new_items)
            notes.delete("1.0", "end")
            refresh()
            self.toast_message(f"Made {len(new_items)} card{'s' if len(new_items) != 1 else ''} from your notes. Check them on the right.")

        def clear_items():
            if items and not self.dialog_confirm("Clear these cards?", f"Remove the {len(items)} unsaved card{'s' if len(items) != 1 else ''} from this set? Nothing saved is changed.", "Clear cards"):
                return
            items.clear()
            refresh()

        ttk.Button(typed_actions, text="Add card", cursor="hand2", command=add_typed).pack(side="left")
        ttk.Button(paste_actions, text="Split into cards", cursor="hand2", command=split_notes).pack(side="left")
        self.speak_button(paste_actions, lambda: richtext.plain(notes.get("1.0", "end"))).pack(side="left", padx=(self.px(8), 0))
        question.bind("<Return>", lambda _event: (answer.focus_set(), "break")[1])
        answer.bind("<Return>", add_typed)
        answer.bind("<KP_Enter>", add_typed)
        answer.bind("<Shift-Return>", lambda _event: None)

        def show_saved(name, count):
            for child in after_save.winfo_children():
                child.destroy()
            self.fit_wrap(tk.Label(after_save, text=f"Saved {count} card{'s' if count != 1 else ''} to {name}.", bg=surface, fg=COLORS["green"], font=self.font("Segoe UI Semibold", 11), wraplength=self.px(360), justify="left"))
            ttk.Button(after_save, text="Study this set", cursor="hand2", command=lambda: self.study_deck(name)).pack(fill="x", pady=(self.px(8), 0))

        def save():
            name = setbuilder.clean_set_name(name_var.get())
            if not name:
                self.toast_message("Name your set first.")
                name_entry.focus_set()
                return
            # Whatever is still in the boxes is part of the set too.
            typed = setbuilder.typed_item(question.get(), answer.get("1.0", "end"))
            if typed:
                items.append(typed)
            if normalize_space(notes.get("1.0", "end")):
                items.extend(setbuilder.notes_to_items(notes.get("1.0", "end"), prompt.get(), make_questions=normalize_space(prompt.get()) in ("", setbuilder.DEFAULT_PROMPT)))
            if not items and not any(self.pending_media.values()):
                self.toast_message("Add at least one card first.")
                return
            chunks = [f"{item['prompt']} => {item['answer'] or SELF_CHECK_ANSWER}" if item["kind"] in ("qa", "ai") else item.get("source") or item["answer"] for item in items]
            self.store.add_capture(Capture(title=name, deck=name, notes="\n".join(chunks), chunks=chunks, **self.pending_media))
            new_cards = []
            for index, item in enumerate(items, 1):
                if aiflow.is_ai_item(item):
                    # AI cards keep their "Made with AI" label and the picture
                    # or PDF page they came from.
                    cues = dict(self.pending_media)
                    cues.update({kind: item[kind] for kind in ("image", "text_file") if item.get(kind)})
                    new_cards.append(Card(deck=name, front=item["prompt"], back=item["answer"] or SELF_CHECK_ANSWER, pathway=f"{ai.AI_PATHWAY} > {name}", association=item.get("association") or ai.AI_NOTE, **cues))
                    continue
                association = "Typed or pasted as a question and answer." if item["kind"] == "qa" else "Made from pasted notes."
                new_cards.append(Card(deck=name, front=item["prompt"], back=item["answer"] or SELF_CHECK_ANSWER, pathway=f"Set > {name} > Card {index}", association=association, **self.pending_media))
            if not new_cards:
                new_cards.append(Card(deck=name, front=f"What does the attached cue help you remember about {name}?", back=f"Use the attached media to recall {name}.", pathway=f"Set > {name} > Cue", association="Use attached media as a memory cue.", **self.pending_media))
            # One save for the whole batch instead of one per card.
            self.store.add_cards(new_cards)
            items.clear()
            question.delete(0, "end")
            answer.delete("1.0", "end")
            notes.delete("1.0", "end")
            self.pending_media = {"text_file": "", "image": "", "audio": "", "video": ""}
            for kind, label in labels.items():
                label.configure(text=f"No {self.MEDIA_NAMES.get(kind, kind)} selected")
            self.view_drafts["capture"] = {"name": name}
            refresh()
            show_saved(name, len(new_cards))
            self.toast_message(f"Saved {len(new_cards)} card{'s' if len(new_cards) != 1 else ''} to {name}.")

        save_button.configure(command=save)
        clear_button.configure(command=clear_items)
        name_var.trace_add("write", update_heading)
        show_mode()
        show_more()
        refresh()
        if not name_var.get():
            name_entry.focus_set()
        self.register_draft_saver("capture", lambda: {
            "name": name_var.get(),
            "mode": mode.get(),
            "prompt": prompt.get(),
            "question": question.get(),
            "answer": answer.get("1.0", "end").strip(),
            "notes": notes.get("1.0", "end").strip(),
            "items": [dict(item) for item in items],
            "more_open": more_open.get(),
            "pending_media": dict(self.pending_media),
            "ai_source": ai_source.get(),
            "ai_text": ai_text.get("1.0", "end").strip(),
            "ai_file": ai_file["path"],
            "ai_count": ai_count.get(),
            "ai_style": ai_style_var.get(),
            "ai_examples": ai_examples.get("1.0", "end").strip(),
        })
        if getattr(self, "_ai_choose_file", False):
            self._ai_choose_file = False
            self.after(200, lambda: self.current_view == "capture" and ai_panel.winfo_exists() and choose_ai_file())

    def media_summary(self, item):
        parts = []
        names = {"text_file": "Text", "image": "Image", "audio": "Audio", "video": "Video"}
        for kind in ("text_file", "image", "audio", "video"):
            path = getattr(item, kind, "")
            if path:
                parts.append(f"{names[kind]}: {Path(path).name}")
        return " | ".join(parts)

    def attachment(self, path):
        """The attached file, only if it is in this profile's attachments folder (see media.attachment_file)."""
        return media.attachment_file(path, self.store.attachment_dir)

    def open_media(self, path):
        target = self.attachment(path)
        if target is None:
            self.toast_message("Media file was not found.")
            return
        try:
            system_open(target)
        except OSError as exc:
            self.dialog_alert("Could not open media", str(exc), "error")

    def audio_play_button(self, parent, path):
        """Play/Stop inside the app; falls back to the default player if needed."""
        button = ttk.Button(parent, text="\u25b6 Play Audio")
        self.add_tooltip(button, "Play the attached audio here. Press again to stop.")

        def playing():
            target = self.attachment(path)
            return target is not None and self.audio_player.path == str(target) and self.audio_player.is_playing()

        def watch():
            if not button.winfo_exists():
                return
            if playing():
                button.after(250, watch)
            else:
                button.configure(text="\u25b6 Play Audio")

        def toggle():
            if playing():
                self.audio_player.stop()
                button.configure(text="\u25b6 Play Audio")
                return
            target = self.attachment(path)
            if target is None:
                self.toast_message("Audio file was not found.")
                return
            if self.audio_player.play(target):
                button.configure(text="\u25a0 Stop")
                button.after(250, watch)
            else:
                self.open_media(path)

        button.configure(command=toggle)
        return button

    def image_photo(self, path, max_width=620, max_height=360):
        """A Tk image of any picture Windows can read, scaled to fit (cached)."""
        source = self.attachment(path)
        if source is None:
            return None
        width, height = self.px(max_width), self.px(max_height)
        preview = media.image_preview(source, self.store.attachment_dir / "previews", width, height)
        if preview is None:
            return None
        key = str(preview)
        photo = self.preview_photos.get(key)
        if photo is None:
            try:
                photo = tk.PhotoImage(file=key)
            except tk.TclError:
                return None
            if len(self.preview_photos) > 40:
                self.preview_photos.clear()
            self.preview_photos[key] = photo
        return photo

    def render_media_controls(self, parent, item):
        media = [(kind, getattr(item, kind, "")) for kind in ("text_file", "image", "audio", "video") if getattr(item, kind, "")]
        if not media:
            return
        panel = self.card(parent, "AltCard.TFrame", 16)
        panel.pack(fill="x", pady=(8, 12))
        ttk.Label(panel, text="Attached cues", style="AltH2.TLabel").pack(anchor="w")
        ttk.Label(panel, text=self.media_summary(item), style="AltMuted.TLabel", wraplength=1040).pack(anchor="w", pady=(4, 10))
        action_row = ttk.Frame(panel, style="AltCard.TFrame")
        action_row.pack(fill="x")
        for index, (kind, path) in enumerate(media):
            label = "Note" if kind == "text_file" else kind.title()
            if kind == "audio":
                button = self.audio_play_button(action_row, path)
            else:
                action = "Open" if kind == "text_file" else "View" if kind == "image" else "Play"
                button = ttk.Button(action_row, text=f"{action} {label}", command=lambda value=path: self.open_media(value))
                self.add_tooltip(button, "Opens in your photo viewer." if kind == "image" else "Opens in your video player." if kind == "video" else "Opens the full note.")
            button.grid(row=0, column=index, sticky="ew", padx=(0 if index == 0 else 8, 0))
            action_row.columnconfigure(index, weight=1)

        for kind, path in media:
            source = self.attachment(path)
            if kind == "text_file" and source is not None:
                try:
                    preview = extract_document_text(source).strip()
                except Exception:
                    preview = ""
                if preview:
                    text_panel = self.card(panel, "WarmCard.TFrame", 12)
                    text_panel.pack(fill="x", pady=(10, 0))
                    ttk.Label(text_panel, text="Note preview", style="WarmH2.TLabel").pack(anchor="w")
                    ttk.Label(text_panel, text=preview[:900] + ("..." if len(preview) > 900 else ""), style="WarmCard.TLabel", wraplength=1000).pack(anchor="w", pady=(4, 0))
            elif kind == "image":
                photo = self.image_photo(path)
                if photo:
                    self.media_images.append(photo)
                    holder = tk.Frame(panel, bg=COLORS["alt"])
                    holder.pack(fill="x", pady=(10, 0))
                    tk.Label(holder, image=photo, bg=COLORS["alt"]).pack(anchor="w")
            elif kind == "video":
                hint = "Videos play in your usual video player."
                ttk.Label(panel, text=hint, style="AltMuted.TLabel", wraplength=1040).pack(anchor="w", pady=(8, 0))

    def resource_items(self, limit=3):
        pool = list(reversed(self.store.captures)) + list(reversed(self.store.cards))
        return [item for item in pool if any(getattr(item, kind, "") for kind in ("text_file", "image", "audio", "video"))][:limit]

    def render_resource_strip(self, parent, title="Study resources"):
        # A small practice-hub strip keeps notes and media nearby without
        # turning every study page into a full library view.
        items = self.resource_items()
        if not items:
            return
        panel = self.card(parent, "AltCard.TFrame", 14)
        panel.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(panel, text=title, style="AltH2.TLabel").pack(anchor="w")
        ttk.Label(panel, text="Attached notes, images, audio, and video stay reachable from study pages.", style="AltMuted.TLabel", wraplength=980).pack(anchor="w", pady=(4, 8))
        for item in items:
            name = getattr(item, "title", "") or getattr(item, "front", "") or "Saved material"
            row = tk.Frame(panel, bg=COLORS["alt"])
            row.pack(fill="x", pady=(0, self.px(6)))
            tk.Label(row, text=name, bg=COLORS["alt"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 11), anchor="w").pack(side="left", fill="x", expand=True, padx=(0, self.px(8)))
            for kind, label, action in [
                ("text_file", "Note", "Read"),
                ("image", "Image", "Display"),
                ("audio", "Audio", "Play"),
                ("video", "Video", "Play"),
            ]:
                path = getattr(item, kind, "")
                if not path:
                    continue
                # Text buttons, like Edit/Remove in lists: filled buttons on
                # the tinted strip were lifted into dark boxes, one per file.
                button = ttk.Button(row, text=label, style="Link.TButton", cursor="hand2", width=0, command=lambda value=path: self.open_media(value))
                button.pack(side="left", padx=(self.px(2), 0))
                self.add_tooltip(button, f"{action} the attached {label.lower()} cue.")

    # Ways through the cards, as on the phone (mobile/src/features/queue.ts):
    # each is a fixed list taken when the session starts.
    REVIEW_MODES = {
        "due": "Due cards",
        "quick": "Quick 10",
        "weak": "Weak cards",
        "new": "New cards",
        "gentle": "Gentle review",
        "everyday": "Everyday cards",
    }

    def review_queue(self, mode, deck=None):
        """The cards a review session in `mode` goes through, for one set when `deck` is given."""
        store = self.store

        def in_deck(card):
            return not deck or (card.deck or "General") == deck

        due = store.due_cards(deck)
        if mode == "weak":
            return [card for card in store.weak_cards() if in_deck(card)][:20]
        if mode == "new":
            return [card for card in store.cards if card.repetitions == 0 and card.lapses == 0 and in_deck(card)][:20]
        if mode == "quick":
            # Compare by identity: `in` on a list of cards runs the dataclass
            # __eq__ over every field, which is slow with big sets.
            taken = {id(card) for card in due}
            extra = [card for card in store.weak_cards() if in_deck(card) and id(card) not in taken]
            return (due + extra)[:10]
        if mode == "gentle":
            everyday = [card for card in due if card.deck == "Everyday Memory"]
            return (everyday or due)[:8]
        if mode == "everyday":
            return [card for card in store.cards if card.deck == "Everyday Memory"][:8]
        return due

    def start_review(self, mode="due", deck=None, return_view=None):
        """Start a review session; False (with a message) when it has no cards."""
        deck = deck if deck is not None else self.deck_filter
        cards = self.review_queue(mode, deck)
        if not cards:
            self.toast_message({
                "due": "Nothing is due right now.",
                "weak": "No weak cards right now. Nice work.",
                "new": "No new cards waiting. Add some in Create.",
            }.get(mode, "No cards to review right now."))
            return False
        self.review_mode = mode
        self.review_deck = deck
        self.review_ids = [card.id for card in cards]
        self.review_total = len(cards)
        self.open_review(cards[0], return_view, "review")
        return True

    def next_review_card(self, done):
        """The card after `done` in this session, or None when it is finished."""
        if self.review_mode == "due":
            remaining = self.store.due_cards(self.review_deck)
            return remaining[0] if remaining else None
        self.review_ids = [card_id for card_id in self.review_ids if card_id != done.id]
        by_id = {card.id: card for card in self.store.cards}
        return next((by_id[card_id] for card_id in self.review_ids if card_id in by_id), None)

    def open_review(self, card=None, return_view=None, context="study"):
        self.review_card = card or self.current_review
        self.return_view = return_view or self.current_view or "study"
        self.review_context = context
        self.show_view("review")

    def review_progress_text(self):
        """A short line naming the session, such as "Quick 10 · 4 left"."""
        if self.review_context != "review":
            return ""
        if self.review_mode == "due":
            left = len(self.store.due_cards(self.review_deck))
        else:
            left = len(self.review_ids)
        name = self.REVIEW_MODES.get(self.review_mode, "Review")
        where = f" in {self.review_deck}" if self.review_deck else ""
        return f"{name}{where} \u00b7 {left} left"

    def view_review(self):
        draft = self.view_drafts.get("review", {})
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        card = self.review_card
        if card is not None and not any(item is card for item in self.store.cards):
            card = None  # deleted, or replaced by a sync, since the session started
        if card is None:
            # Opened from a link, the page finder or Back rather than from a
            # study mode: go through what's due.
            due = self.store.due_cards(self.deck_filter)
            previous = [view for view in getattr(self, "view_history", []) if view != "review"]
            self.return_view = previous[-1] if previous else "study"
            if due:
                card = due[0]
                self.review_mode, self.review_deck, self.review_context = "due", self.deck_filter, "review"
                self.review_ids = [item.id for item in due]
                self.review_total = len(due)
        panel = self.card(page.inner)
        panel.pack(fill="both", expand=True, padx=(0, 8))
        if not card:
            ttk.Label(panel, text="You're all caught up" if self.store.cards else "No cards yet", style="H2.TLabel").pack(anchor="w")
            ttk.Label(panel, text=("Nothing is due right now. Weaker cards or a quick quiz are good extra practice." if self.store.cards else "Make a set first, then come back to review it."), style="CardMuted.TLabel", wraplength=1040).pack(anchor="w", pady=(8, 16))
            if self.store.cards:
                self.button_row(panel, [("Practice weak cards", lambda: self.start_review("weak"), "Primary.TButton"), ("Quick quiz", lambda: self.show_view("quiz"), "TButton")])
            else:
                self.button_row(panel, [("Make a set", lambda: self.start_new_set(), "Primary.TButton")])
            return
        self.review_card = card
        # The phone's flow: question, an optional typed answer and one main
        # button; the answer and the four ratings come after. Showing every
        # step's buttons at once (ten of them) made the next move unclear.
        progress = self.review_progress_text()
        if progress:
            ttk.Label(panel, text=progress, style="CardMuted.TLabel").pack(anchor="w", pady=(0, self.px(8)))
        if quiz_questions.is_ai_card(card):
            self.ai_tag(panel, f"Q: {card.front}\nA: {card.back}").pack(anchor="w", pady=(0, self.px(10)))
        ttk.Label(panel, text=card.front, style="H2.TLabel", wraplength=1040).pack(anchor="w", pady=(0, 8))
        self.speak_button(panel, card.front).pack(anchor="w", pady=(0, 14))
        if self.accessibility.get("read_aloud"):
            self.after(250, lambda: self.speak(card.front))
        self.render_media_controls(panel, card)
        response = self.answer_area(panel, "Your answer (optional)", height=4)
        if draft.get("card_id") == card.id and draft.get("context") == self.review_context:
            response.insert("1.0", draft.get("response", ""))
        before = ttk.Frame(panel, style="Card.TFrame")
        before.pack(fill="x", pady=(self.px(10), 0))
        after = ttk.Frame(panel, style="Card.TFrame")

        def skip_for_today():
            self.store.bury_card(card, 1)
            self.toast_message("Skipped. It'll come back tomorrow and doesn't count as a miss.")
            self.review_card = None
            self.current_review = None
            self.view_drafts["review"] = {}
            next_card = self.next_review_card(card) if self.review_context == "review" else None
            if next_card is not None:
                self.open_review(next_card, self.return_view, "review")
            else:
                self.show_view(self.return_view)

        def undo_last_rating():
            pending = self.store.last_action
            action_card_id = pending["card_id"] if pending else None
            if self.store.undo_last():
                self.toast_message("Last rating undone.")
                restored = next((c for c in self.store.cards if c.id == action_card_id), None)
                if restored:
                    self.open_review(restored, self.return_view, "review")
                else:
                    self.show_view(self.return_view)
            else:
                self.toast_message("Nothing to undo yet.")

        def schedule_from_lab(quality, assessment=None):
            self.store.schedule(card, quality, assessment)
            self.toast_message("Review scheduled.")
            self.review_card = None
            self.current_review = None
            self.view_drafts["review"] = {}
            next_card = self.next_review_card(card) if self.review_context == "review" else None
            if next_card is not None:
                self.open_review(next_card, self.return_view, "review")
            else:
                self.show_view(self.return_view)

        def show_answer():
            """Swap the first step's buttons for the answer, Smart Check's
            verdict (when something was typed) and the ratings."""
            if after.winfo_manager():
                return
            typed = response.get("1.0", "end").strip()
            checked = None
            answer = tk.Frame(after, bg=COLORS["alt"], padx=self.px(18), pady=self.px(14))
            answer.pack(fill="x", pady=(0, self.px(12)))
            self.round_tk_panel(answer, radius=self.px(12))
            tk.Label(answer, text="Answer", bg=COLORS["alt"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10), anchor="w").pack(fill="x")
            if card.back == SELF_CHECK_ANSWER:
                saved = self.plain(
                    "This is a self-check card with no saved answer. Think about how well you remembered, then rate yourself below.",
                    "There is no saved answer for this one. Think about how well you remembered, then pick a button below.",
                )
            else:
                saved = card.back
                if typed:
                    checked = answer_assessment(typed, card.back)
            self.fit_wrap(tk.Label(answer, text=saved, bg=COLORS["alt"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 13), justify="left", anchor="w"), pady=(self.px(4), self.px(6)))
            if card.back != SELF_CHECK_ANSWER:
                self.speak_button(answer, card.back).pack(anchor="w")
            if checked:
                verdict = tk.Frame(after, bg=COLORS["surface"])
                verdict.pack(fill="x", pady=(0, self.px(10)))
                self.speak_button(verdict, self.describe_assessment(checked), "Read result", compact=True).pack(side="right", anchor="n")
                self.fit_wrap(tk.Label(verdict, text=self.describe_assessment(checked), bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 11), justify="left", anchor="w"), side="left", expand=True)
            if self.accessibility.get("read_aloud"):
                self.speak(card.back if not checked else self.describe_assessment(checked))
            before.pack_forget()
            after.pack(fill="x", pady=(self.px(10), 0))
            if self.review_context != "review":
                ttk.Button(after, text="Back", command=lambda: self.show_view(self.return_view)).pack(anchor="w")
                return
            suggested = checked["bucket"] if checked else None
            prompt = "How well did you remember it?" + (f" Smart Check suggests {self.rating_label(suggested)}." if suggested else "")
            ttk.Label(after, text=prompt, style="Card.TLabel").pack(anchor="w", pady=(0, self.px(8)))
            rating = ttk.Frame(after, style="Card.TFrame")
            rating.pack(fill="x")
            for index, (label, quality, key) in enumerate([("Again", 1, "1"), ("Review", 3, "2"), ("Good", 4, "3"), ("Easy", 5, "4")]):
                mark = "  \u2713" if label == suggested else ""
                use = checked if label == suggested else None
                button = ttk.Button(rating, text=f"{self.rating_label(label)}  ({key}){mark}", style=self.bucket_style(label), command=lambda value=quality, used=use: schedule_from_lab(value, used))
                button.grid(row=0, column=index, sticky="ew", padx=self.even_padx(index, 4, self.px(8)))
                self.add_tooltip(button, self.action_hint(label))
                rating.columnconfigure(index, weight=1, uniform="lab-rating")
            links = ttk.Frame(after, style="Card.TFrame")
            links.pack(fill="x", pady=(self.px(10), 0))
            if self.store.last_action:
                undo_button = ttk.Button(links, text=f"Undo last rating ({shortcut('Z')})", style="Link.TButton", width=0, command=undo_last_rating)
                undo_button.pack(side="left")
                self.add_tooltip(undo_button, "Misclick? Roll back the last card you rated.")

        show = ttk.Button(before, text="Show answer", style="Primary.TButton", cursor="hand2", command=show_answer)
        show.pack(fill="x")
        self.add_tooltip(show, "See the saved answer. If you typed one, Smart Check compares them and suggests a rating.")
        links = ttk.Frame(before, style="Card.TFrame")
        links.pack(fill="x", pady=(self.px(10), 0))
        if self.review_context == "review":
            skip_button = ttk.Button(links, text="Skip for today", style="Link.TButton", width=0, command=skip_for_today)
            skip_button.pack(side="left", padx=(0, self.px(8)))
            self.add_tooltip(skip_button, "Bury this card until tomorrow without affecting its stats. It doesn't count as a miss.")
        ttk.Button(links, text="Back", style="Link.TButton", width=0, command=lambda: self.show_view(self.return_view)).pack(side="left")
        response.bind("<Control-Return>", lambda _event: (show_answer(), "break")[1], add="+")
        if self.review_context == "review":
            self.bind_rating_hotkeys(schedule_from_lab, undo_last_rating)
        self.register_draft_saver("review", lambda: {
            "card_id": card.id,
            "context": self.review_context,
            "response": response.get("1.0", "end").strip(),
        })

    # ------------------------------------------------------------------
    # Quick Quiz: varied questions from build_quiz
    # ------------------------------------------------------------------
    QUIZ_ROUND = 10
    QUIZ_TYPE_LABELS = {
        "choice": "Multiple choice",
        "reverse": "Which one goes with it?",
        "cloze": "Fill in the blank",
        "truefalse": "True or false",
        "match": "Match them up",
        "order": "In order",
        "recall": "Type the answer",
    }

    def quiz_deck_options(self):
        return ["All sets"] + self.store.decks()

    def new_quiz_round(self, deck=None):
        """A fresh round: due and weak cards first, the last round's questions last."""
        prefs = self.store.preferences
        deck = deck or self.deck_filter or prefs.get("quiz_deck") or "All sets"
        if deck != "All sets" and deck not in self.store.decks():
            deck = "All sets"
        cards = [
            card for card in self.store.cards
            if (deck == "All sets" or (card.deck or "General") == deck) and normalize_space(card.back) and card.back != SELF_CHECK_ANSWER
        ]
        rng = quiz_questions.Rng(int(time.time() * 1000) & 0xFFFFFFFF)
        made = quiz_questions.build_quiz(cards, self.QUIZ_ROUND, rng, recent_ids=prefs.get("quiz_recent", []))
        prefs = aiflow.remember_round(prefs, [item["id"] for item in made])
        prefs["quiz_deck"] = "" if deck == "All sets" else deck
        self.store.preferences = prefs
        self.store.save()
        self.quiz = {"deck": deck, "questions": made, "index": 0, "score": 0, "answered": None, "match": None}
        return self.quiz

    def quiz_card(self, item):
        return next((card for card in self.store.cards if card.id == item.get("card_id")), None)

    def view_quiz(self):
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        host = self.card(page.inner)
        host.pack(fill="both", expand=True, padx=(0, 8))
        draft = self.view_drafts.get("quiz") or {}
        if isinstance(draft.get("questions"), list) and draft.get("deck"):
            self.quiz = dict(draft)
        else:
            self.new_quiz_round()
        self.register_draft_saver("quiz", lambda: dict(self.quiz or {}))
        self.render_quiz(host)

    def restart_quiz(self, host, deck=None):
        self.new_quiz_round(deck)
        self.render_quiz(host)

    def render_quiz(self, host):
        if not getattr(self, "_building_view", False) and not getattr(self, "_hidden_active", False):
            return self.smooth(lambda: self.render_quiz(host))()
        for child in host.winfo_children():
            child.destroy()
        self.clear_rating_hotkeys()
        quiz = self.quiz
        items = quiz.get("questions") or []
        surface = COLORS["surface"]

        top = ttk.Frame(host, style="Card.TFrame")
        top.pack(fill="x", pady=(0, self.px(18)))
        deck_var = tk.StringVar(value=quiz.get("deck") or "All sets")
        chooser = self.select_button(top, deck_var, self.quiz_deck_options(), on_change=lambda value: self.restart_quiz(host, value))
        chooser.pack(side="left")
        self.add_tooltip(chooser, "Quiz on one set, or mix all of them.")
        new_round = ttk.Button(top, text="New round", cursor="hand2", command=lambda: self.restart_quiz(host, deck_var.get()))
        new_round.pack(side="right")
        self.add_tooltip(new_round, "Start again with different questions. Cards that are due or need work come first.")

        if not items:
            ttk.Label(host, text="Nothing to quiz yet", style="H2.TLabel").pack(anchor="w")
            self.fit_wrap(ttk.Label(host, text="A quiz uses cards that have a saved answer. Add a few to this set, then come back.", style="CardMuted.TLabel", wraplength=self.px(640)), pady=(self.px(6), self.px(16)))
            ttk.Button(host, text="Make a study set", style="Primary.TButton", cursor="hand2", command=self.start_new_set).pack(anchor="w")
            return

        if quiz["index"] >= len(items):
            total = len(items)
            ttk.Label(host, text="Round finished", style="H2.TLabel").pack(anchor="w")
            summary = f"You got {quiz['score']} of {total} right."
            ttk.Label(host, text=summary, style="Card.TLabel").pack(anchor="w", pady=(self.px(8), self.px(6)))
            self.fit_wrap(ttk.Label(host, text="Your answers were saved to each card's review schedule. The next round starts with different questions.", style="CardMuted.TLabel", wraplength=self.px(640)), pady=(0, self.px(20)))
            row = ttk.Frame(host, style="Card.TFrame")
            row.pack(anchor="w")
            play = ttk.Button(row, text="Play again", style="Primary.TButton", cursor="hand2", command=lambda: self.restart_quiz(host, deck_var.get()))
            play.pack(side="left")
            self.add_tooltip(play, self.action_hint("Play Again"))
            ttk.Button(row, text="Back to Study", cursor="hand2", command=lambda: self.show_view("study")).pack(side="left", padx=(self.px(10), 0))
            if self.accessibility.get("read_aloud"):
                self.after(250, lambda: self.speak(f"Round finished. {summary}"))
            return

        item = items[quiz["index"]]
        card = self.quiz_card(item)
        answered = quiz.get("answered")
        meta = tk.Frame(host, bg=surface)
        meta.pack(fill="x")
        tk.Label(meta, text=f"Question {quiz['index'] + 1} of {len(items)}  ·  {self.QUIZ_TYPE_LABELS.get(item['type'], '')}", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11)).pack(side="left")
        tk.Label(meta, text=f"{quiz['score']} right", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11)).pack(side="right")
        if card is not None and quiz_questions.is_ai_card(card):
            self.ai_tag(host, f"Q: {card.front}\nA: {card.back}").pack(anchor="w", pady=(self.px(10), 0))
        prompt = ttk.Label(host, text=item["prompt"], style="H2.TLabel", wraplength=self.px(1000))
        self.fit_wrap(prompt, pady=(self.px(14), self.px(6)))
        if item["type"] == "cloze" and item.get("context"):
            self.fit_wrap(ttk.Label(host, text=f"From: {item['context']}", style="CardMuted.TLabel", wraplength=self.px(1000)), pady=(0, self.px(6)))
        options = item.get("options") or []
        if item["type"] == "match":
            spoken = item["prompt"] + " " + "; ".join(left for left, _right in item.get("pairs", []))
        else:
            spoken = item["prompt"] + (". The choices are: " + "; ".join(options) if options else "")
        self.speak_button(host, spoken).pack(anchor="w", pady=(self.px(6), self.px(16)))
        if self.accessibility.get("read_aloud") and not answered:
            self.after(250, lambda: self.speak(spoken))
        if card is not None:
            self.render_media_controls(host, card)

        body = ttk.Frame(host, style="Card.TFrame")
        body.pack(fill="x")
        if item["type"] == "match":
            self.render_quiz_match(host, body, item)
        elif options:
            self.render_quiz_options(host, body, item)
        else:
            self.render_quiz_typed(host, body, item)

        if answered:
            self.render_quiz_result(host, item, card, answered)
        else:
            skip = ttk.Button(host, text="Skip", style="Link.TButton", cursor="hand2", width=0, command=lambda: self.next_quiz_question(host, rate=False))
            skip.pack(anchor="w", pady=(self.px(14), 0))
            self.add_tooltip(skip, "Move on without an answer. The card's schedule doesn't change.")

    def render_quiz_options(self, host, body, item):
        answered = self.quiz.get("answered")
        for index, option in enumerate(item["options"]):
            style = "Choice.TButton"
            if answered:
                if index == item["answer_index"]:
                    style = "Choice.Good.TButton"
                elif index == answered.get("picked"):
                    style = "Choice.Again.TButton"
            mark = "  ✓" if answered and index == item["answer_index"] else ""
            number = f"{index + 1}.  " if index < 4 else ""
            button = ttk.Button(body, text=number + option + mark, style=style, cursor="hand2",
                                command=(lambda: None) if answered else (lambda value=index: self.pick_quiz_option(host, item, value)))
            button.pack(fill="x", pady=(0, self.px(8)))
        if not answered:
            # Number keys pick an option, like the rating keys in Test Lab;
            # they are cleared with the rating keys when the page changes.
            for index in range(min(4, len(item["options"]))):
                self.bind(f"<Key-{index + 1}>", lambda _event, value=index: self.current_view == "quiz" and not self.quiz.get("answered") and self.pick_quiz_option(host, item, value))
            self._hotkeys_bound = True

    def pick_quiz_option(self, host, item, index):
        correct = quiz_questions.check_answer(item, index)
        self.answer_quiz(host, correct, 4 if correct else 1, picked=index)

    def render_quiz_typed(self, host, body, item):
        answered = self.quiz.get("answered")
        entry = ttk.Entry(body, font=self.font("Segoe UI", 13))
        entry.pack(fill="x", pady=(0, self.px(10)))
        if answered:
            entry.insert(0, str(answered.get("picked") or ""))
            entry.state(["readonly"])
            return
        row = ttk.Frame(body, style="Card.TFrame")
        row.pack(fill="x")
        hint = ttk.Label(body, text="", style="CardMuted.TLabel")

        def check(_event=None):
            text = entry.get()
            if not normalize_space(text):
                self.toast_message("Type an answer first, or press Skip.")
                return "break"
            checked = answer_assessment(text, item["answer"])
            self.answer_quiz(host, checked["bucket"] in ("Good", "Easy"), checked["quality"], picked=text, assessment=checked)
            return "break"

        ttk.Button(row, text="Check", style="Primary.TButton", cursor="hand2", command=check).pack(side="left")
        if item.get("hint"):
            show_hint = ttk.Button(row, text="Show a hint", style="Link.TButton", cursor="hand2", width=0,
                                   command=lambda: (hint.configure(text=f"Hint: {item['hint']}"), hint.pack(anchor="w", pady=(self.px(10), 0))))
            show_hint.pack(side="left", padx=(self.px(10), 0))
        entry.bind("<Return>", check)
        entry.bind("<KP_Enter>", check)
        entry.focus_set()

    def render_quiz_match(self, host, body, item):
        """Click one on the left, then the one on the right that goes with it."""
        quiz = self.quiz
        state = quiz.get("match") or {"done": [], "left": None, "mistakes": 0}
        quiz["match"] = state
        pairs = item.get("pairs") or []
        rights = item.get("options") or []
        matched_rights = {pairs[index][1] for index in state["done"] if index < len(pairs)}
        finished = bool(quiz.get("answered"))
        grid = ttk.Frame(body, style="Card.TFrame")
        grid.pack(fill="x")
        grid.columnconfigure(0, weight=1, uniform="match")
        grid.columnconfigure(1, weight=1, uniform="match")

        def choose_left(index):
            state["left"] = index
            self.render_quiz(host)

        def choose_right(text):
            if state["left"] is None:
                self.toast_message("Pick one on the left first.")
                return
            if pairs[state["left"]][1] == text:
                state["done"].append(state["left"])
                state["left"] = None
                if len(state["done"]) >= len(pairs):
                    mistakes = state["mistakes"]
                    self.answer_quiz(host, mistakes == 0, 4 if mistakes == 0 else 3 if mistakes == 1 else 1, picked=mistakes)
                    return
            else:
                state["mistakes"] += 1
                self.toast_message("Those two don't go together. Try another.")
            self.render_quiz(host)

        for row, (left, _right) in enumerate(pairs):
            done = row in state["done"] or finished
            # Outlined rows like the other quiz answers; the picked one fills.
            style = "Choice.Good.TButton" if done else "Choice.On.TButton" if state["left"] == row else "Choice.TButton"
            ttk.Button(grid, text=left, style=style, cursor="hand2", command=(lambda: None) if done else (lambda i=row: choose_left(i))).grid(row=row, column=0, sticky="ew", padx=(0, self.px(8)), pady=(0, self.px(8)))
        for row, text in enumerate(rights):
            done = text in matched_rights or finished
            ttk.Button(grid, text=text, style="Choice.Good.TButton" if done else "Choice.TButton", cursor="hand2", command=(lambda: None) if done else (lambda t=text: choose_right(t))).grid(row=row, column=1, sticky="ew", pady=(0, self.px(8)))
        if not finished:
            tries = f"  ·  {state['mistakes']} wrong tr{'ies' if state['mistakes'] != 1 else 'y'}" if state["mistakes"] else ""
            self.fit_wrap(ttk.Label(body, text=f"Matched {len(state['done'])} of {len(pairs)}{tries}", style="CardMuted.TLabel", wraplength=self.px(640)), pady=(self.px(4), 0))

    def answer_quiz(self, host, correct, quality, picked=None, assessment=None):
        quiz = self.quiz
        if quiz.get("answered"):
            return
        quiz["answered"] = {"correct": bool(correct), "picked": picked, "quality": int(quality), "assessment": assessment}
        if correct:
            quiz["score"] += 1
        self.render_quiz(host)

    def render_quiz_result(self, host, item, card, answered):
        surface = COLORS["surface"]
        result = tk.Frame(host, bg=surface)
        result.pack(fill="x", pady=(self.px(12), 0))
        if item["type"] == "match":
            mistakes = answered.get("picked") or 0
            message = "All matched first time." if answered["correct"] else f"All matched, with {mistakes} wrong tr{'ies' if mistakes != 1 else 'y'}."
        elif answered["correct"]:
            message = "Correct."
        else:
            message = f"Not quite. The answer is {item['answer']}."
        self.fit_wrap(tk.Label(result, text=message, bg=surface, fg=COLORS["green"] if answered["correct"] else COLORS["ink"], font=self.font("Segoe UI Semibold", 14), justify="left", anchor="w", wraplength=self.px(1000)))
        if answered.get("assessment"):
            self.fit_wrap(tk.Label(result, text=self.describe_assessment(answered["assessment"]), bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11), justify="left", anchor="w", wraplength=self.px(1000)), pady=(self.px(4), 0))
        if card is not None and item["type"] not in ("recall", "match") and normalize_space(card.back) and comparable_text(card.back) != comparable_text(item["answer"]):
            self.fit_wrap(tk.Label(result, text=f"The card: {card.front} → {card.back}", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11), justify="left", anchor="w", wraplength=self.px(1000)), pady=(self.px(4), 0))
        if self.accessibility.get("read_aloud"):
            self.after(150, lambda: self.speak(message))
        suggested = {1: "Again", 2: "Again", 3: "Review", 4: "Good", 5: "Easy"}.get(answered["quality"], "Good")
        actions = ttk.Frame(host, style="Card.TFrame")
        actions.pack(fill="x", pady=(self.px(16), 0))
        last = self.quiz["index"] + 1 >= len(self.quiz["questions"])
        next_label = "See results" if last else "Next question"
        next_button = ttk.Button(actions, text=next_label, style="Primary.TButton", cursor="hand2", command=lambda: self.next_quiz_question(host))
        next_button.pack(side="left")
        self.add_tooltip(next_button, f"Saves “{self.rating_label(suggested)}” to this card's review schedule, then moves on. Enter does the same.")
        next_button.bind("<Return>", lambda _event: (self.next_quiz_question(host), "break")[1])
        next_button.focus_set()
        if card is not None:
            tk.Label(actions, text="or rate it yourself:", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11)).pack(side="left", padx=(self.px(16), self.px(8)))
            for label, quality in (("Again", 1), ("Review", 3), ("Good", 4), ("Easy", 5)):
                ttk.Button(actions, text=self.rating_label(label), style=self.bucket_style(label) if label == suggested else "TButton", cursor="hand2", command=lambda value=quality: self.next_quiz_question(host, quality=value)).pack(side="left", padx=(0, self.px(6)))

    def next_quiz_question(self, host, quality=None, rate=True):
        quiz = self.quiz
        items = quiz.get("questions") or []
        if quiz["index"] < len(items) and rate:
            answered = quiz.get("answered") or {}
            card = self.quiz_card(items[quiz["index"]])
            quality = quality if quality is not None else answered.get("quality")
            if card is not None and quality is not None:
                self.store.schedule(card, quality, answered.get("assessment"), method="quiz_choices" if self.quiz_mode == "choices" else "quiz")
        quiz["index"] += 1
        quiz["answered"] = None
        quiz["match"] = None
        self.render_quiz(host)

    # ------------------------------------------------------------------
    # AI notes and questions (memorypal/ai.py through MemoryPal's server)
    # ------------------------------------------------------------------
    def ai_tag(self, parent, content, kind="card", bg=None, report=True):
        """The "Made with AI, check it" label, with Report beside it."""
        bg = bg or COLORS["surface"]
        row = tk.Frame(parent, bg=bg)
        # A quiet note, not a warning: muted text on a faint chip, with one
        # small amber dot (the logo's) as the only colour.
        chip = tk.Label(row, text="\u25cf  Made with AI, check it", bg=self.blend_hex(bg, COLORS["muted"], 0.10), fg=COLORS["muted"],
                        font=self.font("Segoe UI", 10), padx=self.px(10), pady=self.px(3))
        chip.pack(side="left")
        self.add_tooltip(chip, "An AI wrote this from your notes or file. AI can be wrong: check it before you rely on it.")
        if not report:
            return row
        report = ttk.Button(row, text="Report", style="Link.TButton", cursor="hand2", width=0,
                            command=lambda: self.report_ai_content(kind, content() if callable(content) else content))
        report.pack(side="left", padx=(self.px(6), 0))
        self.add_tooltip(report, "Tell the MemoryPal team this AI content is wrong or inappropriate. Opens Send Feedback with it filled in; nothing is sent until you press Send.")
        return row

    def report_ai_content(self, kind, content):
        self.toast_message("Add what's wrong, then send it. Nothing is sent until you choose to.")
        self.open_feedback({"rating": "1", "category": aiflow.REPORT_CATEGORY, "page": "AI content", "note": aiflow.report_note(kind, content)})

    def ai_prefs(self):
        return self.store.preferences

    def set_ai_prefs(self, prefs):
        self.store.preferences = aiflow.normalize_preferences(prefs)
        self.store.save()

    def ai_remaining_text(self):
        return aiflow.remaining_text(aiflow.remaining_today(self.ai_prefs()))

    def ai_consent_dialog(self, parent=None):
        """The one-time AI screen: what is sent, to whom, and what Google may do with it.

        Shown before the first AI request (and when AI is turned back on in
        Settings). The wording follows PRIVACY_POLICY.md "AI features".
        """
        result = {"value": False}
        top, content, actions = self.dialog_window(
            "Use AI notes and questions?",
            "MemoryPal can make study notes and practice questions from notes, a PDF or a picture you choose, and talk through your cards with you as a live tutor. Before you turn it on:",
            parent=parent,
            width=680,
            resizable=True,
        )
        surface = COLORS["surface"]
        wrap = self.px(680 - 70)
        # Same five points, in the same words, as the phone (AiConsent.tsx).
        points = (
            ("What is sent", "Only what you choose for each request: the text, or the one PDF or picture, plus your existing card questions so the AI doesn't repeat them. For the live tutor: that session's cards and your voice while you talk. Nothing is sent until you press an AI button."),
            ("Who gets it", "It goes through MemoryPal's server to Google's Gemini API, which writes the notes or questions. Live tutor voice goes straight from your computer to Google. Our server doesn't keep any of it; it only counts your requests for the daily limit."),
            ("What Google may do", "We use Gemini's free tier. Google may keep what is sent, including your voice, use it to improve its products, and people at Google may read or listen to it."),
            ("Don't send private things", "No health details, ID numbers, passwords or other people's personal information."),
            ("Check what it makes", f"AI can be wrong. AI cards are labelled \u201cMade with AI, check it\u201d, and you can report a bad result. You need a MemoryPal account, and each account gets up to {aiflow.AI_DAILY_LIMIT} AI requests a day."),
        )
        for title, body in points:
            block = tk.Frame(content, bg=surface)
            block.pack(fill="x", pady=(0, self.px(7)))
            tk.Label(block, text=title, bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 12), anchor="w").pack(fill="x")
            self.fit_wrap(tk.Label(block, text=body, bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11), wraplength=wrap, justify="left", anchor="w"), pady=(self.px(2), 0))
        footer = tk.Frame(content, bg=surface)
        footer.pack(fill="x", pady=(self.px(4), 0))
        links = [("Privacy policy", cloud_config.PRIVACY_URL), ("Google's Gemini API terms", aiflow.GEMINI_TERMS_URL)]
        for index, (text, url) in enumerate((text, url) for text, url in links if url):
            link = tk.Label(footer, text=text, bg=surface, fg=COLORS["primary"], font=self.font("Segoe UI Semibold", 11), cursor="hand2")
            link.pack(side="left", padx=(0 if index == 0 else self.px(16), 0))
            self.keyboard_link(link, lambda _event, address=url: open_web_page(address))
        tk.Label(content, text="You can turn AI off again at any time in Settings.", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 10), anchor="w").pack(fill="x", pady=(self.px(8), 0))

        def finish(value):
            result["value"] = value
            top.destroy()

        later = ttk.Button(actions, text="Not now", cursor="hand2", command=lambda: finish(False))
        later.grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        allow = self.solid_button(actions, "Allow", lambda: finish(True), COLORS["primary"])
        allow.grid(row=0, column=1, sticky="ew")
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        self.present_dialog(top)
        top.bind("<Escape>", lambda _event: finish(False))
        later.focus_set()
        top.wait_window()
        if result["value"]:
            self.set_ai_prefs(aiflow.give_consent(self.ai_prefs()))
            self.toast_message("AI notes and questions are on. Only what you choose is sent.")
        return result["value"]

    def ai_sign_in_prompt(self, message=None):
        choice = self.dialog_choice(
            "Sign in to use AI",
            message or "AI notes and questions run through MemoryPal's server, so they need a free MemoryPal account. Everything else works without one.",
            [("sign_in", "Sign in"), ("create", "Create an account"), ("account", "Open account settings"), ("cancel", "Not now")],
        )
        if choice in ("sign_in", "create"):
            self.open_account_dialog(choice)
        elif choice == "account":
            self.show_view("settings")
        return False

    def ai_ready(self):
        """Sign-in and the one-time consent, before any AI request."""
        state = aiflow.gate(self.ai_prefs(), self.account.signed_in, cloud.configured())
        if state == "not_configured":
            self.dialog_alert("AI isn't ready yet", ai.friendly("not_configured"))
            return False
        if state == "sign_in":
            return self.ai_sign_in_prompt()
        if state == "consent":
            return self.ai_consent_dialog()
        return True

    def show_ai_error(self, error):
        if aiflow.needs_sign_in(error):
            self.ai_sign_in_prompt(aiflow.error_message(error))
            return
        if aiflow.error_code(error) == "limit_reached":
            self.set_ai_prefs(aiflow.remember_remaining(self.ai_prefs(), 0))
        self.dialog_alert(aiflow.error_title(error), aiflow.error_message(error), "error")

    def choose_ai_source_file(self):
        """Ask for a PDF or picture and copy it into the profile; returns its path or None."""
        import shutil
        from tkinter import filedialog

        selected = filedialog.askopenfilename(parent=self, title="Choose a PDF or picture", filetypes=aiflow.SOURCE_FILETYPES + [("All files", "*.*")])
        if not selected:
            return None
        source = Path(selected)
        if source.suffix.lower() not in aiflow.SOURCE_SUFFIXES:
            self.dialog_alert("That file can't be used", "AI notes can read PDFs and PNG, JPEG or WEBP pictures.", "error")
            return None
        try:
            size = source.stat().st_size
        except OSError:
            self.dialog_alert("That file can't be opened", f"“{source.name}” couldn't be opened.", "error")
            return None
        if size > ai.MAX_FILE_BYTES:
            self.dialog_alert("That file is too big", ai.friendly("file_too_large"), "error")
            return None
        self.store.attachment_dir.mkdir(parents=True, exist_ok=True)
        target = self.store.attachment_dir / f"{uuid4().hex}{source.suffix.lower()}"
        try:
            shutil.copy2(source, target)
        except OSError:
            self.dialog_alert("Couldn't copy the file", f"“{source.name}” couldn't be copied into MemoryPal.", "error")
            return None
        return str(target)

    def ai_status_bar(self, parent, before=None):
        """A progress line with Cancel for a running AI request (hidden until shown)."""
        surface = COLORS["surface"]
        frame = tk.Frame(parent, bg=surface)
        bar = SweepBar(frame, width=self.px(160), height=max(4, self.px(5)), track=COLORS["alt"], fill=COLORS["primary"], bg=surface)
        label = tk.Label(frame, text="", bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI", 11), anchor="w", justify="left")
        cancel = ttk.Button(frame, text="Cancel", cursor="hand2")
        bar.pack(side="left", padx=(0, self.px(12)))
        cancel.pack(side="right")
        label.pack(side="left", fill="x", expand=True)
        status = {}

        def alive():
            try:
                return frame.winfo_exists()
            except tk.TclError:
                return False

        def show(text, on_cancel):
            if not alive():
                return
            label.configure(text=text)
            cancel.configure(command=on_cancel)
            options = {"fill": "x", "pady": (self.px(12), 0)}
            if before is not None:
                options["before"] = before
            frame.pack(**options)
            if not self.accessibility.get("reduce_motion"):
                bar.start(18)

        def update(text):
            if alive():
                label.configure(text=text)

        def hide():
            if alive():
                bar.stop()
                frame.pack_forget()

        status.update(show=show, update=update, hide=hide, alive=alive)
        return status

    def run_ai_request(self, action, status, on_result, text="", file_path="", deck="", count=10, style="", examples=""):
        """Send one AI request on a worker thread; `status` shows progress and Cancel.

        on_result(result) runs on the UI thread with make_notes() output
        ({"notes"}) or make_questions() output plus "rows" (set-builder rows
        with pictures attached). Failures become a friendly message.
        """
        if self.ai_job is not None and self.ai_job.state() == "running":
            self.toast_message("An AI request is already running. Wait for it, or cancel it.")
            return False
        if not normalize_space(text) and not file_path:
            self.toast_message("Add some notes or choose a file first.")
            return False
        if not self.ai_ready():
            return False
        account = self.account
        folder = self.store.attachment_dir
        title = deck or (Path(file_path).stem if file_path else "")
        avoid = [card.front for card in self.store.cards if not deck or (card.deck or "General") == deck] if action == "questions" else []

        def work():
            if action == "notes":
                return {"notes": ai.make_notes(account, text=text, file_path=file_path or None, title=title, style=style)}
            made = ai.make_questions(account, text=text, file_path=file_path or None, count=count, avoid=avoid, title=title, style=style, examples=examples)
            pictures = {}
            if aiflow.source_kind(file_path) == "pdf":
                pages = [item["page"] for item in made["questions"] if item.get("page")]
                pictures = aiflow.page_images(file_path, pages, folder, Path(file_path).stem)
            made["rows"] = aiflow.staged_from_questions(made["questions"], deck or "General", title, file_path or "", pictures)
            return made

        job = aiflow.Job(work).start()
        self.ai_job = job
        started = time.monotonic()
        status["show"](aiflow.progress_text(action, 0), job.cancel)

        def poll():
            state = job.state()
            if state == "running":
                status["update"](aiflow.progress_text(action, time.monotonic() - started))
                self.after(200, poll)
                return
            if self.ai_job is job:
                self.ai_job = None
            status["hide"]()
            if state == "cancelled":
                self.toast_message("Cancelled. Nothing was added.")
                return
            if state == "failed":
                self.show_ai_error(job.error)
                return
            result = job.result or {}
            remaining = (result.get("notes") or result).get("remaining")
            self.set_ai_prefs(aiflow.remember_remaining(self.ai_prefs(), remaining))
            on_result(result)

        self.after(200, poll)
        return True

    def add_rows_to_set_draft(self, rows, deck=""):
        """Put AI rows in the set builder's draft (when its page isn't showing them)."""
        if self.current_view == "capture":
            self.save_current_draft()
        draft = self.capture_draft()
        draft["items"] = [dict(item) for item in draft.get("items", []) if item] + [dict(row) for row in rows]
        if deck and not setbuilder.clean_set_name(draft.get("name")):
            draft["name"] = deck
        self.view_drafts["capture"] = draft

    def show_ai_notes(self, notes, deck="", source=""):
        self.ai_notes = {"notes": notes, "deck": deck, "source": source, "saved": False}
        self.show_view("ainotes")

    def view_ainotes(self):
        """AI study notes, readable and scrollable, with read aloud, save and report."""
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        panel = self.card(page.inner)
        panel.pack(fill="both", expand=True, padx=(0, self.px(8)))
        surface = COLORS["surface"]
        state = self.ai_notes
        if not state:
            ttk.Label(panel, text="No AI notes yet", style="H2.TLabel").pack(anchor="w")
            self.fit_wrap(ttk.Label(panel, text="Open a set, choose Make with AI, and press Make notes.", style="CardMuted.TLabel", wraplength=self.px(640)), pady=(self.px(self.TITLE_GAP), self.px(16)))
            ttk.Button(panel, text="Make with AI", style="Primary.TButton", cursor="hand2", command=lambda: self.start_new_set(mode="Make with AI")).pack(anchor="w")
            return
        notes = state["notes"]
        full_text = ai.notes_text(notes)
        head = tk.Frame(panel, bg=surface)
        head.pack(fill="x")
        self.speak_button(head, full_text, "Read aloud").pack(side="right", anchor="n", padx=(self.px(12), 0))
        title = tk.Label(head, text=notes.get("title") or "Study notes", bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI Bold", 22), justify="left", anchor="w", wraplength=self.px(820))
        self.fit_wrap(title, side="left", expand=True)
        meta = tk.Frame(panel, bg=surface)
        meta.pack(fill="x", pady=(self.px(10), 0))
        self.ai_tag(meta, full_text, kind="notes").pack(side="left")
        source_name = f"From {Path(state['source']).suffix.lstrip('.').upper()} you chose" if state.get("source") else "From your notes"
        info = "  ·  ".join(part for part in (source_name, f"Set: {state['deck']}" if state.get("deck") else "", self.ai_remaining_text()) if part)
        tk.Label(meta, text=info, bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 10)).pack(side="left", padx=(self.px(12), 0))

        body = tk.Frame(panel, bg=surface)
        body.pack(fill="x", pady=(self.px(18), 0))
        wrap = self.px(960)
        for section in notes.get("sections", []):
            block = tk.Frame(body, bg=surface)
            block.pack(fill="x", pady=(0, self.px(18)))
            heading_row = tk.Frame(block, bg=surface)
            heading_row.pack(fill="x")
            spoken = ". ".join([section.get("heading", "")] + section.get("bullets", []))
            self.speak_button(heading_row, spoken, "Read this part", compact=True).pack(side="right", anchor="n")
            if section.get("heading"):
                self.fit_wrap(tk.Label(heading_row, text=section["heading"], bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 15), justify="left", anchor="w", wraplength=wrap), side="left", expand=True)
            for bullet in section.get("bullets", []):
                line = tk.Frame(block, bg=surface)
                line.pack(fill="x", pady=(self.px(6), 0))
                tk.Label(line, text="•", bg=surface, fg=COLORS["primary"], font=self.font("Segoe UI Semibold", 12)).pack(side="left", anchor="n", padx=(self.px(4), self.px(10)))
                self.fit_wrap(tk.Label(line, text=bullet, bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI", 12), justify="left", anchor="w", wraplength=wrap), side="left", expand=True)
        terms = notes.get("key_terms", [])
        if terms:
            box = tk.Frame(body, bg=COLORS["alt"], padx=self.px(20), pady=self.px(16))
            box.pack(fill="x", pady=(0, self.px(18)))
            tk.Label(box, text="Key terms", bg=COLORS["alt"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 15), anchor="w").pack(fill="x", pady=(0, self.px(6)))
            for item in terms:
                line = tk.Frame(box, bg=COLORS["alt"])
                line.pack(fill="x", pady=(self.px(4), 0))
                self.fit_wrap(tk.Label(line, text=f"{item['term']}  —  {item['definition']}", bg=COLORS["alt"], fg=COLORS["ink"], font=self.font("Segoe UI", 12), justify="left", anchor="w", wraplength=wrap))
        if not notes.get("sections") and not terms:
            ttk.Label(body, text="The AI didn't send back any notes for this. Try more text or a clearer file.", style="CardMuted.TLabel").pack(anchor="w")

        actions = ttk.Frame(panel, style="Card.TFrame")
        actions.pack(fill="x", pady=(self.px(6), 0))
        status = self.ai_status_bar(panel)

        def save_notes():
            deck = state.get("deck") or ""
            if not deck:
                deck = self.dialog_text("Save notes to a set", "Which set are these notes for?", initial=setbuilder.clean_set_name(self.capture_draft().get("name")))
                if not deck:
                    return
                state["deck"] = deck
            self.store.add_capture(Capture(**aiflow.notes_capture_fields(notes, deck, state.get("source", ""))))
            state["saved"] = True
            self.toast_message(f"Notes saved to {deck}. Find them in the Library.")
            self.show_view("ainotes")

        def questions_from_notes():
            deck = state.get("deck") or setbuilder.clean_set_name(self.capture_draft().get("name"))

            def done(result):
                rows = result.get("rows", [])
                if not rows:
                    self.dialog_alert("No questions this time", "The AI couldn't make questions from these notes. Try again, or add more detail.")
                    return
                self.add_rows_to_set_draft(rows, deck)
                self.show_view("capture")
                self.toast_message(f"Made {len(rows)} question{'s' if len(rows) != 1 else ''}. Check them, edit or remove any, then save the set.")

            self.run_ai_request("questions", status, done, text=full_text, deck=deck)

        save_label = "Saved" if state.get("saved") else (f"Save notes to {state['deck']}" if state.get("deck") else "Save notes to a set")
        save = ttk.Button(actions, text=save_label, style="Primary.TButton", cursor="hand2", command=save_notes, state="disabled" if state.get("saved") else "normal")
        save.pack(side="left")
        self.add_tooltip(save, "Keep these notes in the set, as notes you can read in the Library.")
        make = ttk.Button(actions, text="Make questions from these notes", cursor="hand2", command=questions_from_notes)
        make.pack(side="left", padx=(self.px(10), 0))
        self.add_tooltip(make, "Sends these notes to the AI for practice questions, which you check in the set builder before saving. Uses one AI request.")
        ttk.Button(actions, text="Back to the set", cursor="hand2", command=lambda: self.show_view("capture")).pack(side="left", padx=(self.px(10), 0))

    def edit_staged_item(self, item):
        """Change a staged card's question and answer before the set is saved. True if changed."""
        result = {"value": False}
        top, content, actions = self.dialog_window("Edit card", "Change the question or answer. Nothing is saved until you save the set.", width=560, resizable=True)
        ttk.Label(content, text="Question", style="CardMuted.TLabel").pack(anchor="w")
        question = ttk.Entry(content, font=self.font("Segoe UI", 12))
        question.insert(0, item.get("prompt", ""))
        question.pack(fill="x", pady=(self.px(4), self.px(12)))
        ttk.Label(content, text="Answer", style="CardMuted.TLabel").pack(anchor="w")
        answer = self.text_box(content, 3, 12)
        answer.insert("1.0", item.get("answer", ""))
        answer.pack(fill="both", expand=True, pady=(self.px(4), 0))
        error = FormMessage(content, pady=(self.px(6), 0), text="", bg=COLORS["surface"], fg=COLORS["again_fg"], font=self.font("Segoe UI", 10), anchor="w")

        def submit():
            prompt = normalize_space(question.get())
            if not prompt:
                error.configure(text="A card needs a question.")
                return
            item["prompt"] = prompt
            item["answer"] = normalize_space(answer.get("1.0", "end"))
            result["value"] = True
            top.destroy()

        ttk.Button(actions, text="Cancel", command=top.destroy).grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        self.solid_button(actions, "Save", submit, COLORS["primary"]).grid(row=0, column=1, sticky="ew")
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        self.present_dialog(top)
        top.bind("<Escape>", lambda _event: top.destroy())
        question.focus_set()
        top.wait_window()
        return result["value"]

    def render_ai_settings(self, parent):
        card = self.card(parent, "Card.TFrame", 22)
        card.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(card, text="AI features", style="H2.TLabel").pack(anchor="w")
        self.fit_wrap(ttk.Label(
            card,
            text="Make study notes and practice questions from your notes, a PDF or a picture. On unless you turn it off here, and it needs a MemoryPal account. "
                 "Only what you choose is sent, to Google's Gemini API through MemoryPal's server. On Gemini's free tier Google may keep it, use it to improve its products, and people may read it, so don't send private or sensitive information.",
            style="CardMuted.TLabel",
            wraplength=self.px(1040),
        ), pady=(self.px(4), self.px(12)))
        enabled = tk.BooleanVar(value=aiflow.has_consent(self.ai_prefs()))

        def changed(checked):
            if checked:
                self.ai_consent_dialog()
            else:
                self.set_ai_prefs(aiflow.withdraw_consent(self.ai_prefs()))
                self.toast_message("AI features are off. Nothing more will be sent.")
            self.show_view("settings")

        self.check_toggle(card, enabled, "Use AI notes and questions", on_change=changed, fit=True).pack(fill="x", pady=(0, self.px(10)))
        remaining = self.ai_remaining_text()
        limit = f"Each account can make up to {aiflow.AI_DAILY_LIMIT} AI requests a day; the count starts again every day."
        self.fit_wrap(ttk.Label(card, text=f"{limit} {remaining}." if remaining and not remaining.endswith(".") else f"{limit} {remaining}".strip(), style="CardMuted.TLabel", wraplength=self.px(1040)), pady=(0, self.px(4)))
        if liveaudio.available():
            self.render_microphone_choice(card)
        if cloud_config.PRIVACY_URL:
            link = tk.Label(card, text="How AI uses your data (privacy policy)", bg=COLORS["surface"], fg=COLORS["primary"], font=self.font("Segoe UI", 10), cursor="hand2")
            link.pack(anchor="w", pady=(self.px(6), 0))
            self.keyboard_link(link, lambda _event: open_web_page(cloud_config.PRIVACY_URL))

    DEFAULT_MICROPHONE = "System default"

    def microphone_file(self):
        return Path(app_paths.DATA_DIR) / "microphone.txt"

    def saved_microphone(self):
        """The chosen microphone's name on this computer ("" = the system default)."""
        try:
            return self.microphone_file().read_text(encoding="utf-8").strip()[:200]
        except OSError:
            return ""

    def render_microphone_choice(self, parent):
        row = tk.Frame(parent, bg=COLORS["surface"])
        row.pack(fill="x", pady=(self.px(10), self.px(4)))
        tk.Label(row, text="Microphone for the AI tutor", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 11)).pack(side="left", padx=(0, self.px(12)))
        names = [name for name, _default in liveaudio.input_devices()]
        saved = self.saved_microphone()
        if saved and saved not in names:
            names.append(saved)
        choice = tk.StringVar(value=saved or self.DEFAULT_MICROPHONE)

        def chosen(value):
            try:
                path = self.microphone_file()
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("" if value == self.DEFAULT_MICROPHONE else value, encoding="utf-8")
            except OSError:
                self.toast_message("Couldn't save the microphone choice.")
                return
            self.toast_message(f"The AI tutor will listen with: {value}.")

        self.select_button(row, choice, [self.DEFAULT_MICROPHONE] + names, on_change=chosen).pack(side="left", fill="x", expand=True)

    # ------------------------------------------------------------------
    # Notifications: the week's reminders, shown by Windows or macOS
    # ------------------------------------------------------------------
    NOTIFY_REFRESH_MS = 10 * 60 * 1000

    def notification_settings(self):
        return notifications.normalize_settings((self.store.preferences or {}).get("notifications"))

    def set_notification_settings(self, **changes):
        settings = self.notification_settings()
        settings.update(changes)
        prefs = dict(self.store.preferences or {})
        prefs["notifications"] = notifications.normalize_settings(settings)
        self.set_ai_prefs(prefs)
        self.refresh_notifications(force=True)

    def refresh_notifications(self, force=False):
        """Hand the next week's notifications to the system, if they changed.

        Run when MemoryPal starts, closes, switches profile, the settings
        change, and every few minutes while it is open, so studying takes
        back a reminder about what was just done.
        """
        if not desktopnotify.supported():
            return
        try:
            planned = notifications.plan_notifications(self.store, self.notification_settings())
        except Exception:
            return
        signature = desktopnotify.signature(planned)
        if not force and signature == getattr(self, "_notify_signature", None):
            return
        if not planned and getattr(self, "_notify_signature", None) is None and not self.notification_settings()["enabled"] and not force:
            # Never turned on in this run: nothing of ours to take back.
            self._notify_signature = signature
            return
        self._notify_signature = signature
        desktopnotify.schedule(planned, app_paths.DATA_DIR / "notifications")

    def keep_notifications_fresh(self):
        self.refresh_notifications()
        self._notify_after = self.after(self.NOTIFY_REFRESH_MS, self.keep_notifications_fresh)

    def close_app(self):
        try:
            self.refresh_notifications()
        finally:
            self.destroy()

    def send_test_notification(self):
        planned = notifications.plan_notifications(self.store, self.notification_settings())
        if desktopnotify.send_test(planned, app_paths.DATA_DIR / "notifications"):
            self._notify_signature = desktopnotify.signature(planned)
            self.toast_message("A sample notification is on its way.")
        else:
            self.dialog_alert("Notifications aren't available", "This computer didn't accept MemoryPal's notification. Check that notifications are allowed for MemoryPal in the system settings.", "error")

    def render_notification_settings(self, parent):
        card = self.card(parent, "Card.TFrame", 22)
        card.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(card, text="Notifications", style="H2.TLabel").pack(anchor="w")
        settings = self.notification_settings()
        system = "Windows" if sys.platform == "win32" else "macOS" if IS_MAC else ""
        where = f"{system} shows them even when MemoryPal is closed, and studying takes back the ones you no longer need." if system else "They need Windows or macOS, so this computer won't show them."
        self.fit_wrap(ttk.Label(
            card,
            text=f"Reminders about what's waiting for you: due cards, your study plan, tests and streaks. {where} The same choices as on the phone.",
            style="CardMuted.TLabel",
            wraplength=self.px(1040),
        ), pady=(self.px(4), self.px(12)))
        enabled = tk.BooleanVar(value=settings["enabled"])

        def switched(checked):
            self.set_notification_settings(enabled=bool(checked))
            self.show_view("settings")

        self.check_toggle(card, enabled, "Study notifications", on_change=switched, fit=True).pack(fill="x", pady=(0, self.px(10)))
        if not settings["enabled"]:
            return

        time_labels = {time: datetime(2000, 1, 1, *notifications.clock(time)).strftime("%I:%M %p").lstrip("0") for time in notifications.REMINDER_TIMES}
        time_labels[notifications.BEST_TIME] = "Best time for you"
        quiet_labels = {quiet: "Off" if quiet == "off" else " to ".join(datetime(2000, 1, 1, *notifications.clock(part)).strftime("%I:%M %p").lstrip("0") for part in quiet.split("-")) for quiet in notifications.QUIET_CHOICES}
        choices = tk.Frame(card, bg=COLORS["surface"])
        choices.pack(fill="x", pady=(0, self.px(12)))
        for column, (title, labels, key) in enumerate((("Reminder time", time_labels, "time"), ("Quiet hours", quiet_labels, "quiet"))):
            box = tk.Frame(choices, bg=COLORS["surface"])
            box.grid(row=0, column=column, sticky="ew", padx=self.even_padx(column, 2, self.px(12)))
            choices.columnconfigure(column, weight=1, uniform="notify")
            ttk.Label(box, text=title, style="CardMuted.TLabel").pack(anchor="w")
            by_label = {label: value for value, label in labels.items()}
            variable = tk.StringVar(value=labels[settings[key]])
            self.select_button(box, variable, list(labels.values()), on_change=lambda label, key=key, by_label=by_label: self.set_notification_settings(**{key: by_label[label]})).pack(fill="x", pady=(self.px(4), 0))
        if settings["time"] == notifications.BEST_TIME:
            self.fit_wrap(ttk.Label(card, text="The hour you usually get the most right, once MemoryPal has seen enough of your practice. Until then, 7:00 PM. Nothing shows in quiet hours.", style="CardMuted.TLabel", wraplength=self.px(1040)), pady=(0, self.px(10)))

        toggle_grid = tk.Frame(card, bg=COLORS["surface"])
        toggle_grid.pack(fill="x", pady=(0, self.px(12)))
        rows = [(kind, notifications.KIND_LABELS[kind]) for kind in notifications.KINDS]
        for index, (kind, (label, detail)) in enumerate(rows + [("one_a_day", ("At most one a day", "Only the most useful notification each day."))]):
            on = settings["one_a_day"] if kind == "one_a_day" else kind in settings["kinds"]
            var = tk.BooleanVar(value=on)

            def toggled(checked, kind=kind):
                if kind == "one_a_day":
                    self.set_notification_settings(one_a_day=bool(checked))
                    return
                current = set(self.notification_settings()["kinds"])
                current.add(kind) if checked else current.discard(kind)
                self.set_notification_settings(kinds=[each for each in notifications.KINDS if each in current])

            row = self.check_toggle(toggle_grid, var, f"{label}: {detail}", on_change=toggled, bg=COLORS["surface"], wraplength=470, fit=True)
            row.grid(row=index // 2, column=index % 2, sticky="ew", padx=self.even_padx(index % 2, 2, self.px(12)), pady=(0 if index < 2 else self.px(8), 0))
            toggle_grid.columnconfigure(index % 2, weight=1, uniform="notify-toggles")
        if desktopnotify.supported():
            self.button_row(card, [("Send a test notification", self.send_test_notification, "TButton")], "Card.TFrame")

    # ------------------------------------------------------------------
    # Talk-back study: hands-free review
    # ------------------------------------------------------------------
    def talkback_queue(self):
        """Cards with saved answers: due ones first, else ones that need work."""
        answerable = lambda cards: [card for card in cards if normalize_space(card.back) and card.back != SELF_CHECK_ANSWER]
        due = answerable(self.store.due_cards(self.deck_filter))
        if due:
            return due[:20], False
        pool = self.store.weak_cards()
        if self.deck_filter:
            pool = [card for card in pool if (card.deck or "General") == self.deck_filter]
        return answerable(pool)[:10], True

    def stop_talkback(self):
        state, self.talkback = self.talkback, None
        self.listener.stop()
        if state is not None and state.get("tutor") is not None:
            # Leaving the page ends the call; results the tutor saved are kept.
            state["tutor"].stop()
            self.save_live_ratings(state["tutor"])
        if state is not None:
            pulse = state.get("pulse")
            if pulse:
                try:
                    self.after_cancel(pulse)
                except tk.TclError:
                    pass

    # ------------------------------------------------------------------
    # Live AI tutor: Talk-back as a spoken conversation (Gemini Live)
    # ------------------------------------------------------------------
    def live_tutor_possible(self):
        """This copy has the audio packages and a cloud to ask for the conversation."""
        return liveaudio.available() and cloud.configured()

    def talkback_choice(self, panel, queue, practicing):
        """Talk-back's first screen: the live AI tutor, or classic Talk-back (offline)."""
        surface = COLORS["surface"]
        ttk.Label(panel, text="How would you like to practice?", style="H2.TLabel").pack(anchor="w")
        count = len(queue)
        lead = "Nothing is due right now, so this uses cards that need more practice. " if practicing else ""
        self.fit_wrap(tk.Label(panel, text=f"{lead}{count} card{'s' if count != 1 else ''} ready.", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 12), justify="left", anchor="w", wraplength=self.px(760)), pady=(self.px(6), self.px(18)))

        def option(title, body, icon, command, primary):
            box = self.card(panel, "Card.TFrame", 18)
            box.pack(fill="x", pady=(0, self.px(12)))
            row = tk.Frame(box, bg=surface)
            row.pack(fill="x")
            self.icon_badge(row, icon, 40).pack(side="left", padx=(0, self.px(14)))
            text = tk.Frame(row, bg=surface)
            text.pack(side="left", fill="x", expand=True)
            tk.Label(text, text=title, bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 14), anchor="w").pack(anchor="w")
            self.fit_wrap(tk.Label(text, text=body, bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11), justify="left", anchor="w", wraplength=self.px(640)))
            ttk.Button(row, text="Start", style="Primary.TButton" if primary else "TButton", cursor="hand2", command=command).pack(side="right", padx=(self.px(14), 0))

        def live():
            if not self.ai_ready():
                return
            self._talkback_mode = "live"
            self.show_view("talkback")

        def classic():
            self._talkback_mode = "classic"
            self.show_view("talkback")

        option("Talk with the AI tutor", "A real conversation, like a voice call. Answer in your own words, talk over it, ask for a hint or why. It saves how you did on each card. Needs the internet and uses one AI request.", "mic", live, True)
        option("Classic Talk-back", "Each question is read aloud and you type the answer. Works offline." if not CLASSIC_VOICE_ANSWERS else "Each question is read aloud and you answer by voice or by typing. Works offline.", "speaker", classic, False)

    def save_live_ratings(self, tutor):
        for card, outcome in tutor.take_ratings():
            assessment = livetutor.live_assessment(outcome)
            if assessment is not None and card in self.store.cards:
                self.store.schedule(card, assessment["quality"], assessment, method="tutor")

    def view_live_tutor(self, panel, queue):
        surface = COLORS["surface"]
        cards = queue[:ai.MAX_LIVE_CARDS]
        state = {"token": self.route_token, "tutor": None, "pulse": None, "levels": {"tutor": 0.0, "you": 0.0}, "shown": 0.0, "phase": ""}
        self.talkback = state

        def alive():
            return self.talkback is state and state["token"] == self.route_token and panel.winfo_exists()

        top = tk.Frame(panel, bg=surface)
        top.pack(fill="x")
        progress = tk.Label(top, text="", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11))
        progress.pack(side="left")
        clock = tk.Label(top, text="", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11))
        clock.pack(side="right")

        size = self.px(200)
        orb = tk.Canvas(panel, width=size, height=size, bg=surface, highlightthickness=0)
        orb.pack(pady=(self.px(24), self.px(8)))
        status = tk.Label(panel, text="Connecting to your tutor…", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 14))
        status.pack()
        tutor_line = tk.Label(panel, text="", bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI", 15), justify="left", anchor="w", wraplength=self.px(860))
        self.fit_wrap(tutor_line, pady=(self.px(22), 0))
        you_line = tk.Label(panel, text="", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 12), justify="left", anchor="w", wraplength=self.px(860))
        self.fit_wrap(you_line, pady=(self.px(6), 0))

        controls = ttk.Frame(panel, style="Card.TFrame")
        controls.pack(fill="x", pady=(self.px(22), 0))
        icon_size = self.px(18)

        def control(text, icon, command, style="TButton"):
            drop = self.text_icon_drop(self.style.lookup(style, "font") or self.font("Segoe UI", 11))
            image = self.dropped_icon(self.line_icon(icon, icon_size, self.on_color(COLORS["primary"]) if style == "Primary.TButton" else COLORS["ink"]), drop)
            # Its own greyed icon for the disabled state: without one, Tk
            # covers the icon with a dotted stipple that reads as a box.
            dim = self.dropped_icon(self.line_icon(icon, icon_size, COLORS["muted"]), drop)
            spec = (image, "disabled", dim) if image is not None and dim is not None else image
            button = ttk.Button(controls, text=f" {text}", image=spec or "", compound="left", style=style, cursor="hand2", command=command)
            button._memorypal_icon = (image, dim)
            return button

        mute = control("Mute", "mic", lambda: state["tutor"] and state["tutor"].set_muted(not state["tutor"].muted))
        mute.pack(side="left")
        mute.state(["disabled"])
        end = control("End", "stop", lambda: state["tutor"] and state["tutor"].stop())
        end.pack(side="left", padx=(self.px(10), 0))
        hint = "Say \u201cskip\u201d, \u201cgive me a hint\u201d or \u201cwhy?\u201d at any time. AI can be wrong."
        self.fit_wrap(tk.Label(panel, text=f"{hint} {liveaudio.permission_hint()}".strip(), bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 10), justify="left", anchor="w", wraplength=self.px(860)), pady=(self.px(14), 0))

        orb_cache = {}
        orb_steps = 32

        def orb_image(colour, halo_fill, step):
            """A smooth (supersampled) halo + core for one swell step, cached."""
            key = (colour, halo_fill, step)
            if key in orb_cache:
                return orb_cache[key]
            modules = self.pillow_modules()
            if modules is None:
                return None
            Image, ImageDraw, ImageTk = modules
            grow = step / orb_steps
            scale = 4
            big = size * scale
            picture = Image.new("RGBA", (big, big), (0, 0, 0, 0))
            pen = ImageDraw.Draw(picture)
            middle = big / 2
            halo = big * self.ORB_HALO * (1 + self.ORB_SWELL * grow)
            core = big * self.ORB_CORE * (1 + self.ORB_SWELL * grow)
            pen.ellipse((middle - halo, middle - halo, middle + halo, middle + halo), fill=halo_fill)
            pen.ellipse((middle - core, middle - core, middle + core, middle + core), fill=colour)
            picture = picture.resize((size, size), Image.LANCZOS)
            orb_cache[key] = ImageTk.PhotoImage(picture)
            return orb_cache[key]

        orb_items = {"orb": None, "icon": None, "drawn": None}

        def draw(who, muted):
            # A soft circle that swells with whoever is speaking: the tutor in the
            # app's colour, you in green. Runs every frame (see animate) and is
            # drawn from cached smooth images, so it stays round and fluid.
            state["who"], state["muted_now"] = who, muted
            target = 0.0 if muted else state["levels"].get(who or "you", 0.0) if who else 0.0
            # Ease towards the loudness by the time passed (the same feel at
            # 60Hz or 144Hz): about 22% of the way per 60Hz frame.
            now = time.perf_counter()
            elapsed = min(0.1, max(0.0, now - state.get("drawn_at", now - 1 / 60)))
            state["drawn_at"] = now
            state["shown"] += (target - state["shown"]) * (1 - 0.78 ** (elapsed * 60))
            grow = 0.0 if self.accessibility.get("reduce_motion") else min(1.0, state["shown"])
            colour = COLORS["line"] if muted else COLORS["green"] if who == "you" else COLORS["primary"]
            step = round(grow * orb_steps)
            # The halo tint changes with grow too: quantise it with the step.
            halo_fill = self.blend_hex(surface, colour, 0.16 + 0.2 * step / orb_steps)
            icon_name = "mic" if who == "you" or muted else "speaker"
            drawn = (colour, halo_fill, step, icon_name)
            if drawn == orb_items["drawn"]:
                return
            orb_items["drawn"] = drawn
            middle = size / 2
            picture = orb_image(colour, halo_fill, step)
            if picture is None:
                orb.delete("all")
                orb_items["orb"] = orb_items["icon"] = None
                core = size * self.ORB_CORE * (1 + self.ORB_SWELL * step / orb_steps)
                halo = size * self.ORB_HALO * (1 + self.ORB_SWELL * step / orb_steps)
                orb.create_oval(middle - halo, middle - halo, middle + halo, middle + halo, fill=halo_fill, outline="")
                orb.create_oval(middle - core, middle - core, middle + core, middle + core, fill=colour, outline="")
            elif orb_items["orb"] is None:
                orb.delete("all")
                orb_items["orb"] = orb.create_image(middle, middle, image=picture)
            else:
                orb.itemconfigure(orb_items["orb"], image=picture)
            image = self.line_icon(icon_name, self.px(44), self.on_color(colour))
            if image is not None:
                if orb_items["icon"] is None or picture is None:
                    orb_items["icon"] = orb.create_image(middle, middle, image=image)
                else:
                    orb.itemconfigure(orb_items["icon"], image=image)
                orb._memorypal_icon = image

        def animate(_now=None):
            # Every screen refresh (FrameClock); poll() updates text at 12 fps.
            if not alive() or state["tutor"] is None or not orb.winfo_exists():
                state["frame"] = None
                return False
            draw(state.get("who", ""), state.get("muted_now", False))
            if state.get("frame") is None:
                state["frame"] = ("tutor-orb", str(orb))
                FrameClock.of(self).add(state["frame"], animate)
            return True

        def on_level(who, value):
            state["levels"][who] = value  # from the audio thread: a plain float swap

        def show_error(message):
            for child in panel.winfo_children():
                child.destroy()
            ttk.Label(panel, text="Live tutor", style="H2.TLabel").pack(anchor="w")
            self.fit_wrap(ttk.Label(panel, text=message, style="Card.TLabel", wraplength=self.px(760)), pady=(self.px(8), self.px(20)))
            row = ttk.Frame(panel, style="Card.TFrame")
            row.pack(anchor="w")

            def again():
                self._talkback_mode = "live"
                self.show_view("talkback")

            def classic():
                self._talkback_mode = "classic"
                self.show_view("talkback")

            ttk.Button(row, text="Try again", style="Primary.TButton", cursor="hand2", command=again).pack(side="left")
            ttk.Button(row, text="Use classic Talk-back", cursor="hand2", command=classic).pack(side="left", padx=(self.px(10), 0))

        def show_done(snap):
            for child in panel.winfo_children():
                child.destroy()
            rated = [r for r in snap.results if r.outcome != "skipped"]
            right = sum(1 for r in rated if r.outcome == "right")
            ttk.Label(panel, text="Nice work", style="H2.TLabel").pack(anchor="w")
            ttk.Label(panel, text=f"{right} of {len(rated)} right" if rated else "No cards answered this time", style="Card.TLabel").pack(anchor="w", pady=(self.px(8), self.px(16)))
            missed = [r for r in snap.results if r.outcome != "right"]
            if missed:
                tk.Label(panel, text="Worth another look", bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 13)).pack(anchor="w", pady=(0, self.px(6)))
                for result in missed:
                    self.fit_wrap(tk.Label(panel, text=result.card.front, bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI", 12), justify="left", anchor="w", wraplength=self.px(860)))
                    detail = f"You said \u201c{result.said}\u201d. Answer: {result.card.back}" if result.said else f"Answer: {result.card.back}"
                    self.fit_wrap(tk.Label(panel, text=detail, bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11), justify="left", anchor="w", wraplength=self.px(860)), pady=(0, self.px(10)))
            row = ttk.Frame(panel, style="Card.TFrame")
            row.pack(anchor="w", pady=(self.px(10), 0))

            def again():
                self._talkback_mode = "live"
                self.show_view("talkback")

            ttk.Button(row, text="Talk again", style="Primary.TButton", cursor="hand2", command=lambda: self.ai_ready() and again()).pack(side="left")
            ttk.Button(row, text="Back to Study", cursor="hand2", command=lambda: self.show_view("study")).pack(side="left", padx=(self.px(10), 0))

        def poll():
            if not alive():
                return
            tutor = state["tutor"]
            tutor.tick()
            self.save_live_ratings(tutor)
            snap = tutor.snapshot()
            if snap.phase == "done":
                state["tutor"] = None
                show_done(snap)
                return
            if snap.phase == "error":
                state["tutor"] = None
                kept = len(snap.results)
                show_error(snap.error + (f" {kept} card{'s' if kept != 1 else ''} saved before it stopped." if kept else ""))
                return
            connecting = snap.phase == "connecting"
            progress.configure(text=f"{len(snap.results)} of {snap.total} cards")
            clock.configure(text="" if connecting else f"{snap.seconds_left // 60}:{snap.seconds_left % 60:02d} left")
            status.configure(text="Connecting to your tutor…" if connecting else "Muted. Press Unmute to answer." if snap.muted else "Tutor is talking. Jump in any time." if snap.speaking == "tutor" else "Listening…")
            tutor_line.configure(text=snap.tutor_line)
            you_line.configure(text=f"You: {snap.you_line}" if snap.you_line else "")
            if not connecting and state["phase"] != "live":
                mute.state(["!disabled"])
            if snap.muted != state.get("muted"):
                state["muted"] = snap.muted
                mute.configure(text=" Unmute" if snap.muted else " Mute")
            state["phase"] = snap.phase
            state["who"] = "you" if snap.speaking == "you" else "tutor" if snap.speaking == "tutor" else ""
            state["muted_now"] = snap.muted
            if state.get("frame") is None:
                animate()
            state["pulse"] = self.after(80, poll)

        def started(result, error):
            if not alive():
                return
            if error is not None:
                if aiflow.needs_sign_in(error):
                    self.ai_sign_in_prompt(aiflow.error_message(error))
                if aiflow.error_code(error) == "limit_reached":
                    self.set_ai_prefs(aiflow.remember_remaining(self.ai_prefs(), 0))
                show_error(aiflow.error_message(error))
                return
            if result.get("remaining") is not None:
                self.set_ai_prefs(aiflow.remember_remaining(self.ai_prefs(), result["remaining"]))
            by_key = {key: cards[index] for key, index in result["keys"].items()}
            tutor = livetutor.LiveTutor(result["token"], result["setup"], by_key, result["minutes"], livetutor.open_websocket, liveaudio.LiveAudio(on_level, self.saved_microphone()))
            state["tutor"] = tutor
            self.stop_speaking()
            tutor.start()
            poll()

        draw("", False)
        progress.configure(text=f"0 of {min(len(cards), ai.MAX_LIVE_CARDS)} cards")
        deck = self.deck_filter or ""
        self.run_in_background(lambda: ai.start_live(self.account, cards, deck), started)

    def view_talkback(self):
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        panel = self.card(page.inner)
        panel.pack(fill="both", expand=True, padx=(0, self.px(8)))
        surface = COLORS["surface"]
        queue, practicing = self.talkback_queue()
        if not queue:
            ttk.Label(panel, text="Nothing to practice yet", style="H2.TLabel").pack(anchor="w")
            self.fit_wrap(ttk.Label(panel, text="Talk-back study needs cards with saved answers. Make a study set with questions and answers, then come back.", style="CardMuted.TLabel", wraplength=self.px(640)), pady=(self.px(6), self.px(16)))
            ttk.Button(panel, text="Make a study set", style="Primary.TButton", command=self.start_new_set).pack(anchor="w")
            return
        mode = self.__dict__.pop("_talkback_mode", "")
        if mode == "live":
            self.view_live_tutor(panel, queue)
            return
        if not mode and self.live_tutor_possible():
            self.talkback_choice(panel, queue, practicing)
            return
        voice_wanted = bool(self.accessibility.get("listen_answers", True))
        state = {
            "queue": queue, "index": 0, "right": 0, "answered": 0, "paused": False,
            # Typed answers until the recogniser is confirmed (and always off Windows).
            "typed": True, "can_listen": False, "phase": "idle", "silences": 0,
            "token": self.route_token, "pulse": None,
        }
        self.talkback = state

        top = tk.Frame(panel, bg=surface)
        top.pack(fill="x")
        progress = tk.Label(top, text="", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11))
        progress.pack(side="left")
        score = tk.Label(top, text="", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11))
        score.pack(side="right")
        if practicing:
            self.fit_wrap(tk.Label(panel, text="Nothing is due right now, so this round uses cards that need more practice.", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11), justify="left", wraplength=self.px(640)), pady=(self.px(4), 0))

        question = tk.Label(panel, text="", bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI Bold", 24), justify="left", anchor="w", wraplength=self.px(900))
        self.fit_wrap(question, pady=(self.px(28), self.px(20)))

        # The listening indicator: a dot (red while the microphone is open,
        # like a recording light) with a plain status line beside it.
        status_row = tk.Frame(panel, bg=surface)
        status_row.pack(fill="x")
        dot_size = self.px(14)
        # The dot and icon drop to the middle of the status words' capitals
        # (a Label's text sits low in its line box on Windows).
        status_font = self.font("Segoe UI Semibold", 13)
        status_drop = 2 * self.text_icon_drop(status_font)
        dot = tk.Canvas(status_row, width=dot_size, height=dot_size, bg=surface, highlightthickness=0)
        dot.pack(side="left", padx=(0, self.px(10)), pady=(status_drop, 0))
        status_icon = tk.Label(status_row, bg=surface)
        status_icon.pack(side="left", padx=(0, self.px(8)), pady=(status_drop, 0))
        status = tk.Label(status_row, text="", bg=surface, fg=COLORS["ink"], font=status_font, anchor="w", justify="left")
        status.pack(side="left", fill="x", expand=True)

        heard = tk.Label(panel, text="", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 12), justify="left", anchor="w", wraplength=self.px(900))
        self.fit_wrap(heard, pady=(self.px(14), 0))
        feedback = tk.Label(panel, text="", bg=surface, fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 14), justify="left", anchor="w", wraplength=self.px(900))
        self.fit_wrap(feedback, pady=(self.px(6), 0))

        typed_row = ttk.Frame(panel, style="Card.TFrame")
        typed_entry = ttk.Entry(typed_row, font=self.font("Segoe UI", 13))
        typed_entry.pack(side="left", fill="x", expand=True, padx=(0, self.px(10)))
        check_button = ttk.Button(typed_row, text="Check", style="Primary.TButton", cursor="hand2")
        # As tall as the answer box beside it.
        check_button.pack(side="left", fill="y")
        typed_anchor = ttk.Frame(panel, style="Card.TFrame")
        typed_anchor.pack(fill="x", pady=(self.px(18), 0))

        # "You said" and the verdict take room only once they have words: two
        # empty lines left a 74px hole between the status and the answer box.
        def show_line(label, text, **options):
            label.configure(text=text, **options)
            if not text:
                label.pack_forget()
            elif label.winfo_manager() != "pack":
                spot = (feedback if label is heard and feedback.winfo_manager() == "pack"
                        else typed_row if typed_row.winfo_manager() == "pack" else typed_anchor)
                label.pack(fill="x", anchor="w", pady=(self.px(14) if label is heard else self.px(6), 0), before=spot)

        heard.pack_forget()
        feedback.pack_forget()

        controls = ttk.Frame(panel, style="Card.TFrame")
        controls.pack(fill="x", pady=(self.px(18), 0))
        notice = tk.Label(panel, text="", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11), justify="left", anchor="w", wraplength=self.px(900))
        self.fit_wrap(notice, pady=(self.px(16), 0))
        hint = tk.Label(panel, text="", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI", 11), justify="left", anchor="w", wraplength=self.px(900))
        self.fit_wrap(hint, pady=(self.px(6), 0))

        icon_size = self.px(18)

        def control(text, icon, command, style="TButton"):
            drop = self.text_icon_drop(self.style.lookup(style, "font") or self.font("Segoe UI", 11))
            image = self.dropped_icon(self.line_icon(icon, icon_size, self.on_color(COLORS["primary"]) if style == "Primary.TButton" else COLORS["ink"]), drop)
            # Its own greyed icon for the disabled state: without one, Tk
            # covers the icon with a dotted stipple that reads as a box.
            dim = self.dropped_icon(self.line_icon(icon, icon_size, COLORS["muted"]), drop)
            spec = (image, "disabled", dim) if image is not None and dim is not None else image
            button = ttk.Button(controls, text=f" {text}", image=spec or "", compound="left", style=style, cursor="hand2", command=command)
            button._memorypal_icon = (image, dim)
            return button

        def say(text):
            # Without a system voice, say so once per round, not on every card.
            if not self.speak(text, quiet=state.get("voice_warned", False)):
                state["voice_warned"] = True

        def alive():
            return self.talkback is state and state["token"] == self.route_token and panel.winfo_exists()

        def later(ms, callback):
            if alive():
                self.after(ms, lambda: alive() and callback())

        def set_status(text, kind):
            """kind: reading, listening, typing, checking, paused, done."""
            status.configure(text=text)
            icon_name = {"reading": "speaker", "listening": "mic", "typing": "keyboard", "paused": "pause"}.get(kind)
            image = self.line_icon(icon_name, icon_size, COLORS["ink"]) if icon_name else None
            status_icon.configure(image=image or "")
            status_icon._memorypal_icon = image
            colour = {"listening": COLORS["danger"], "reading": COLORS["primary"], "typing": COLORS["primary"]}.get(kind, COLORS["line"])
            draw_dot(colour)
            if state.get("pulse"):
                self.after_cancel(state["pulse"])
                state["pulse"] = None
            if kind == "listening" and not self.accessibility.get("reduce_motion"):
                pulse(True)

        def draw_dot(colour):
            dot.delete("all")
            dot.create_oval(1, 1, dot_size - 1, dot_size - 1, fill=colour, outline=colour)

        def pulse(bright):
            if not alive() or state["phase"] != "listening":
                return
            draw_dot(COLORS["danger"] if bright else self.blend_hex(surface, COLORS["danger"], 0.35))
            state["pulse"] = self.after(520, lambda: pulse(not bright))

        def card():
            return state["queue"][state["index"]]

        def spoken(current):
            """(question, answer) to say: a real question for note cards with a "bit N" front."""
            made = quiz_questions.card_question(current, "recall", [current], quiz_questions.Rng(0))
            return (made["prompt"], made["answer"]) if made else (current.front, current.back)

        def update_counts():
            total = len(state["queue"])
            progress.configure(text=f"Card {min(state['index'] + 1, total)} of {total}")
            score.configure(text=f"{state['right']} right of {state['answered']}" if state["answered"] else "")

        def after_speech(then):
            """Run then() once the voice has finished (never listen over it)."""
            def wait():
                if not alive():
                    return
                if self.speaker.speaking():
                    later(150, wait)
                else:
                    later(self.pace(250), then)
            wait()

        def listen_seconds():
            return 20 if self.accessibility.get("more_time") else 12

        def warm_listener():
            """Load the recogniser while the voice is still talking, with this round's answers as hints."""
            if state["typed"] or not state["can_listen"]:
                return
            if "hints" not in state:
                answers = [spoken(current)[1] for current in state["queue"]]
                commands = [phrase for phrases in listen.SPOKEN_COMMANDS.values() for phrase in phrases]
                state["hints"] = commands + answers
            seconds = listen_seconds()
            # This card's answer first, so it is kept even in a very long round.
            hints = [spoken(card())[1]] + state["hints"]
            self.listener.prepare(hints, max_seconds=seconds, initial_silence=seconds / 2, end_silence=1.4)

        def ask():
            if not alive() or state["paused"]:
                return
            self.listener.stop()
            state["phase"] = "reading"
            state["silences"] = 0
            update_counts()
            question.configure(text=spoken(card())[0])
            show_line(heard, "")
            show_line(feedback, "")
            typed_entry.delete(0, "end")
            set_status("Reading the question", "reading")
            warm_listener()
            say(f"Question {state['index'] + 1}. {spoken(card())[0]}")
            after_speech(answer_turn)

        def answer_turn():
            if not alive() or state["paused"]:
                return
            if state["typed"] or not state["can_listen"]:
                state["phase"] = "typing"
                set_status("Type your answer, then press Enter", "typing")
                typed_entry.focus_set()
                return
            if not self.listener.prepared():
                warm_listener()
            if not self.listener.go():
                switch_to_typing("The microphone couldn't be started, so answers are typed for now.")
                return
            state["phase"] = "listening"
            state["mic_open"] = False
            # Say "Listening" only once the microphone really is open, so
            # the first words are never spoken into a recogniser still loading.
            set_status("Getting the microphone ready", "checking")
            poll_listener()

        def poll_listener():
            if not alive() or state["phase"] != "listening":
                return
            if not state["mic_open"] and self.listener.microphone_open():
                state["mic_open"] = True
                set_status("Listening. Say your answer.", "listening")
            result = self.listener.poll()
            if result is None:
                later(60 if not state["mic_open"] else 150, poll_listener)
                return
            if result.heard:
                command = next((found for found in map(listen.spoken_command, result.readings()[:2]) if found), None)
                if command == "repeat":
                    ask()
                elif command == "skip":
                    skip()
                elif command == "pause":
                    toggle_pause()
                elif command == "dont_know":
                    judge("", said="I don't know")
                else:
                    # The recogniser's other guesses at the same words count
                    # too: take whichever reading is closest to the answer.
                    expected = spoken(card())[1]
                    best = max(result.readings(), key=lambda reading: answer_assessment(reading, expected)["score"])
                    judge(best, said=best)
                return
            if result.status == "silence":
                state["silences"] += 1
                if state["silences"] >= 2:
                    toggle_pause(message="Paused because nothing was heard. Press Resume when you're ready.")
                    return
                state["phase"] = "reading"
                set_status("Didn't catch that. Listening again in a moment.", "reading")
                warm_listener()
                say("I didn't catch that.")
                after_speech(answer_turn)
                return
            switch_to_typing(f"Speech recognition stopped: {result.message} Answers are typed for now.")

        def switch_to_typing(message):
            state["typed"] = True
            self.listener.stop()
            notice.configure(text=message)
            refresh_controls()
            if state["phase"] in ("listening", "typing", "reading"):
                state["phase"] = "typing"
                set_status("Type your answer, then press Enter", "typing")
                typed_entry.focus_set()

        def judge(answer_text, said=""):
            if not alive() or state["phase"] not in ("listening", "typing"):
                return
            self.listener.stop()
            state["phase"] = "checking"
            current = card()
            expected = spoken(current)[1]
            checked = answer_assessment(answer_text, expected)
            correct = checked["bucket"] in ("Good", "Easy")
            state["answered"] += 1
            state["right"] += 1 if correct else 0
            self.store.schedule(current, checked["quality"], checked, method="talkback")
            show_line(heard, f"You said: {said}" if said else "")
            if correct:
                message = "Correct."
                show_line(feedback, message, fg=COLORS["green"])
            else:
                message = f"Not quite. The answer is {expected}."
                show_line(feedback, message, fg=COLORS["ink"])
            update_counts()
            set_status("Checking", "checking")
            say(message)
            after_speech(next_card)

        def next_card():
            if not alive():
                return
            state["index"] += 1
            if state["index"] >= len(state["queue"]):
                finish()
            else:
                ask()

        def skip():
            if not alive():
                return
            self.listener.stop()
            self.stop_speaking()
            state["paused"] = False
            refresh_controls()
            next_card()

        def repeat():
            if not alive():
                return
            self.stop_speaking()
            state["paused"] = False
            refresh_controls()
            ask()

        def toggle_pause(message=""):
            if not alive():
                return
            state["paused"] = not state["paused"]
            if state["paused"]:
                self.listener.stop()
                self.stop_speaking()
                state["phase"] = "paused"
                set_status(message or "Paused", "paused")
            else:
                ask()
            refresh_controls()

        def toggle_typing():
            if not state["can_listen"]:
                return
            state["typed"] = not state["typed"]
            notice.configure(text="")
            refresh_controls()
            if state["phase"] in ("listening", "typing"):
                self.listener.stop()
                state["phase"] = "typing" if state["typed"] else "reading"
                answer_turn()

        def check_typed(_event=None):
            if state["phase"] != "typing":
                return "break"
            text = typed_entry.get()
            judge(text, said=normalize_space(text) or "(nothing)")
            return "break"

        def finish():
            self.listener.stop()
            state["phase"] = "done"
            for child in panel.winfo_children():
                child.destroy()
            total = state["answered"]
            summary = f"You got {state['right']} of {total} right." if total else "Round finished."
            ttk.Label(panel, text="Round finished", style="H2.TLabel").pack(anchor="w")
            ttk.Label(panel, text=summary, style="Card.TLabel").pack(anchor="w", pady=(self.px(8), self.px(20)))
            row = ttk.Frame(panel, style="Card.TFrame")
            row.pack(anchor="w")
            ttk.Button(row, text="Study again", style="Primary.TButton", cursor="hand2", command=lambda: self.show_view("talkback")).pack(side="left")
            ttk.Button(row, text="Back to Study", cursor="hand2", command=lambda: self.show_view("study")).pack(side="left", padx=(self.px(10), 0))
            say(f"Round finished. {summary}")

        def refresh_controls():
            for child in controls.winfo_children():
                child.destroy()
            buttons = [
                control("Resume" if state["paused"] else "Pause", "play" if state["paused"] else "pause", toggle_pause),
                control("Repeat", "repeat", repeat),
                control("Skip", "skip", skip),
            ]
            if state["can_listen"]:
                buttons.append(control("Answer by voice" if state["typed"] else "Type instead", "mic" if state["typed"] else "keyboard", toggle_typing))
            for column, button in enumerate(buttons):
                button.grid(row=0, column=column, sticky="w", padx=(0 if column == 0 else self.px(10), 0))
            if state["typed"]:
                typed_row.pack(fill="x", pady=(self.px(14), 0), before=typed_anchor)
            else:
                typed_row.pack_forget()
            hint.configure(text="Say \"repeat\", \"skip\", \"pause\" or \"I don't know\" at any time." if state["can_listen"] and not state["typed"] else "")

        check_button.configure(command=check_typed)
        typed_entry.bind("<Return>", check_typed)
        typed_entry.bind("<KP_Enter>", check_typed)

        def recogniser_ready(available, _error=None):
            if not alive():
                return
            state["can_listen"] = bool(available) and voice_wanted
            state["typed"] = not state["can_listen"]
            if not available and not getattr(self, "_talkback_notice_given", False):
                # Said once per run of the app, not on every card.
                self._talkback_notice_given = True
                text = ("This computer has no offline speech recogniser, so type your answers. Questions and results are still read aloud."
                        if not listen.platform_supported() else
                        "Windows speech recognition isn't set up on this computer, so type your answers. Questions and results are still read aloud.")
                notice.configure(text=text)
                refresh_controls()
                # Say it once too, since this mode is meant to be used by ear.
                say("Type your answers. I'll still read the questions and results aloud.")
                after_speech(ask)
                return
            elif available and not voice_wanted:
                notice.configure(text="Listening is turned off in Settings, so answers are typed.")
            refresh_controls()
            ask()

        update_counts()
        refresh_controls()
        set_status("Getting ready", "checking")
        if not CLASSIC_VOICE_ANSWERS:
            # Typed answers only: the offline recogniser misheard too often.
            # The AI tutor is the way to answer out loud.
            state["can_listen"], state["typed"] = False, True
            notice.configure(text="Type your answers here. To answer out loud, use the AI tutor.")
            refresh_controls()
            later(50, ask)
        elif not listen.platform_supported():
            later(50, lambda: recogniser_ready(False))
        else:
            self.run_in_background(self.listener.probe, recogniser_ready)

    @staticmethod
    def bit_prompt(bit, fallback):
        """A real question for a note bit (note_questions rules), else the fallback prompt."""
        made = quiz_questions.question_for_bit(bit)
        if made is not None and made["type"] != "hint":
            return made["prompt"], made["answer"]
        return fallback, normalize_space(richtext.plain(bit))

    def card_prompt(self, card):
        """A card's front, or a real question when the front is a generic "bit N" one."""
        if quiz_questions.is_generic_front(card.front, card.back, card.deck):
            return self.bit_prompt(card.back, card.front or card.deck or "Saved card")
        return card.front or card.deck or "Saved card", card.back

    def material_bits(self, deck=None):
        """Words to practice with: saved notes and cards, or one set's when `deck` is given."""
        bits = []
        for capture in self.store.notes_for_deck(deck) if deck else self.store.captures:
            bits.extend(richtext.plain(bit) for bit in capture.chunks or split_study_bits(capture.notes))
        for card in self.store.cards:
            if not deck or (card.deck or "General") == deck:
                bits.extend([card.front, card.back])
        return [bit for bit in bits if bit]

    def puzzle_set(self, deck):
        """The Puzzles page using one set's cards and notes."""
        self.puzzle_deck = deck
        self.show_view("games")

    REPETITION_WEAK = "Weakest cards"
    REPETITION_OWN = "My own list"

    def open_repetition(self, source=None, deck=None):
        """Open the repetition path on a set, or ("weak", deck) on the
        weakest cards, optionally of one set (a study plan step)."""
        draft = dict(self.view_drafts.get("shuffle", {}))
        if source == "weak":
            draft["source"] = self.REPETITION_WEAK
            draft["weak_deck"] = deck
        elif source:
            draft["source"] = source
        draft.pop("path", None)
        self.view_drafts["shuffle"] = draft
        self.show_view("shuffle")

    def repetition_items(self, source, own_text, weak_deck=None):
        """The path's items for a source: a set's cards oldest first, the
        weakest cards, or a typed list."""
        if source == self.REPETITION_OWN:
            return repetition.items_from_text(own_text)
        if source == self.REPETITION_WEAK:
            weak = [card for card in self.store.weak_cards() if not weak_deck or (card.deck or "General") == weak_deck]
            return repetition.items_from_cards(weak[:repetition.WEAK_LIMIT])
        return repetition.items_from_cards(self.store.technique_items(source)[0])

    def view_shuffle(self):
        """Repetition path: recall a list in growing runs (5, 5-4, 5-4-3,
        then 3-2-1). Practice only, so rounds never reschedule cards. The
        phone's Repetition path screen builds the same rounds."""
        draft = self.view_drafts.get("shuffle", {})
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        weak_deck = draft.get("weak_deck")
        weak_label = f"Weakest in {weak_deck}" if weak_deck else self.REPETITION_WEAK
        sets = self.store.decks()
        values = sets + [weak_label, self.REPETITION_OWN]
        source = draft.get("source") or (sets[0] if sets else self.REPETITION_OWN)
        if source == self.REPETITION_WEAK:
            source = weak_label
        if source not in values:
            source = sets[0] if sets else self.REPETITION_OWN

        def source_key(value):
            return self.REPETITION_WEAK if value == weak_label else value

        path = draft.get("path")
        if path:
            self.register_draft_saver("shuffle", lambda: self.view_drafts.get("shuffle", {}))
            self.render_repetition_rounds(page.inner, path)
            return

        done = draft.get("done")
        if done:
            # The drill warms the list up; the schedule is what makes it last.
            draft.pop("done", None)
            rounds, deck = done.get("rounds", 0), done.get("deck")
            due = len(self.store.due_cards(deck)) if deck else len(self.store.due_cards())
            summary = self.card(page.inner, "AltCard.TFrame")
            summary.pack(fill="x", padx=(0, 8), pady=(0, self.px(16)))
            ttk.Label(summary, text=f"Path done: {rounds} round{'s' if rounds != 1 else ''}", style="AltCard.TLabel", font=self.font("Segoe UI Semibold", 14)).pack(anchor="w")
            if due:
                where = f" in {deck}" if deck else ""
                line = f"{due} card{' is' if due == 1 else 's are'} due{where}. Recall them now while the order is fresh, and the schedule brings them back before they fade."
                buttons = [("Review the due cards", lambda: self.start_review("due", deck or ""), "Primary.TButton")]
            else:
                line = "Nothing is due right now. A quick quiz mixes the order up, which checks you know each one on its own."
                buttons = [("Take a quick quiz", lambda: self.show_view("quiz"), "TButton")]
            ttk.Label(summary, text=line, style="AltCard.TLabel", wraplength=self.px(1000), justify="left").pack(anchor="w", pady=(self.px(4), self.px(10)))
            self.button_row(summary, buttons, style="AltCard.TFrame")
        ttk.Label(page.inner, text="Recall a list in growing runs: 5, then 5-4, then 5-4-3, then back down to 1. Saying a run in order, again and again, makes it stick.", style="Muted.TLabel", wraplength=self.px(1040)).pack(anchor="w", padx=(0, 8), pady=(0, self.px(14)))
        panel = self.card(page.inner)
        panel.pack(fill="x", padx=(0, 8))
        source_row = ttk.Frame(panel, style="Card.TFrame")
        source_row.pack(fill="x", pady=(0, self.px(12)))
        ttk.Label(source_row, text="Practice", style="CardMuted.TLabel").pack(side="left", padx=(0, self.px(8)))
        source_var = tk.StringVar(value=source)
        own_frame = ttk.Frame(panel, style="Card.TFrame")
        own_box = self.answer_area(own_frame, "Things to remember", 'One per line. Write "prompt - answer" to give an item its own question.', 5)
        own_box.insert("1.0", draft.get("own", ""))
        count_label = ttk.Label(panel, text="", style="CardMuted.TLabel")
        controls = ttk.Frame(panel, style="Card.TFrame")
        start_var = tk.StringVar(value=draft.get("start", ""))
        range_var = tk.StringVar(value=draft.get("range", ""))
        ttk.Label(controls, text="Start at item", style="CardMuted.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Entry(controls, textvariable=start_var).grid(row=1, column=0, sticky="ew", padx=(0, self.px(10)))
        ttk.Label(controls, text="Loop range (optional)", style="CardMuted.TLabel").grid(row=0, column=1, sticky="w")
        ttk.Entry(controls, textvariable=range_var).grid(row=1, column=1, sticky="ew")
        controls.columnconfigure(0, weight=1, uniform="path")
        controls.columnconfigure(1, weight=1, uniform="path")
        example = ttk.Label(panel, text="Example: start 5 with range 3 gives 5, 5-4, 5-4-3, then 3-2-1. Leave the range empty to walk all the way back to item 1.", style="CardMuted.TLabel", wraplength=self.px(980))
        rounds_label = ttk.Label(panel, text="", style="Card.TLabel", wraplength=self.px(980))
        own_shown = {"value": False}

        def numbers():
            values = []
            for var in (start_var, range_var):
                text = var.get().strip()
                if not text:
                    values.append(None)
                elif re.fullmatch(r"-?\d+", text):
                    values.append(int(text))
                else:
                    return None
            return values

        def current_items():
            return self.repetition_items(source_key(source_var.get()), own_box.get("1.0", "end"), weak_deck)

        def refresh(_event=None):
            if not count_label.winfo_exists():
                return
            items = current_items()
            own = source_var.get() == self.REPETITION_OWN
            if own != own_shown["value"]:
                own_shown["value"] = own
                if own:
                    own_frame.pack(fill="x", before=count_label)
                else:
                    own_frame.pack_forget()
            count = len(items)
            count_label.configure(text=f"{count} item{'s' if count != 1 else ''}, in order." if count else ("Nothing typed yet." if own else "No cards with answers here yet."))
            picked = numbers()
            steps = repetition.repetition_steps(count, *picked) if picked else []
            rounds_label.configure(text=("Rounds: " + ", ".join(label for label, _ in steps)) if steps else "")
            start_hint.configure(text=f"Leave the start empty to begin at item {repetition.default_start(count) or 5}.")

        self.select_button(source_row, source_var, values, on_change=lambda _value: refresh()).pack(side="left")
        count_label.pack(anchor="w", pady=(0, self.px(12)))
        controls.pack(fill="x")
        start_hint = ttk.Label(panel, text="", style="CardMuted.TLabel")
        start_hint.pack(anchor="w", pady=(self.px(4), 0))
        example.pack(anchor="w", pady=(self.px(8), self.px(4)))
        self.bind_rewrap(example)
        rounds_label.pack(anchor="w", pady=(0, self.px(12)))
        own_box.bind("<KeyRelease>", refresh, add="+")
        for var in (start_var, range_var):
            var.trace_add("write", lambda *_args: refresh())

        def save_draft(extra=None):
            data = {"source": source_key(source_var.get()), "weak_deck": weak_deck, "own": own_box.get("1.0", "end").strip(), "start": start_var.get(), "range": range_var.get()}
            data.update(extra or {})
            return data

        def build():
            items = current_items()
            if not items:
                self.toast_message("Type a few things to remember first." if source_var.get() == self.REPETITION_OWN else "This choice has no cards with answers yet.")
                return
            picked = numbers()
            if picked is None:
                self.toast_message("Start and loop range must be whole numbers.")
                return
            steps = repetition.repetition_steps(len(items), *picked)
            self.view_drafts["shuffle"] = save_draft({"path": {"items": items, "steps": [[label, list(indexes)] for label, indexes in steps], "round": 0}})
            self.show_view("shuffle")

        self.button_row(panel, [("Start the path", build, "Primary.TButton")])
        refresh()
        self.register_draft_saver("shuffle", lambda: save_draft() if count_label.winfo_exists() else self.view_drafts.get("shuffle", {}))

    def render_repetition_rounds(self, parent, path):
        """One round of a built path at a time: the prompts to recall in
        order, an optional typed recall Smart Check compares, and the answers."""
        items, steps = path["items"], path["steps"]
        path["round"] = min(max(int(path.get("round", 0)), 0), len(steps) - 1)
        panel = self.card(parent)
        panel.pack(fill="x", padx=(0, 8))
        body = ttk.Frame(panel, style="Card.TFrame")
        body.pack(fill="x")

        def leave(done=None):
            draft = dict(self.view_drafts.get("shuffle", {}))
            draft.pop("path", None)
            draft.pop("done", None)
            if done:
                draft["done"] = done
            self.view_drafts["shuffle"] = draft
            self.show_view("shuffle")

        def finish():
            draft = self.view_drafts.get("shuffle", {})
            source = draft.get("source")
            deck = source if source in self.store.decks() else (draft.get("weak_deck") if source == self.REPETITION_WEAK else None)
            leave({"rounds": len(steps), "deck": deck})

        @self.smooth
        def render():
            for child in body.winfo_children():
                child.destroy()
            index = path["round"]
            label, indexes = steps[index]
            ttk.Label(body, text=f"Round {index + 1} of {len(steps)}", style="CardMuted.TLabel").pack(anchor="w")
            ttk.Label(body, text=f"Repeat {label}", style="H2.TLabel").pack(anchor="w", pady=(self.px(4), 0))
            ttk.Progressbar(body, maximum=len(steps), value=index + 1).pack(fill="x", pady=(self.px(10), self.px(14)))
            ttk.Label(body, text="Recall these, in this order", style="CardMuted.TLabel").pack(anchor="w")
            for item_index in indexes:
                ttk.Label(body, text=f"{item_index + 1}. {items[item_index]['prompt']}", style="Card.TLabel", wraplength=self.px(1040)).pack(anchor="w", pady=(self.px(3), 0))
            response = self.answer_area(body, "Your recall (optional)", "One answer per line. Type them to have Smart Check compare, or just say them and show the answers.", 4)
            result = ttk.Frame(body, style="Card.TFrame")
            result.pack(fill="x")
            shown = {"value": False}

            def reveal():
                if shown["value"]:
                    return
                shown["value"] = True
                expected = repetition.round_expected(items, indexes)
                typed = response.get("1.0", "end").strip()
                ttk.Label(result, text="Answers", style="CardMuted.TLabel").pack(anchor="w")
                for item_index in indexes:
                    item = items[item_index]
                    ttk.Label(result, text=f"{item_index + 1}. {item['answer']}", style="Card.TLabel", wraplength=self.px(1040), justify="left").pack(anchor="w", pady=(self.px(3), 0))
                    if item.get("hook"):
                        # The card's memory hook, saved in Memory techniques.
                        ttk.Label(result, text=f"Hook: {item['hook']}", style="CardMuted.TLabel", wraplength=self.px(1020), justify="left").pack(anchor="w", padx=(self.px(18), 0))
                ttk.Frame(result, style="Card.TFrame", height=self.px(8)).pack(fill="x")
                self.speak_button(result, ". ".join(items[item_index]["answer"] for item_index in indexes), "Read the answers aloud", compact=True).pack(anchor="w", pady=(0, self.px(10)))
                if typed:
                    checked = answer_assessment(typed, expected)
                    self.store.log_practice("repetition", checked["bucket"] in ("Good", "Easy"))
                    ttk.Label(result, text=self.describe_assessment(checked), style="Card.TLabel", wraplength=self.px(1040)).pack(anchor="w", pady=(0, self.px(6)))
                # A round counts toward the daily goal and streak, like a quiz answer.
                self.store.record_practice()
                check.configure(state="disabled")

            def move(delta):
                path["round"] = min(max(path["round"] + delta, 0), len(steps) - 1)
                render()

            actions = ttk.Frame(body, style="Card.TFrame")
            actions.pack(fill="x", pady=(self.px(10), 0))
            check = ttk.Button(actions, text="Check or show answers", style="Primary.TButton", command=reveal)
            check.pack(side="left")
            last = index == len(steps) - 1
            ttk.Button(actions, text="Previous", command=lambda: move(-1), state="disabled" if index == 0 else "normal").pack(side="left", padx=(self.px(10), 0))
            ttk.Button(actions, text="Finish" if last else "Next round", command=finish if last else (lambda: move(1))).pack(side="left", padx=(self.px(10), 0))
            ttk.Button(actions, text="Change the path", style="Link.TButton", command=leave).pack(side="right")
            response.focus_set()

        render()

    def view_tools(self):
        draft = self.view_drafts.get("tools", {})
        # A study plan step can open this page on one set with a technique chosen.
        preset = draft.pop("preset", None) if isinstance(draft.get("preset"), dict) else None
        if preset and preset.get("deck") in self.store.decks():
            draft = dict(draft, ideas="\n".join(self.store.technique_items(preset["deck"])[1]), hook_set=preset["deck"], output="")
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        panel = self.card(page.inner)
        panel.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(panel, text="Association builder", style="H2.TLabel").pack(anchor="w")
        ttk.Label(panel, text="Ideas, separated by commas or new lines", style="CardMuted.TLabel", wraplength=1040).pack(anchor="w", pady=(self.px(self.TITLE_GAP), 12))
        self.render_resource_strip(page.inner, "Reference cues")
        ideas = self.text_box(panel, 4, 12)
        ideas.insert("1.0", draft.get("ideas", "mitosis, meiosis, chromosomes"))
        ideas.pack(fill="x", pady=(0, 12))
        # The result box only shows once there is a hook in it, instead of
        # an empty grey box with "will appear here" in it.
        output = self.card(page.inner, "AltCard.TFrame")
        out = ttk.Label(output, text=draft.get("output", ""), style="AltCard.TLabel", wraplength=1080)
        out.pack(anchor="w")
        if draft.get("output"):
            output.pack(fill="x", padx=(0, 8), pady=(0, 16))

        last = {"kind": ""}

        def technique(generate, kind):
            def run():
                last["kind"] = kind
                out.configure(text=generate(techniques.parse_ideas(ideas.get("1.0", "end"))))
                if not output.winfo_ismapped():
                    output.pack(fill="x", padx=(0, 8), pady=(0, 16), before=strategy_panel)
            return run

        acronym = technique(techniques.acronym, "acronym")
        story = technique(techniques.story, "story")
        peg_list = technique(techniques.peg_list, "peg")
        palace = technique(techniques.palace, "palace")
        chunk_map = technique(techniques.chunk_map, "chunk")
        link_chain = technique(techniques.link_chain, "chain")

        def saved():
            ideas.delete("1.0", "end")
            ideas.insert("1.0", ", ".join(self.material_bits()[:10]))

        self.button_row(panel, [("Acronym", acronym, "TButton"), ("Mini story", story, "TButton"), ("Peg list", peg_list, "TButton"), ("Memory palace", palace, "TButton"), ("Chunk map", chunk_map, "TButton"), ("Link chain", link_chain, "TButton")])
        self.button_row(panel, [("Use my notes", saved, "Link.TButton")])

        # Build the hooks from one set's cards, then save each card's line as its memory hook.
        sets = self.store.decks()
        if sets:
            set_row = ttk.Frame(panel, style="Card.TFrame")
            set_row.pack(fill="x", pady=(self.px(10), 0))
            ttk.Label(set_row, text="Or use a set", style="CardMuted.TLabel").pack(side="left", padx=(0, self.px(8)))
            set_var = tk.StringVar(value=draft.get("hook_set", sets[0]) if draft.get("hook_set") in sets else sets[0])
            self.select_button(set_row, set_var, sets).pack(side="left", padx=(0, self.px(8)))

            def load_set():
                _cards, items = self.store.technique_items(set_var.get())
                ideas.delete("1.0", "end")
                ideas.insert("1.0", "\n".join(items))

            def save_hooks():
                deck = set_var.get()
                cards, items = self.store.technique_items(deck)
                if not last["kind"] or techniques.parse_ideas(ideas.get("1.0", "end")) != techniques.parse_ideas("\n".join(items)):
                    self.dialog_alert("Make the hooks first", f"Press Load set to fill in {deck}, choose a technique above, then save.")
                    return
                if not self.dialog_confirm("Save as memory hooks?", f"Each of the {len(cards)} cards in {deck} gets its own line from this technique, added to its memory hook.", "Save hooks"):
                    return
                changed = self.store.add_technique_hooks(deck, last["kind"])
                self.toast_message(f"Added hooks to {changed} card{'s' if changed != 1 else ''} in {deck}." if changed else "Those cards already have these hooks.")
                show_next(deck)

            def show_next(deck):
                """Saving hooks leads on to practice instead of ending here:
                drill the set in order with its hooks, then the schedule."""
                for child in next_box.winfo_children():
                    child.destroy()
                ttk.Label(next_box, text=f"Next, say {deck} in order a few times with the repetition path. Each card shows its hook when you check the answers, and again when it comes up for review.", style="Card.TLabel", wraplength=self.px(980), justify="left").pack(anchor="w", pady=(0, self.px(8)))
                buttons = [("Drill it with the repetition path", lambda: self.open_repetition(deck), "Primary.TButton")]
                due = len(self.store.due_cards(deck))
                if due:
                    buttons.append((f"Review the {due} due now", lambda: self.start_review("due", deck), "TButton"))
                self.button_row(next_box, buttons)
                if not next_box.winfo_ismapped():
                    next_box.pack(fill="x", pady=(self.px(12), 0))

            load = ttk.Button(set_row, text="Load set", command=load_set)
            load.pack(side="left", padx=(0, self.px(8)))
            self.add_tooltip(load, "Fill the box with this set's answers, oldest card first.")
            if preset and preset.get("deck") in sets:
                set_var.set(preset["deck"])
            save = ttk.Button(set_row, text="Save as hooks", command=save_hooks)
            save.pack(side="left")
            next_box = ttk.Frame(panel, style="Card.TFrame")
            self.add_tooltip(save, "Add each card's line from the technique to that card's memory hook.")

        strategy_panel = self.card(page.inner, "Card.TFrame", 22)
        strategy_panel.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(strategy_panel, text="Technique planner", style="H2.TLabel").pack(anchor="w")
        ttk.Frame(strategy_panel, style="Card.TFrame", height=self.px(10)).pack(fill="x")
        strategy_mode = tk.StringVar(value=draft.get("strategy_mode", "Retrieval practice"))
        self.select_button(
            strategy_panel,
            strategy_mode,
            ["Retrieval practice", "Spaced practice", "Interleaving", "Elaboration", "Concrete examples", "Dual coding", "Spaced retrieval"],
        ).pack(fill="x", pady=(0, self.px(10)))
        strategy_text = self.text_box(strategy_panel, 4, 12)
        strategy_text.insert("1.0", draft.get("strategy_text", ""))
        strategy_text.pack(fill="x", pady=(0, self.px(10)))
        strategy_out = ttk.Label(strategy_panel, text=draft.get("strategy_output", ""), style="Card.TLabel", wraplength=self.px(1040))

        def set_strategy_out(text):
            # The plan shows under the buttons once there is one.
            strategy_out.configure(text=text)
            if not strategy_out.winfo_ismapped():
                strategy_out.pack(anchor="w", pady=(self.px(14), 0))

        def strategy_bits():
            raw = strategy_text.get("1.0", "end").strip()
            bits = split_study_bits(raw) if raw else self.material_bits()[:8]
            return bits[:8]

        def build_strategy_plan():
            bits = strategy_bits()
            if not bits:
                set_strategy_out("Add notes here or save material first.")
                return
            mode = strategy_mode.get()
            if mode == "Retrieval practice":
                lines = [f"{index + 1}. Before looking, answer: what do I remember about {bit}?" for index, bit in enumerate(bits)]
            elif mode == "Spaced practice":
                first = bits[0]
                lines = [
                    f"Now: explain {first} from memory.",
                    "Later today: review only the parts that felt weak.",
                    "Tomorrow: answer the same prompt without notes.",
                    "In three days: mix it with a different topic in Quiz or Test Lab.",
                ]
            elif mode == "Interleaving":
                mixed = bits[::2] + bits[1::2]
                lines = [f"{index + 1}. Practice: {bit}" for index, bit in enumerate(mixed)]
            elif mode == "Elaboration":
                lines = [f"{index + 1}. Why does {bit} matter, and what does it connect to?" for index, bit in enumerate(bits)]
            elif mode == "Concrete examples":
                lines = [f"{index + 1}. Find one real example of: {bit}" for index, bit in enumerate(bits)]
            elif mode == "Dual coding":
                lines = [f"{index + 1}. Pair {bit} with a quick sketch, image cue, or short audio reminder." for index, bit in enumerate(bits)]
            else:
                lines = [
                    "Start with one small answer.",
                    "Repeat it after 30 seconds, 1 minute, 2 minutes, and 4 minutes.",
                    "If it is missed, return to the shortest interval.",
                    "Best for names, routines, safety steps, and important everyday facts.",
                ]
            set_strategy_out(f"{mode} plan:\n\n" + "\n".join(lines))

        self.button_row(strategy_panel, [("Build plan", build_strategy_plan, "TButton"), ("Use my notes", lambda: (strategy_text.delete("1.0", "end"), strategy_text.insert("1.0", "\n".join(self.material_bits()[:8]))), "Link.TButton")])
        if strategy_out.cget("text"):
            strategy_out.pack(anchor="w", pady=(self.px(14), 0))
        runners = {"acronym": acronym, "story": story, "peg": peg_list, "palace": palace, "chunk": chunk_map, "chain": link_chain}
        if preset and preset.get("technique") in runners:
            runners[preset["technique"]]()
        self.register_draft_saver("tools", lambda: {
            "ideas": ideas.get("1.0", "end").strip(),
            "output": out.cget("text"),
            "strategy_mode": strategy_mode.get(),
            "strategy_text": strategy_text.get("1.0", "end").strip(),
            "strategy_output": strategy_out.cget("text"),
        })

    # ------------------------------------------------------------------
    # Puzzles (rules in memorypal/puzzles.py, the same as the phone's)
    # ------------------------------------------------------------------
    PUZZLE_ICONS = {
        "sequence": "keyboard", "words": "library", "pairs": "games", "missing": "search", "names": "person",
        "places": "elder", "story": "study", "routine": "plan", "sort": "stats", "search": "search", "nback": "repeat",
    }
    PUZZLE_SHOW_TITLES = {
        "sequence": "Remember these numbers", "words": "Remember these words", "pairs": "Remember which go together",
        "missing": "Remember this list", "names": "Meet these people", "places": "Remember where you put them",
        "story": "Read this short story", "routine": "Remember the steps in order",
    }
    PUZZLE_AVATAR_TONES = ("#c8553d", "#2a7f62", "#3d5a80", "#9a6fb0", "#b5838d", "#6b8f71")

    def puzzle_everyday(self):
        return self.store.onboarding.get("persona") in ("everyday", "caregiver") or bool(self.accessibility.get("caregiver_mode"))

    def puzzle_results(self):
        return puzzles.normalize_results(self.store.preferences.get("puzzles"))

    def save_puzzle_results(self, results):
        self.store.preferences = aiflow.normalize_preferences(dict(self.store.preferences, puzzles=results))
        self.store.save()

    def puzzle_material(self, deck):
        if not deck:
            return None
        return puzzles.material_from([(card.front, card.back) for card in self.store.cards if (card.deck or "General") == deck])

    def view_games(self):
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        self.puzzle_page = page
        self.puzzle_host = self.page_frame(page.inner)
        self.puzzle_host.pack(fill="both", expand=True, padx=(0, 8))
        self.puzzle_game = None
        self.render_puzzle_hub()

    def clear_puzzle_host(self):
        host = getattr(self, "puzzle_host", None)
        if host is None or not host.winfo_exists():
            return None
        for child in host.winfo_children():
            child.destroy()
        try:
            self.puzzle_page.canvas.yview_moveto(0)
        except (AttributeError, tk.TclError):
            pass
        return host

    def render_puzzle_hub(self):
        self.puzzle_game = None
        self.smooth(self._render_puzzle_hub)()

    def _render_puzzle_hub(self):
        host = self.clear_puzzle_host()
        if host is None:
            return
        results = self.puzzle_results()
        today = today_iso()
        mix = puzzles.todays_puzzles(results, today, self.puzzle_everyday())

        hero = self.card(host)
        hero.pack(fill="x", pady=(0, self.px(14)))
        ttk.Label(hero, text="Today's puzzles", style="H2.TLabel").pack(anchor="w")
        ttk.Label(hero, text="About 5 minutes: " + ", ".join(puzzles.puzzle(kind)["title"] for kind in mix) + ".", style="Card.TLabel", wraplength=self.px(900)).pack(anchor="w", pady=(self.px(6), 0))
        ttk.Label(hero, text=puzzles.streak_text(results, today), style="CardMuted.TLabel", wraplength=self.px(900)).pack(anchor="w", pady=(self.px(4), self.px(12)))
        self.button_row(hero, [("Start today's puzzles", lambda: self.start_puzzles(mix, daily=True), "Primary.TButton")])

        all_sets = "All my sets"
        set_values = [all_sets] + self.store.decks()
        if getattr(self, "puzzle_deck", None) not in set_values:
            self.puzzle_deck = all_sets
        set_var = tk.StringVar(value=self.puzzle_deck)
        set_row = self.page_frame(host)
        set_row.pack(fill="x", pady=(0, self.px(10)))
        ttk.Label(set_row, text="Pairs and word puzzles use", style="Muted.TLabel").pack(side="left", padx=(0, self.px(8)))

        def change_set(value):
            self.puzzle_deck = value
            self.render_puzzle_hub()

        self.select_button(set_row, set_var, set_values, on_change=change_set).pack(side="left")
        deck = None if self.puzzle_deck == all_sets else self.puzzle_deck
        material = self.puzzle_material(deck)
        rows = []
        for info in puzzles.PUZZLES:
            kind = info["kind"]
            saved = results["kinds"].get(kind)
            body = f"{info['body']} {puzzles.SKILLS[info['skill']]}."
            if deck and puzzles.uses_material(kind):
                body += f" Uses {deck}." if puzzles.enough_for(kind, material) else f" {deck} is too short for this, so it uses everyday words."
            note = f"Level {saved['level']}" if saved else ""
            rows.append((self.PUZZLE_ICONS.get(kind, "games"), info["title"], body, note, lambda k=kind: self.start_puzzles([k])))
        self.hub_heading(host, "All puzzles", top=self.px(6))
        self.link_list(host, rows).pack(fill="x")

    def open_puzzle(self, kind, deck=None):
        """Open Puzzles and start one puzzle, or today's mix ("daily")."""
        self.puzzle_deck = deck if deck in self.store.decks() else "All my sets"
        self.show_view("games")

        def start():
            if getattr(self, "puzzle_host", None) is None or not self.puzzle_host.winfo_exists():
                return
            if kind == "daily":
                self.start_puzzles(puzzles.todays_puzzles(self.puzzle_results(), today_iso(), self.puzzle_everyday()), daily=True)
            else:
                self.start_puzzles([kind])
        self.after_idle(start)

    def start_puzzles(self, queue, daily=False):
        deck = None if daily or getattr(self, "puzzle_deck", "All my sets") == "All my sets" else self.puzzle_deck
        self.puzzle_game = {
            "queue": list(queue), "daily": daily, "slot": 0, "round_number": 1, "played": [], "log": [],
            "later": None, "ending": False, "material": self.puzzle_material(deck), "seed": random.randrange(1, 10 ** 9),
            "level": puzzles.start_level(self.puzzle_results(), queue[0]), "round": None, "token": 0,
        }
        self.puzzle_render("intro")

    def puzzle_seed(self):
        game = self.puzzle_game
        game["seed"] = (game["seed"] + 7919) % 2147483647
        return game["seed"]

    def puzzle_rounds_for(self, kind):
        game = self.puzzle_game
        if game["daily"]:
            return 1 if kind == "story" else puzzles.DAILY_ROUNDS
        return puzzles.ROUNDS

    def puzzle_render(self, phase):
        game = self.puzzle_game
        if game is None:
            return
        game["phase"] = phase
        game["token"] += 1
        self.smooth(lambda: self._puzzle_render(phase))()

    def _puzzle_render(self, phase):
        game = self.puzzle_game
        host = self.clear_puzzle_host()
        if host is None:
            return
        kind = game["queue"][game["slot"]]
        info = puzzles.puzzle(kind)
        title = "Today's puzzles" if game["daily"] else info["title"]
        top = self.page_frame(host)
        top.pack(fill="x", pady=(0, self.px(10)))
        back = ttk.Button(top, text="Back to puzzles", style="Link.TButton", cursor="hand2", command=self.leave_puzzles)
        back.pack(side="left")
        line = title
        if phase not in ("intro", "done", "later"):
            line = f"{info['title']} · round {game['round_number']} of {self.puzzle_rounds_for(kind)} · level {game['round']['level']}"
        elif phase == "intro" and game["daily"]:
            line = f"Puzzle {game['slot'] + 1} of {len(game['queue'])}"
        ttk.Label(top, text=line, style="Muted.TLabel").pack(side="right")
        panel = self.card(host)
        panel.pack(fill="x")
        getattr(self, f"puzzle_phase_{phase}")(panel, kind, info)

    def leave_puzzles(self):
        self.stop_speaking()
        self.render_puzzle_hub()

    def puzzle_big(self, parent, text, size=30, wrap=900, anchor="center"):
        label = tk.Label(parent, text=text, bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", size), wraplength=self.px(wrap), justify="left" if anchor == "w" else "center")
        label.pack(anchor=anchor, pady=(self.px(6), self.px(10)))
        return label

    def puzzle_phase_intro(self, panel, kind, info):
        game = self.puzzle_game
        ttk.Label(panel, text=info["title"], style="H2.TLabel").pack(anchor="w")
        ttk.Label(panel, text=info["body"], style="Card.TLabel", wraplength=self.px(900)).pack(anchor="w", pady=(self.px(6), self.px(10)))
        tip = tk.Frame(panel, bg=COLORS["alt"], padx=self.px(14), pady=self.px(10), bd=0, highlightthickness=0)
        self.round_tk_panel(tip)
        tip.pack(fill="x", pady=(0, self.px(10)))
        tk.Label(tip, text=f"Tip: {info['tip']}", bg=COLORS["alt"], fg=COLORS["ink"], font=self.font("Segoe UI", 12), anchor="w", justify="left", wraplength=self.px(860)).pack(fill="x")
        best = self.puzzle_results()["kinds"].get(kind, {}).get("best", 0)
        ttk.Label(panel, text=f"Level {game['level']}" + (f" · your best is {best}" if best else ""), style="CardMuted.TLabel").pack(anchor="w", pady=(0, self.px(12)))
        self.button_row(panel, [("Start", lambda: self.puzzle_new_round(kind, game["level"]), "Primary.TButton")])

    def puzzle_new_round(self, kind, level):
        game = self.puzzle_game
        made = puzzles.make_round(kind, level, self.puzzle_seed(), game["material"])
        if game["daily"] and kind == "story":
            half = (len(made["questions"]) + 1) // 2
            game["later"] = {"round": dict(made, questions=made["questions"][half:]), "played": []}
            made = dict(made, questions=made["questions"][:half])
        game.update(round=made, helped=False, q_index=0, picks=[], trimmed=None, digits="", chosen=[], order=[], found=[], wrong_taps=0, nback_started=False)
        self.puzzle_render("show" if puzzles.show_ms(made) > 0 else "answer")

    def puzzle_phase_show(self, panel, kind, info):
        game = self.puzzle_game
        made = game["round"]
        head = ttk.Frame(panel, style="Card.TFrame")
        head.pack(fill="x")
        ttk.Label(head, text=self.PUZZLE_SHOW_TITLES.get(kind, "Remember these"), style="H2.TLabel").pack(side="left")
        spoken = " ".join(made["answer"]) if kind == "sequence" else ". ".join(made["show"])
        self.speak_button(head, spoken).pack(side="right")
        if kind == "sequence":
            self.puzzle_big(panel, made["show"][0], 40)
        elif kind == "story":
            self.puzzle_big(panel, made["show"][0], 17, anchor="w")
        elif kind == "names":
            for index, (name, detail) in enumerate(made["people"]):
                row = tk.Frame(panel, bg=COLORS["surface"])
                row.pack(fill="x", pady=(self.px(6), 0))
                size = self.px(52)
                avatar = tk.Canvas(row, width=size, height=size, bg=COLORS["surface"], highlightthickness=0)
                avatar.create_oval(1, 1, size - 1, size - 1, fill=self.PUZZLE_AVATAR_TONES[index % len(self.PUZZLE_AVATAR_TONES)], outline="")
                self.create_centered_canvas_text(avatar, size / 2, size / 2, name[0], fill="#ffffff", font=self.font("Segoe UI Semibold", 18))
                avatar.pack(side="left", padx=(0, self.px(14)))
                self.text_stack(row, [
                    (name, self.font("Segoe UI Bold", 18), COLORS["ink"]),
                    (detail, self.font("Segoe UI", 13), COLORS["ink"]),
                ]).pack(side="left", fill="x", expand=True)
        else:
            for item in made["show"]:
                tk.Label(panel, text=item, bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Bold", 18), anchor="w" if kind in ("routine", "places") else "center", justify="left", wraplength=self.px(900)).pack(anchor="w" if kind in ("routine", "places") else "center", pady=(self.px(4), 0))
        total = self.pace(puzzles.show_ms(made))
        bar = ttk.Progressbar(panel, orient="horizontal", mode="determinate", maximum=total, value=total, style="Horizontal.TProgressbar")
        bar.pack(fill="x", pady=(self.px(16), self.px(4)))
        left_label = ttk.Label(panel, text="", style="CardMuted.TLabel")
        left_label.pack(anchor="w", pady=(0, self.px(12)))
        self.button_row(panel, [("I'm ready", lambda: self.puzzle_render("answer"), "Primary.TButton")])
        token = game["token"]
        started = time.monotonic()

        def tick():
            if self.puzzle_game is not game or game["token"] != token or not bar.winfo_exists():
                return
            left = max(0, total - int((time.monotonic() - started) * 1000))
            bar.configure(value=left)
            left_label.configure(text=f"{math.ceil(left / 1000)} seconds left")
            if left <= 0:
                self.puzzle_render("answer")
            else:
                self.after(200, tick)

        tick()

    def puzzle_finish(self, response, later=False):
        game = self.puzzle_game
        result = puzzles.score(game["round"], response)
        game["last"] = result
        game["last_line"] = puzzles.feedback(result["right"], self.puzzle_seed(), bool(self.accessibility.get("simple_language")))
        if later:
            story = game["later"]
            self.puzzle_save_game("story", story["played"] + [{"level": game["round"]["level"], "right": result["right"]}])
            game["later"] = None
            game["ending"] = True
        else:
            game["played"].append({"level": game["round"]["level"], "right": result["right"], "helped": game["helped"]})
        self.puzzle_render("result")

    def puzzle_save_game(self, kind, rounds):
        game = self.puzzle_game
        before = self.puzzle_results()["kinds"].get(kind, {}).get("best", 0)
        results = puzzles.record_game(self.puzzle_results(), kind, rounds, today_iso())
        self.save_puzzle_results(results)
        best = results["kinds"].get(kind, {}).get("best", 0) > before > 0
        game["log"].append({"kind": kind, "right": sum(1 for item in rounds if item["right"]), "rounds": len(rounds), "best": best})

    def puzzle_go_on(self):
        game = self.puzzle_game
        kind = game["queue"][game["slot"]]
        if game["ending"]:
            self.puzzle_render("done")
            return
        if game["round_number"] < self.puzzle_rounds_for(kind):
            level = puzzles.next_level(kind, game["round"]["level"], game["last"]["right"], game["helped"])
            game["round_number"] += 1
            self.puzzle_new_round(kind, level)
            return
        if game["daily"] and kind == "story" and game["later"]:
            game["later"]["played"] = list(game["played"])
        else:
            self.puzzle_save_game(kind, game["played"])
        self.store.record_practice()
        if game["slot"] + 1 < len(game["queue"]):
            game["slot"] += 1
            game["round_number"] = 1
            game["played"] = []
            game["level"] = puzzles.start_level(self.puzzle_results(), game["queue"][game["slot"]])
            self.puzzle_render("intro")
            return
        if game["later"]:
            game.update(round=game["later"]["round"], helped=False, q_index=0, picks=[], trimmed=None)
            self.puzzle_render("later")
            return
        self.puzzle_render("done")

    def puzzle_phase_result(self, panel, kind, info):
        game = self.puzzle_game
        result = game["last"]
        made = game["round"]
        good = result["right"]
        box = tk.Frame(panel, bg=COLORS["good_bg" if good else "review_bg"], padx=self.px(16), pady=self.px(12), bd=0, highlightthickness=0)
        self.round_tk_panel(box)
        box.pack(fill="x", pady=(0, self.px(14)))
        fg = COLORS["good_fg" if good else "review_fg"]
        bg = COLORS["good_bg" if good else "review_bg"]
        tk.Label(box, text=game["last_line"], bg=bg, fg=fg, font=self.font("Segoe UI Semibold", 15), anchor="w").pack(fill="x")
        if made["kind"] == "sequence":
            detail = f"It was {' '.join(puzzles.digit_groups(made['answer']))}."
        elif made["kind"] == "words":
            detail = f"You remembered {result['correct']} of {result['total']}: {', '.join(made['answer'])}."
        elif made["kind"] == "routine":
            detail = f"{result['correct']} of {result['total']} steps in the right place. The order was: {', then '.join(made['answer'])}."
        elif made["kind"] == "search":
            detail = f"You found {result['correct']} of {result['total']}."
        else:
            detail = f"{result['correct']} of {result['total']} right."
        tk.Label(box, text=detail, bg=bg, fg=fg, font=self.font("Segoe UI", 12), anchor="w", justify="left", wraplength=self.px(860)).pack(fill="x", pady=(self.px(4), 0))
        last_one = game["ending"] or (game["round_number"] >= self.puzzle_rounds_for(kind) and game["slot"] + 1 >= len(game["queue"]) and not game["later"])
        label = "Finish" if last_one else "Next puzzle" if game["round_number"] >= self.puzzle_rounds_for(kind) else "Next round"
        self.button_row(panel, [(label, self.puzzle_go_on, "Primary.TButton")])

    def puzzle_phase_done(self, panel, kind, info):
        game = self.puzzle_game
        ttk.Label(panel, text="All done", style="H2.TLabel").pack(anchor="w", pady=(0, self.px(8)))
        for line in game["log"]:
            row = tk.Frame(panel, bg=COLORS["surface"])
            row.pack(fill="x", pady=(self.px(2), 0))
            tk.Label(row, text=puzzles.puzzle(line["kind"])["title"], bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI Semibold", 13), anchor="w").pack(side="left")
            tk.Label(row, text=f"{line['right']} of {line['rounds']}", bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI", 13)).pack(side="right")
        for line in game["log"]:
            if line["best"]:
                tk.Label(panel, text=f"New best in {puzzles.puzzle(line['kind'])['title']}!", bg=COLORS["surface"], fg=COLORS["good_fg"], font=self.font("Segoe UI Semibold", 12), anchor="w").pack(fill="x", pady=(self.px(6), 0))
        ttk.Label(panel, text=puzzles.streak_text(self.puzzle_results(), today_iso()), style="Card.TLabel").pack(anchor="w", pady=(self.px(10), 0))
        ttk.Label(panel, text=self.plain("The puzzles follow your level, so they stay just challenging enough.", "Come back tomorrow for more."), style="CardMuted.TLabel", wraplength=self.px(900)).pack(anchor="w", pady=(self.px(4), self.px(14)))
        self.button_row(panel, [("Play again", lambda: self.start_puzzles(game["queue"], game["daily"]), "Primary.TButton"), ("Back to puzzles", self.leave_puzzles, "TButton")])

    def puzzle_phase_later(self, panel, kind, info):
        self.puzzle_phase_answer(panel, "story", puzzles.puzzle("story"), later=True)

    def puzzle_help_button(self, parent, command, used):
        button = ttk.Button(parent, text="Help me", command=command, cursor="hand2")
        if used:
            button.state(["disabled"])
        self.add_tooltip(button, "Gives a clue. The level stays the same.")
        return button

    def puzzle_phase_answer(self, panel, kind, info, later=False):
        game = self.puzzle_game
        made = game["round"]
        if later or made["kind"] in ("pairs", "missing", "names", "places", "story", "sort", "nback"):
            self.puzzle_answer_choice(panel, made, later)
        elif made["kind"] == "sequence":
            self.puzzle_answer_sequence(panel, made)
        elif made["kind"] == "words":
            self.puzzle_answer_words(panel, made)
        elif made["kind"] == "routine":
            self.puzzle_answer_routine(panel, made)
        elif made["kind"] == "search":
            self.puzzle_answer_search(panel, made)

    def puzzle_answer_choice(self, panel, made, later):
        game = self.puzzle_game
        if made["kind"] == "nback" and not game["nback_started"]:
            ttk.Label(panel, text="Remember this word", style="H2.TLabel").pack(anchor="w")
            self.puzzle_big(panel, made["items"][0], 34)
            ttk.Label(panel, text="Next, say whether each new word is the same as the one just before it.", style="CardMuted.TLabel", wraplength=self.px(900)).pack(anchor="w", pady=(0, self.px(12)))

            def begin():
                game["nback_started"] = True
                self.puzzle_render("answer")

            self.button_row(panel, [("Next word", begin, "Primary.TButton")])
            return
        questions = made["questions"]
        index = game["q_index"]
        question = questions[index]
        options = game["trimmed"] or question["options"]
        if later:
            ttk.Label(panel, text="Earlier you read a story. Do you still remember it?", style="CardMuted.TLabel", wraplength=self.px(900)).pack(anchor="w", pady=(0, self.px(8)))
        if made["kind"] == "missing" and made.get("remaining"):
            ttk.Label(panel, text="Still here", style="CardMuted.TLabel").pack(anchor="w")
            ttk.Label(panel, text=", ".join(made["remaining"]), style="Card.TLabel", wraplength=self.px(900)).pack(anchor="w", pady=(0, self.px(10)))
        if made["kind"] in ("nback", "sort"):
            self.puzzle_big(panel, question["prompt"], 30)
        prompt = "Same as the word before?" if made["kind"] == "nback" else "Where does it belong?" if made["kind"] == "sort" else question["prompt"]
        head = ttk.Frame(panel, style="Card.TFrame")
        head.pack(fill="x", pady=(0, self.px(10)))
        ttk.Label(head, text=prompt, style="H2.TLabel", wraplength=self.px(760)).pack(side="left")
        spoken = (f"{question['prompt']}. " if made["kind"] in ("nback", "sort") else "") + f"{prompt} The choices are {', '.join(options)}."
        self.speak_button(head, spoken, compact=True).pack(side="right")
        if len(questions) > 1 and made["kind"] != "nback":
            ttk.Label(panel, text=f"Question {index + 1} of {len(questions)}", style="CardMuted.TLabel").pack(anchor="w", pady=(0, self.px(8)))
        holder = tk.Frame(panel, bg=COLORS["surface"])
        holder.pack(fill="x")
        buttons = {}
        side_by_side = len(options) == 2
        for column, option in enumerate(options):
            button = ttk.Button(holder, text=option, style="Choice.TButton", cursor="hand2")
            buttons[option] = button
            if side_by_side:
                holder.columnconfigure(column, weight=1, uniform="choice")
                button.grid(row=0, column=column, sticky="ew", padx=self.even_padx(column, 2, self.px(10)))
            else:
                button.pack(fill="x", pady=(0, self.px(8)))
        token = game["token"]

        def choose(option):
            if game.get("revealing"):
                return
            game["revealing"] = True
            for name, button in buttons.items():
                button.configure(style="Choice.Good.TButton" if name == question["answer"] else "Choice.Again.TButton" if name == option else "Choice.TButton", command=lambda: None)

            def advance():
                game["revealing"] = False
                if self.puzzle_game is not game or game["token"] != token:
                    return
                game["picks"] = game["picks"] + [option]
                game["trimmed"] = None
                if index + 1 < len(questions):
                    game["q_index"] = index + 1
                    self.puzzle_render(game["phase"])
                else:
                    self.puzzle_finish(game["picks"], later=later)

            self.after(self.pace(900), advance)

        for option, button in buttons.items():
            button.configure(command=lambda o=option: choose(o))
        if len(options) > 2:
            def helper():
                game["helped"] = True
                game["trimmed"] = puzzles.clue(question, self.puzzle_seed())
                self.puzzle_render(game["phase"])

            row = ttk.Frame(panel, style="Card.TFrame")
            row.pack(fill="x", pady=(self.px(6), 0))
            self.puzzle_help_button(row, helper, bool(game["trimmed"])).pack(side="left")

    def puzzle_answer_sequence(self, panel, made):
        game = self.puzzle_game
        answer = made["answer"]
        ttk.Label(panel, text="Tap the numbers in order", style="H2.TLabel").pack(anchor="w")
        shown = self.puzzle_big(panel, " ".join(puzzles.digit_groups(game["digits"])) or "–", 34)
        pad = tk.Frame(panel, bg=COLORS["surface"])
        pad.pack(fill="x", pady=(0, self.px(10)))
        for column in range(3):
            pad.columnconfigure(column, weight=1, uniform="keypad")

        def refresh():
            shown.configure(text=" ".join(puzzles.digit_groups(game["digits"])) or "–")

        def press(key):
            if key == "back":
                game["digits"] = game["digits"][:-1]
            elif key == "ok":
                if game["digits"]:
                    self.puzzle_finish(game["digits"])
                return
            elif len(game["digits"]) < len(answer) + 2:
                game["digits"] += key
            refresh()

        keys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "back", "0", "ok"]
        for index, key in enumerate(keys):
            label = "Undo" if key == "back" else "Check" if key == "ok" else key
            button = ttk.Button(pad, text=label, style="Primary.TButton" if key == "ok" else "Keypad.TButton" if key.isdigit() else "TButton", cursor="hand2", command=lambda k=key: press(k))
            row, column = divmod(index, 3)
            button.grid(row=row, column=column, sticky="nsew", padx=(0 if column == 0 else self.px(8), 0), pady=(0 if row == 0 else self.px(8), 0))
        # The keyboard's own number keys work too.
        def key_event(event):
            if self.puzzle_game is not game or game.get("phase") != "answer" or self.current_view != "games" or not pad.winfo_exists():
                return None
            if isinstance(event.widget, (tk.Entry, tk.Text, ttk.Entry)):
                return None
            if event.char and event.char.isdigit():
                press(event.char)
            elif event.keysym == "BackSpace":
                press("back")
            elif event.keysym in ("Return", "KP_Enter"):
                press("ok")
            return None

        self.bind("<Key>", key_event)
        pad.bind("<Destroy>", lambda _e: self.unbind("<Key>"), add="+")

        def helper():
            game["helped"] = True
            game["digits"] = answer[: max(1, len(answer) // 3)]
            self.puzzle_render("answer")

        row = ttk.Frame(panel, style="Card.TFrame")
        row.pack(fill="x")
        self.puzzle_help_button(row, helper, game["helped"]).pack(side="left")

    def puzzle_answer_words(self, panel, made):
        game = self.puzzle_game
        shown = made["answer"]
        if game.get("typing"):
            ttk.Label(panel, text="Type the words you remember", style="H2.TLabel").pack(anchor="w", pady=(0, self.px(8)))
            box = self.text_box(panel, 4, 12)
            box.pack(fill="x", pady=(0, self.px(10)))
            box.focus_set()

            def stop_typing():
                game["typing"] = False
                self.puzzle_render("answer")

            self.button_row(panel, [("Check", lambda: self.puzzle_finish(box.get("1.0", "end")), "Primary.TButton"), ("Tap them instead", stop_typing, "TButton")])
            return
        ttk.Label(panel, text="Tap the words you saw", style="H2.TLabel").pack(anchor="w")
        ttk.Label(panel, text=f"{len(shown)} of these were on the screen.", style="CardMuted.TLabel").pack(anchor="w", pady=(self.px(4), self.px(10)))
        grid = tk.Frame(panel, bg=COLORS["surface"])
        grid.pack(fill="x", pady=(0, self.px(10)))
        columns = 3
        for column in range(columns):
            grid.columnconfigure(column, weight=1, uniform="words")
        buttons = {}

        def toggle(option):
            chosen = game["chosen"]
            game["chosen"] = [item for item in chosen if item != option] if option in chosen else chosen + [option]
            buttons[option].configure(style="Choice.On.TButton" if option in game["chosen"] else "Choice.TButton")

        for index, option in enumerate(made["options"]):
            button = ttk.Button(grid, text=option, style="Choice.On.TButton" if option in game["chosen"] else "Choice.TButton", cursor="hand2", command=lambda o=option: toggle(o))
            buttons[option] = button
            row, column = divmod(index, columns)
            button.grid(row=row, column=column, sticky="ew", padx=(0 if column == 0 else self.px(8), 0), pady=(0 if row == 0 else self.px(8), 0))

        def helper():
            missing = next((word for word in shown if word not in game["chosen"]), None)
            game["helped"] = True
            if missing:
                toggle(missing)
            self.puzzle_render("answer")

        def start_typing():
            game["typing"] = True
            self.puzzle_render("answer")

        row = ttk.Frame(panel, style="Card.TFrame")
        row.pack(fill="x")
        ttk.Button(row, text="Done", style="Primary.TButton", cursor="hand2", command=lambda: self.puzzle_finish(list(game["chosen"]))).pack(side="left", padx=(0, self.px(8)))
        self.puzzle_help_button(row, helper, game["helped"]).pack(side="left", padx=(0, self.px(8)))
        ttk.Button(row, text="Type them instead", style="Link.TButton", cursor="hand2", command=start_typing).pack(side="left")

    def puzzle_answer_routine(self, panel, made):
        game = self.puzzle_game
        options = made["options"]
        order = game["order"]
        ttk.Label(panel, text="Tap the steps in order", style="H2.TLabel").pack(anchor="w")
        ttk.Label(panel, text=f"Which comes first? {len(order)} of {len(options)} placed.", style="CardMuted.TLabel").pack(anchor="w", pady=(self.px(4), self.px(10)))

        def tap(index):
            if index in game["order"]:
                return
            game["order"] = game["order"] + [index]
            if len(game["order"]) == len(options):
                self.puzzle_finish([options[i] for i in game["order"]])
            else:
                self.puzzle_render("answer")

        for index, option in enumerate(options):
            at = order.index(index) if index in order else -1
            text = f"{at + 1}. {option}" if at >= 0 else option
            ttk.Button(panel, text=text, style="Choice.On.TButton" if at >= 0 else "Choice.TButton", cursor="hand2", command=lambda i=index: tap(i)).pack(fill="x", pady=(0, self.px(8)))

        def undo():
            game["order"] = game["order"][:-1]
            self.puzzle_render("answer")

        def helper():
            game["helped"] = True
            want = made["answer"][len(game["order"])]
            index = next((i for i, option in enumerate(options) if option == want and i not in game["order"]), None)
            if index is not None:
                tap(index)

        row = ttk.Frame(panel, style="Card.TFrame")
        row.pack(fill="x", pady=(self.px(4), 0))
        undo_button = ttk.Button(row, text="Undo", command=undo, cursor="hand2")
        if not order:
            undo_button.state(["disabled"])
        undo_button.pack(side="left", padx=(0, self.px(8)))
        self.puzzle_help_button(row, helper, game["helped"]).pack(side="left")

    def puzzle_answer_search(self, panel, made):
        game = self.puzzle_game
        total = made["answer"]
        head = ttk.Frame(panel, style="Card.TFrame")
        head.pack(fill="x")
        ttk.Label(head, text=f"Find every “{made['target']}”", style="H2.TLabel").pack(side="left")
        self.speak_button(head, f"Find every {made['target']}", compact=True).pack(side="right")
        status = ttk.Label(panel, text="", style="CardMuted.TLabel")
        status.pack(anchor="w", pady=(self.px(4), self.px(10)))
        grid = tk.Frame(panel, bg=COLORS["surface"])
        grid.pack(fill="x", pady=(0, self.px(10)))
        columns = 4
        for column in range(columns):
            grid.columnconfigure(column, weight=1, uniform="tiles")
        buttons = []

        def show_status():
            wrong = game["wrong_taps"]
            status.configure(text=f"Found {len(game['found'])} of {total}" + (f" · {wrong} other word{'s' if wrong != 1 else ''} tapped" if wrong else ""))

        def tap(index):
            if index in game["found"]:
                return
            if made["tiles"][index] != made["target"]:
                game["wrong_taps"] += 1
                show_status()
                return
            game["found"] = game["found"] + [index]
            buttons[index].configure(style="Choice.Good.TButton")
            show_status()
            if len(game["found"]) >= total:
                self.after(400, lambda: self.puzzle_game is game and self.puzzle_finish({"found": len(game["found"]), "wrong": game["wrong_taps"]}))

        for index, tile in enumerate(made["tiles"]):
            button = ttk.Button(grid, text=tile, style="Choice.Good.TButton" if index in game["found"] else "Choice.TButton", cursor="hand2", command=lambda i=index: tap(i))
            row, column = divmod(index, columns)
            button.grid(row=row, column=column, sticky="ew", padx=(0 if column == 0 else self.px(8), 0), pady=(0 if row == 0 else self.px(8), 0))
            buttons.append(button)
        show_status()

        def helper():
            game["helped"] = True
            index = next((i for i, tile in enumerate(made["tiles"]) if tile == made["target"] and i not in game["found"]), None)
            if index is not None:
                tap(index)

        row = ttk.Frame(panel, style="Card.TFrame")
        row.pack(fill="x")
        ttk.Button(row, text="I'm done", cursor="hand2", command=lambda: self.puzzle_finish({"found": len(game["found"]), "wrong": game["wrong_taps"]})).pack(side="left", padx=(0, self.px(8)))
        self.puzzle_help_button(row, helper, game["helped"]).pack(side="left")

    def open_path(self, path):
        target = Path(path)
        if not target.exists():
            folder = target.parent if target.suffix else target
            folder.mkdir(parents=True, exist_ok=True)
        try:
            system_open(target)
        except OSError:
            import webbrowser

            webbrowser.open(target.resolve().as_uri())

    def open_data_folder(self):
        self.open_path(app_paths.DATA_DIR)

    def export_feedback(self):
        if not self.store.feedback:
            self.toast_message("No feedback to export yet.")
            return
        import csv
        from tkinter import filedialog

        path = filedialog.asksaveasfilename(
            title="Export MemoryPal feedback",
            defaultextension=".csv",
            initialfile="memorypal-feedback.csv",
            filetypes=[("CSV files", "*.csv")],
        )
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["created_at", "rating", "category", "page", "note"])
            writer.writeheader()
            for entry in self.store.feedback:
                writer.writerow({
                    "created_at": entry.created_at,
                    "rating": entry.rating,
                    "category": entry.category,
                    "page": entry.page,
                    "note": entry.note,
                })
        self.toast_message("Feedback exported.")

    def feedback_report_text(self, entries):
        details = feedback_report.system_details(self.accessibility, self.theme)
        return feedback_report.compose_report(entries, details)

    def send_feedback_now(self, collect, reply_to, button, done=None):
        """Send the waiting notes straight from the app, without freezing it."""
        reply_to = (reply_to or "").strip()
        if reply_to and not feedback_report.looks_like_email(reply_to):
            self.dialog_alert("Check your email address", "That doesn't look like an email address. Fix it, or leave the box empty to send without one.", "error", parent=self.feedback_window())
            return
        self.feedback_reply_to = reply_to
        entries = collect()
        if not entries:
            return
        if getattr(self, "_feedback_sending", False):
            return
        self._feedback_sending = True
        subject, body = self.feedback_report_text(entries)
        ids = [entry.id for entry in entries]
        outcome = {}
        idle_label = str(button.cget("text"))
        try:
            button.configure(text="Sending\u2026", state="disabled", cursor="watch")
        except tk.TclError:
            pass

        def work():
            outcome["result"] = feedback_report.send_report(subject, body, reply_to)

        def finish():
            self._feedback_sending = False
            result = outcome["result"]
            if result.ok:
                self.store.mark_feedback_sent(ids)
                self.toast_message(f"Sent! Thank you, the MemoryPal team got your {'notes' if len(ids) != 1 else 'note'}.")
            elif result.status == "offline":
                self.dialog_alert("Couldn't reach the internet", "Your notes are saved. Try again when you're online, or save them as a file to send later.", "error", parent=self.feedback_window())
            elif result.status == "activation":
                self.dialog_alert("Almost ready", "Sending from the app has to be switched on once by the MemoryPal team. Your notes are saved; try again a little later, or use Email it meanwhile.", "info", parent=self.feedback_window())
            else:
                self.dialog_alert("Couldn't send the feedback", f"{result.detail} Your notes are saved; try Email or Save instead.".strip(), "error")
            if result.ok and done:
                done()
                return
            try:
                button.configure(text=idle_label, state="normal", cursor="hand2")
            except tk.TclError:
                pass

        def wait(thread):
            if thread.is_alive():
                self.after(100, lambda: wait(thread))
            else:
                finish()

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        self.after(100, lambda: wait(thread))

    def email_feedback(self, collect, prefer_gmail=False, done=None):
        entries = collect()
        if not entries:
            return
        import webbrowser

        subject, body = self.feedback_report_text(entries)
        attachment = None
        if len(body) > feedback_report.MAX_LINK_BODY:
            # Too long for an email link: save the whole report to attach.
            attachment = feedback_report.save_report(feedback_report.default_report_folder() / feedback_report.default_report_name(), subject, body)
        short = feedback_report.link_body(body, attachment.name if attachment else None)
        opened = False
        if not prefer_gmail and feedback_report.has_mail_app():
            try:
                system_open(feedback_report.mailto_url(subject, short))
                opened = True
            except OSError:
                opened = False
        if not opened:
            opened = webbrowser.open(feedback_report.gmail_url(subject, short))
        if attachment:
            self.reveal_file(attachment)
            self.toast_message(f"Email opened. Attach {attachment.name} (it's open in {FILE_MANAGER}), then press Send.")
        elif opened:
            self.toast_message("Your email is ready. Check it, then press Send.")
        else:
            self.dialog_alert("Couldn't open email", "No email app or browser could be opened. Use Send instead; it doesn't need an email app.", "error", parent=self.feedback_window())
            return
        if done:
            done()

    def save_feedback_file(self, collect, done=None):
        entries = collect()
        if not entries:
            return
        from tkinter import filedialog

        subject, body = self.feedback_report_text(entries)
        path = filedialog.asksaveasfilename(
            parent=self,
            title="Save MemoryPal feedback",
            initialdir=str(feedback_report.default_report_folder()),
            initialfile=feedback_report.default_report_name(),
            defaultextension=".txt",
            filetypes=[("Text file", "*.txt")],
        )
        if not path:
            return
        try:
            saved = feedback_report.save_report(path, subject, body)
        except OSError as exc:
            self.dialog_alert("Couldn't save the file", str(exc), "error")
            return
        if self.dialog_confirm("Feedback saved", f"Saved as {saved.name}. To send it, use Email it and attach the file. Thank you!", "Show the File", parent=self.feedback_window()):
            self.reveal_file(saved)
        if done:
            done()

    def reveal_file(self, path):
        try:
            system_reveal(path)
        except OSError:
            pass

    def feedback_window(self):
        """The open Send feedback dialog, so messages about sending sit above it."""
        top = getattr(self, "_feedback_top", None)
        try:
            return top if top is not None and top.winfo_exists() else None
        except tk.TclError:
            return None

    def open_feedback(self, draft=None):
        """Send feedback from a dialog over the page it is about.

        It used to be a page of its own, which took the person away from the
        thing they wanted to describe. Notes are saved on this computer and
        go nowhere until Send, Email it or Save as file is pressed.
        """
        draft = dict(draft or {})
        about = draft.get("page") or self.page_titles().get(self.current_view, ("", ""))[1] or "Overall app"
        top, content, actions = self.dialog_window(
            "Send feedback",
            "Tell us what's working, what's confusing, or what's broken. Nothing is sent until you choose to.",
            width=600,
            resizable=True,
        )
        self._feedback_top = top

        def caption(text, top_pad=8):
            tk.Label(content, text=text, bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10), anchor="w").pack(fill="x", pady=(self.px(top_pad), self.px(4)))

        rating_var = tk.StringVar(value=draft.get("rating", "5"))
        category_var = tk.StringVar(value=draft.get("category", "Usability"))
        categories = ["Usability", "Bug", "Confusing", "Accessibility", "Feature idea", "Performance", "General", aiflow.REPORT_CATEGORY]
        caption("How is MemoryPal going? (1 to 5)", 0)
        self.pill_group(content, rating_var, ["1", "2", "3", "4", "5"], max_columns=5, bg=COLORS["surface"]).pack(fill="x")
        caption("What kind of note")
        self.select_button(content, category_var, categories).pack(fill="x")
        caption(f"Your note (about: {about})")
        note = self.text_box(content, height=5, font_size=11)
        note.pack(fill="both", expand=True)
        note.insert("1.0", draft.get("note", ""))
        caption("Your email (optional, so we can reply)")
        reply_var = tk.StringVar(value=draft.get("reply_to", getattr(self, "feedback_reply_to", "")))
        ttk.Entry(content, textvariable=reply_var).pack(fill="x")
        waiting = len(self.store.unsent_feedback())
        tk.Label(
            content,
            text=("Sent with your system version, text size and theme, never your cards or profile name."
                  + (f" {waiting} earlier note{'s' if waiting != 1 else ''} will go too." if waiting else "")),
            bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 9), anchor="w", justify="left", wraplength=self.px(540),
        ).pack(fill="x", pady=(self.px(10), 0))

        def notes_to_send():
            """Saved notes, plus the one being typed (saved first so nothing is lost)."""
            typed = note.get("1.0", "end").strip()
            if typed:
                rating = int(rating_var.get()) if rating_var.get().isdigit() else 0
                self.store.add_feedback(rating, category_var.get(), about, typed)
                note.delete("1.0", "end")
            if not self.store.feedback:
                self.toast_message("Write a note first, then send it.")
                return None
            return list(self.store.feedback)

        def unsent_notes():
            """Notes not sent from the app yet (the typed one saved first)."""
            if notes_to_send() is None:
                return None
            waiting = self.store.unsent_feedback()
            if not waiting:
                self.toast_message("All your notes have already been sent. Write a new one to send more.")
                return None
            return waiting

        def close():
            if top.winfo_exists():
                top.destroy()

        email = ttk.Button(actions, text="Email it", command=lambda: self.email_feedback(notes_to_send, done=close))
        email.grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        self.add_tooltip(email, "Opens your email app (or Gmail in your browser) with everything filled in.")
        save = ttk.Button(actions, text="Save as file", command=lambda: self.save_feedback_file(notes_to_send, done=close))
        save.grid(row=0, column=1, sticky="ew", padx=(0, self.px(8)))
        self.add_tooltip(save, "Saves your notes as a text file to keep or attach.")
        ttk.Button(actions, text="Cancel", command=close).grid(row=0, column=2, sticky="ew", padx=(0, self.px(8)))
        send = self.solid_button(actions, "Send", None)
        send.configure(command=lambda: self.send_feedback_now(unsent_notes, reply_var.get(), send, done=close))
        send.grid(row=0, column=3, sticky="ew")
        for column, weight in enumerate((1, 1, 1, 2)):
            actions.columnconfigure(column, weight=weight)
        self.present_dialog(top)
        top.bind("<Escape>", lambda _event: close())
        note.focus_set()
        top.wait_window()

    # ------------------------------------------------------------------
    # Accounts and cloud sync
    # ------------------------------------------------------------------
    SYNC_AFTER_CHANGE_MS = 5_000
    SYNC_EVERY_MS = 5 * 60_000
    REFRESH_AFTER_SYNC = ("dashboard", "study", "create", "library", "decks", "stats", "settings", "elder", "plan")

    def init_cloud(self):
        """Link the active profile to its account (if any) and keep it in sync."""
        old = getattr(self, "_sync_timer", None)
        if old:
            try:
                self.after_cancel(old)
            except tk.TclError:
                pass
        self._sync_timer = None
        self._syncing = False
        self._applying_sync = False
        self._changed_during_sync = False
        # A sync still running for the previous profile reports back to
        # nobody: its finish is matched against this number.
        self._sync_generation = getattr(self, "_sync_generation", 0) + 1
        if not hasattr(self, "sign_in_limiter"):
            # Slows repeated wrong passwords or codes on this computer; the
            # server's own rate limits are the real protection.
            self.sign_in_limiter = security.AttemptLimiter()
        self.sync_status = ""
        self.account = cloud.Account(self.store.data_file.parent)
        self.account.client.captcha = cloud.browser_check()
        if self.store.recovered_from is not None:
            # Restored from the last good save: merge with the cloud as if new,
            # so cards newer than that save come back instead of being deleted.
            self.account.state.start_over()
        self.store.save_listeners.append(self._changed_since_sync)
        if not getattr(self, "_sync_focus_bound", False):
            self.bind("<FocusIn>", self._sync_on_return, add="+")
            self._sync_focus_bound = True
        if self.auto_sync_ready():
            self.schedule_sync(3000)

    def auto_sync_ready(self):
        """Signed in, with automatic sync on (the default)."""
        return self.account.can_sync and self.account.state.auto_sync

    def set_auto_sync(self, value):
        state = self.account.state
        state.auto_sync = bool(value)
        state.save()
        if state.auto_sync and self.account.can_sync:
            self.schedule_sync(0)
        elif self._sync_timer:
            try:
                self.after_cancel(self._sync_timer)
            except tk.TclError:
                pass
            self._sync_timer = None
        self.refresh_account_card()

    def _sync_on_return(self, event):
        """Coming back to the window fetches what other devices did meanwhile."""
        if event.widget is not self or self._syncing or not self.auto_sync_ready():
            return
        now = time.monotonic()
        if now - getattr(self, "_last_return_sync", 0.0) < 60:
            return
        self._last_return_sync = now
        self.schedule_sync(500)

    def _changed_since_sync(self):
        if not self._applying_sync and self.auto_sync_ready():
            if self._syncing:
                self._changed_during_sync = True  # goes up right after this sync
            else:
                self.schedule_sync(self.SYNC_AFTER_CHANGE_MS)

    def schedule_sync(self, delay_ms):
        if self._sync_timer:
            try:
                self.after_cancel(self._sync_timer)
            except tk.TclError:
                pass
        self._sync_timer = self.after(delay_ms, self.sync_now)

    def run_in_background(self, work, done, on_ui_requests=False):
        """Run `work` on a worker thread and call `done(result, error)` back on the UI thread.

        Tk isn't thread-safe, so the worker never touches widgets: when
        `on_ui_requests` is set, it gets a function that runs a callable on
        the UI thread (via a queue this thread polls) and waits for it.
        """
        import queue

        requests = queue.Queue()
        outcome = {}

        def on_ui(fn):
            box, ready = {}, threading.Event()
            requests.put((fn, box, ready))
            ready.wait()
            if "error" in box:
                raise box["error"]
            return box.get("value")

        def run():
            try:
                outcome["value"] = work(on_ui) if on_ui_requests else work()
            except Exception as error:  # reported to the UI thread below
                outcome["error"] = error

        thread = threading.Thread(target=run, daemon=True)

        def poll():
            while not requests.empty():
                fn, box, ready = requests.get()
                try:
                    box["value"] = fn()
                except Exception as error:
                    box["error"] = error
                ready.set()
            if thread.is_alive():
                self.after(40, poll)
            else:
                done(outcome.get("value"), outcome.get("error"))

        thread.start()
        self.after(40, poll)

    def sync_now(self, manual=False, mode=None):
        self._sync_timer = None
        if self._syncing:
            self._changed_during_sync = True
            return
        if not self.account.can_sync:
            return
        self._syncing = True
        self._changed_during_sync = False
        self.sync_status = "Syncing…"
        self.refresh_account_card()
        # The profile can change while the network calls run. Everything
        # below sticks to the profile this sync started with, and its
        # merge step refuses to run once another profile is open, so one
        # profile's cards can never be written into (or deleted from)
        # another's account.
        account, store = self.account, self.store
        generation = self._sync_generation

        def still_current():
            if account is not self.account or store is not self.store:
                raise cloud.CloudError("The profile changed while syncing.", "profile_changed")

        def read_payload():
            still_current()
            self.save_current_draft()
            return store.payload()

        def write_payload(payload):
            still_current()
            self._applying_sync = True
            try:
                store.replace_with(payload)
            finally:
                self._applying_sync = False

        def finished(result, error):
            if generation != self._sync_generation:
                return  # the profile changed while syncing; its own sync is running
            self._syncing = False
            if account is not self.account:
                return
            if isinstance(error, cloud.CloudError) and error.code == "other_account":
                self.sync_status = error.message
                self.refresh_account_card()
                self.choose_account_merge()
                return
            if error is None:
                self.sync_status = ""
                if normalize_accessibility(self.store.accessibility) != self.accessibility:
                    # Text size, motion or contrast changed on another device.
                    self.save_current_draft()
                    self.accessibility = dict(self.store.accessibility)
                    self.apply_accessibility_preferences()
                    self.rebuild_shell(self.current_view, refresh_styles=True)
                elif self.current_view == "welcome" and self.store.onboarding.get("done"):
                    # Signed in on a new device during first launch: the
                    # account already answered the setup questions.
                    self.show_view("dashboard")
                elif result and result.get("applied") and self.current_view in self.REFRESH_AFTER_SYNC:
                    self.show_view(self.current_view)
                else:
                    self.refresh_header_status()
                    self.refresh_account_card()
                if manual:
                    self.toast_message("Everything is in sync.")
            else:
                message = error.message if isinstance(error, cloud.CloudError) else f"Sync stopped: {error}"
                self.sync_status = message
                self.refresh_account_card()
                if manual or not account.can_sync:
                    # Signed out by the server, Drive access taken back, or two-step turned on elsewhere: say so once.
                    self.dialog_alert("Couldn't sync", message, "error")
            changed = self._changed_during_sync and error is None
            if changed and account.can_sync:
                self.schedule_sync(self.SYNC_AFTER_CHANGE_MS)
            elif self.auto_sync_ready():
                self.schedule_sync(self.SYNC_EVERY_MS)

        if mode == "replace":
            self.keep_copy_before_account_switch()
        self.run_in_background(lambda on_ui: account.sync(read_payload, write_payload, on_ui, mode=mode), finished, on_ui_requests=True)

    def keep_copy_before_account_switch(self):
        """Save this profile's data next to it before it's swapped for an account's."""
        import shutil

        try:
            self.save_current_draft()
            self.store.save()
            target = self.store.data_file.with_name(f"before-account-switch-{time.strftime('%Y%m%d-%H%M%S')}.json")
            shutil.copy2(self.store.data_file, target)
        except OSError:
            pass

    def choose_account_merge(self):
        """This profile last synced with another account: ask before mixing the two."""
        email = self.account.sync_email or "this account"
        choice = self.dialog_choice(
            "Different account",
            f"This profile's cards and progress came from a different account than {email}.\n\n"
            f"Use {email}'s cards: this profile switches to that account's cards and progress. "
            "A copy of what's here now is saved in the profile folder first.\n\n"
            f"Add these cards to {email}: both sets end up together in that account.",
            [("replace", f"Use {email}'s cards"), ("merge", "Add these cards"), ("cancel", "Disconnect" if self.account.uses_drive() else "Sign out")],
        )
        if choice in ("replace", "merge"):
            self.sync_now(manual=True, mode=choice)
        elif self.account.uses_drive():
            self.run_in_background(self.account.drive.disconnect, lambda _r, _e: None)
        else:
            try:
                self.account.sign_out()
            except cloud.CloudError:
                pass
            self.sync_status = ""
            self.refresh_account_card()
            self.refresh_header_status()


    def sync_chip_text(self):
        """(icon, text) for the header sync chip; empty text hides it."""
        if self.account.uses_drive():
            if not self.account.drive.linked:
                return "cloud", "Not syncing"
        elif not cloud.configured():
            return "", ""
        elif not self.account.signed_in:
            return "cloud", "Not signed in"
        if self._syncing:
            return "syncing", "Syncing\u2026"
        if self.sync_status:
            return "warning", "Not synced"
        return "cloud", "Synced" if self.account.state.auto_sync else "Auto sync off"

    def set_chip_icon(self, chip, name, color):
        """Put a line icon before a chip's text, sized to the text beside it.

        The gap is part of the picture (clear pixels on its right), not a
        leading space: a space in Segoe UI is only a few pixels wide, so the
        cloud and flame sat against their words, by different amounts.
        """
        size = max(14, self.px(17))
        image = self.line_icon(name, size, color)
        if image is None:
            return
        gap = max(4, self.px(6))
        cache = self.__dict__.setdefault("_chip_icon_cache", {})
        key = (str(image), gap)
        padded = cache.get(key)
        if padded is None:
            try:
                width, height = image.width(), image.height()
                padded = tk.PhotoImage(master=self, width=width + gap, height=height)
                self.tk.call(padded.name, "copy", image.name, "-to", 0, 0)
            except (tk.TclError, AttributeError):
                padded = image
            cache[key] = padded
        try:
            padded = self.dropped_icon(padded, self.text_icon_drop(chip.cget("font")))
        except tk.TclError:
            pass
        chip.configure(image=padded, compound="left")

    def refresh_sync_chip(self):
        chip = getattr(self, "sync_chip", None)
        if chip is None or not chip.winfo_exists():
            return
        icon, text = self.sync_chip_text()
        if not text:
            chip.pack_forget()
            return
        chip.configure(text=text)
        self.set_chip_icon(chip, icon, COLORS["muted"])
        if not chip.winfo_manager():
            chip.pack(side="left")

    def refresh_account_card(self):
        self.refresh_sync_chip()
        label = getattr(self, "_account_status_label", None)
        if label is not None and label.winfo_exists():
            label.configure(text=self.account_status_text())

    def account_status_text(self):
        if self.account.uses_drive():
            return self.drive_status_text()
        if not cloud.configured():
            return "Sync isn't set up in this copy of MemoryPal yet."
        if not self.account.signed_in:
            return "Keep your cards, progress and settings on all your devices: this computer, your phone, and more."
        if self.sync_status:
            return f"Signed in as {self.account.email}. {self.sync_status}"
        last = self.account.state.last_synced
        mode = "Syncs automatically." if self.account.state.auto_sync else "Automatic sync is off."
        return f"Signed in as {self.account.email}. {mode} " + (f"Last synced {last}." if last else "Not synced yet.")

    def drive_status_text(self):
        link = self.account.drive
        if not link.linked:
            return "Connect Google Drive to keep your cards, progress and settings on all your devices: this computer, your phone, and more. They're kept in your own Google Drive, in a private folder only MemoryPal can open."
        if self.sync_status:
            return f"Syncing with Google Drive ({link.email}). {self.sync_status}"
        last = self.account.state.last_synced
        mode = "Syncs automatically." if self.account.state.auto_sync else "Automatic sync is off."
        return f"Syncing with Google Drive ({link.email}). {mode} " + (f"Last synced {last}." if last else "Not synced yet.")

    def connect_drive(self):
        """Connect Google Drive in the browser, then sync straight away."""
        account = self.account
        self.toast_message("Finish connecting Google Drive in your browser.")

        def done(link, error):
            if account is not self.account:
                return
            if error is not None:
                self.dialog_alert("Google Drive isn't connected", getattr(error, "message", str(error)), "error")
                return
            self.mark_sign_in_prompted()
            self.toast_message(f"Google Drive connected ({link.get('email') or 'your account'}). Your cards are syncing.")
            if self.current_view == "settings":
                self.show_view("settings")
            elif self.current_view == "signin":
                self.show_view(self.start_view())
            self.sync_now()

        self.run_in_background(account.drive.connect, done)

    def disconnect_drive(self):
        if not self.dialog_confirm(
            "Disconnect Google Drive?",
            "Your cards stay on this computer and in your Google Drive; this computer just stops syncing until you connect again.",
            "Disconnect",
        ):
            return
        account = self.account
        self.sync_status = ""
        self.run_in_background(account.drive.disconnect, lambda _r, _e: (self.toast_message("Google Drive disconnected."), self.show_view("settings") if self.current_view == "settings" else None))

    def render_sync_options(self, card):
        auto = tk.BooleanVar(value=self.account.state.auto_sync)
        auto.trace_add("write", lambda *_args: self.set_auto_sync(auto.get()))
        self.check_toggle(card, auto, "Sync automatically: a few seconds after each change, when you come back to MemoryPal, and every few minutes", fit=True).pack(fill="x", pady=(0, self.px(12)))
        self._auto_sync_var = auto
        ttk.Label(card, text="Cards, reviews, streaks and settings sync. Pictures, recordings and attached files stay on the computer that has them.", style="CardMuted.TLabel", wraplength=self.px(1040)).pack(anchor="w", pady=(0, self.px(12)))

    def render_drive_card(self, parent):
        card = self.card(parent, "Card.TFrame", 22)
        card.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(card, text="Sync with Google Drive", style="H2.TLabel").pack(anchor="w")
        self._account_status_label = ttk.Label(card, text=self.account_status_text(), style="CardMuted.TLabel", wraplength=self.px(1040))
        self.fit_wrap(self._account_status_label, pady=(4, 12))
        if self.account.drive.linked:
            self.render_sync_options(card)
            self.button_row(card, [
                ("Sync now", lambda: self.sync_now(manual=True), "TButton"),
                ("Disconnect", self.disconnect_drive, "TButton"),
            ])
        else:
            self.button_row(card, [("Connect Google Drive", self.connect_drive, "Primary.TButton")])

    def member_status_text(self):
        """The MemoryPal account line when cards sync through Google Drive."""
        if not cloud.configured():
            return "Accounts aren't set up in this copy of MemoryPal yet."
        if not self.account.signed_in:
            return "A MemoryPal account lets you make study notes and questions with AI. Your cards don't need one: they sync through Google Drive."
        return f"Signed in as {self.account.email}. Your account is used for AI notes and questions; your cards sync through Google Drive."

    def render_account_card(self, parent):
        uses_drive = self.account.uses_drive()
        if uses_drive:
            self.render_drive_card(parent)
        card = self.card(parent, "Card.TFrame", 22)
        card.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(card, text="MemoryPal account" if uses_drive else "Account & sync", style="H2.TLabel").pack(anchor="w")
        status = ttk.Label(card, text=self.member_status_text() if uses_drive else self.account_status_text(), style="CardMuted.TLabel", wraplength=self.px(1040))
        if not uses_drive:
            self._account_status_label = status
        self.fit_wrap(status, pady=(4, 12))
        if not uses_drive and not getattr(sys, "frozen", False):
            # Started from the .py files: the Google sign-in details only go
            # into installed builds, so say why Google Drive isn't offered.
            self.fit_wrap(ttk.Label(
                card,
                text="Google Drive sync isn't offered in this copy because it was started from the Python files without MemoryPal's Google sign-in details. "
                     "Installed versions have them. To use Drive here, add latest_app/memorypal/google_client.py with CLIENT_ID and CLIENT_SECRET (see docs/GOOGLE_DRIVE_SYNC.md).",
                style="CardMuted.TLabel", wraplength=self.px(1040)), pady=(0, 12))
        if not cloud.configured():
            return
        if self.account.signed_in:
            if not uses_drive:
                self.render_sync_options(card)
            self.button_row(card, ([] if uses_drive else [("Sync now", lambda: self.sync_now(manual=True), "TButton")]) + [
                ("Two-step sign-in", self.open_two_step_manager, "TButton"),
                ("Sign out", self.sign_out_account, "TButton"),
                ("Delete account", self.delete_cloud_account, "TButton"),
            ])
        else:
            self.button_row(card, [
                ("Create account", lambda: self.open_account_dialog("create"), "Primary.TButton"),
                ("Sign in", lambda: self.open_account_dialog("sign_in"), "TButton"),
            ])
        legal = [(label, url) for label, url in (("Privacy policy", cloud_config.PRIVACY_URL), ("Terms of use", cloud_config.TERMS_URL)) if url]
        if legal:
            links = tk.Frame(card, bg=COLORS["surface"])
            links.pack(anchor="w", pady=(self.px(12), 0))
            for label, url in legal:
                link = tk.Label(links, text=label, bg=COLORS["surface"], fg=COLORS["primary"], font=self.font("Segoe UI", 10), cursor="hand2")
                link.pack(side="left", padx=(0, self.px(14)))
                self.keyboard_link(link, lambda _event, target=url: open_web_page(target))

    def profiles_using_account(self, user_id):
        """Other profiles on this computer that last synced with this account."""
        names = []
        for name in list_profiles():
            if name == active_profile_name():
                continue
            try:
                state = cloud.SyncState(app_paths.profile_dir(name))
            except OSError:
                continue
            if user_id and state.user_id == user_id:
                names.append(name)
        return names

    def account_signed_in(self, session, message):
        """Remember a new session, sync straight away, and refresh Settings."""
        sharing = self.profiles_using_account(session.user_id)
        if sharing and not self.dialog_confirm(
            "Account already in use",
            f"The profile \"{sharing[0]}\" already syncs with {session.email or 'this account'}. "
            "If this profile signs in too, both profiles will share the same cards, progress and settings.",
            "Share the account",
        ):
            self.client_sign_out(session)
            return
        self.account.remember(session)
        self.mark_sign_in_prompted()
        if self.account.uses_drive() and not self.account.drive.linked:
            message = message.replace(" Your cards are syncing.", "")
        self.toast_message(message)
        if self.current_view == "settings":
            self.show_view("settings")
        elif self.current_view == "signin":
            # First launch: with Drive sync, on to connecting Google Drive;
            # otherwise on to the setup questions (or Today, when the
            # account's first sync brings them along).
            self.show_view("signin" if self.account.uses_drive() and not self.account.drive.linked else self.start_view())
        self.sync_now()

    def client_sign_out(self, session):
        """End a session that was never kept (the person changed their mind)."""
        self.run_in_background(lambda: self.account.client.sign_out(session), lambda _result, _error: None)

    def password_hint(self, password_field, email=None, email_field=None):
        """A live strength line for a password box: (values) -> (text, colour)."""
        def hint(values):
            password = values.get(password_field, "")
            if not password:
                return f"At least {security.MIN_PASSWORD} characters, with letters and at least one number. Three or four unrelated words and a number make a strong, memorable password.", COLORS["muted"]
            address = email if email is not None else values.get(email_field, "")
            score = security.password_strength(password, address)
            problems = security.password_problems(password, address)
            colour = (COLORS["again_fg"], COLORS["again_fg"], COLORS["warm_text"], COLORS["green"], COLORS["green"])[score]
            text = f"Strength: {security.STRENGTH_LABELS[score]}."
            return (f"{text} {problems[0]}" if problems else text), colour
        return hint

    def check_not_leaked(self, password):
        """Refuse passwords known from data breaches (only a hash prefix is sent)."""
        seen = security.pwned_count(password)
        if seen:
            raise cloud.CloudError(f"This password has appeared in data breaches {seen:,} times, so attackers try it first. Please choose a different one.", "pwned_password")

    def cloud_dialog(self, title, body, fields, submit_label, work, on_success, extra_links=(), hint=None, extra_widgets=None, footer=None, browser_check=False):
        """A small form dialog whose network call runs in the background.

        fields: [(name, label, secret)], or a list of such tuples for fields
        that share one row (birth month and year). work(values) runs on a worker thread;
        on_success(result, values) runs on the UI thread after the dialog closes.
        hint(values) -> (text, colour) updates a line under the fields as people type.
        footer(content) adds widgets under the fields and returns {name: getter};
        the getters are read on the UI thread into `values` when submitting.
        """
        top, content, actions = self.dialog_window(title, body, width=520)
        if extra_widgets:
            extra_widgets(content)
        entries = {}
        for index, group in enumerate(fields):
            group = group if isinstance(group, list) else [group]
            row = tk.Frame(content, bg=COLORS["surface"])
            row.pack(fill="x", pady=(self.px(10) if index else 0, 0))
            for column, (name, label, secret) in enumerate(group):
                row.columnconfigure(column, weight=1, uniform="field")
                cell = tk.Frame(row, bg=COLORS["surface"])
                cell.grid(row=0, column=column, sticky="ew", padx=(self.px(12) if column else 0, 0))
                tk.Label(cell, text=label, bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10), anchor="w").pack(fill="x", pady=(0, self.px(4)))
                entry = ttk.Entry(cell, show="•" if secret else "")
                entry.pack(fill="x")
                entries[name] = entry
        if hint is not None:
            hint_label = tk.Label(content, text="", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 10), anchor="w", justify="left", wraplength=self.px(470))
            self.fit_wrap(hint_label, pady=(self.px(6), 0))

            def update_hint(_event=None):
                text, colour = hint({name: entry.get() for name, entry in entries.items()})
                hint_label.configure(text=text, fg=colour)

            for entry in entries.values():
                entry.bind("<KeyRelease>", update_hint, add="+")
            update_hint()
        footer_values = footer(content) if footer else {}
        # Shown only while there is something to say, under the fields.
        error = FormMessage(content, after=content.pack_slaves()[-1], pady=(self.px(10), 0), text="", bg=COLORS["surface"], fg=COLORS["again_fg"], font=self.font("Segoe UI", 10), anchor="w", justify="left", wraplength=self.px(470))
        if extra_links:
            # The side ways out ("Forgot your password?") share one line.
            links = tk.Frame(content, bg=COLORS["surface"])
            links.pack(fill="x", pady=(self.px(14), 0))
            for index, (text, action) in enumerate(extra_links):
                link = tk.Label(links, text=text, bg=COLORS["surface"], fg=COLORS["primary"], font=self.font("Segoe UI", 10), cursor="hand2", anchor="w")
                link.pack(side="left", padx=(self.px(20) if index else 0, 0))
                self.keyboard_link(link, lambda _event, act=action: (top.destroy(), act()))
        busy = {"on": False}

        def submit():
            if busy["on"]:
                return
            values = {name: entry.get() for name, entry in entries.items()}
            values.update({name: read() for name, read in (footer_values or {}).items()})
            busy["on"] = True
            waiting = "Working…"
            if browser_check and self.account.client.captcha:
                waiting = "Working… Finish the quick check in the browser window that opens."
            error.configure(text=waiting, fg=COLORS["muted"])
            go.configure(state="disabled")

            def done(result, failure):
                busy["on"] = False
                if not top.winfo_exists():
                    return
                go.configure(state="normal")
                if failure is not None:
                    error.configure(text=failure.message if isinstance(failure, cloud.CloudError) else str(failure), fg=COLORS["again_fg"])
                    return
                top.destroy()
                on_success(result, values)

            self.run_in_background(lambda: work(values), done)

        ttk.Button(actions, text="Cancel", command=top.destroy).grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        go = self.solid_button(actions, submit_label, submit)
        go.grid(row=0, column=1, sticky="ew")
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=2)
        self.present_dialog(top)
        top.bind("<Return>", lambda _event: submit())
        top.bind("<Escape>", lambda _event: top.destroy())
        next(iter(entries.values())).focus_set()

    def open_account_dialog(self, mode):
        client = self.account.client
        if mode == "create":
            age_gate = cloud.AgeGate(app_paths.DATA_DIR)
            if age_gate.blocked():
                self.dialog_alert(f"Accounts are for ages {security.MIN_ACCOUNT_AGE} and up", security.UNDER_AGE_MESSAGE, "info")
                return

            def create(values):
                # The age check runs on the device before anything is sent,
                # and the birth month and year are never stored or uploaded.
                if age_gate.blocked():
                    raise cloud.CloudError(security.UNDER_AGE_MESSAGE, "under_age")
                today = date.today()
                problem, under_age = security.account_age_check(values["birth_month"], values["birth_year"], today.year, today.month)
                if under_age:
                    age_gate.refuse()
                if problem:
                    raise cloud.CloudError(problem, "under_age" if under_age else "age_format")
                email, password = values["email"].strip(), values["password"]
                if not cloud.looks_like_email(email):
                    raise cloud.CloudError("That doesn't look like an email address.")
                if password != values["again"]:
                    raise cloud.CloudError("The two passwords don't match.")
                if not values.get("agreed"):
                    raise cloud.CloudError("To create an account, tick the box to agree to the Terms of Use and Privacy Policy.")
                cloud.check_password(password, email)
                self.check_not_leaked(password)
                return client.sign_up(email, password, cloud.consent_record()), email

            def consent_box(content):
                agreed = tk.BooleanVar(value=False)
                row = tk.Frame(content, bg=COLORS["surface"])
                row.pack(fill="x", pady=(self.px(12), 0))
                # The app's own tick box: Tk's native one drew a white-edged
                # square that didn't match the theme.
                self.check_toggle(row, agreed, "I agree to the Terms of Use and Privacy Policy, including AI features", wraplength=560).pack(anchor="w", fill="x")
                self.terms_links(row, indent=True)
                return {"agreed": agreed.get}

            def created(result, _values):
                session, email = result
                if session:
                    self.account_signed_in(session, "Account created. Your cards are syncing.")
                else:
                    self.open_code_dialog(email)

            self.cloud_dialog(
                "Create your MemoryPal account",
                "Use an email you can check: we'll email you a code to confirm it. You don't need an account to use MemoryPal; it only keeps your cards in step across devices.",
                [
                    [("birth_month", "Month you were born (1-12)", False), ("birth_year", "Year you were born", False)],
                    ("email", "Email", False),
                    [("password", "Password", True), ("again", "Password again", True)],
                ],
                "Create account", create, created,
                extra_links=[("Already have an account? Sign in", lambda: self.open_account_dialog("sign_in"))],
                hint=self.password_hint("password", email_field="email"),
                footer=consent_box,
                browser_check=True,
            )
            return

        def sign_in(values):
            email = values["email"].strip()
            wait = self.sign_in_limiter.wait_seconds(email)
            if wait:
                raise cloud.CloudError(security.wait_message(wait), "local_rate_limit")
            try:
                session = client.sign_in(email, values["password"])
            except cloud.CloudError as error:
                if error.code == "email_not_confirmed":
                    # Not confirmed yet: send a fresh code and go to the code
                    # box (this dialog has nowhere to type it). If resending is
                    # rate-limited, the earlier code still works.
                    try:
                        client.resend_confirmation(email)
                    except cloud.CloudError:
                        pass
                    return ("confirm", email)
                if error.code in ("invalid_credentials", "invalid_grant"):
                    self.sign_in_limiter.failed(email)
                raise
            self.sign_in_limiter.succeeded(email)
            return session

        def signed_in(session, _values):
            if isinstance(session, tuple):
                self.open_code_dialog(session[1])
            elif session.needs_second_step:
                self.open_second_step_dialog(session, lambda full: self.account_signed_in(full, "Signed in. Your cards are syncing."))
            else:
                self.account_signed_in(session, "Signed in. Your cards are syncing.")

        self.cloud_dialog(
            "Sign in to MemoryPal",
            "Sign in with the same account on every device to keep your cards in step.",
            [("email", "Email", False), ("password", "Password", True)],
            "Sign in", sign_in, signed_in,
            extra_links=[("Forgot your password?", self.open_reset_dialog), ("New here? Create an account", lambda: self.open_account_dialog("create"))],
            footer=lambda content: self.terms_links(content, "By signing in you agree to the Terms of Use and Privacy Policy, including AI features.") or {},
            browser_check=True,
        )

    def terms_links(self, parent, lead="", indent=False):
        """The AI note and Terms/Privacy links where people agree to the Terms (agreeing turns AI on)."""
        box = tk.Frame(parent, bg=COLORS["surface"])
        box.pack(fill="x", padx=(self.px(24) if indent else 0, 0), pady=(self.px(6), 0))
        text = f"{lead} {aiflow.AI_TERMS_NOTE}".strip()
        tk.Label(box, text=text, bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 10), wraplength=self.px(470), justify="left", anchor="w").pack(anchor="w", fill="x")
        links = tk.Frame(box, bg=COLORS["surface"])
        links.pack(anchor="w", pady=(self.px(4), 0))
        for label, url in (("Read the Terms of Use", cloud_config.TERMS_URL), ("Read the Privacy Policy", cloud_config.PRIVACY_URL)):
            if not url:
                continue
            link = tk.Label(links, text=label, bg=COLORS["surface"], fg=COLORS["primary"], font=self.font("Segoe UI", 10), cursor="hand2")
            link.pack(side="left", padx=(0, self.px(14)))
            self.keyboard_link(link, lambda _event, target=url: open_web_page(target))

    def open_second_step_dialog(self, session, on_done):
        """Ask for the authenticator code after the password (two-step sign-in)."""
        client = self.account.client
        key = f"{session.email}#authenticator"

        def check(values):
            wait = self.sign_in_limiter.wait_seconds(key)
            if wait:
                raise cloud.CloudError(security.wait_message(wait), "local_rate_limit")
            try:
                full = client.verify_authenticator(session, session.factors[0]["id"], values["code"])
            except cloud.CloudError:
                self.sign_in_limiter.failed(key)
                raise
            self.sign_in_limiter.succeeded(key)
            return full

        self.cloud_dialog(
            "Two-step sign-in",
            "Open your authenticator app and type the 6-digit code it shows for MemoryPal.",
            [("code", "Authenticator code", False)],
            "Continue", check, lambda full, _values: on_done(full),
        )

    def open_code_dialog(self, email):
        client = self.account.client
        key = f"{email}#confirm"

        def resend():
            self.run_in_background(lambda: client.resend_confirmation(email), lambda _r, error: self.toast_message(error.message if error else "A new code is on its way.") or self.open_code_dialog(email))

        def confirm(values):
            wait = self.sign_in_limiter.wait_seconds(key)
            if wait:
                raise cloud.CloudError(security.wait_message(wait), "local_rate_limit")
            try:
                return client.verify_code(email, values["code"], "signup")
            except cloud.CloudError:
                self.sign_in_limiter.failed(key)
                raise

        self.cloud_dialog(
            "Check your email",
            f"We sent a code to {email}. Type it here to finish creating your account. (It can take a minute; check the spam folder too.)",
            [("code", "Code from the email", False)],
            "Confirm", confirm,
            lambda session, _values: self.account_signed_in(session, "Email confirmed. Your cards are syncing."),
            extra_links=[("Send a new code", resend)],
        )

    def open_reset_dialog(self):
        client = self.account.client

        def ask(values):
            email = values["email"].strip()
            if not cloud.looks_like_email(email):
                raise cloud.CloudError("That doesn't look like an email address.")
            client.request_password_reset(email)
            return email

        def reset_with_code(email):
            key = f"{email}#reset"

            def verify(values):
                if values["password"] != values["again"]:
                    raise cloud.CloudError("The two passwords don't match.")
                cloud.check_password(values["password"], email)
                self.check_not_leaked(values["password"])
                wait = self.sign_in_limiter.wait_seconds(key)
                if wait:
                    raise cloud.CloudError(security.wait_message(wait), "local_rate_limit")
                try:
                    session = client.verify_code(email, values["code"], "recovery")
                except cloud.CloudError:
                    self.sign_in_limiter.failed(key)
                    raise
                if not session.needs_second_step:
                    client.set_password(session, values["password"])
                return session, values["password"]

            def verified(result, _values):
                session, password = result
                if not session.needs_second_step:
                    self.account_signed_in(session, "Password changed. You're signed in.")
                    return

                # Two-step accounts confirm the authenticator before the password changes.
                def finish(full):
                    self.run_in_background(
                        lambda: client.set_password(full, password),
                        lambda _r, error: self.dialog_alert("Couldn't change the password", error.message, "error") if error else self.account_signed_in(full, "Password changed. You're signed in."),
                    )

                self.open_second_step_dialog(session, finish)

            self.cloud_dialog(
                "Choose a new password",
                f"If {email} has a MemoryPal account, a code is on its way there.",
                [("code", "Code from the email", False), ("password", "New password", True), ("again", "New password again", True)],
                "Save new password", verify, verified,
                hint=self.password_hint("password", email=email),
            )

        self.cloud_dialog("Reset your password", "Enter your account's email and we'll send a code to choose a new password.", [("email", "Email", False)], "Send code", ask, lambda email, _values: reset_with_code(email), browser_check=True)

    def open_two_step_manager(self):
        """Turn two-step sign-in (an authenticator app) on or off."""
        account = self.account
        client = account.client

        def loaded(result, error):
            if error is not None:
                self.dialog_alert("Couldn't check two-step sign-in", getattr(error, "message", str(error)), "error")
                return
            session, factors = result
            if factors:
                if self.dialog_confirm(
                    "Turn off two-step sign-in?",
                    "Signing in will need only your password again. Your account is safer with two-step sign-in on.",
                    "Turn off", destructive=True,
                ):
                    self.run_in_background(
                        lambda: client.remove_authenticator(session, factors[0]["id"]),
                        lambda _r, failure: self.dialog_alert("Couldn't turn it off", failure.message, "error") if failure else self.toast_message("Two-step sign-in is off."),
                    )
                return
            self.run_in_background(lambda: client.enroll_authenticator(session), lambda setup, failure: self.dialog_alert("Couldn't start set-up", failure.message, "error") if failure else self.show_authenticator_setup(session, setup))

        self.run_in_background(lambda: (lambda session: (session, client.factors(session)))(account.active_session()), loaded)

    def show_authenticator_setup(self, session, setup):
        client = self.account.client
        secret = " ".join(setup["secret"][i:i + 4] for i in range(0, len(setup["secret"]), 4))

        def show_key(content):
            box = tk.Frame(content, bg=COLORS["alt"], padx=self.px(14), pady=self.px(12))
            box.pack(fill="x", pady=(0, self.px(6)))
            tk.Label(box, text="Setup key", bg=COLORS["alt"], fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10), anchor="w").pack(fill="x")
            tk.Label(box, text=secret, bg=COLORS["alt"], fg=COLORS["ink"], font=self.font("Consolas", 15), anchor="w").pack(fill="x", pady=(self.px(4), self.px(8)))
            ttk.Button(box, text="Copy key", command=lambda: (self.clipboard_clear(), self.clipboard_append(setup["secret"]), self.toast_message("Key copied."))).pack(anchor="w")

        def verify(values):
            return client.verify_authenticator(session, setup["factor_id"], values["code"])

        def done(full, _values):
            self.account.remember(full)
            self.toast_message("Two-step sign-in is on. You'll need your authenticator code on new devices.")

        self.cloud_dialog(
            "Set up two-step sign-in",
            "1. Open an authenticator app (Microsoft Authenticator, Google Authenticator, 1Password...).\n2. Add an account and choose \"enter a setup key\" (time-based).\n3. Type the key below, then enter the 6-digit code the app shows.",
            [("code", "Code from the app", False)],
            "Turn on", verify, done,
            extra_widgets=show_key,
        )

    def sign_out_account(self):
        body = ("Your cards stay on this computer and keep syncing through Google Drive." if self.account.uses_drive()
                else "Your cards stay on this computer; they just stop syncing until you sign in again.")
        if not self.dialog_confirm("Sign out?", body, "Sign out"):
            return
        account = self.account
        self.run_in_background(account.sign_out, lambda _r, _e: (self.toast_message("Signed out."), self.show_view("settings") if self.current_view == "settings" else None))

    def delete_cloud_account(self):
        if not self.dialog_confirm(
            "Delete your account?",
            ("This permanently deletes your MemoryPal account. Your cards stay on this computer and in your Google Drive. This can't be undone."
             if self.account.uses_drive() else
             "This permanently deletes your MemoryPal account and the cloud copy of your cards on every device. The cards on this computer stay here. This can't be undone."),
            "Delete account", destructive=True,
        ):
            return
        account = self.account

        def done(_result, error):
            if error is not None:
                self.dialog_alert("Couldn't delete the account", getattr(error, "message", str(error)), "error")
                return
            self.toast_message("Your account was deleted." if account.uses_drive() else "Your account and its cloud copy were deleted.")
            if self.current_view == "settings":
                self.show_view("settings")

        self.run_in_background(account.delete_account, done)

    def view_settings(self):
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)

        profile_count = len(list_profiles())
        due = len(self.store.due_cards())
        storage_path = str(app_paths.DATA_DIR)
        profile_path = str(self.store.data_file)
        attachment_path = str(self.store.attachment_dir)

        self.render_account_card(page.inner)
        self.render_ai_settings(page.inner)
        self.render_notification_settings(page.inner)

        grid = self.page_frame(page.inner)
        grid.pack(fill="x", padx=(0, 8), pady=(0, 16))
        # Equal columns so neither card is squeezed; card text wraps to fit.
        grid.columnconfigure(0, weight=1, uniform="settings")
        grid.columnconfigure(1, weight=1, uniform="settings")

        appearance = self.card(grid, "Card.TFrame", 22)
        appearance.grid(row=0, column=0, sticky="nsew", padx=self.even_padx(0, 2, self.card_gap()), pady=(0, self.card_gap()))
        ttk.Label(appearance, text="Appearance", style="H2.TLabel").pack(anchor="w")
        self.fit_wrap(ttk.Label(appearance, text=f"Current theme: {self.theme.title()}. Navigation stays expanded for a steadier layout.", style="CardMuted.TLabel", wraplength=self.px(500)), pady=(4, 12))
        self.button_row(
            appearance,
            [
                ("Light mode" if self.theme == "dark" else "Dark mode", self.toggle_theme, "TButton"),
            ],
        )

        window_card = self.card(grid, "Card.TFrame", 22)
        window_card.grid(row=0, column=1, sticky="nsew", padx=self.even_padx(1, 2, self.card_gap()), pady=(0, self.card_gap()))
        ttk.Label(window_card, text="Window", style="H2.TLabel").pack(anchor="w")
        keys = "Control-Command-F" if IS_MAC else "F11"
        self.fit_wrap(ttk.Label(window_card, text=f"Full screen hides everything but MemoryPal. {keys} turns it on or off, and Esc leaves it.", style="CardMuted.TLabel", wraplength=self.px(500)), pady=(4, 12))
        self.button_row(window_card, [("Leave full screen" if self.is_fullscreen else "Full screen", self.toggle_true_fullscreen, "TButton")], "Card.TFrame")

        profile_card = self.card(grid, "Card.TFrame", 22)
        profile_card.grid(row=1, column=0, sticky="nsew", padx=self.even_padx(0, 2, self.card_gap()), pady=(0, self.card_gap()))
        ttk.Label(profile_card, text="Profiles", style="H2.TLabel").pack(anchor="w")
        self.fit_wrap(ttk.Label(profile_card, text=f"Active profile: {active_profile_name()}  \u00b7  {profile_count} profile{'s' if profile_count != 1 else ''} on this PC.", style="CardMuted.TLabel", wraplength=self.px(500)), pady=(4, 12))
        self.button_row(profile_card, [("Manage profiles", self.open_profile_manager, "TButton")])

        study_card = self.card(grid, "Card.TFrame", 22)
        study_card.grid(row=1, column=1, sticky="nsew", padx=self.even_padx(1, 2, self.card_gap()), pady=(0, self.card_gap()))
        ttk.Label(study_card, text="Study defaults", style="H2.TLabel").pack(anchor="w")
        self.fit_wrap(ttk.Label(study_card, text=f"Daily goal: {self.store.daily_goal} cards. Due now: {due}. Cards stay on this computer unless you sync them with an account or export them.", style="CardMuted.TLabel", wraplength=self.px(500)), pady=(4, 12))
        # The goal's button sits with the goal it changes.
        self.button_row(study_card, [("Edit daily goal", self.edit_daily_goal, "TButton"), ("Start due review", lambda: self.show_view("review"), "TButton")], "Card.TFrame")

        accessibility_card = self.card(grid, "Card.TFrame", 22)
        accessibility_card.grid(row=2, column=0, columnspan=2, sticky="nsew")
        ttk.Label(accessibility_card, text="Accessibility", style="H2.TLabel").pack(anchor="w")
        self.fit_wrap(ttk.Label(
            accessibility_card,
            text="Tune MemoryPal for larger text, steadier screens, clearer contrast, and caregiver-supported use. These settings are saved to this profile.",
            style="CardMuted.TLabel",
            wraplength=self.px(1040),
            justify="left",
        ), pady=(4, 12))
        text_size = tk.StringVar(value=self.accessibility.get("text_size", "Comfort"))
        ttk.Label(accessibility_card, text="Text size", style="CardMuted.TLabel").pack(anchor="w")
        self.select_button(
            accessibility_card,
            text_size,
            ["Comfort", "Large", "Extra Large"],
            on_change=lambda value: self.update_accessibility_preference("text_size", value),
        ).pack(fill="x", pady=(self.px(4), self.px(12)))
        toggle_grid = tk.Frame(accessibility_card, bg=COLORS["surface"])
        toggle_grid.pack(fill="x", pady=(0, self.px(12)))
        accessibility_toggles = [
            ("high_contrast", "Higher contrast text and borders"),
            ("reduce_motion", "Reduce fades and motion"),
            ("simple_language", "Use simpler wording where available"),
            ("caregiver_mode", "Caregiver mode: hide Reset so shared data can't be wiped"),
            ("read_aloud", "Read questions and answers aloud automatically"),
            ("more_time", "More time: slower timed games, messages, and speech"),
            ("listen_answers", "Talk-back study listens for spoken answers (Windows)"),
            ("focus_outline", "Thicker outline on the focused button (keyboard use)"),
        ]
        if not CLASSIC_VOICE_ANSWERS:
            accessibility_toggles = [item for item in accessibility_toggles if item[0] != "listen_answers"]
        for index, (key, label) in enumerate(accessibility_toggles):
            var = tk.BooleanVar(value=bool(self.accessibility.get(key)))
            row = self.check_toggle(toggle_grid, var, label, on_change=lambda checked, pref=key: self.update_accessibility_preference(pref, checked), bg=COLORS["surface"], wraplength=470, fit=True)
            row.grid(row=index // 2, column=index % 2, sticky="ew", padx=self.even_padx(index % 2, 2, self.px(12)), pady=(0 if index < 2 else self.px(8), 0))
            toggle_grid.columnconfigure(index % 2, weight=1, uniform="toggles")
        self.button_row(
            accessibility_card,
            [
                ("Use senior layout", self.apply_senior_layout_defaults, "TButton"),
                ("Everyday memory", lambda: self.show_view("elder"), "TButton"),
                ("Send feedback", self.open_feedback, "TButton"),
                ("Export feedback notes", self.export_feedback, "TButton"),
            ],
            "Card.TFrame",
        )

        welcome_card = self.card(page.inner, "Card.TFrame", 22)
        welcome_card.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(welcome_card, text="Welcome & tour", style="H2.TLabel").pack(anchor="w")
        chosen = self.store.onboarding.get("persona")
        persona_title = onboarding.persona(chosen)["title"] if chosen else "Not chosen yet"
        ttk.Label(welcome_card, text=f"Set up for: {persona_title}. Answer the welcome questions again to change your study modes and comfort settings, or replay the guided tour (also \u201cShow me around\u201d in the \u22ef menu at the top).", style="CardMuted.TLabel", wraplength=self.px(1040)).pack(anchor="w", pady=(4, 12))
        self.button_row(welcome_card, [("Replay tour", self.start_tour, "TButton"), ("Redo welcome questions", lambda: self.show_view("welcome"), "TButton")])

        storage = self.card(page.inner, "Card.TFrame", 22)
        storage.pack(fill="x", padx=(0, 8), pady=(0, 16))
        ttk.Label(storage, text="Storage and backups", style="H2.TLabel").pack(anchor="w")
        self.fit_wrap(ttk.Label(storage, text="MemoryPal stores profiles in the platform app-data folder and keeps attachments beside the active profile.", style="CardMuted.TLabel", wraplength=self.px(1040)), pady=(4, 12))
        for label, value in [
            ("Version", f"{APP_NAME} {APP_VERSION}"),
            ("App data", storage_path),
            ("Active profile", profile_path),
            ("Attachments", attachment_path),
        ]:
            row = tk.Frame(storage, bg=COLORS["surface"])
            row.pack(fill="x", pady=(0, self.px(10)))
            tk.Label(row, text=label, bg=COLORS["surface"], fg=COLORS["primary"], font=self.font("Segoe UI Semibold", 11), width=14, anchor="w").pack(side="left", padx=(0, self.px(12)))
            value_label = tk.Label(row, text=value, bg=COLORS["surface"], fg=COLORS["ink"], font=self.font("Segoe UI", 10), wraplength=self.px(850), justify="left", anchor="w")
            value_label.pack(side="left", fill="x", expand=True)
            self.bind_rewrap(value_label)
        self.button_row(
            storage,
            [
                ("Open data folder", self.open_data_folder, "TButton"),
                ("Export backup", self.export_data, "TButton"),
                ("Import backup", self.import_data, "TButton"),
            ] + ([] if self.accessibility.get("caregiver_mode") else [("Reset", self.reset_data, "Danger.TButton")]),
        )

    def view_library(self):
        # On a card, like the other pages: on the bare page background the
        # quiet buttons and the filter had no visible edge in the light theme.
        tools = self.card(self.view_host)
        tools.pack(fill="x", padx=(0, 8), pady=(0, self.card_gap()))
        if self.deck_filter:
            filter_row = tk.Frame(tools, bg=COLORS["alt"], padx=self.px(14), pady=self.px(8))
            filter_row.pack(fill="x", pady=(0, 10))
            tk.Label(filter_row, text=f"Showing {self.deck_filter}", bg=COLORS["alt"], fg=COLORS["primary"], font=self.font("Segoe UI Semibold", 11)).pack(side="left")
            ttk.Button(filter_row, text="Clear filter", command=self.clear_deck_filter).pack(side="right")
        search_var = tk.StringVar()
        filter_var = tk.StringVar(value=getattr(self, "library_show", "All"))
        self.library_show = "All"
        ttk.Label(tools, text="Search your cards", style="CardMuted.TLabel").pack(anchor="w", pady=(0, self.px(4)))
        top = ttk.Frame(tools, style="Card.TFrame")
        top.pack(fill="x", pady=(0, 10))
        ttk.Entry(top, textvariable=search_var).grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.select_button(top, filter_var, ["All", "Due", "Weak", "Captures"], on_change=lambda _value: render(), width=10).grid(row=0, column=1, sticky="ew")
        top.columnconfigure(0, weight=3)
        top.columnconfigure(1, weight=1)
        # Everyday actions only; resetting everything lives in Settings, behind
        # a confirmation, rather than as a big red button beside "Add cards".
        # Backups live in Settings and the header's More menu, so only the
        # page's own action sits here.
        self.button_row(tools, [("Add cards", lambda: self.show_view("capture"), "Primary.TButton")], "Card.TFrame")
        page = ScrollFrame(self.view_host)
        page.pack(fill="both", expand=True)
        # The list sits left of the scrollbar; end the search card at the
        # same edge so the two line up on the right.
        tools.pack_configure(padx=(0, 8 + page.scrollbar.winfo_reqwidth()))

        def matches(text):
            query = normalize_space(search_var.get()).lower()
            return not query or query in text.lower()

        # Building a widget block per card freezes Tk with thousands of cards,
        # so the list shows a page at a time with a "Show more" button. Tk's
        # layout time grows with the page, so pages stay short.
        page_size = 20
        limit = {"count": page_size}

        def show_more():
            limit["count"] += page_size
            render()

        @self.smooth
        def render():
            for child in page.inner.winfo_children():
                child.destroy()
            mode = filter_var.get()
            shown = 0
            hidden = 0
            if mode in ("All", "Captures"):
                captures = self.store.notes_for_deck(self.deck_filter) if self.deck_filter else self.store.captures
                sets = self.store.decks()
                for capture in captures:
                    chunks = capture.chunks or split_study_bits(capture.notes)
                    searchable = " ".join([capture.title, capture.notes, " ".join(chunks)])
                    if not matches(searchable):
                        continue
                    item = self.card(page.inner)
                    item.pack(fill="x", padx=(0, 8), pady=(0, 10))
                    capture_head = ttk.Frame(item, style="Card.TFrame")
                    capture_head.pack(fill="x")
                    remove = ttk.Button(capture_head, text="Delete", command=lambda c=capture: self.delete_notes(c, render))
                    remove.pack(side="right")
                    read = ttk.Button(capture_head, text="Read", command=lambda c=capture: self.open_notes(c, on_done=render))
                    read.pack(side="right", padx=(0, self.px(6)))
                    self.add_tooltip(read, "Read all of these notes, edit them, or make questions from them.")
                    self.speak_button(capture_head, richtext.plain(". ".join([capture.title] + chunks)), compact=True).pack(side="right", padx=(0, self.px(6)))
                    in_set = capture_deck(capture, sets)
                    ttk.Label(capture_head, text="  \u00b7  ".join(part for part in ("Notes", in_set, capture.created_at) if part), style="CardMuted.TLabel").pack(side="left", anchor="w")
                    ttk.Label(item, text=capture.title, style="H2.TLabel", wraplength=1060).pack(anchor="w", pady=(6, 5))
                    if aiflow.is_ai_capture(capture):
                        self.ai_tag(item, lambda c=capture: c.notes, kind="notes").pack(anchor="w", pady=(0, self.px(6)))
                    ttk.Label(item, text=f"{len(chunks)} study bits", style="CardMuted.TLabel").pack(anchor="w")
                    for index, chunk in enumerate(chunks[:5], 1):
                        ttk.Label(item, text=f"{index}. {richtext.plain(chunk)}", style="Card.TLabel", wraplength=1080).pack(anchor="w", pady=(2, 0))
                    self.render_media_controls(item, capture)
                    shown += 1
            card_pool = self.store.cards
            if mode == "Due":
                card_pool = self.store.due_cards()
            elif mode == "Weak":
                card_pool = self.store.weak_cards()
            if mode != "Captures":
                if self.deck_filter:
                    card_pool = [card for card in card_pool if (card.deck or "General") == self.deck_filter]
                for card in card_pool:
                    searchable = " ".join([card.deck, card.front, card.back, card.pathway, card.association])
                    if not matches(searchable):
                        continue
                    if shown >= limit["count"]:
                        hidden += 1
                        continue
                    item = self.card(page.inner, padding=18)
                    item.pack(fill="x", padx=(0, 8), pady=(0, 8))
                    seen = card.last_result != "New"
                    status_line = "  \u00b7  ".join([
                        card.deck or "General",
                        f"Due {relative_day(card.next_review)}" if seen else "New",
                        *([f"Last: {self.rating_label(card.last_result)}"] if seen else []),
                    ])
                    if card.buried_until > today_iso():
                        status_line += f"  \u00b7  Skipped until {relative_day(card.buried_until)}"
                    head = ttk.Frame(item, style="Card.TFrame")
                    head.pack(fill="x")
                    # width=0: as wide as the word, so it ends on the card's
                    # right edge instead of 45px short of it.
                    edit = ttk.Button(head, text="Edit", style="Link.TButton", cursor="hand2", width=0, command=lambda c=card: self.open_card_editor(c, render))
                    edit.pack(side="right")
                    self.speak_button(head, f"{card.front}. The answer is: {card.back}", compact=True).pack(side="right", padx=(0, self.px(6)))
                    self.add_tooltip(edit, "Change the words, set or memory hook, or delete this card.")
                    # Set with its capitals centred, like Edit beside it (a
                    # Label sat ~2px lower than the button's word on Windows).
                    self.text_stack(head, [(status_line, self.font("Segoe UI", 11), COLORS["muted"])]).pack(side="left", fill="x", expand=True)
                    if self.store.is_leech(card):
                        tk.Label(item, text=f"Missed {card.lapses} times. Try rewording it or adding a memory hook.", bg=COLORS["again_bg"], fg=COLORS["again_fg"], font=self.font("Segoe UI Semibold", 10), padx=self.px(8), pady=self.px(3)).pack(anchor="w", pady=(4, 0))
                    if quiz_questions.is_ai_card(card):
                        self.ai_tag(item, f"Q: {card.front}\nA: {card.back}").pack(anchor="w", pady=(self.px(6), 0))
                    ttk.Label(item, text=card.front, style="ItemTitle.TLabel", wraplength=1060).pack(anchor="w", pady=(6, 3))
                    ttk.Label(item, text=card.back, style="Card.TLabel", wraplength=1080).pack(anchor="w")
                    if card.association:
                        ttk.Label(item, text=f"Memory hook: {card.association}", style="CardMuted.TLabel", wraplength=1080).pack(anchor="w", pady=(8, 0))
                    self.render_media_controls(item, card)
                    shown += 1
            if hidden:
                more = self.page_frame(page.inner)
                more.pack(fill="x", pady=(4, 12))
                ttk.Label(more, text=f"Showing {shown} of {shown + hidden}. Search to narrow the list.", style="Muted.TLabel").pack(side="left")
                ttk.Button(more, text=f"Show {min(page_size, hidden)} more", command=show_more).pack(side="right")
            if shown == 0:
                ttk.Label(page.inner, text="No matching material.", style="Muted.TLabel").pack(anchor="w")
            # Search re-renders after the page was built; wrap to the real width again.
            self.fit_wrap_tree(page.inner)

        render()
        # Search as you type (after a short pause, so a long library isn't
        # rebuilt on every key) instead of a separate Apply button.
        pending = {"job": None}

        def search_soon(*_args):
            if pending["job"]:
                self.after_cancel(pending["job"])
            pending["job"] = self.after(250, lambda: render() if page.winfo_exists() else None)

        search_var.trace_add("write", search_soon)

    def open_notes(self, capture, bit=-1, on_done=None):
        """Read saved notes in full; `bit` marks the one a card came from."""
        chunks = capture.chunks or split_study_bits(capture.notes)
        in_set = capture_deck(capture, self.store.decks())
        top, content, actions = self.dialog_window(capture.title, "  \u00b7  ".join(part for part in (f"In {in_set}" if in_set else "Not in a set", capture.created_at) if part), width=720, resizable=True)
        box = self.text_box(content, height=min(18, max(6, len(chunks) * 2)), font_size=11)
        box.tag_configure("source", background=COLORS["warm"], foreground=COLORS["ink"])
        self.rich_tags(box, 11)
        for index, chunk in enumerate(chunks):
            start = box.index("end-1c")
            tags = ("source",) if index == bit else ()
            box.insert("end", "\u2192 " if index == bit else "\u2022 ", tags)
            self.insert_rich(box, chunk, *tags)
            box.insert("end", "\n\n")
        box.configure(state="disabled")
        box.pack(fill="both", expand=True)
        if 0 <= bit < len(chunks):
            box.see(f"{bit * 2 + 1}.0")
            tk.Label(content, text="The arrow marks where your card came from.", bg=COLORS["surface"], fg=COLORS["muted"], font=self.font("Segoe UI", 10), anchor="w").pack(fill="x", pady=(self.px(6), 0))

        def make_questions():
            top.destroy()
            self._ai_prefill_text = "\n".join(chunks)
            self.open_ai_builder(in_set or None)

        def edit():
            top.destroy()
            if self.edit_notes(capture):
                if on_done:
                    on_done()
                self.open_notes(capture, on_done=on_done)

        self.speak_button(actions, richtext.plain(". ".join([capture.title] + chunks))).grid(row=0, column=0, sticky="w", padx=(0, self.px(8)))
        make = ttk.Button(actions, text="Make questions from these notes", command=make_questions)
        make.grid(row=0, column=1, sticky="ew", padx=(0, self.px(8)))
        edit_button = ttk.Button(actions, text="Edit", command=edit)
        edit_button.grid(row=0, column=2, sticky="ew", padx=(0, self.px(8)))
        self.add_tooltip(edit_button, "Change these notes, and make words bold, italic or highlighted.")
        self.solid_button(actions, "Close", top.destroy).grid(row=0, column=3, sticky="ew")
        actions.columnconfigure(1, weight=1)
        actions.columnconfigure(2, weight=1)
        actions.columnconfigure(3, weight=1)
        self.present_dialog(top)
        top.bind("<Escape>", lambda _event: top.destroy())
        top.wait_window()

    def notes_edit_text(self, capture):
        """Saved notes as one editable text: one study bit per line."""
        return "\n".join(capture.chunks or split_study_bits(capture.notes))

    def edit_notes(self, capture):
        """Edit saved notes' title and text, with bold, italics and highlighting. True when saved."""
        top, content, actions = self.dialog_window("Edit notes", "Each line is one study bit. Select words and use B, I or Highlight to mark what matters.", width=760, resizable=True)
        surface = COLORS["surface"]
        tk.Label(content, text="Title", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10), anchor="w").pack(fill="x", pady=(0, self.px(4)))
        title = ttk.Entry(content)
        title.insert(0, capture.title)
        title.pack(fill="x")
        tk.Label(content, text="Notes", bg=surface, fg=COLORS["muted"], font=self.font("Segoe UI Semibold", 10), anchor="w").pack(fill="x", pady=(self.px(12), self.px(4)))
        box = self.text_box(content, height=16, font_size=12)
        box.insert("1.0", self.notes_edit_text(capture))
        box.edit_modified(False)
        self.format_bar(content, box, bg=surface).pack(fill="x", pady=(0, self.px(8)))
        box.pack(fill="both", expand=True)
        error = FormMessage(content, pady=(self.px(6), 0), text="", bg=surface, fg=COLORS["again_fg"], font=self.font("Segoe UI", 10), anchor="w")
        result = {"saved": False}

        def save():
            text = box.get("1.0", "end").strip()
            if not normalize_space(text):
                error.configure(text="Notes need some text. To remove them, use Delete in the Library.")
                return
            self.store.update_capture(capture.id, title.get(), text)
            result["saved"] = True
            top.destroy()
            self.toast_message("Notes saved.")

        ttk.Button(actions, text="Cancel", command=top.destroy).grid(row=0, column=0, sticky="ew", padx=(0, self.px(8)))
        self.solid_button(actions, "Save", save).grid(row=0, column=1, sticky="ew")
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=2)
        self.present_dialog(top)
        top.bind("<Escape>", lambda _event: top.destroy())
        top.bind(f"<{MOD}-Return>", lambda _event: save())
        box.focus_set()
        top.wait_window()
        return result["saved"]

    def delete_notes(self, capture, on_done=None):
        if not self.dialog_confirm("Delete these notes?", f"\u201c{capture.title[:80]}\u201d will be removed. Cards made from them stay. This can't be undone.", "Delete", destructive=True):
            return
        self.store.delete_capture(capture.id)
        self.toast_message("Notes deleted.")
        if on_done:
            on_done()

    def export_data(self):
        import shutil
        from tkinter import filedialog

        path = filedialog.asksaveasfilename(title="Export MemoryPal data", defaultextension=".json", initialfile="memorypal-data.json", filetypes=[("JSON files", "*.json")])
        if path:
            self.store.save()
            shutil.copy2(self.store.data_file, path)
            self.toast_message("Data exported.")

    def import_data(self):
        import json
        from tkinter import filedialog

        path = filedialog.askopenfilename(title="Import MemoryPal data", filetypes=[("JSON files", "*.json")])
        if not path:
            return
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("cards", []), list):
                raise ValueError("This file isn't a MemoryPal backup.")
            count = len(raw.get("cards", []))
            if not self.dialog_confirm(
                "Replace this profile's data?",
                f"The backup has {count} card{'s' if count != 1 else ''}. Importing replaces everything in “{active_profile_name()}”. "
                "A copy of what's there now is saved first, next to your data, in case you want it back.",
                "Replace with backup",
                destructive=True,
            ):
                return
            import shutil
            safety = self.store.data_file.with_name(f"memorypal-data.before-import-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json")
            self.store.save()
            shutil.copy2(self.store.data_file, safety)
            self.account.state.start_over()
            self.store.apply_raw(raw)
            self.store.onboarding = {"done": True, "persona": self.store.onboarding.get("persona", "")}
            self.store.save(merge_existing=False)
            self.accessibility = normalize_accessibility(self.store.accessibility)
            self.apply_accessibility_preferences()
            self.show_view("library")
        except (OSError, json.JSONDecodeError, ValueError, TypeError, OverflowError) as exc:
            self.dialog_alert("Import failed", str(exc), "error")

    def reset_data(self):
        body = "Clear local data and restore sample cards?"
        if self.account.uses_drive() and self.account.drive.linked:
            body = (f"This clears this profile on this computer. Your cards and progress are still in your Google Drive "
                    f"({self.account.drive.email}) and come back the next time it syncs.")
        elif self.account.signed_in and not self.account.uses_drive():
            body = (f"This clears this profile on this computer. Your cards and progress are still in your account "
                    f"({self.account.email}) and come back the next time it syncs. To remove them everywhere, "
                    "delete your account in Settings.")
        if self.dialog_confirm("Reset MemoryPal", body, "Reset", destructive=True):
            self.account.state.start_over()
            self.store.reset()
            self.accessibility = normalize_accessibility(self.store.accessibility)
            self.apply_accessibility_preferences()
            self.show_view("library")


def main():
    enable_dpi_awareness()
    app = MemoryPalApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
