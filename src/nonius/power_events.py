from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QAbstractNativeEventFilter

WM_DISPLAYCHANGE = 0x007E
WM_POWERBROADCAST = 0x0218
WM_DPICHANGED = 0x02E0
PBT_APMSUSPEND = 4
PBT_APMRESUMECRITICAL = 6
PBT_APMRESUMESUSPEND = 7
PBT_APMRESUMEAUTOMATIC = 18
RESUME_EVENTS = {PBT_APMRESUMECRITICAL, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC}
DISPLAY_EVENTS = {WM_DISPLAYCHANGE, WM_DPICHANGED}

if sys.platform == "win32":
    from ctypes import wintypes

    _MSG_PTR = ctypes.POINTER(wintypes.MSG)
else:
    _MSG_PTR = None


class PowerEventFilter(QAbstractNativeEventFilter):
    """Flush pending buckets, break integration chains, and flag UI DPI resync on resume."""

    def __init__(self, controller, on_display_change=None):
        super().__init__()
        self.controller = controller
        self.on_display_change = on_display_change

    def _notify_display_change(self):
        callback = self.on_display_change
        if callback is not None:
            callback()

    def nativeEventFilter(self, event_type, message):
        if (
            _MSG_PTR is not None
            and message is not None
            and bytes(event_type) in {b"windows_generic_MSG", b"windows_dispatcher_MSG"}
        ):
            ptr = int(message)
            if ptr:
                msg = ctypes.cast(ptr, _MSG_PTR).contents
                if msg.message == WM_POWERBROADCAST:
                    if msg.wParam == PBT_APMSUSPEND:
                        self.controller.suspend()
                    elif msg.wParam == PBT_APMRESUMESUSPEND:
                        if getattr(self.controller, "suspended", False):
                            self.controller.resume()
                        self._notify_display_change()
                    elif msg.wParam in RESUME_EVENTS:
                        self.controller.resume()
                        self._notify_display_change()
                elif msg.message in DISPLAY_EVENTS:
                    self._notify_display_change()
        return False, 0
