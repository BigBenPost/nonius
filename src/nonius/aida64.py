from __future__ import annotations

import ctypes
import locale
import math
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

MAX_XML_BYTES = 1024 * 1024
DEFAULT_RETRY_BACKOFF_SECONDS = 0.015

UI_GROUP_ORDER = (
    "thermals",
    "power",
    "voltages",
    "fans",
    "clocks",
    "memory",
    "system",
)

UI_GROUP_LABELS = {
    "thermals": "Thermals",
    "power": "Power",
    "voltages": "Voltages",
    "fans": "Fans & Duty",
    "clocks": "Clocks & Load",
    "memory": "Memory & VRAM",
    "system": "Network & System",
}

UI_GROUP_DEFAULT_UNITS = {
    "thermals": "°C",
    "power": "W",
    "voltages": "V",
    "fans": "RPM",
    "clocks": "MHz",
    "memory": "MB",
    "system": "",
}

PRIMARY_ONBOARDING_GROUPS = (
    "thermals",
    "power",
    "voltages",
    "fans",
    "clocks",
    "memory",
)

_SUPPORTED_TAGS = {"temp", "pwr", "power", "fan", "duty", "volt", "curr", "flow", "sys"}

_SYS_NON_NUMERIC_IDS = frozenset(
    {
        "SDATE",
        "SYEAR",
        "SMONTH",
        "SMONTHNAME",
        "SDAYOFMONTH",
        "SDOW",
        "SDOWNAME",
        "SWEEKOFYEAR",
        "STIME",
        "STIMENS",
        "SHOUR12",
        "SHOUR24",
        "SMIN",
        "SSEC",
        "SUPTIME",
        "SUPTIMENS",
        "SBIOSVER",
        "SWINVER",
        "SPWRSTATE",
        "SCURRENTUSER",
        "SMOBONAME",
        "SCPUSTR",
        "SGPU1NAME",
        "SGPU2NAME",
        "SGPU3NAME",
        "SGPU4NAME",
        "SMOBO",
        "SBIOSDATE",
        "SPRIIPADDR",
        "SEXTIPADDR",
    }
)

_NUMBER_UNIT_RE = re.compile(
    r"^([+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+))(?:\s*([A-Za-z°/%]+(?:/[A-Za-z]+)?))?$"
)
_LEAF_FIELD_RE = re.compile(r"<(id|label|value|unit)>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
_BARE_AMP_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")

# Ordered classification patterns for AIDA64 <sys> sensor IDs.
_SYS_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"^S(?:.*CLK|CPUFSB|CC-\d+(?:-\d+)*)$", re.IGNORECASE), "clocks", "MHz"),
    (re.compile(r"^S.*MUL$", re.IGNORECASE), "clocks", "x"),
    (re.compile(r"^S.*MEMUTI$", re.IGNORECASE), "memory", "%"),
    (
        re.compile(r"^S(?:BATTLVL|BATTWEAR(?:LVL)?|MASTVOL|DISPBRILVL)$", re.IGNORECASE),
        "system",
        "%",
    ),
    (re.compile(r"^S.*(?:UTI|ACT)$", re.IGNORECASE), "clocks", "%"),
    (re.compile(r"^S.*MEM$", re.IGNORECASE), "memory", "MB"),
    (re.compile(r"^SNIC\d+(?:DL|UL)RATE$", re.IGNORECASE), "system", "KB/s"),
    (re.compile(r"^SNIC\d+TOT(?:DL|UL)$", re.IGNORECASE), "system", "MB"),
    (re.compile(r"^SNIC\d+CONNSPD$", re.IGNORECASE), "system", "Mbps"),
    (re.compile(r"^S(?:DISK|DSK)\d+(?:READ|WRITE)SPD$", re.IGNORECASE), "system", "MB/s"),
    (re.compile(r"^SDRV[A-Z](?:USED|FREE)SPC$", re.IGNORECASE), "system", "GB"),
    (re.compile(r"^SVREFRATE$", re.IGNORECASE), "system", "Hz"),
    (re.compile(r"^S.*FPS$", re.IGNORECASE), "system", "FPS"),
)

