from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nonius.storage import SensorMeta

DOMAIN_ORDER: tuple[str, ...] = (
    "cpu",
    "gpu",
    "storage",
    "fans",
    "memory",
    "network",
    "power",
    "system",
)

DOMAIN_LABELS: dict[str, str] = {
    "cpu": "CPU",
    "gpu": "GPU",
    "storage": "Storage",
    "fans": "Fans & Cooling",
    "memory": "Memory & VRAM",
    "network": "Network",
    "power": "Power & Energy",
    "system": "System & Board",
}

TOTAL_POWER_KEY = -1
TOTAL_POWER_SENSOR_ID = "TOTAL_PWR"
TOTAL_POWER_LABEL = "Total Power (Model)"

_CPU_CORE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^TCC-\d+(?:-\d+)*$", re.IGNORECASE),
    re.compile(r"^TCPU\d+(?:C\d+)?$", re.IGNORECASE),
    re.compile(r"^SCPU\d+(?:CLK|UTI)$", re.IGNORECASE),
    re.compile(r"^SCC-\d+(?:-\d+)*(?:CLK|UTI)?$", re.IGNORECASE),
    re.compile(r"^[PV]CPU(?:CORE|C)\d+$", re.IGNORECASE),
)

_NET_ID_RE = re.compile(r"^S(?:NIC\d+|.*(?:NIC|ETH|WIFI|WLAN))", re.IGNORECASE)
_MEMORY_ID_RE = re.compile(r"^(?:S.*(?:MEM|VMEM)|T(?:DIMM|MEM|RAM)\d*)", re.IGNORECASE)
_STORAGE_ID_RE = re.compile(
    r"^(?:[TS](?:HDD|SSD|NVME|DISK|DSK)\d*|SDRV[A-Z](?:UTI|USEDSPC|FREESPC))",
    re.IGNORECASE,
)
_POWER_RAIL_ID_RE = re.compile(
    r"^[PVICS]?(?:BATT|BAT\d|PSU|UPS|AC|WALL|DIMM|DRAM|TOTAL|SYS|MOBO|AUX)",
    re.IGNORECASE,
)
_PSU_VOLTAGE_ID_RE = re.compile(r"^V(?:33|5|12|N12|33SB|5SB|5VSB|3V3|5V|12V)\b", re.IGNORECASE)
_CPU_ID_RE = re.compile(r"^[TPVSIC](?:CPU|CC-|CORE|PKG|APU|SOC|DIE|CCD)", re.IGNORECASE)
_GPU_ID_RE = re.compile(r"^[TPVSIC]GPU\d*", re.IGNORECASE)

_STORAGE_LABEL_HINTS = ("nvme", "ssd", "hdd", "disk", "drive", "storage")
_POWER_LABEL_HINTS = ("battery", "psu", "dimm", "dram", "+3.3v", "+5v", "+12v", "-12v")
_CPU_LABEL_HINTS = ("cpu", "processor")
_GPU_LABEL_HINTS = ("gpu", "geforce", "radeon", "graphics")


def is_cpu_core_sensor(sensor_id: str) -> bool:
    """Return True for per-core CPU sensors (e.g., TCC-1-1, TCPU1, SCPU1CLK)."""
    sid = sensor_id.strip()
    if not sid:
        return False
    return any(pattern.match(sid) for pattern in _CPU_CORE_PATTERNS)


def classify_hardware_domain(
    category: str,
    sensor_id: str,
    ui_group: str = "",
    label: str = "",
) -> str:
    """Classify a sensor into a hardware subsystem domain in DOMAIN_ORDER."""
    cat = (category or "").strip().lower()
    sid = (sensor_id or "").strip().upper()
    grp = (ui_group or "").strip().lower()
    lbl = (label or "").strip().lower()

    if sid == TOTAL_POWER_SENSOR_ID:
        return "power"

    if cat in ("fan", "duty", "flow") or grp == "fans":
        return "fans"

    if grp == "network" or _NET_ID_RE.match(sid):
        return "network"

    # DIMM / DRAM / battery / PSU power rails belong under Power & Energy, not Memory.
    if cat == "pwr" and _POWER_RAIL_ID_RE.match(sid):
        return "power"

    if grp == "memory" or _MEMORY_ID_RE.match(sid):
        return "memory"

    if _STORAGE_ID_RE.match(sid) or (
        cat == "temp" and any(hint in lbl for hint in _STORAGE_LABEL_HINTS)
    ):
        return "storage"

    if cat in ("pwr", "volt", "curr", "sys") and (
        _POWER_RAIL_ID_RE.match(sid) or _PSU_VOLTAGE_ID_RE.match(sid)
    ):
        return "power"

    if _CPU_ID_RE.match(sid) or (
        cat in ("temp", "pwr", "volt", "curr") and any(hint in lbl for hint in _CPU_LABEL_HINTS)
    ):
        return "cpu"

    if _GPU_ID_RE.match(sid) or (
        cat in ("temp", "pwr", "volt", "curr") and any(hint in lbl for hint in _GPU_LABEL_HINTS)
    ):
        return "gpu"

    if cat == "pwr":
        return "power"

    if cat in ("volt", "curr") and any(hint in lbl for hint in _POWER_LABEL_HINTS):
        return "power"

    return "system"


