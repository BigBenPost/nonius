import ctypes
import math
import mmap
import sys
import uuid

import pytest

from nonius.aida64 import (
    MAX_XML_BYTES,
    SensorReading,
    SharedMemorySource,
    SourceError,
    classify_sys_sensor,
    parse_snapshot,
)

FULL_SNAPSHOT = b"""<temp><id>TCPUPKG</id><label>CPU Package</label><value>74</value></temp>
<temp><id>TGPU1DIO</id><label>GPU1 Diode</label><value>68.5</value></temp>
<pwr><id>PCPUPKG</id><label>CPU Package</label><value>44.07</value></pwr>
<pwr><id>PGPU1</id><label>GPU Power</label><value>124 W</value></pwr>
<fan><id>FCPU</id><label>CPU Fan</label><value>2450</value></fan>
<duty><id>DGPU1</id><label>GPU1 Fan</label><value>62</value></duty>
<volt><id>VCPU</id><label>CPU Core</label><value>1.154</value></volt>
<volt><id>VNEG12</id><label>-12V Rail</label><value>-12.01</value></volt>
<curr><id>ICPU</id><label>CPU Current</label><value>38.5</value></curr>
<flow><id>FLW1</id><label>Coolant Flow</label><value>120</value></flow>
<sys><id>SDATE</id><label>Date</label><value>2026-12-27</value></sys>
<sys><id>STIME</id><label>Time</label><value>15:30:00</value></sys>
<sys><id>SUPTIME</id><label>UpTime</label><value>04:12:33</value></sys>
<sys><id>SBIOSVER</id><label>BIOS Version</label><value>BHCN45WW</value></sys>
<sys><id>SCPUCLK</id><label>CPU Clock</label><value>4120</value></sys>
<sys><id>SCPUUTI</id><label>CPU Utilization</label><value>38</value></sys>
<sys><id>SMEMUTI</id><label>Memory Utilization</label><value>52</value></sys>
<sys><id>SUSEDMEM</id><label>Used Memory</label><value>11840</value></sys>
<sys><id>SGPU1USEDDEMEM</id><label>GPU1 VRAM</label><value>4.2 GB</value></sys>
<sys><id>SNIC1DLRATE</id><label>NIC1 Download</label><value>142.5</value></sys>\0unused"""


def test_parse_all_categories_and_skip_non_numeric_sys():
    readings = parse_snapshot(FULL_SNAPSHOT)
    by_id = {r.identity: r for r in readings}
    assert ("sys", "SDATE") not in by_id
    assert ("sys", "STIME") not in by_id
    assert ("sys", "SUPTIME") not in by_id
    assert ("sys", "SBIOSVER") not in by_id

    assert by_id[("temp", "TCPUPKG")] == SensorReading(
        "temp", "TCPUPKG", "CPU Package", 74.0, "°C", "thermals"
    )
    assert by_id[("pwr", "PCPUPKG")].value == pytest.approx(44.07)
    assert by_id[("pwr", "PGPU1")].value == pytest.approx(124.0)
    assert by_id[("fan", "FCPU")] == SensorReading("fan", "FCPU", "CPU Fan", 2450.0, "RPM", "fans")
    assert by_id[("duty", "DGPU1")] == SensorReading("duty", "DGPU1", "GPU1 Fan", 62.0, "%", "fans")
    assert by_id[("volt", "VNEG12")].value == pytest.approx(-12.01)
    assert by_id[("curr", "ICPU")].unit == "A"
    assert by_id[("flow", "FLW1")].unit == "L/h"
    assert by_id[("sys", "SCPUCLK")] == SensorReading(
        "sys", "SCPUCLK", "CPU Clock", 4120.0, "MHz", "clocks"
    )
    assert by_id[("sys", "SCPUUTI")].unit == "%"
    assert by_id[("sys", "SCPUUTI")].ui_group == "clocks"
    assert by_id[("sys", "SMEMUTI")] == SensorReading(
        "sys", "SMEMUTI", "Memory Utilization", 52.0, "%", "memory"
    )
    assert by_id[("sys", "SUSEDMEM")] == SensorReading(
        "sys", "SUSEDMEM", "Used Memory", 11840.0, "MB", "memory"
    )
    assert by_id[("sys", "SGPU1USEDDEMEM")].value == pytest.approx(4.2 * 1024.0)
    assert by_id[("sys", "SNIC1DLRATE")].unit == "KB/s"