if sys.platform == "win32":
    from ctypes import wintypes as _wintypes

    class _MemoryInfo(ctypes.Structure):
        _fields_ = [
            ("base", ctypes.c_void_p),
            ("allocation_base", ctypes.c_void_p),
            ("allocation_protect", _wintypes.DWORD),
            ("region_size", ctypes.c_size_t),
            ("state", _wintypes.DWORD),
            ("protect", _wintypes.DWORD),
            ("type", _wintypes.DWORD),
        ]

    _MEMORY_INFO_PTR = ctypes.POINTER(_MemoryInfo)
else:
    _MemoryInfo = None
    _MEMORY_INFO_PTR = None

_KERNEL32 = None
_KERNEL32_LOCK = threading.Lock()


def _get_kernel32():
    global _KERNEL32
    if _KERNEL32 is None:
        with _KERNEL32_LOCK:
            if _KERNEL32 is None:
                from ctypes import wintypes

                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.OpenFileMappingW.argtypes = (
                    wintypes.DWORD,
                    wintypes.BOOL,
                    wintypes.LPCWSTR,
                )
                kernel.OpenFileMappingW.restype = wintypes.HANDLE
                kernel.MapViewOfFile.argtypes = (
                    wintypes.HANDLE,
                    wintypes.DWORD,
                    wintypes.DWORD,
                    wintypes.DWORD,
                    ctypes.c_size_t,
                )
                kernel.MapViewOfFile.restype = ctypes.c_void_p
                kernel.VirtualQuery.argtypes = (
                    ctypes.c_void_p,
                    _MEMORY_INFO_PTR,
                    ctypes.c_size_t,
                )
                kernel.VirtualQuery.restype = ctypes.c_size_t
                kernel.UnmapViewOfFile.argtypes = (ctypes.c_void_p,)
                kernel.UnmapViewOfFile.restype = wintypes.BOOL
                kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
                kernel.CloseHandle.restype = wintypes.BOOL
                _KERNEL32 = kernel
    return _KERNEL32


class SourceError(Exception):
    """An unavailable, malformed, or inconsistent AIDA64 snapshot."""

    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class SensorReading:
    category: str
    sensor_id: str
    label: str
    value: float
    unit: str
    ui_group: str

    @property
    def identity(self) -> tuple[str, str]:
        return (self.category, self.sensor_id)


def classify_sys_sensor(sensor_id: str) -> tuple[str, str]:
    """Map an AIDA64 <sys> sensor ID to (ui_group, default_unit)."""
    for pattern, ui_group, unit in _SYS_PATTERNS:
        if pattern.match(sensor_id):
            return ui_group, unit
    return "system", ""


def _parse_numeric_and_unit(raw_value: str, raw_unit: str) -> tuple[float, str] | None:
    match = _NUMBER_UNIT_RE.fullmatch(raw_value.strip())
    if not match:
        return None
    try:
        numeric = float(match[1].replace(",", "."))
    except ValueError:
        return None
    if not math.isfinite(numeric):
        return None
    unit = (match[2] or raw_unit or "").strip()
    return numeric, unit


def _clean_zero(value: float) -> float:
    return 0.0 if value == 0.0 else value


