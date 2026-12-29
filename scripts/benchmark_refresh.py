"""Run with: QT_QPA_PLATFORM=offscreen uv run --locked python scripts/benchmark_refresh.py"""

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from time import perf_counter

if sys.platform == "win32" and os.environ.get("QT_QPA_PLATFORM") == "offscreen":
    _fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if _fonts.is_dir():
        os.environ.setdefault("QT_QPA_FONTDIR", str(_fonts))

from PySide6.QtWidgets import QApplication

from nonius.aida64 import SensorReading
from nonius.controller import Controller, Snapshot
from nonius.storage import Settings, Store, day_bounds
from nonius.ui import MainWindow

# Representative 24-sensor desktop profile matching observed live AIDA64 hardware exports.
BENCH_SENSORS = [
    SensorReading("temp", "TCPUPKG", "CPU Package", 72.0, "°C", "thermals"),
    SensorReading("temp", "TGPU1DIO", "GPU1 Diode", 65.0, "°C", "thermals"),
    SensorReading("temp", "TGPU1HOT", "GPU1 Hotspot", 76.0, "°C", "thermals"),
    SensorReading("temp", "THDD1", "NVMe SSD #1", 45.0, "°C", "thermals"),
    SensorReading("temp", "THDD2", "NVMe SSD #2", 41.0, "°C", "thermals"),
    SensorReading("temp", "TMOBO", "Motherboard", 38.0, "°C", "thermals"),
    SensorReading("temp", "TVRM", "VRM MOS", 52.0, "°C", "thermals"),
    SensorReading("temp", "TCHIP", "Chipset", 48.0, "°C", "thermals"),
    SensorReading("pwr", "PCPUPKG", "CPU Package", 42.0, "W", "power"),
    SensorReading("pwr", "PGPU1", "GPU1 Power", 58.0, "W", "power"),
    SensorReading("pwr", "PDIMM", "DIMM Power", 2.4, "W", "power"),
    SensorReading("pwr", "PCORES", "CPU Cores", 31.0, "W", "power"),
    SensorReading("volt", "VCPU", "CPU Core", 1.15, "V", "voltages"),
    SensorReading("volt", "VGPU1", "GPU1 Core", 0.85, "V", "voltages"),
    SensorReading("volt", "V33", "+3.3 V", 3.312, "V", "voltages"),
    SensorReading("volt", "V5", "+5 V", 5.015, "V", "voltages"),
    SensorReading("volt", "V12", "+12 V", 12.048, "V", "voltages"),
    SensorReading("fan", "FCPU", "CPU Fan", 2200.0, "RPM", "fans"),
    SensorReading("fan", "FGPU1", "GPU1 Fan", 1850.0, "RPM", "fans"),
    SensorReading("duty", "DGPU1", "GPU1 Fan Duty", 52.0, "%", "fans"),
    SensorReading("sys", "SCPUCLK", "CPU Clock", 4100.0, "MHz", "clocks"),
    SensorReading("sys", "SCPUUTI", "CPU Utilization", 40.0, "%", "clocks"),
    SensorReading("sys", "SMEMUTI", "RAM Utilization", 58.0, "%", "memory"),
    SensorReading("sys", "SUSEDMEM", "Used Memory", 14200.0, "MB", "memory"),
]

_LARGE_TABLES = ("rollup_1m", "rollup_15m", "power_intervals", "power_samples")


def _explain_traced_queries(store: Store, traced_sql: list[str]) -> dict[str, list[str]]:
    plans: dict[str, list[str]] = {}
    seen_shapes: set[str] = set()
    for sql in traced_sql:
        stripped = sql.strip()
        upper = stripped.upper()
        if not (upper.startswith("SELECT") or upper.startswith("DELETE")):
            continue
        if not any(tbl in stripped for tbl in _LARGE_TABLES):
            continue
        shape = re.sub(r"\d+", "?", stripped)
        if shape in seen_shapes:
            continue
        seen_shapes.add(shape)
        plan = [row[3] for row in store.db.execute(f"EXPLAIN QUERY PLAN {stripped}").fetchall()]
        plans[shape] = plan
    return plans