def test_sys_classification_precedence_and_groups():
    assert classify_sys_sensor("SGPU1MEMCLK") == ("clocks", "MHz")
    assert classify_sys_sensor("SMEMCLK") == ("clocks", "MHz")
    assert classify_sys_sensor("SMEMUTI") == ("memory", "%")
    assert classify_sys_sensor("SVMEMUTI") == ("memory", "%")
    assert classify_sys_sensor("SBATTLVL") == ("system", "%")
    assert classify_sys_sensor("SBATTWEAR") == ("system", "%")
    assert classify_sys_sensor("SBATTWEARLVL") == ("system", "%")
    assert classify_sys_sensor("SDISPBRILVL") == ("system", "%")
    assert classify_sys_sensor("SMASTVOL") == ("system", "%")
    assert classify_sys_sensor("SCC-1-1") == ("clocks", "MHz")
    assert classify_sys_sensor("SCPUMUL") == ("clocks", "x")
    assert classify_sys_sensor("SCPUUTI") == ("clocks", "%")
    assert classify_sys_sensor("SDISK1ACT") == ("clocks", "%")
    assert classify_sys_sensor("SDSK1READSPD") == ("system", "MB/s")
    assert classify_sys_sensor("SDRVCUSEDSPC") == ("system", "GB")
    assert classify_sys_sensor("SNIC2CONNSPD") == ("system", "Mbps")
    assert classify_sys_sensor("SVREFRATE") == ("system", "Hz")
    assert classify_sys_sensor("SUSEDMEM") == ("memory", "MB")
    assert classify_sys_sensor("SRTSSFPS") == ("system", "FPS")
    assert classify_sys_sensor("SCUSTOM") == ("system", "")


def test_unescaped_html_in_leaf_value_and_calendar_sys_ids_ignored():
    raw = (
        b"<sys><id>SYEAR</id><label>Year</label><value>2026</value></sys>"
        b"<sys><id>SMIN</id><label>Minute</label><value>36</value></sys>"
        b"<sys><id>SSEC</id><label>Second</label><value>52</value></sys>"
        b"<sys><id>SEXTIPADDR</id><label>External IP Address</label><value>"
        b'<!DOCTYPE HTML PUBLIC "-//IETF//DTD HTML 2.0//EN">\n<html><head>\n'
        b"<title>400 Bad Request</title>\n</hea</value></sys>"
        b"<sys><id>SCC-1-1</id><label>CPU Core #1 &amp; Clock</label><value>3400</value></sys>"
        b"<pwr><id>PCPUPKG</id><label>CPU & Package</label><value>32.5</value></pwr>"
        b"<sys><id>SBATTWEARLVL</id><label>Battery Wear Level</label><value>40</value></sys>"
        b"<sys><id>SDSK1READSPD</id><label>Disk 1 Read Speed</label><value>12.5</value></sys>"
        b"<sys><id>SDRVCUSEDSPC</id><label>Drive C: Used Space</label><value>747</value></sys>"
    )
    readings = parse_snapshot(raw)
    by_id = {r.identity: r for r in readings}
    assert ("sys", "SYEAR") not in by_id
    assert ("sys", "SMIN") not in by_id
    assert ("sys", "SSEC") not in by_id
    assert ("sys", "SEXTIPADDR") not in by_id
    assert by_id[("sys", "SCC-1-1")] == SensorReading(
        "sys", "SCC-1-1", "CPU Core #1 & Clock", 3400.0, "MHz", "clocks"
    )
    assert by_id[("pwr", "PCPUPKG")].label == "CPU & Package"
    assert by_id[("sys", "SBATTWEARLVL")].unit == "%"
    assert by_id[("sys", "SDSK1READSPD")].unit == "MB/s"
    assert by_id[("sys", "SDRVCUSEDSPC")].unit == "GB"


def test_source_temp_unit_fahrenheit_and_explicit_overrides():
    raw = b"<temp><id>TCPU</id><label>CPU</label><value>176</value></temp>"
    assert parse_snapshot(raw, source_temp_unit="F")[0].value == pytest.approx(80.0)
    assert parse_snapshot(raw, source_temp_unit="C")[0].value == pytest.approx(176.0)

    explicit_f = b"<temp><id>TCPU</id><label>CPU</label><value>176 F</value></temp>"
    assert parse_snapshot(explicit_f, source_temp_unit="C")[0].value == pytest.approx(80.0)
    assert parse_snapshot(explicit_f, source_temp_unit="F")[0].value == pytest.approx(80.0)

    explicit_c = (
        b"<temp><id>TCPU</id><label>CPU</label><value>74</value><unit>\xc2\xb0C</unit></temp>"
    )
    assert parse_snapshot(explicit_c, source_temp_unit="F")[0].value == pytest.approx(74.0)

    with pytest.raises(ValueError, match="source_temp_unit"):
        parse_snapshot(raw, source_temp_unit="K")