def _normalize_sensor(
    category: str,
    sensor_id: str,
    raw_value: str,
    raw_unit: str,
    source_temp_unit: str,
) -> tuple[float, str, str] | None:
    if category == "sys" and sensor_id.upper() in _SYS_NON_NUMERIC_IDS:
        return None
    parsed = _parse_numeric_and_unit(raw_value, raw_unit)
    if parsed is None:
        return None
    value, unit = parsed
    unit_key = unit.lower()

    if category == "temp":
        if unit_key in ("", "c", "°c"):
            celsius = (
                (value - 32.0) * 5.0 / 9.0 if (not unit_key and source_temp_unit == "F") else value
            )
        elif unit_key in ("f", "°f"):
            celsius = (value - 32.0) * 5.0 / 9.0
        else:
            return None
        if not math.isfinite(celsius) or not (-50.0 <= celsius <= 200.0):
            return None
        return _clean_zero(celsius), "°C", "thermals"

    if category == "pwr":
        if unit == "MW":
            return None
        factor = {"": 1.0, "w": 1.0, "mw": 0.001, "kw": 1000.0}.get(unit_key)
        if factor is None:
            return None
        watts = value * factor
        if not math.isfinite(watts) or not (0.0 <= watts <= 100_000.0):
            return None
        return _clean_zero(watts), "W", "power"

    if category == "fan":
        if unit_key not in ("", "rpm"):
            return None
        if not (0.0 <= value <= 50_000.0):
            return None
        return _clean_zero(value), "RPM", "fans"

    if category == "duty":
        if unit_key not in ("", "%"):
            return None
        if not (0.0 <= value <= 100.0):
            return None
        return _clean_zero(value), "%", "fans"

    if category == "volt":
        if unit == "MV":
            return None
        factor = {"": 1.0, "v": 1.0, "mv": 0.001}.get(unit_key)
        if factor is None:
            return None
        volts = value * factor
        if not math.isfinite(volts) or not (-50.0 <= volts <= 100.0):
            return None
        return _clean_zero(volts), "V", "voltages"

    if category == "curr":
        if unit == "MA":
            return None
        factor = {"": 1.0, "a": 1.0, "ma": 0.001}.get(unit_key)
        if factor is None:
            return None
        amps = value * factor
        if not math.isfinite(amps) or not (-1_000.0 <= amps <= 1_000.0):
            return None
        return _clean_zero(amps), "A", "voltages"

    if category == "flow":
        factor = {"": 1.0, "l/h": 1.0, "l/min": 60.0, "gph": 3.78541}.get(unit_key)
        if factor is None:
            return None
        lph = value * factor
        if not math.isfinite(lph) or not (0.0 <= lph <= 10_000.0):
            return None
        return _clean_zero(lph), "L/h", "fans"

    if category == "sys":
        ui_group, default_unit = classify_sys_sensor(sensor_id)
        if value < 0.0:
            return None
        if default_unit == "MHz":
            factor = {"": 1.0, "mhz": 1.0, "ghz": 1000.0, "khz": 0.001}.get(unit_key)
            if factor is None:
                return None
            scaled = value * factor
            if not math.isfinite(scaled) or not (0.0 <= scaled <= 1_000_000.0):
                return None
            return _clean_zero(scaled), "MHz", ui_group
        if default_unit == "%":
            if unit_key not in ("", "%"):
                return None
            if value > 100.0:
                return None
            return _clean_zero(value), "%", ui_group
        if default_unit == "MB":
            factor = {
                "": 1.0,
                "b": 1.0 / (1024.0 * 1024.0),
                "mb": 1.0,
                "mib": 1.0,
                "kb": 1.0 / 1024.0,
                "kib": 1.0 / 1024.0,
                "gb": 1024.0,
                "gib": 1024.0,
                "tb": 1024.0 * 1024.0,
                "tib": 1024.0 * 1024.0,
            }.get(unit_key)
            if factor is None:
                return None
            scaled = value * factor
            if not math.isfinite(scaled) or not (0.0 <= scaled <= 1_000_000_000.0):
                return None
            return _clean_zero(scaled), "MB", ui_group
        if default_unit == "KB/s":
            factor = {
                "": 1.0,
                "kb/s": 1.0,
                "kib/s": 1.0,
                "b/s": 1.0 / 1024.0,
                "mb/s": 1024.0,
                "mib/s": 1024.0,
                "gb/s": 1024.0 * 1024.0,
                "gib/s": 1024.0 * 1024.0,
            }.get(unit_key)
            if factor is None:
                return None
            scaled = value * factor
            if not math.isfinite(scaled) or not (0.0 <= scaled <= 1_000_000_000.0):
                return None
            return _clean_zero(scaled), "KB/s", ui_group
        if default_unit == "MB/s":
            factor = {
                "": 1.0,
                "mb/s": 1.0,
                "mib/s": 1.0,
                "kb/s": 1.0 / 1024.0,
                "kib/s": 1.0 / 1024.0,
                "b/s": 1.0 / (1024.0 * 1024.0),
                "gb/s": 1024.0,
                "gib/s": 1024.0,
            }.get(unit_key)
            if factor is None:
                return None
            scaled = value * factor
            if not math.isfinite(scaled) or not (0.0 <= scaled <= 100_000_000.0):
                return None
            return _clean_zero(scaled), "MB/s", ui_group
        if default_unit == "GB":
            factor = {
                "": 1.0,
                "gb": 1.0,
                "gib": 1.0,
                "mb": 1.0 / 1024.0,
                "mib": 1.0 / 1024.0,
                "tb": 1024.0,
                "tib": 1024.0,
            }.get(unit_key)
            if factor is None:
                return None
            scaled = value * factor
            if not math.isfinite(scaled) or not (0.0 <= scaled <= 1_000_000_000.0):
                return None
            return _clean_zero(scaled), "GB", ui_group
        if default_unit == "FPS":
            if unit_key not in ("", "fps"):
                return None
            if not (0.0 <= value <= 100_000.0):
                return None
            return _clean_zero(value), "FPS", ui_group
        if not math.isfinite(value) or not (0.0 <= value <= 1e12):
            return None
        return _clean_zero(value), unit or default_unit, ui_group

    return None


