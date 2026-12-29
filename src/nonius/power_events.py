from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QAbstractNativeEventFilter

WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 4
PBT_APMRESUMECRITICAL = 6
PBT_APMRESUMESUSPEND = 7
PBT_APMRESUMEAUTOMATIC = 18
RESUME_EVENTS = {PBT_APMRESUMECRITICAL, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC}

if sys.platform == "win32":
    from ctypes import wintypes

    _MSG_PTR = ctypes.POINTER(wintypes.MSG)
else:
    _MSG_PTR = None


class PowerEventFilter(QAbstractNativeEventFilter):
    """Flush pending buckets and break integration chains across Windows suspends."""

    def __init__(self, controller):
        super().__init__()
        self.controller = controller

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
                    elif msg.wParam in RESUME_EVENTS:
                        self.controller.resume()
        return False, 0
