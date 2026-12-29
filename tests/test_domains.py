from collections import Counter

import pytest

from nonius.domains import (
    DOMAIN_LABELS,
    DOMAIN_ORDER,
    TOTAL_POWER_KEY,
    classify_hardware_domain,
    default_domain_plot_keys,
    is_cpu_core_sensor,
)
from nonius.storage import SensorMeta


def _meta(
    key: int,
    category: str,
    sensor_id: str,
    ui_group: str = "",
    label: str = "",
    *,
    pinned: bool = False,
    archived: bool = False,
) -> SensorMeta:
    return SensorMeta(
        sensor_key=key,
        category=category,
        sensor_id=sensor_id,
        ui_group=ui_group,
        label=label or sensor_id,
        alias="",
        unit="",
        enabled=True,
        pinned=pinned,
        archived=archived,
        first_seen_ts=1000,
        last_seen_ts=2000,
    )


def test_domain_constants_complete():
    assert DOMAIN_ORDER == (
        "cpu",
        "gpu",
        "storage",
        "fans",
        "memory",
        "network",
        "power",
        "system",
    )
    assert set(DOMAIN_LABELS.keys()) == set(DOMAIN_ORDER)
    assert TOTAL_POWER_KEY == -1


def test_classify_real_pc_24_sensor_profile():
    real_24 = [
        # CPU (15)
        ("temp", "TCPUPKG", "thermals", "CPU Package"),
        ("temp", "TCPUIAC", "thermals", "CPU IA Cores"),
        ("temp", "TCPUGTC", "thermals", "CPU GT Cores"),
        ("temp", "TCC-1-1", "thermals", "CPU Core #1"),
        ("temp", "TCC-1-2", "thermals", "CPU Core #2"),
        ("temp", "TCC-1-3", "thermals", "CPU Core #3"),
        ("temp", "TCC-1-4", "thermals", "CPU Core #4"),
        ("temp", "TCC-1-5", "thermals", "CPU Core #5"),
        ("temp", "TCC-1-6", "thermals", "CPU Core #6"),
        ("pwr", "PCPUPKG", "power", "CPU Package"),
        ("pwr", "PCPUIAC", "power", "CPU IA Cores"),
        ("pwr", "PCPUGTC", "power", "CPU GT Cores"),
        ("pwr", "PCPUUNC", "power", "CPU Uncore"),
        ("volt", "VCPU", "voltages", "CPU Core"),
        ("volt", "VCPUVID", "voltages", "CPU VID"),
        # GPU (4)
        ("temp", "TGPU1DIO", "thermals", "GPU1 Diode"),
        ("temp", "TGPU1HOT", "thermals", "GPU1 Hotspot"),
        ("pwr", "PGPU1", "power", "GPU1"),
        ("volt", "VGPU1", "voltages", "GPU1"),
        # Storage (2)
        ("temp", "THDD1", "thermals", "NVMe SSD #1"),
        ("temp", "THDD1TS2", "thermals", "NVMe SSD #2"),
        # Power & Energy (3)
        ("pwr", "PBATTCHR", "power", "Battery Charge Rate"),
        ("pwr", "PDIMM", "power", "DIMM"),
        ("volt", "VBATT", "voltages", "Battery"),
    ]
    assert len(real_24) == 24
    counts = Counter(classify_hardware_domain(*row) for row in real_24)
    assert counts == {"cpu": 15, "gpu": 4, "storage": 2, "power": 3}


@pytest.mark.parametrize(
    "category,sensor_id,ui_group,label,expected",
    [
        ("fan", "FCPU", "fans", "CPU Fan", "fans"),
        ("fan", "FGPU1", "fans", "GPU1 Fan", "fans"),
        ("duty", "DGPU1", "fans", "GPU1 Fan Duty", "fans"),
        ("flow", "WFLOW1", "fans", "Coolant Flow", "fans"),
        ("sys", "SCPUCLK", "clocks", "CPU Clock", "cpu"),
        ("sys", "SCPUUTI", "clocks", "CPU Utilization", "cpu"),
        ("sys", "SGPU1CLK", "clocks", "GPU1 Clock", "gpu"),
        ("sys", "SGPU1UTI", "clocks", "GPU1 Utilization", "gpu"),
        ("sys", "SMEMUTI", "memory", "RAM Utilization", "memory"),
        ("sys", "SUSEDMEM", "memory", "Used Memory", "memory"),
        ("sys", "SGPU1USEDDEMEM", "memory", "GPU1 VRAM Used", "memory"),
        ("temp", "TDIMM1", "thermals", "DIMM #1", "memory"),
        ("pwr", "PDIMM", "power", "DIMM", "power"),
        ("sys", "SNIC1DLRATE", "system", "NIC1 Download Rate", "network"),
        ("sys", "SNIC1TOTUL", "system", "NIC1 Total Upload", "network"),
        ("sys", "SDISK1READSPD", "system", "Disk1 Read Speed", "storage"),
        ("sys", "SDSK1ACT", "clocks", "Disk 1 Activity", "storage"),
        ("sys", "SDSK1READSPD", "system", "Disk 1 Read Speed", "storage"),
        ("sys", "SDRVCUTI", "clocks", "Drive C: Utilization", "storage"),
        ("sys", "SDRVCUSEDSPC", "system", "Drive C: Used Space", "storage"),
        ("sys", "SBATTLVL", "system", "Battery Level", "power"),
        ("sys", "SBATTWEARLVL", "system", "Battery Wear Level", "power"),
        ("temp", "TMOBO", "thermals", "Motherboard", "system"),
        ("temp", "TVRM", "thermals", "VRM MOS", "system"),
        ("sys", "SRTSSFPS", "system", "Framerate", "system"),
        ("volt", "V12", "voltages", "+12V Rail", "power"),
        ("pwr", "TOTAL_PWR", "power", "Total Power (Model)", "power"),
    ],
)
def test_classify_full_desktop_and_edge_sensors(category, sensor_id, ui_group, label, expected):
    assert classify_hardware_domain(category, sensor_id, ui_group, label) == expected