def _escape_leaf_fields(text: str) -> str:
    """Escape raw XML characters inside AIDA64 leaf fields (<id>, <label>, <value>, <unit>).

    AIDA64 writes unescaped text into leaf elements (for example HTML error pages in
    SEXTIPADDR or device names containing '&'). Escaping only matched leaf bodies keeps
    top-level DTD/entity guards and torn-snapshot parse errors intact.
    """

    def _repl(match: re.Match[str]) -> str:
        tag, inner = match.group(1), match.group(2)
        escaped = _BARE_AMP_RE.sub("&amp;", inner).replace("<", "&lt;").replace(">", "&gt;")
        return f"<{tag}>{escaped}</{tag}>"

    return _LEAF_FIELD_RE.sub(_repl, text)


def parse_snapshot(raw: bytes, *, source_temp_unit: str = "C") -> list[SensorReading]:
    """Parse AIDA64's null-terminated XML fragments across all sensor categories."""
    if source_temp_unit not in ("C", "F"):
        raise ValueError("source_temp_unit must be 'C' or 'F'.")
    if len(raw) > MAX_XML_BYTES:
        raise SourceError("Shared memory payload exceeds maximum size limit.")
    raw = raw.split(b"\0", 1)[0]
    text = None
    declaration = re.match(
        rb'(?:\xef\xbb\xbf)?\s*<\?xml\b[^?]*?\bencoding\s*=\s*([\'"])([A-Za-z][A-Za-z0-9._-]*)\1',
        raw,
        re.IGNORECASE,
    )
    encodings = (
        (declaration[2].decode("ascii"),)
        if declaration
        else dict.fromkeys(("utf-8-sig", "gb18030", locale.getpreferredencoding(False)))
    )
    # Permissive Windows ANSI codecs can decode GB18030 bytes into mojibake.
    for encoding in encodings:
        try:
            text = raw.decode(encoding).lstrip("\ufeff")
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if text is None:
        raise SourceError("Unable to decode AIDA64 shared memory encoding.")
    text = _escape_leaf_fields(text)
    upper_text = text.upper()
    if "<!DOCTYPE" in upper_text or "<!ENTITY" in upper_text:
        raise SourceError("Unsupported XML declaration in shared memory.")
    text = re.sub(r"^\s*<\?xml[^?]*\?>", "", text, flags=re.IGNORECASE).strip()
    if not text:
        raise SourceError("AIDA64 has not exported any sensor data yet.", retryable=True)
    try:
        root = ET.fromstring(f"<snapshot>{text}</snapshot>")
    except ET.ParseError as exc:
        raise SourceError(
            "AIDA64 shared memory is updating or incomplete; retrying.", retryable=True
        ) from exc

    readings: list[SensorReading] = []
    seen: set[tuple[str, str]] = set()
    for node in root.iter():
        raw_tag = node.tag.rsplit("}", 1)[-1].lower()
        if raw_tag not in _SUPPORTED_TAGS:
            continue
        category = "pwr" if raw_tag == "power" else raw_tag
        fields = {child.tag.rsplit("}", 1)[-1].lower(): child.text or "" for child in node}
        sensor_id = fields.get("id", "").strip()
        if not sensor_id:
            continue
        label = fields.get("label", sensor_id).strip() or sensor_id
        normalized = _normalize_sensor(
            category,
            sensor_id,
            fields.get("value", ""),
            fields.get("unit", ""),
            source_temp_unit,
        )
        if normalized is None:
            continue
        value, unit, ui_group = normalized
        identity = (category, sensor_id)
        if identity in seen:
            raise SourceError(f"AIDA64 exported a duplicate sensor ID: {category}:{sensor_id}")
        seen.add(identity)
        readings.append(SensorReading(category, sensor_id, label, value, unit, ui_group))
    return readings