def run_once(app: QApplication, days: int):
    now = datetime.now().astimezone().replace(second=0, microsecond=0)
    now_ts = int(now.timestamp())
    retention_days = max(7, min(days, 30))
    seed_1m_days = (retention_days + 2) if days >= retention_days else days

    with tempfile.TemporaryDirectory(prefix="nonius-benchmark-") as directory:
        store = Store(Path(directory) / "benchmark.sqlite3")
        ctrl = window = None
        try:
            settings = Settings(
                energy_sensor_ids=("PCPUPKG", "PGPU1"),
                retention_days_1m=retention_days,
            )
            store.save_settings(settings)
            catalog = store.upsert_sensors(BENCH_SENSORS, now_ts - days * 86400)
            keys = [catalog[r.identity].sensor_key for r in BENCH_SENSORS]

            # Seed N days of 15m rollups (permanent tier) + bounded 1m rollups + power log.
            start_365 = ((now_ts - days * 86400) // 900) * 900
            start_1m = ((now_ts - seed_1m_days * 86400) // 900) * 900
            count_15m = days * 96
            count_1m = seed_1m_days * 1440
            count_pwr = days * 1440
            start_pwr = now_ts - count_pwr * 60

            with store.db:
                store.db.executemany(
                    "INSERT INTO power_samples VALUES (?, 100.0, ?, ?)",
                    (
                        (
                            float(start_pwr + i * 60),
                            '{"PCPUPKG":42.0,"PGPU1":58.0}',
                            settings.signature,
                        )
                        for i in range(count_pwr)
                    ),
                )
                store.db.executemany(
                    "INSERT INTO power_intervals VALUES (?, ?, 100.0, 100.0)",
                    (
                        (float(start_pwr + i * 60), float(start_pwr + (i + 1) * 60))
                        for i in range(count_pwr - 1)
                    ),
                )
                for key in keys:
                    store.db.executemany(
                        "INSERT INTO rollup_15m VALUES (?, ?, 40.0, 80.0, 27000.0, 450)",
                        ((key, start_365 + i * 900) for i in range(count_15m)),
                    )
                    store.db.executemany(
                        "INSERT INTO rollup_1m VALUES (?, ?, 45.0, 75.0, 1800.0, 30, 72.0)",
                        ((key, start_1m + i * 60) for i in range(count_1m)),
                    )

            db_size_mb = round(store.db_size_bytes() / (1024 * 1024), 2)

            prune_queries: list[str] = []
            store.db.set_trace_callback(prune_queries.append)
            prune_start = perf_counter()
            pruned_rows = store.prune_old_rollups(now_ts, retention_days=retention_days)
            prune_ms = round((perf_counter() - prune_start) * 1000, 3)
            store.db.set_trace_callback(None)

            wall = now
            mono = 1000.0
            ctrl = Controller(store, None, lambda: wall, lambda: mono)
            window = MainWindow(ctrl)
            cold_start = perf_counter()
            window.show()
            app.processEvents()
            cold_ms = round((perf_counter() - cold_start) * 1000, 3)

            # Prime the initial live tick so steady-state 2s ticks measure true in-memory overhead.
            wall = wall + timedelta(seconds=2)
            mono += 2.0
            ctrl.receive(Snapshot(BENCH_SENSORS, "", wall, mono, ctrl.generation))
            app.processEvents()

            def measure_refresh(hidden: bool, inject_live_tick: bool):
                nonlocal wall, mono
                if hidden:
                    window.hide()
                else:
                    window.show()
                queries: list[str] = []
                # Attach SQL trace BEFORE ctrl.receive so signal-driven refreshes are counted!
                store.db.set_trace_callback(queries.append)
                t0 = perf_counter()
                if inject_live_tick:
                    wall = wall + timedelta(seconds=2)
                    mono += 2.0
                    ctrl.receive(Snapshot(BENCH_SENSORS, "", wall, mono, ctrl.generation))
                else:
                    window.refresh()
                elapsed = (perf_counter() - t0) * 1000
                store.db.set_trace_callback(None)
                return {"ms": round(elapsed, 3), "sql_statements": len(queries)}

            traced_range_sql: list[str] = []

            def measure_range(range_days: int, prefer_15m: bool):
                store.db.set_trace_callback(traced_range_sql.append)
                t0 = perf_counter()
                tier, res = store.query_rollups(
                    keys[:4], now_ts - range_days * 86400, now_ts, prefer_15m=prefer_15m
                )
                elapsed = (perf_counter() - t0) * 1000
                store.db.set_trace_callback(None)
                total_pts = sum(len(v) for v in res.values())
                return {"tier": tier, "points": total_pts, "ms": round(elapsed, 3)}

            def measure_total_power(range_days: int, preferred: str):
                store.db.set_trace_callback(traced_range_sql.append)
                t0 = perf_counter()
                tier, pts = store.query_total_power(
                    now_ts - range_days * 86400, now_ts, preferred=preferred
                )
                elapsed = (perf_counter() - t0) * 1000
                store.db.set_trace_callback(None)
                return {"tier": tier, "points": len(pts), "ms": round(elapsed, 3)}

            def measure_domain_switch(domain: str):
                t0 = perf_counter()
                window.select_domain(domain)
                app.processEvents()
                elapsed = (perf_counter() - t0) * 1000
                return round(elapsed, 3)

            visible_unchanged = measure_refresh(False, False)
            visible_live_2s_tick = measure_refresh(False, True)
            hidden_unchanged = measure_refresh(True, False)
            hidden_live_2s_tick = measure_refresh(True, True)

            window.show()
            domain_switch_ms = {
                "cpu": measure_domain_switch("cpu"),
                "power": measure_domain_switch("power"),
                "overview": measure_domain_switch("overview"),
            }
            # After switching domains, steady-state live 2s tick must remain 0 SQL.
            window.select_domain("cpu")
            cpu_live_2s_tick = measure_refresh(False, True)
            window.select_domain("power")
            power_live_2s_tick = measure_refresh(False, True)
            window.select_domain("overview")

            query_today_1m = measure_range(1, False)
            query_7d_1m = measure_range(7, False)
            query_30d_15m = measure_range(30, True)
            query_365d_15m = measure_range(days, True)
            query_total_power_today = measure_total_power(1, "1m")
            query_total_power_365d = measure_total_power(days, "15m")

            ledger_days = [now.date() - timedelta(days=i) for i in range(min(30, days))]
            ledger_sql: list[str] = []
            store.db.set_trace_callback(ledger_sql.append)
            t0 = perf_counter()
            store.day_peak_temps(ledger_days)
            ledger_peaks_ms = round((perf_counter() - t0) * 1000, 3)
            store.db.set_trace_callback(None)

            old_day = now.date() - timedelta(days=days - 1)
            lower, upper = day_bounds(old_day)
            plans = {
                "power_intervals_old_day": [
                    row[3]
                    for row in store.db.execute(
                        "EXPLAIN QUERY PLAN SELECT start,end,w0,w1 FROM power_intervals "
                        "WHERE start>=? AND start<?",
                        (lower - 90, upper),
                    ).fetchall()
                ],
                **_explain_traced_queries(store, prune_queries),
                **_explain_traced_queries(store, traced_range_sql),
                **_explain_traced_queries(store, ledger_sql),
            }

            result = {
                "days": days,
                "sensors": len(keys),
                "db_size_mb": db_size_mb,
                "pruned_1m_rows": pruned_rows,
                "prune_ms": prune_ms,
                "cold_render_ms": cold_ms,
                "visible_unchanged": visible_unchanged,
                "visible_live_2s_tick": visible_live_2s_tick,
                "cpu_live_2s_tick": cpu_live_2s_tick,
                "power_live_2s_tick": power_live_2s_tick,
                "hidden_unchanged": hidden_unchanged,
                "hidden_live_2s_tick": hidden_live_2s_tick,
                "domain_switch_ms": domain_switch_ms,
                "query_today_1m": query_today_1m,
                "query_7d_1m": query_7d_1m,
                "query_30d_15m": query_30d_15m,
                "query_365d_15m": query_365d_15m,
                "query_total_power_today": query_total_power_today,
                "query_total_power_365d": query_total_power_365d,
                "ledger_30d_peaks_ms": ledger_peaks_ms,
                "query_plans": plans,
            }
        finally:
            if window is not None:
                window.quitting = True
                window.close()
            if ctrl is not None:
                ctrl.stop()
            store.close()
        return result


def main():
    parser = argparse.ArgumentParser(
        description="Benchmark 365-day multi-sensor SQLite storage and UI refresh"
    )
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    if args.days < 1 or args.repeat < 1:
        parser.error("--days and --repeat must be positive")
    app = QApplication([])
    runs = [run_once(app, args.days) for _ in range(args.repeat)]
    budgets = {
        "visible_unchanged": 0,
        "visible_live_2s_tick": 0,
        "cpu_live_2s_tick": 0,
        "power_live_2s_tick": 0,
        "hidden_unchanged": 0,
        "hidden_live_2s_tick": 0,
    }
    for run in runs:
        for name, maximum in budgets.items():
            if run[name]["sql_statements"] > maximum:
                raise RuntimeError(
                    f"{name} executed {run[name]['sql_statements']} SQL statements "
                    f"(budget: {maximum})"
                )
        for plan_name, details in run["query_plans"].items():
            if any("SCAN" in step for step in details):
                raise RuntimeError(f"Unexpected table SCAN for {plan_name}: {details}")
            if not any(
                "SEARCH" in step
                and "(" in step
                and ("PRIMARY KEY" in step or "sqlite_autoindex_" in step)
                for step in details
            ):
                raise RuntimeError(
                    f"Expected indexed seek predicate for {plan_name}, got {details}"
                )

    if args.repeat == 1:
        report = runs[0]
    else:
        report = {
            "runs": runs,
            "query_budgets": budgets,
            "median_ms": {
                "cold_render": median(run["cold_render_ms"] for run in runs),
                "prune": median(run["prune_ms"] for run in runs),
                "query_365d_15m": median(run["query_365d_15m"]["ms"] for run in runs),
                "ledger_30d_peaks": median(run["ledger_30d_peaks_ms"] for run in runs),
                **{name: median(run[name]["ms"] for run in runs) for name in budgets},
            },
            "timing_policy": (
                "Compare on the same host/runtime; wall-clock observations "
                "are not portable CI limits."
            ),
        }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