@pytest.mark.parametrize(
    "sensor_id,expected",
    [
        ("TCC-1-1", True),
        ("TCC-1-6", True),
        ("TCC-2-16", True),
        ("TCPU1", True),
        ("TCPU64", True),
        ("SCPU1CLK", True),
        ("SCPU12UTI", True),
        ("SCC-1-1CLK", True),
        ("PCPUCORE1", True),
        ("TCPUPKG", False),
        ("TCPUIAC", False),
        ("TCPUGTC", False),
        ("PCPUPKG", False),
        ("VCPU", False),
        ("VCPUVID", False),
        ("SCPUCLK", False),
        ("SCPUUTI", False),
        ("TGPU1DIO", False),
        ("", False),
    ],
)
def test_is_cpu_core_sensor(sensor_id, expected):
    assert is_cpu_core_sensor(sensor_id) is expected


def test_default_domain_plot_keys():
    metas = [
        _meta(1, "temp", "TCC-1-1", "thermals", pinned=False),
        _meta(2, "temp", "TCPUPKG", "thermals", pinned=True),
        _meta(3, "temp", "TCPUIAC", "thermals", pinned=True),
        _meta(4, "pwr", "PCPUPKG", "power", pinned=True),
        _meta(5, "volt", "VCPU", "voltages", pinned=True),
        _meta(6, "temp", "TGPU1DIO", "thermals", pinned=True),
        _meta(7, "temp", "TGPU1HOT", "thermals", pinned=True),
        _meta(8, "pwr", "PGPU1", "power", pinned=True),
        _meta(9, "volt", "VGPU1", "voltages", pinned=True),
        _meta(10, "temp", "THDD1", "thermals", pinned=True),
        _meta(11, "temp", "THDD1TS2", "thermals", pinned=False),
        _meta(12, "pwr", "PBATTCHR", "power", pinned=True),
        _meta(13, "pwr", "PDIMM", "power", pinned=False),
        _meta(14, "fan", "FCPU", "fans", pinned=True),
        _meta(15, "fan", "FGPU1", "fans", pinned=True),
    ]

    assert default_domain_plot_keys("cpu", metas, ("PCPUPKG", "PGPU1")) == [2, 4, 5]
    assert default_domain_plot_keys("gpu", metas, ("PCPUPKG", "PGPU1")) == [6, 7, 8]
    assert default_domain_plot_keys("storage", metas, ("PCPUPKG", "PGPU1")) == [10, 11]
    assert default_domain_plot_keys("power", metas, ("PCPUPKG", "PGPU1", "PBATTCHR")) == [
        TOTAL_POWER_KEY,
        4,
        8,
        12,
    ]
    assert default_domain_plot_keys("fans", metas, ("PCPUPKG", "PGPU1")) == [14, 15]
    assert default_domain_plot_keys("network", metas, ("PCPUPKG", "PGPU1")) == []

    # With CPU/GPU clocks, utilization, and RAM present, defaults include them cleanly.
    rich = [
        *metas,
        _meta(16, "sys", "SCPUUTI", "clocks", "CPU Utilization"),
        _meta(17, "sys", "SCPUCLK", "clocks", "CPU Clock"),
        _meta(18, "sys", "SGPU1UTI", "clocks", "GPU1 Utilization"),
        _meta(19, "sys", "SMEMUTI", "memory", "Memory Utilization"),
        _meta(20, "sys", "SUSEDMEM", "memory", "Used Memory"),
    ]
    assert default_domain_plot_keys("cpu", rich, ("PCPUPKG", "PGPU1")) == [2, 4, 16, 17]
    assert default_domain_plot_keys("gpu", rich, ("PCPUPKG", "PGPU1")) == [6, 7, 8, 18]
    assert default_domain_plot_keys("memory", rich, ("PCPUPKG", "PGPU1")) == [19, 20]