class SharedMemorySource:
    """Open an existing AIDA64 shared-memory mapping read-only; never create one."""

    def __init__(
        self,
        mapping_name: str = "AIDA64_SensorValues",
        *,
        retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
        max_attempts: int = 3,
    ):
        self.mapping_name = mapping_name
        self.retry_backoff_seconds = retry_backoff_seconds
        self.max_attempts = max(1, max_attempts)

    def read(self, *, source_temp_unit: str = "C") -> list[SensorReading]:
        last_error: SourceError | None = None
        for attempt in range(self.max_attempts):
            try:
                return parse_snapshot(self._copy_mapping(), source_temp_unit=source_temp_unit)
            except SourceError as exc:
                last_error = exc
                if not exc.retryable or attempt + 1 >= self.max_attempts:
                    raise
                if self.retry_backoff_seconds > 0:
                    time.sleep(self.retry_backoff_seconds)
        assert last_error is not None
        raise last_error

    def _copy_mapping(self) -> bytes:
        if sys.platform != "win32" or _MemoryInfo is None:
            raise SourceError("Live AIDA64 acquisition requires Windows with AIDA64 running.")

        kernel = _get_kernel32()
        handle = kernel.OpenFileMappingW(0x0004, False, self.mapping_name)
        if not handle:
            code = ctypes.get_last_error()
            if code == 5:
                raise SourceError(
                    "Access denied reading AIDA64 shared memory. Run AIDA64 and Nonius "
                    "under the same user and privilege level."
                )
            raise SourceError(
                "AIDA64 shared memory not found. Start AIDA64 and enable shared memory export."
            )
        view = None
        try:
            view = kernel.MapViewOfFile(handle, 0x0004, 0, 0, 0)
            if not view:
                raise SourceError("Unable to map AIDA64 shared memory view.")
            info = _MemoryInfo()
            if not kernel.VirtualQuery(view, ctypes.byref(info), ctypes.sizeof(info)):
                raise SourceError("Unable to determine AIDA64 shared memory size.")
            size = min(info.region_size, MAX_XML_BYTES)
            first = ctypes.string_at(view, size).split(b"\0", 1)[0]
            second = ctypes.string_at(view, size).split(b"\0", 1)[0]
            if first != second:
                raise SourceError("AIDA64 is currently updating shared memory.", retryable=True)
            if len(first) == size:
                raise SourceError("AIDA64 shared memory is missing a null terminator.")
            return first
        finally:
            if view:
                kernel.UnmapViewOfFile(view)
            kernel.CloseHandle(handle)
