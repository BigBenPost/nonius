from __future__ import annotations

import json
import math
import time
from datetime import datetime, timedelta

from nonius.aida64 import SensorReading
from nonius.storage import SAMPLE_SECONDS, Settings, Store


class DemoSource:
    """Synthesizes multi-day, multi-sensor workloads (idle, gaming, AI inference spikes)."""

    def __init__(self, store: Store, *, now: datetime | None = None, sparse: bool = False):
        self.sparse = sparse
        self.started = time.monotonic()
        self.base = (now or datetime.now().astimezone()).replace(
            hour=18, minute=42, second=0, microsecond=0
        )
        default_settings = Settings(energy_sensor_ids=("PCPUPKG", "PGPU1"))
        if not store.db.execute("SELECT 1 FROM settings WHERE key='preferences'").fetchone():
            store.save_settings(default_settings)

        latest = store.db.execute("SELECT MAX(ts) FROM power_samples").fetchone()[0]
        if latest is not None:
            self.base = datetime.fromtimestamp(
                max(self.base.timestamp(), latest + SAMPLE_SECONDS), self.base.tzinfo
            )
            return

        # Seed 7 realistic days (including an idle gap + gaming & AI inference spikes).
        first_readings = self._readings_at(0.0, 0)
        catalog = store.upsert_sensors(
            first_readings,
            int((self.base - timedelta(days=7)).timestamp()),
        )

        power_samples = []
        power_intervals = []
        rollup_1m_rows = []
        rollup_15m_acc: dict[tuple[int, int], list[float]] = {}

        for offset in reversed(range(7)):
            day = self.base - timedelta(days=offset)
            stamp = day.replace(hour=8, minute=0)
            # Stop 1 minute before self.base on today so the first live tick never overlaps
            # or double-counts the 18:42 bucket.
            end = day - timedelta(minutes=1) if offset == 0 else day.replace(hour=20, minute=0)
            previous_pwr = None
            while stamp <= end:
                minutes = (stamp - day.replace(hour=8, minute=0)).total_seconds() / 60.0
                # Simulate a 35-minute sleep gap on today & day-2 so gap rendering is visible.
                if offset in (0, 2) and 210 <= minutes < 245:
                    previous_pwr = None
                    stamp += timedelta(minutes=1)
                    continue

                ts = stamp.timestamp()
                bts = (int(ts) // 60) * 60
                b15 = (bts // 900) * 900
                readings = self._readings_at(minutes, offset)
                pwr_map = {r.sensor_id: r.value for r in readings if r.category == "pwr"}
                total_w = round(pwr_map["PCPUPKG"] + pwr_map["PGPU1"], 1)
                comps = {"PCPUPKG": pwr_map["PCPUPKG"], "PGPU1": pwr_map["PGPU1"]}
                power_samples.append((ts, total_w, json.dumps(comps), default_settings.signature))
                if previous_pwr is not None:
                    power_intervals.append((previous_pwr[0], ts, previous_pwr[1], total_w))
                previous_pwr = (ts, total_w)

                for r in readings:
                    meta = catalog[r.identity]
                    spread = self._spread_for(r)
                    mn = max(0.0, r.value - spread)
                    mx = r.value + spread * 1.15
                    p95 = r.value + spread * 0.9
                    if r.unit == "%":
                        mx = min(100.0, mx)
                        p95 = min(mx, p95)
                    # 30 simulated 2-second samples per 1-minute bucket.
                    rollup_1m_rows.append((meta.sensor_key, bts, mn, mx, r.value * 30.0, 30, p95))
                    acc = rollup_15m_acc.get((meta.sensor_key, b15))
                    if acc is None:
                        rollup_15m_acc[(meta.sensor_key, b15)] = [mn, mx, r.value * 30.0, 30]
                    else:
                        acc[0] = min(acc[0], mn)
                        acc[1] = max(acc[1], mx)
                        acc[2] += r.value * 30.0
                        acc[3] += 30
                stamp += timedelta(minutes=1)

        rollup_15m_rows = [
            (key, bts, v[0], v[1], v[2], int(v[3])) for (key, bts), v in rollup_15m_acc.items()
        ]
        base_ts_int = int(self.base.timestamp())
        with store.db:
            store.db.execute("UPDATE sensors SET last_seen_ts = ?", (base_ts_int,))
            store.db.executemany("INSERT INTO power_samples VALUES (?, ?, ?, ?)", power_samples)
            store.db.executemany("INSERT INTO power_intervals VALUES (?, ?, ?, ?)", power_intervals)
            store.db.executemany(
                "INSERT OR REPLACE INTO rollup_1m VALUES (?, ?, ?, ?, ?, ?, ?)",
                rollup_1m_rows,
            )
            store.db.executemany(
                "INSERT OR REPLACE INTO rollup_15m VALUES (?, ?, ?, ?, ?, ?)",
                rollup_15m_rows,
            )

    def seed_ring_buffer(self, ring, *, minutes: int = 60):
        """Pre-populate the in-memory ring buffer so 15m/1h live charts render immediately."""
        end_ts = self.base.timestamp()
        start_min = 642.0 - minutes
        step = 10  # 10-second synthetic spacing for fast demo init.
        total_steps = (minutes * 60) // step
        for i in range(total_steps):
            elapsed_min = start_min + (i * step) / 60.0
            ts = end_ts - (minutes * 60) + i * step
            ring.record_snapshot(self._readings_at(elapsed_min, 0), ts)
        # Clear pending buckets seeded for the live preview so demo doesn't double-write.
        ring.pop_completed_buckets(flush_all=True)

    @staticmethod
    def _spread_for(r: SensorReading) -> float:
        if r.unit == "°C":
            return 2.4
        if r.unit == "W":
            return max(0.3, r.value * 0.08)
        if r.unit == "RPM":
            return 85.0
        if r.unit == "V":
            return 0.018
        if r.unit == "MHz":
            return 60.0
        return max(0.5, r.value * 0.05)

    @staticmethod
    def _load_factor(minutes: float, offset: int) -> float:
        gaming = math.exp(-(((minutes - 390.0) / 88.0) ** 2))
        ai_burst = 0.88 * math.exp(-(((minutes - 625.0) / 58.0) ** 2))
        wave = 0.08 * math.sin(minutes / 24.0) + 0.04 * math.sin(minutes / 6.3)
        day_mod = 1.0 + 0.06 * math.sin(offset)
        return max(0.05, min(1.0, (0.20 + 0.72 * gaming + 0.64 * ai_burst + wave) * day_mod))

    def _readings_at(self, minutes: float, offset: int) -> list[SensorReading]:
        load = self._load_factor(minutes, offset)
        cpu_w = round(14.0 + 48.0 * load + 2.5 * math.sin(minutes / 4.2), 1)
        gpu_w = round(16.0 + 118.0 * (load**1.15) + 3.2 * math.cos(minutes / 5.1), 1)
        cpu_temp = round(44.0 + 44.0 * load + 1.5 * math.sin(minutes / 3.0), 1)
        gpu_temp = round(39.0 + 36.0 * load + 1.2 * math.cos(minutes / 4.0), 1)
        gpu_hot = round(gpu_temp + 9.5 + 3.0 * load, 1)
        nvme_temp = round(38.0 + 11.0 * load, 1)
        nvme2_temp = round(41.0 + 12.0 * load, 1)
        cpu_vcore = round(0.84 + 0.34 * load, 3)

        # 24-sensor sparse baseline mirroring typical Temp/Power/Volt hardware exports
        # across CPU (15), GPU (4), Storage (2), and Power & Energy (3).
        items = [
            SensorReading("temp", "TCPUPKG", "CPU Package", cpu_temp, "°C", "thermals"),
            SensorReading(
                "temp", "TCPUIAC", "CPU IA Cores", round(cpu_temp - 1.4, 1), "°C", "thermals"
            ),
            SensorReading(
                "temp", "TCPUGTC", "CPU GT Cores", round(cpu_temp - 7.8, 1), "°C", "thermals"
            ),
            *[
                SensorReading(
                    "temp",
                    f"TCC-1-{core}",
                    f"CPU Core #{core}",
                    round(cpu_temp - 3.6 + 1.1 * math.sin(minutes / 5.0 + core), 1),
                    "°C",
                    "thermals",
                )
                for core in range(1, 7)
            ],
            SensorReading("temp", "TGPU1DIO", "GPU1 Diode", gpu_temp, "°C", "thermals"),
            SensorReading("temp", "TGPU1HOT", "GPU1 Hotspot", gpu_hot, "°C", "thermals"),
            SensorReading("temp", "THDD1", "NVMe SSD #1", nvme_temp, "°C", "thermals"),
            SensorReading("temp", "THDD1TS2", "NVMe SSD #2", nvme2_temp, "°C", "thermals"),
            SensorReading("pwr", "PCPUPKG", "CPU Package", cpu_w, "W", "power"),
            SensorReading("pwr", "PCPUIAC", "CPU IA Cores", round(cpu_w * 0.69, 1), "W", "power"),
            SensorReading(
                "pwr", "PCPUGTC", "CPU GT Cores", round(1.1 + 1.6 * load, 1), "W", "power"
            ),
            SensorReading("pwr", "PCPUUNC", "CPU Uncore", round(4.2 + 3.4 * load, 1), "W", "power"),
            SensorReading("pwr", "PGPU1", "GPU1", gpu_w, "W", "power"),
            SensorReading(
                "pwr",
                "PBATTCHR",
                "Battery Charge Rate",
                round(6.0 + 9.0 * (1.0 - load * 0.4), 1),
                "W",
                "power",
            ),
            SensorReading("pwr", "PDIMM", "DIMM", round(1.8 + 1.1 * load, 1), "W", "power"),
            SensorReading("volt", "VCPU", "CPU Core", cpu_vcore, "V", "voltages"),
            SensorReading(
                "volt", "VCPUVID", "CPU VID", round(cpu_vcore + 0.013, 3), "V", "voltages"
            ),
            SensorReading("volt", "VGPU1", "GPU1", round(0.68 + 0.24 * load, 3), "V", "voltages"),
            SensorReading("volt", "VBATT", "Battery", 12.140, "V", "voltages"),
        ]
        if not self.sparse:
            items.extend(
                [
                    SensorReading(
                        "fan", "FCPU", "CPU Fan", round(1350 + 2350 * load), "RPM", "fans"
                    ),
                    SensorReading(
                        "fan", "FGPU1", "GPU1 Fan", round(1100 + 2200 * load), "RPM", "fans"
                    ),
                    SensorReading(
                        "duty", "DGPU1", "GPU1 Fan Duty", round(32 + 48 * load), "%", "fans"
                    ),
                    SensorReading(
                        "sys", "SCPUCLK", "CPU Clock", round(2800 + 1850 * load), "MHz", "clocks"
                    ),
                    SensorReading(
                        "sys", "SGPU1CLK", "GPU1 Clock", round(1120 + 1350 * load), "MHz", "clocks"
                    ),
                    SensorReading(
                        "sys", "SCPUUTI", "CPU Utilization", round(12 + 76 * load), "%", "clocks"
                    ),
                    SensorReading(
                        "sys", "SGPU1UTI", "GPU1 Utilization", round(8 + 88 * load), "%", "clocks"
                    ),
                    SensorReading(
                        "sys", "SMEMUTI", "RAM Utilization", round(46 + 32 * load), "%", "memory"
                    ),
                    SensorReading(
                        "sys", "SUSEDMEM", "Used Memory", round(7400 + 14400 * load), "MB", "memory"
                    ),
                    SensorReading(
                        "sys",
                        "SGPU1USEDDEMEM",
                        "GPU1 VRAM Used",
                        round(1200 + 5200 * load),
                        "MB",
                        "memory",
                    ),
                ]
            )
        return items

    def clock(self) -> datetime:
        return self.base + timedelta(seconds=time.monotonic() - self.started)

    def read(self, *, source_temp_unit: str = "C") -> list[SensorReading]:
        _ = source_temp_unit
        return self._readings_at(642.0 + (time.monotonic() - self.started) / 60.0, 0)