@pytest.mark.parametrize("encoding", ["utf-8-sig", "gb18030"])
def test_nested_root_declaration_and_multibyte_labels(encoding):
    label = "CPU \u5c01\u88c5"
    xml = (
        f'<?XML version="1.0"?><root><pwr><id>PCPU</id><label>{label}</label>'
        "<value>0,125 kW</value></pwr></root>"
    )
    parsed = parse_snapshot(xml.encode(encoding))
    assert parsed == [SensorReading("pwr", "PCPU", label, 125.0, "W", "power")]


@pytest.mark.parametrize("preferred", ["cp1252", "cp1251", "ascii"])
def test_gb18030_labels_do_not_depend_on_windows_ansi_locale(monkeypatch, preferred):
    monkeypatch.setattr("nonius.aida64.locale.getpreferredencoding", lambda _set: preferred)
    label = "\u5904\u7406\u5668\u5c01\u88c5"
    xml = f"<pwr><id>P</id><label>{label}</label><value>125 W</value></pwr>"
    assert parse_snapshot(xml.encode("gb18030"))[0].label == label


@pytest.mark.parametrize(
    "encoding,label",
    [("windows-1252", "M\u00e9t\u00e9o"), ("utf-8-sig", "CPU \u5c01\u88c5")],
)
def test_explicit_encoding_takes_precedence_over_fallbacks(encoding, label):
    declared = "utf-8" if encoding == "utf-8-sig" else encoding
    xml = (
        f'<?xml version="1.0" encoding="{declared}"?>'
        f"<pwr><id>P</id><label>{label}</label><value>1</value></pwr>"
    )
    assert parse_snapshot(xml.encode(encoding)) == [
        SensorReading("pwr", "P", label, 1.0, "W", "power")
    ]


def test_bad_declared_encoding_rejected():
    raw = b'<?xml version="1.0" encoding="ascii"?><pwr><id>P</id><label>\xe9</label></pwr>'
    with pytest.raises(SourceError, match="encoding"):
        parse_snapshot(raw)


@pytest.mark.parametrize(
    "tag,sid,value,unit,expected,expected_unit",
    [
        ("pwr", "P1", "500", "mW", 0.5, "W"),
        ("power", "P1", "0", "W", 0.0, "W"),
        ("pwr", "P1", ".5 W", "", 0.5, "W"),
        ("pwr", "P1", "1.25 kW", "", 1250.0, "W"),
        ("volt", "V1", "1150", "mV", 1.15, "V"),
        ("curr", "I1", "2500", "mA", 2.5, "A"),
        ("curr", "I1", "-50", "A", -50.0, "A"),
        ("temp", "T1", "-10", "C", -10.0, "°C"),
        ("flow", "FLW1", "2", "L/min", 120.0, "L/h"),
        ("flow", "FLW1", "10", "GPH", 37.8541, "L/h"),
        ("sys", "SCPUCLK", "4.5 GHz", "", 4500.0, "MHz"),
        ("sys", "SCPUCLK", "500 kHz", "", 0.5, "MHz"),
        ("sys", "SUSEDMEM", "2048 KB", "", 2.0, "MB"),
        ("sys", "SUSEDMEM", "2 GiB", "", 2048.0, "MB"),
        ("sys", "SUSEDMEM", "1 TiB", "", 1024.0 * 1024.0, "MB"),
        ("sys", "SNIC1TOTDL", "1048576 B", "", 1.0, "MB"),
        ("sys", "SNIC1DLRATE", "2 MiB/s", "", 2048.0, "KB/s"),
        ("sys", "SNIC1ULRATE", "2048 B/s", "", 2.0, "KB/s"),
        ("sys", "SDISK1READSPD", "512 KiB/s", "", 0.5, "MB/s"),
        ("sys", "SDISK1WRITESPD", "2 GiB/s", "", 2048.0, "MB/s"),
    ],
)
def test_supported_unit_conversions(tag, sid, value, unit, expected, expected_unit):
    xml = (
        f"<{tag}><id>{sid}</id><label>Sensor</label><value>{value}</value>"
        f"<unit>{unit}</unit></{tag}>"
    )
    parsed = parse_snapshot(xml.encode())
    assert len(parsed) == 1
    assert parsed[0].value == pytest.approx(expected)
    assert parsed[0].unit == expected_unit


def test_negative_zero_is_normalized_to_positive_zero():
    readings = parse_snapshot(b"<pwr><id>P1</id><value>-0</value></pwr>")
    assert len(readings) == 1
    assert readings[0].value == 0.0
    assert math.copysign(1.0, readings[0].value) > 0.0