def _pick_by_ids(
    metas: Sequence[SensorMeta],
    preferred_ids: Sequence[str],
) -> list[int]:
    by_upper = {m.sensor_id.upper(): m.sensor_key for m in metas}
    picked: list[int] = []
    for pid in preferred_ids:
        key = by_upper.get(pid.upper())
        if key is not None and key not in picked:
            picked.append(key)
    return picked


def default_domain_plot_keys(
    domain: str,
    metas: Sequence[SensorMeta],
    energy_ids: Sequence[str],
) -> list[int]:
    """Return sensible default plotted sensor keys for a hardware domain."""
    active = [m for m in metas if not m.archived] or list(metas)
    if not active and domain != "power":
        return []

    if domain == "power":
        keys: list[int] = [TOTAL_POWER_KEY]
        energy_set = {eid.upper() for eid in energy_ids}
        pwr_metas = [m for m in active if m.category == "pwr"]
        matched_energy = [m for m in pwr_metas if m.sensor_id.upper() in energy_set]
        if matched_energy:
            for m in sorted(matched_energy, key=lambda item: item.sensor_key):
                if m.sensor_key not in keys:
                    keys.append(m.sensor_key)
        else:
            domain_pwr = [
                m
                for m in pwr_metas
                if classify_hardware_domain(m.category, m.sensor_id, m.ui_group, m.label) == "power"
            ] or pwr_metas
            for m in sorted(
                domain_pwr, key=lambda item: (0 if item.pinned else 1, item.sensor_key)
            )[:3]:
                if m.sensor_key not in keys:
                    keys.append(m.sensor_key)
        return keys

    domain_metas = [
        m
        for m in active
        if classify_hardware_domain(m.category, m.sensor_id, m.ui_group, m.label) == domain
    ]
    if not domain_metas:
        return []

    ordered = sorted(domain_metas, key=lambda m: (0 if m.pinned else 1, m.sensor_key))

    if domain == "cpu":
        non_core = [m for m in ordered if not is_cpu_core_sensor(m.sensor_id)] or ordered
        picked = _pick_by_ids(non_core, ("TCPUPKG", "PCPUPKG", "SCPUUTI", "SCPUCLK", "VCPU"))[:4]
        if not picked:
            for cat in ("temp", "pwr", "volt"):
                match = next((m.sensor_key for m in non_core if m.category == cat), None)
                if match is not None and match not in picked:
                    picked.append(match)
        if not picked:
            picked = [m.sensor_key for m in non_core[:3]]
        return picked

    if domain == "gpu":
        picked = _pick_by_ids(
            ordered, ("TGPU1DIO", "TGPU1HOT", "TGPU1", "PGPU1", "SGPU1UTI", "SGPU1CLK")
        )[:4]
        if not picked:
            temps = [m.sensor_key for m in ordered if m.category == "temp"][:2]
            pwrs = [m.sensor_key for m in ordered if m.category == "pwr"][:1]
            picked = temps + [k for k in pwrs if k not in temps]
        if not picked:
            picked = [m.sensor_key for m in ordered[:3]]
        return picked[:4]

    if domain == "memory":
        picked = _pick_by_ids(ordered, ("SMEMUTI", "SUSEDMEM", "SGPU1USEDDEMEM", "SMEMCLK"))[:4]
        if not picked:
            picked = [m.sensor_key for m in ordered[:4]]
        return picked

    if domain == "storage":
        temps = [m.sensor_key for m in ordered if m.category == "temp"]
        picked = temps[:4] if temps else [m.sensor_key for m in ordered[:4]]
        return picked

    return [m.sensor_key for m in ordered[:4]]
