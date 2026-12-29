from __future__ import annotations

import csv
import json
import math
import os
import sqlite3
import threading
import uuid
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from nonius.domains import TOTAL_POWER_KEY, TOTAL_POWER_LABEL, TOTAL_POWER_SENSOR_ID
from nonius.storage import (
    clipped_energy,
    day_bounds,
    query_total_power_points,
    read_max_interval_seconds,
    resolve_rollup_tier,
)

_EXCEL_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_CANCEL_CHECK_INTERVAL = 256


class _ExportCancelled(Exception):
    """Raised internally when a background export is interrupted cleanly."""


def _check_cancel(cancel_check: Callable[[], bool] | None):
    if cancel_check is not None and cancel_check():
        raise _ExportCancelled()


def _csv_safe_text(value: str) -> str:
    """Neutralize spreadsheet formula triggers on string metadata cells without altering numbers."""
    if value and value[0] in _EXCEL_FORMULA_PREFIXES:
        return "'" + value
    return value


def _open_readonly_wal(db_path: Path) -> sqlite3.Connection:
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=5)


@contextmanager
def _atomic_output(
    out_path: Path,
    *,
    encoding: str,
    newline: str | None = None,
    cancel_check: Callable[[], bool] | None = None,
):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.parent / f".{out_path.name}.{uuid.uuid4().hex}.tmp"
    committed = False
    try:
        with tmp_path.open("w", encoding=encoding, newline=newline) as stream:
            yield stream
        _check_cancel(cancel_check)
        os.replace(tmp_path, out_path)
        committed = True
    finally:
        if not committed:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def export_daily_energy_csv(
    db_path: Path,
    out_path: Path,
    *,
    end_day: date,
    days: int = 30,
    tariff: float = 0.6,
    zone: tzinfo | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> int:
    """Stream daily energy summary CSV (UTF-8 BOM) over a separate read-only WAL connection."""
    _check_cancel(cancel_check)
    conn = _open_readonly_wal(db_path)
    try:
        bound = read_max_interval_seconds(conn)
        rows_written = 0
        with _atomic_output(
            out_path, encoding="utf-8-sig", newline="", cancel_check=cancel_check
        ) as stream:
            writer = csv.writer(stream)
            writer.writerow(
                [
                    "Date",
                    "Energy_kWh",
                    "Estimated_Cost_RMB",
                    "Recorded_Minutes",
                    "Peak_W",
                    "Tariff_RMB_per_kWh",
                ]
            )
            for offset in reversed(range(days)):
                _check_cancel(cancel_check)
                day = end_day - timedelta(days=offset)
                lower, upper = day_bounds(day, zone)
                kwh, seconds = 0.0, 0.0
                for start, end, w0, w1 in conn.execute(
                    "SELECT start, end, w0, w1 FROM power_intervals WHERE start >= ? AND start < ?",
                    (lower - bound, upper),
                ):
                    e, s = clipped_energy(start, end, w0, w1, lower, upper)
                    kwh += e
                    seconds += s
                peak = conn.execute(
                    "SELECT MAX(watts) FROM power_samples WHERE ts >= ? AND ts < ?",
                    (lower, upper),
                ).fetchone()[0]
                active = seconds > 0.0
                writer.writerow(
                    [
                        day.isoformat(),
                        f"{kwh:.6f}" if active else "",
                        f"{kwh * tariff:.4f}" if active else "",
                        f"{seconds / 60.0:.2f}",
                        f"{float(peak):g}" if active and peak is not None else "",
                        tariff,
                    ]
                )
                rows_written += 1
        return rows_written
    finally:
        conn.close()


def _write_json_sensor_header(stream, info: dict, first_sensor: bool):
    if not first_sensor:
        stream.write(",\n")
    stream.write("    {\n")
    stream.write(f'      "category": {json.dumps(info["category"])},\n')
    stream.write(f'      "sensor_id": {json.dumps(info["sensor_id"])},\n')
    stream.write(f'      "name": {json.dumps(info["name"])},\n')
    stream.write(f'      "unit": {json.dumps(info["unit"])},\n')
    stream.write('      "points": [')


def export_telemetry_file(
    db_path: Path,
    out_path: Path,
    *,
    fmt: str,
    resolution: str,
    sensor_keys: list[int],
    start_ts: float,
    end_ts: float,
    tariff: float = 0.6,
    end_day: date | None = None,
    zone: tzinfo | None = None,
    ring_series: list[dict] | None = None,
    end_inclusive: bool = False,
    resolution_label: str | None = None,
    include_total_power: bool = False,
    live_total_power: Sequence[tuple[float, float]] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> int:
    """Export telemetry rollups, live memory samples, or daily energy as CSV (UTF-8 BOM) / JSON."""
    _check_cancel(cancel_check)
    if resolution == "daily":
        return export_daily_energy_csv(
            db_path,
            out_path,
            end_day=end_day or datetime.now().astimezone().date(),
            days=30,
            tariff=tariff,
            zone=zone,
            cancel_check=cancel_check,
        )

    if fmt not in ("csv", "json"):
        raise ValueError(f"Unsupported export format: {fmt!r}")

    want_total_power = include_total_power or (TOTAL_POWER_KEY in sensor_keys)

    if resolution == "live":
        if ring_series is None and not (want_total_power and live_total_power is not None):
            raise ValueError("Live export requires in-memory ring_series data.")
        combined_series = list(ring_series or [])
        if want_total_power and live_total_power is not None:
            if not any(item.get("sensor_id") == TOTAL_POWER_SENSOR_ID for item in combined_series):
                combined_series.insert(
                    0,
                    {
                        "category": "pwr",
                        "sensor_id": TOTAL_POWER_SENSOR_ID,
                        "name": TOTAL_POWER_LABEL,
                        "unit": "W",
                        "points": list(live_total_power),
                    },
                )
        return _write_live_export(
            out_path,
            fmt,
            combined_series,
            start_ts=start_ts,
            end_ts=end_ts,
            resolution_label=resolution_label or "live",
            cancel_check=cancel_check,
        )

    conn = _open_readonly_wal(db_path)
    try:
        sensor_rows = conn.execute(
            "SELECT sensor_key, category, sensor_id, label, alias, unit FROM sensors"
        ).fetchall()
        meta_by_key = {
            r[0]: {
                "category": r[1],
                "sensor_id": r[2],
                "name": (r[4] or "").strip() or r[3],
                "unit": r[5],
            }
            for r in sensor_rows
        }
        keys = [k for k in sensor_keys if k in meta_by_key]
        preferred = "15m" if resolution == "15m" else "1m"
        if keys:
            actual_tier = resolve_rollup_tier(
                conn,
                keys,
                start_ts,
                end_ts,
                preferred,
                end_inclusive=end_inclusive,
            )
        elif want_total_power:
            actual_tier = (
                "15m" if (preferred == "15m" or (end_ts - start_ts) / 86400.0 > 14.0) else "1m"
            )
        else:
            actual_tier = preferred
        table = "rollup_15m" if actual_tier == "15m" else "rollup_1m"
        start_i, end_i = int(math.floor(start_ts)), int(math.ceil(end_ts))
        end_op = "<=" if end_inclusive else "<"

        total_power_points = []
        if want_total_power:
            _, total_power_points = query_total_power_points(
                conn,
                start_ts,
                end_ts,
                preferred=actual_tier,
                end_inclusive=end_inclusive,
            )
        total_power_info = {
            "category": "pwr",
            "sensor_id": TOTAL_POWER_SENSOR_ID,
            "name": TOTAL_POWER_LABEL,
            "unit": "W",
        }

        if fmt == "json":
            total_points = 0
            has_any_sensor = want_total_power or bool(keys)
            first_sensor = True
            with _atomic_output(out_path, encoding="utf-8", cancel_check=cancel_check) as stream:
                start_iso = datetime.fromtimestamp(start_ts, UTC).isoformat()
                end_iso = datetime.fromtimestamp(end_ts, UTC).isoformat()
                stream.write("{\n")
                stream.write(f'  "resolution": {json.dumps(actual_tier)},\n')
                stream.write(f'  "start_utc": {json.dumps(start_iso)},\n')
                stream.write(f'  "end_utc": {json.dumps(end_iso)},\n')
                stream.write('  "sensors": [')
                if has_any_sensor:
                    stream.write("\n")
                if want_total_power:
                    _check_cancel(cancel_check)
                    _write_json_sensor_header(stream, total_power_info, first_sensor=first_sensor)
                    first_sensor = False
                    first_pt = True
                    for rp in total_power_points:
                        if total_points % _CANCEL_CHECK_INTERVAL == 0:
                            _check_cancel(cancel_check)
                        pt = {
                            "timestamp": datetime.fromtimestamp(rp.bucket_ts, UTC).isoformat(),
                            "min": rp.min_val,
                            "avg": rp.avg_val,
                            "max": rp.max_val,
                            "samples": rp.sample_count,
                        }
                        if table == "rollup_1m":
                            pt = {
                                "timestamp": pt["timestamp"],
                                "min": rp.min_val,
                                "avg": rp.avg_val,
                                "p95": rp.p95_val,
                                "max": rp.max_val,
                                "samples": rp.sample_count,
                            }
                        stream.write("\n        " if first_pt else ",\n        ")
                        stream.write(json.dumps(pt))
                        first_pt = False
                        total_points += 1
                    stream.write("\n      ]\n    }" if not first_pt else "]\n    }")

                for key in keys:
                    _check_cancel(cancel_check)
                    info = meta_by_key[key]
                    _write_json_sensor_header(stream, info, first_sensor=first_sensor)
                    first_sensor = False
                    first_pt = True
                    if table == "rollup_1m":
                        cursor = conn.execute(
                            "SELECT bucket_ts, min_val, max_val, sum_val, sample_count, p95_val "
                            f"FROM rollup_1m WHERE sensor_key = ? AND bucket_ts >= ? "
                            f"AND bucket_ts {end_op} ? ORDER BY bucket_ts",
                            (key, start_i, end_i),
                        )
                        for bts, mn, mx, sm, cnt, p95 in cursor:
                            if total_points % _CANCEL_CHECK_INTERVAL == 0:
                                _check_cancel(cancel_check)
                            pt = {
                                "timestamp": datetime.fromtimestamp(bts, UTC).isoformat(),
                                "min": mn,
                                "avg": sm / max(1, cnt),
                                "p95": p95,
                                "max": mx,
                                "samples": cnt,
                            }
                            stream.write("\n        " if first_pt else ",\n        ")
                            stream.write(json.dumps(pt))
                            first_pt = False
                            total_points += 1
                    else:
                        cursor = conn.execute(
                            "SELECT bucket_ts, min_val, max_val, sum_val, sample_count "
                            f"FROM rollup_15m WHERE sensor_key = ? AND bucket_ts >= ? "
                            f"AND bucket_ts {end_op} ? ORDER BY bucket_ts",
                            (key, start_i, end_i),
                        )
                        for bts, mn, mx, sm, cnt in cursor:
                            if total_points % _CANCEL_CHECK_INTERVAL == 0:
                                _check_cancel(cancel_check)
                            pt = {
                                "timestamp": datetime.fromtimestamp(bts, UTC).isoformat(),
                                "min": mn,
                                "avg": sm / max(1, cnt),
                                "max": mx,
                                "samples": cnt,
                            }
                            stream.write("\n        " if first_pt else ",\n        ")
                            stream.write(json.dumps(pt))
                            first_pt = False
                            total_points += 1
                    stream.write("\n      ]\n    }" if not first_pt else "]\n    }")
                stream.write("\n  ]\n}\n" if has_any_sensor else "]\n}\n")
            return total_points

        rows_written = 0
        with _atomic_output(
            out_path, encoding="utf-8-sig", newline="", cancel_check=cancel_check
        ) as stream:
            writer = csv.writer(stream)
            header = [
                "Timestamp_UTC",
                "Category",
                "Sensor_ID",
                "Sensor_Name",
                "Unit",
                "Min",
                "Avg",
                "P95" if table == "rollup_1m" else "P95_Archived",
                "Max",
                "Samples",
            ]
            writer.writerow(header)
            if want_total_power:
                _check_cancel(cancel_check)
                for rp in total_power_points:
                    if rows_written % _CANCEL_CHECK_INTERVAL == 0:
                        _check_cancel(cancel_check)
                    writer.writerow(
                        [
                            datetime.fromtimestamp(rp.bucket_ts, UTC).isoformat(),
                            "pwr",
                            TOTAL_POWER_SENSOR_ID,
                            TOTAL_POWER_LABEL,
                            "W",
                            f"{rp.min_val:.4f}",
                            f"{rp.avg_val:.4f}",
                            f"{rp.p95_val:.4f}"
                            if (table == "rollup_1m" and rp.p95_val is not None)
                            else "",
                            f"{rp.max_val:.4f}",
                            rp.sample_count,
                        ]
                    )
                    rows_written += 1

            for key in keys:
                _check_cancel(cancel_check)
                info = meta_by_key[key]
                safe_category = _csv_safe_text(str(info["category"]))
                safe_sensor_id = _csv_safe_text(str(info["sensor_id"]))
                safe_name = _csv_safe_text(str(info["name"]))
                safe_unit = _csv_safe_text(str(info["unit"]))
                if table == "rollup_1m":
                    cursor = conn.execute(
                        "SELECT bucket_ts, min_val, max_val, sum_val, sample_count, p95_val "
                        f"FROM rollup_1m WHERE sensor_key = ? AND bucket_ts >= ? "
                        f"AND bucket_ts {end_op} ? ORDER BY bucket_ts",
                        (key, start_i, end_i),
                    )
                    for bts, mn, mx, sm, cnt, p95 in cursor:
                        if rows_written % _CANCEL_CHECK_INTERVAL == 0:
                            _check_cancel(cancel_check)
                        writer.writerow(
                            [
                                datetime.fromtimestamp(bts, UTC).isoformat(),
                                safe_category,
                                safe_sensor_id,
                                safe_name,
                                safe_unit,
                                f"{mn:.4f}",
                                f"{sm / max(1, cnt):.4f}",
                                f"{p95:.4f}",
                                f"{mx:.4f}",
                                cnt,
                            ]
                        )
                        rows_written += 1
                else:
                    cursor = conn.execute(
                        "SELECT bucket_ts, min_val, max_val, sum_val, sample_count "
                        f"FROM rollup_15m WHERE sensor_key = ? AND bucket_ts >= ? "
                        f"AND bucket_ts {end_op} ? ORDER BY bucket_ts",
                        (key, start_i, end_i),
                    )
                    for bts, mn, mx, sm, cnt in cursor:
                        if rows_written % _CANCEL_CHECK_INTERVAL == 0:
                            _check_cancel(cancel_check)
                        writer.writerow(
                            [
                                datetime.fromtimestamp(bts, UTC).isoformat(),
                                safe_category,
                                safe_sensor_id,
                                safe_name,
                                safe_unit,
                                f"{mn:.4f}",
                                f"{sm / max(1, cnt):.4f}",
                                "",
                                f"{mx:.4f}",
                                cnt,
                            ]
                        )
                        rows_written += 1
        return rows_written
    finally:
        conn.close()


def _write_live_export(
    out_path: Path,
    fmt: str,
    ring_series: list[dict],
    *,
    start_ts: float = 0.0,
    end_ts: float = 0.0,
    resolution_label: str = "live",
    cancel_check: Callable[[], bool] | None = None,
) -> int:
    _check_cancel(cancel_check)
    if fmt == "json":
        resolved_start, resolved_end = start_ts, end_ts
        if resolved_start == 0.0 and resolved_end == 0.0:
            all_ts = [ts for item in ring_series for ts, _ in item.get("points", [])]
            if all_ts:
                resolved_start, resolved_end = min(all_ts), max(all_ts)
        total = 0
        with _atomic_output(out_path, encoding="utf-8", cancel_check=cancel_check) as stream:
            start_iso = datetime.fromtimestamp(resolved_start, UTC).isoformat()
            end_iso = datetime.fromtimestamp(resolved_end, UTC).isoformat()
            stream.write("{\n")
            stream.write(f'  "resolution": {json.dumps(resolution_label)},\n')
            stream.write(f'  "start_utc": {json.dumps(start_iso)},\n')
            stream.write(f'  "end_utc": {json.dumps(end_iso)},\n')
            stream.write('  "sensors": [')
            if ring_series:
                stream.write("\n")
            for s_idx, item in enumerate(ring_series):
                _check_cancel(cancel_check)
                info = {
                    "category": item["category"],
                    "sensor_id": item["sensor_id"],
                    "name": item["name"],
                    "unit": item["unit"],
                }
                _write_json_sensor_header(stream, info, first_sensor=(s_idx == 0))
                first_pt = True
                for ts, val in item.get("points", []):
                    if total % _CANCEL_CHECK_INTERVAL == 0:
                        _check_cancel(cancel_check)
                    pt = {
                        "timestamp": datetime.fromtimestamp(ts, UTC).isoformat(),
                        "value": val,
                    }
                    stream.write("\n        " if first_pt else ",\n        ")
                    stream.write(json.dumps(pt))
                    first_pt = False
                    total += 1
                stream.write("\n      ]\n    }" if not first_pt else "]\n    }")
            stream.write("\n  ]\n}\n" if ring_series else "]\n}\n")
        return total

    rows_written = 0
    with _atomic_output(
        out_path, encoding="utf-8-sig", newline="", cancel_check=cancel_check
    ) as stream:
        writer = csv.writer(stream)
        writer.writerow(["Timestamp_UTC", "Category", "Sensor_ID", "Sensor_Name", "Unit", "Value"])
        for item in ring_series:
            _check_cancel(cancel_check)
            safe_category = _csv_safe_text(str(item["category"]))
            safe_sensor_id = _csv_safe_text(str(item["sensor_id"]))
            safe_name = _csv_safe_text(str(item["name"]))
            safe_unit = _csv_safe_text(str(item["unit"]))
            for ts, val in item.get("points", []):
                if rows_written % _CANCEL_CHECK_INTERVAL == 0:
                    _check_cancel(cancel_check)
                writer.writerow(
                    [
                        datetime.fromtimestamp(ts, UTC).isoformat(),
                        safe_category,
                        safe_sensor_id,
                        safe_name,
                        safe_unit,
                        f"{val:.4f}",
                    ]
                )
                rows_written += 1
    return rows_written


class ExportWorker(QThread):
    """Background worker that streams exports without stalling live sampling."""

    completed = Signal(str, int)
    failed = Signal(str)

    def __init__(self, db_path: Path, out_path: Path, kwargs: dict, parent=None):
        super().__init__(parent)
        self.db_path = db_path
        self.out_path = out_path
        self.kwargs = kwargs
        self._cancel_event = threading.Event()

    def requestInterruption(self):
        self._cancel_event.set()
        super().requestInterruption()

    def _is_cancelled(self) -> bool:
        return self._cancel_event.is_set() or self.isInterruptionRequested()

    def run(self):
        try:
            kwargs = dict(self.kwargs)
            kwargs["cancel_check"] = self._is_cancelled
            count = export_telemetry_file(self.db_path, self.out_path, **kwargs)
            if not self._is_cancelled():
                self.completed.emit(str(self.out_path), count)
        except _ExportCancelled:
            return
        except Exception as exc:
            if not self._is_cancelled():
                self.failed.emit(str(exc))