@pytest.mark.parametrize(
    "xml",
    [
        "<pwr><id>P</id><value>-1</value></pwr>",
        "<pwr><id>P</id><value>N/A</value></pwr>",
        "<pwr><id>P</id><value>NaN</value></pwr>",
        "<pwr><id>P</id><value>inf</value></pwr>",
        "<pwr><id>P</id><value>1,000,000</value></pwr>",
        "<pwr><id>P</id><value>12 V</value></pwr>",
        "<pwr><id>P</id><value>5 MW</value></pwr>",
        "<volt><id>V</id><value>5 MV</value></volt>",
        "<curr><id>I</id><value>5 MA</value></curr>",
        "<temp><id>T</id><value>999</value></temp>",
        "<temp><id>T</id><value>-60</value></temp>",
        "<duty><id>D</id><value>150</value></duty>",
        "<fan><id>F</id><value>-50</value></fan>",
        "<sys><id>SCPUUTI</id><value>120</value></sys>",
        f"<sys><id>SCPUCLK</id><value>{'9' * 308} GHz</value></sys>",
        f"<sys><id>SUSEDMEM</id><value>{'9' * 305} TB</value></sys>",
        f"<sys><id>SNIC1DLRATE</id><value>{'9' * 305} GB/s</value></sys>",
        f"<sys><id>SDISK1READSPD</id><value>{'9' * 306} GB/s</value></sys>",
    ],
)
def test_out_of_range_overflow_or_wrong_unit_omitted(xml):
    assert parse_snapshot(xml.encode()) == []


@pytest.mark.parametrize("raw", [b"", b"<pwr>", b"<!DOCTYPE x><root/>", b"x" * (MAX_XML_BYTES + 1)])
def test_malformed_or_unbounded_snapshot_rejected(raw):
    with pytest.raises(SourceError):
        parse_snapshot(raw)


def test_same_id_across_different_categories_allowed_but_duplicate_in_same_category_rejected():
    both = (
        b"<temp><id>CPU</id><label>CPU Temp</label><value>60</value></temp>"
        b"<pwr><id>CPU</id><label>CPU Power</label><value>45</value></pwr>"
    )
    assert len(parse_snapshot(both)) == 2

    dup = (
        b"<pwr><id>PCPU</id><label>A</label><value>10</value></pwr>"
        b"<power><id>PCPU</id><label>B</label><value>20</value></power>"
    )
    with pytest.raises(SourceError, match="duplicate"):
        parse_snapshot(dup)


def test_torn_snapshot_retried_with_backoff_then_recovers(monkeypatch):
    sleeps = []
    monkeypatch.setattr("nonius.aida64.time.sleep", sleeps.append)
    source = SharedMemorySource(retry_backoff_seconds=0.015)
    snapshots = iter((b"<pwr>", FULL_SNAPSHOT))
    monkeypatch.setattr(source, "_copy_mapping", lambda: next(snapshots))
    assert len(source.read()) >= 10
    assert sleeps == [0.015]


def test_non_retryable_error_does_not_spin(monkeypatch):
    source = SharedMemorySource(retry_backoff_seconds=0.015)
    calls = []

    def fail():
        calls.append(1)
        raise SourceError("missing", retryable=False)

    monkeypatch.setattr(source, "_copy_mapping", fail)
    with pytest.raises(SourceError, match="missing"):
        source.read()
    assert len(calls) == 1


def test_retryable_errors_are_bounded(monkeypatch):
    source = SharedMemorySource(retry_backoff_seconds=0.0, max_attempts=3)
    calls = []

    def fail():
        calls.append(1)
        raise SourceError("torn", retryable=True)

    monkeypatch.setattr(source, "_copy_mapping", fail)
    with pytest.raises(SourceError, match="torn"):
        source.read()
    assert len(calls) == 3


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 named shared memory")
def test_real_windows_mapping_read_writer_exit_and_zero_pointer_cache_growth():
    name = "Nonius-test-" + uuid.uuid4().hex
    source = SharedMemorySource(name, retry_backoff_seconds=0.0)
    payload = b"<pwr><id>PCPUPKG</id><label>CPU Package</label><value>62.5</value></pwr>"
    with mmap.mmap(-1, 4096, tagname=name, access=mmap.ACCESS_WRITE) as writer:
        writer.write(payload + b"\0")
        readings = source.read()
        assert readings == [SensorReading("pwr", "PCPUPKG", "CPU Package", 62.5, "W", "power")]
        cache_before = len(ctypes._pointer_type_cache)
        for _ in range(25):
            assert source.read() == readings
        assert len(ctypes._pointer_type_cache) == cache_before
        writer.seek(0)
        assert writer.read(len(payload)) == payload
    with pytest.raises(SourceError):
        source.read()


@pytest.mark.skipif(sys.platform == "win32", reason="non-Windows message")
def test_live_reader_has_actionable_platform_error():
    with pytest.raises(SourceError, match="Windows"):
        SharedMemorySource().read()
