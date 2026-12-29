from __future__ import annotations

import json
import math
import sqlite3
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path

from nonius.aida64 import SensorReading, SourceError
from nonius.ring_buffer import MinuteAggregate, percentile_r7

SCHEMA_VERSION = 2
SAMPLE_SECONDS = 60
MAX_GAP_SECONDS = 90
MIN_INTERVAL_BOUND = 90.0
MAX_AUTO_PIN_PER_GROUP = 3
FALLBACK_AUTO_PIN_PER_GROUP = 2

_EXPECTED_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "settings": ("key", "value"),
    "sensors": (
        "sensor_key",
        "category",
        "sensor_id",
        "ui_group",
        "label",
        "alias",
        "unit",
        "enabled",
        "pinned",
        "archived",
        "first_seen_ts",
        "last_seen_ts",
    ),
    "rollup_1m": (
        "sensor_key",
        "bucket_ts",
        "min_val",
        "max_val",
        "sum_val",
        "sample_count",
        "p95_val",
    ),
    "rollup_15m": (
        "sensor_key",
        "bucket_ts",
        "min_val",
        "max_val",
        "sum_val",
        "sample_count",
    ),
    "power_samples": ("ts", "watts", "components", "signature"),
    "power_intervals": ("start", "end", "w0", "w1"),
}

# Default headline sensor IDs auto-pinned on first discovery.
DEFAULT_PINNED_IDS = frozenset(
    {
        "TCPUPKG",
        "TGPU1DIO",
        "TGPU1HOT",
        "TGPU1",
        "THDD1",
        "TSSD1",
        "PCPUPKG",
        "PGPU1",
        "VCPU",
        "VGPU1",
        "FCPU",
        "FGPU1",
        "SCPUCLK",
        "SCPUUTI",
        "SGPU1CLK",
        "SGPU1UTI",
        "SMEMUTI",
        "SUSEDMEM",
        "SNIC1DLRATE",
    }
)


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_strict_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


@dataclass(frozen=True)
class Settings:
    energy_sensor_ids: tuple[str, ...] = ()
    tariff: float = 0.6
    overhead_watts: float = 0.0
    close_to_tray: bool = True
    poll_interval_seconds: int = 2
    ring_window_minutes: int = 60
    retention_days_1m: int = 30
    source_temp_unit: str = "C"
    onboarding_dismissed: bool = False
    theme: str = "light"
    language: str = "en"

    def __post_init__(self):
        if not all(isinstance(key, str) and key for key in self.energy_sensor_ids):
            raise ValueError("Invalid energy sensor ID.")
        if len(set(self.energy_sensor_ids)) != len(self.energy_sensor_ids):
            raise ValueError("Duplicate energy sensor ID.")
        if (
            not _is_strict_number(self.tariff)
            or not math.isfinite(self.tariff)
            or not 0.0 <= self.tariff <= 100.0
        ):
            raise ValueError("Tariff must be between 0 and 100 RMB / kWh.")
        if (
            not _is_strict_number(self.overhead_watts)
            or not math.isfinite(self.overhead_watts)
            or not 0.0 <= self.overhead_watts <= 10000.0
        ):
            raise ValueError("Fixed overhead power must be between 0 and 10000 W.")
        if not isinstance(self.close_to_tray, bool):
            raise ValueError("Close-to-tray preference must be a boolean.")
        if not _is_strict_int(self.poll_interval_seconds) or not (
            1 <= self.poll_interval_seconds <= 10
        ):
            raise ValueError("Poll interval must be between 1 and 10 seconds.")
        if not _is_strict_int(self.ring_window_minutes) or self.ring_window_minutes not in (15, 60):
            raise ValueError("In-memory ring window must be 15 or 60 minutes.")
        if not _is_strict_int(self.retention_days_1m) or not (7 <= self.retention_days_1m <= 365):
            raise ValueError("1-minute retention must be between 7 and 365 days.")
        if not isinstance(self.source_temp_unit, str) or self.source_temp_unit not in ("C", "F"):
            raise ValueError("Source temperature unit must be 'C' or 'F'.")
        if not isinstance(self.onboarding_dismissed, bool):
            raise ValueError("Onboarding-dismissed preference must be a boolean.")
        if not isinstance(self.theme, str) or self.theme not in ("light", "dark"):
            raise ValueError("Theme must be 'light' or 'dark'.")
        if not isinstance(self.language, str) or self.language not in ("en", "zh_CN"):
            raise ValueError("Language must be 'en' or 'zh_CN'.")

    @property
    def signature(self) -> str:
        return json.dumps(
            [sorted(self.energy_sensor_ids), float(self.overhead_watts)], separators=(",", ":")
        )


@dataclass(frozen=True)
class SensorMeta:
    sensor_key: int
    category: str
    sensor_id: str
    ui_group: str
    label: str
    alias: str
    unit: str
    enabled: bool
    pinned: bool
    archived: bool
    first_seen_ts: int
    last_seen_ts: int

    @property
    def identity(self) -> tuple[str, str]:
        return (self.category, self.sensor_id)

    @property
    def display_name(self) -> str:
        return self.alias.strip() or self.label


@dataclass(frozen=True)
class RollupPoint:
    bucket_ts: int
    min_val: float
    max_val: float
    avg_val: float
    sample_count: int
    p95_val: float | None


@dataclass(frozen=True)
class PowerReading:
    timestamp: float
    watts: float
    components: dict[str, float]
    signature: str


@dataclass(frozen=True)
class DayTotal:
    day: date
    kwh: float
    recorded_seconds: float
    peak_watts: float


def day_bounds(day: date, zone: tzinfo | None = None) -> tuple[float, float]:
    # Resolve each local midnight separately so DST days can be 23 or 25 hours.
    return tuple(
        datetime.combine(day + timedelta(days=i), time.min, tzinfo=zone).astimezone(UTC).timestamp()
        for i in (0, 1)
    )


def clipped_energy(
    start: float, end: float, w0: float, w1: float, lower: float, upper: float
) -> tuple[float, float]:
    a, b = max(start, lower), min(end, upper)
    if b <= a or end <= start:
        return 0.0, 0.0
    left = w0 + (w1 - w0) * (a - start) / (end - start)
    right = w0 + (w1 - w0) * (b - start) / (end - start)
    return (left + right) / 2.0 * (b - a) / 3_600_000.0, b - a


def read_max_interval_seconds(conn: sqlite3.Connection) -> float:
    """Read the persisted midnight query bound with a safe fallback to recorded intervals."""
    row = conn.execute("SELECT value FROM settings WHERE key='meta'").fetchone()
    if row:
        try:
            meta = json.loads(row[0])
            if isinstance(meta, dict):
                val = meta.get("max_interval_seconds")
                if _is_strict_number(val) and math.isfinite(float(val)):
                    return max(MIN_INTERVAL_BOUND, float(val))
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    row = conn.execute("SELECT MAX(end - start) FROM power_intervals").fetchone()
    raw = row[0] if row else None
    if raw is not None and math.isfinite(float(raw)):
        return max(MIN_INTERVAL_BOUND, float(raw))
    return MIN_INTERVAL_BOUND


def resolve_rollup_tier(
    conn: sqlite3.Connection,
    sensor_keys: Sequence[int],
    start_ts: float,
    end_ts: float,
    preferred: str = "1m",
    *,
    end_inclusive: bool = False,
) -> str:
    """Choose between '1m' and '15m' rollups using O(log N) per-sensor primary-key seeks."""
    if preferred == "15m":
        return "15m"
    if not sensor_keys:
        return "1m"
    if (end_ts - start_ts) / 86400.0 > 14.0:
        return "15m"

    start_i = int(math.floor(start_ts))
    end_i = int(math.ceil(end_ts))
    end_op = "<=" if end_inclusive else "<"

    for key in sensor_keys:
        row = conn.execute(
            "SELECT bucket_ts FROM rollup_1m WHERE sensor_key = ? ORDER BY bucket_ts LIMIT 1",
            (key,),
        ).fetchone()
        if row is None:
            has_15m = conn.execute(
                f"SELECT 1 FROM rollup_15m WHERE sensor_key = ? AND bucket_ts >= ? "
                f"AND bucket_ts {end_op} ? LIMIT 1",
                (key, start_i, end_i),
            ).fetchone()
            if has_15m is not None:
                return "15m"
            continue

        earliest_1m = int(row[0])
        if start_i >= earliest_1m:
            continue

        # Any 15m bucket strictly before earliest_1m's 15m slot proves older history exists in 15m.
        earliest_15m_slot = (earliest_1m // 900) * 900
        upper_prior = min(end_i, earliest_15m_slot)
        if start_i < upper_prior:
            has_prior_15m = conn.execute(
                "SELECT 1 FROM rollup_15m WHERE sensor_key = ? AND bucket_ts >= ? "
                "AND bucket_ts < ? LIMIT 1",
                (key, start_i, upper_prior),
            ).fetchone()
            if has_prior_15m is not None:
                return "15m"

        # If earliest_1m fell mid-slot, check whether earlier minutes in that 15m slot were pruned.
        slot_in_range = earliest_15m_slot >= start_i and (
            earliest_15m_slot <= end_i if end_inclusive else earliest_15m_slot < end_i
        )
        if earliest_1m > earliest_15m_slot and slot_in_range:
            slot_row = conn.execute(
                "SELECT sample_count FROM rollup_15m WHERE sensor_key = ? AND bucket_ts = ?",
                (key, earliest_15m_slot),
            ).fetchone()
            if slot_row is not None:
                count_1m = conn.execute(
                    "SELECT COALESCE(SUM(sample_count), 0) FROM rollup_1m "
                    "WHERE sensor_key = ? AND bucket_ts >= ? AND bucket_ts < ?",
                    (key, earliest_15m_slot, earliest_15m_slot + 900),
                ).fetchone()[0]
                if int(slot_row[0]) > int(count_1m):
                    return "15m"
    return "1m"


def query_total_power_points(
    conn: sqlite3.Connection,
    start_ts: float,
    end_ts: float,
    preferred: str = "1m",
    *,
    end_inclusive: bool = False,
) -> tuple[str, list[RollupPoint]]:
    """Aggregate power_samples into aligned 1m or 15m RollupPoints via indexed PK range seek."""
    span_days = (end_ts - start_ts) / 86400.0
    tier = "15m" if (preferred == "15m" or span_days > 14.0) else "1m"
    bucket_size = 900 if tier == "15m" else 60
    end_op = "<=" if end_inclusive else "<"

    cursor = conn.execute(
        f"SELECT ts, watts FROM power_samples WHERE ts >= ? AND ts {end_op} ? ORDER BY ts",
        (float(start_ts), float(end_ts)),
    )

    points: list[RollupPoint] = []
    current_bucket: int | None = None
    bucket_vals: list[float] = []

    def _flush_bucket(bts: int, vals: list[float]):
        if not vals:
            return
        points.append(
            RollupPoint(
                bucket_ts=bts,
                min_val=min(vals),
                max_val=max(vals),
                avg_val=sum(vals) / len(vals),
                sample_count=len(vals),
                p95_val=percentile_r7(vals, 0.95) if tier == "1m" else None,
            )
        )

    for ts, watts in cursor:
        w = float(watts)
        if not math.isfinite(w):
            continue
        bts = (int(math.floor(float(ts))) // bucket_size) * bucket_size
        if current_bucket is None:
            current_bucket = bts
            bucket_vals = [w]
        elif bts == current_bucket:
            bucket_vals.append(w)
        else:
            _flush_bucket(current_bucket, bucket_vals)
            current_bucket = bts
            bucket_vals = [w]

    if current_bucket is not None:
        _flush_bucket(current_bucket, bucket_vals)
    return tier, points


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path, timeout=5)
        try:
            self._initialize()
        except Exception:
            self.db.close()
            raise
        self._daily_cache: OrderedDict[tuple[date, float, float], DayTotal] = OrderedDict()
        self._settings_cache: Settings | None = None
        self._sensors_cache: dict[tuple[str, str], SensorMeta] | None = None
        self._max_interval_cache: float | None = None
        self._cache_changes = self.db.total_changes

    @property
    def revision(self) -> int:
        return self.db.total_changes

    def _initialize(self):
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise ValueError(
                "This database was created by a newer version of Nonius. Please upgrade Nonius."
            )
        if version == 1:
            raise ValueError(
                "Legacy Powerlog v1 database detected at this path. Open Nonius with its "
                "default data directory to import legacy data safely without modifying Powerlog."
            )
        if version not in (0, SCHEMA_VERSION):
            raise ValueError(
                f"Unsupported database schema version ({version}); refusing to modify database."
            )

        # Validate any pre-existing tables BEFORE executing WAL/CREATE/PRAGMA user_version
        # so foreign or incompatible SQLite files are rejected without mutation.
        existing_tables = {
            row[0]
            for row in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
            ).fetchall()
            if not row[0].startswith("sqlite_")
        }
        if version == 0:
            unexpected = existing_tables - _EXPECTED_TABLE_COLUMNS.keys()
            if unexpected:
                raise ValueError(
                    "Incompatible SQLite database detected at this path "
                    f"(unexpected tables: {', '.join(sorted(unexpected))})."
                )
        for table, columns in _EXPECTED_TABLE_COLUMNS.items():
            if table in existing_tables:
                self.db.execute(f"SELECT {', '.join(columns)} FROM {table} LIMIT 0")

        self.db.executescript(f"""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            PRAGMA journal_size_limit=4194304;
            PRAGMA busy_timeout=5000;
            PRAGMA temp_store=MEMORY;
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sensors (
                sensor_key INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                sensor_id TEXT NOT NULL,
                ui_group TEXT NOT NULL,
                label TEXT NOT NULL,
                alias TEXT NOT NULL DEFAULT '',
                unit TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                pinned INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                first_seen_ts INTEGER NOT NULL,
                last_seen_ts INTEGER NOT NULL,
                UNIQUE(category, sensor_id)
            );
            CREATE TABLE IF NOT EXISTS rollup_1m (
                sensor_key INTEGER NOT NULL,
                bucket_ts INTEGER NOT NULL,
                min_val REAL NOT NULL,
                max_val REAL NOT NULL,
                sum_val REAL NOT NULL,
                sample_count INTEGER NOT NULL,
                p95_val REAL NOT NULL,
                PRIMARY KEY (sensor_key, bucket_ts)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS rollup_15m (
                sensor_key INTEGER NOT NULL,
                bucket_ts INTEGER NOT NULL,
                min_val REAL NOT NULL,
                max_val REAL NOT NULL,
                sum_val REAL NOT NULL,
                sample_count INTEGER NOT NULL,
                PRIMARY KEY (sensor_key, bucket_ts)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS power_samples (
                ts REAL PRIMARY KEY,
                watts REAL NOT NULL,
                components TEXT NOT NULL,
                signature TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS power_intervals (
                start REAL PRIMARY KEY,
                end REAL NOT NULL,
                w0 REAL NOT NULL,
                w1 REAL NOT NULL
            );
            PRAGMA user_version={SCHEMA_VERSION};
        """)
        for table, columns in _EXPECTED_TABLE_COLUMNS.items():
            self.db.execute(f"SELECT {', '.join(columns)} FROM {table} LIMIT 0")

    def close(self):
        try:
            self.db.execute("PRAGMA optimize")
        except sqlite3.Error:
            pass
        self.db.close()

    def db_size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total

    def _check_cache(self):
        if self._cache_changes != self.db.total_changes:
            self._daily_cache.clear()
            self._settings_cache = None
            self._sensors_cache = None
            self._max_interval_cache = None
            self._cache_changes = self.db.total_changes

    def load_settings(self) -> Settings:
        self._check_cache()
        if self._settings_cache is not None:
            return self._settings_cache
        row = self.db.execute("SELECT value FROM settings WHERE key='preferences'").fetchone()
        if not row:
            result = Settings()
        else:
            try:
                data = json.loads(row[0])
                if not isinstance(data, dict):
                    raise ValueError("Invalid preferences format.")
                raw_ids = data.get("energy_sensor_ids", data.get("sensor_ids", []))
                if not isinstance(raw_ids, list):
                    raise ValueError("Invalid energy sensor ID list.")
                raw_tariff = data.get("tariff", 0.6)
                raw_overhead = data.get("overhead_watts", 0.0)
                raw_tray = data.get("close_to_tray", True)
                raw_poll = data.get("poll_interval_seconds", 2)
                raw_ring = data.get("ring_window_minutes", 60)
                raw_ret = data.get("retention_days_1m", 30)
                raw_unit = data.get("source_temp_unit", "C")
                raw_onboard = data.get("onboarding_dismissed", False)
                raw_theme = data.get("theme", "light")
                raw_lang = data.get("language", "en")
                if not _is_strict_number(raw_tariff):
                    raise ValueError("Invalid tariff value.")
                if not _is_strict_number(raw_overhead):
                    raise ValueError("Invalid overhead_watts value.")
                if not isinstance(raw_tray, bool):
                    raise ValueError("Invalid close_to_tray value.")
                if not _is_strict_int(raw_poll):
                    raise ValueError("Invalid poll_interval_seconds value.")
                if not _is_strict_int(raw_ring):
                    raise ValueError("Invalid ring_window_minutes value.")
                if not _is_strict_int(raw_ret):
                    raise ValueError("Invalid retention_days_1m value.")
                if not isinstance(raw_unit, str):
                    raise ValueError("Invalid source_temp_unit value.")
                if not isinstance(raw_onboard, bool):
                    raise ValueError("Invalid onboarding_dismissed value.")
                if not isinstance(raw_theme, str) or raw_theme not in ("light", "dark"):
                    raise ValueError("Invalid theme value.")
                if not isinstance(raw_lang, str) or raw_lang not in ("en", "zh_CN"):
                    raise ValueError("Invalid language value.")
                cleaned = {
                    "energy_sensor_ids": tuple(raw_ids),
                    "tariff": float(raw_tariff),
                    "overhead_watts": float(raw_overhead),
                    "close_to_tray": raw_tray,
                    "poll_interval_seconds": raw_poll,
                    "ring_window_minutes": raw_ring,
                    "retention_days_1m": raw_ret,
                    "source_temp_unit": raw_unit,
                    "onboarding_dismissed": raw_onboard,
                    "theme": raw_theme,
                    "language": raw_lang,
                }
                result = Settings(**cleaned)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError(
                    f"Unable to read preferences; preserve the database and check settings ({exc})."
                ) from exc
        self._settings_cache = result
        return result

    def save_settings(self, settings: Settings):
        self._check_cache()
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO settings VALUES ('preferences', ?)",
                (json.dumps(asdict(settings)),),
            )
        self._settings_cache = settings
        self._cache_changes = self.db.total_changes

    def get_meta(self, key: str) -> dict | None:
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        try:
            data = json.loads(row[0])
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None

    def set_meta(self, key: str, value: dict):
        self._check_cache()
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO settings VALUES (?, ?)",
                (key, json.dumps(value)),
            )
        self._daily_cache.clear()
        self._settings_cache = None
        self._sensors_cache = None
        self._max_interval_cache = None
        self._cache_changes = self.db.total_changes

    def max_interval_seconds(self) -> float:
        self._check_cache()
        if self._max_interval_cache is not None:
            return self._max_interval_cache
        bound = read_max_interval_seconds(self.db)
        self._max_interval_cache = bound
        return bound

    def _update_max_interval_in_tx(self, elapsed: float, current_bound: float | None = None):
        current = current_bound if current_bound is not None else self.max_interval_seconds()
        if elapsed <= current:
            return
        meta = self.get_meta("meta") or {}
        existing = meta.get("max_interval_seconds")
        persisted = (
            float(existing)
            if _is_strict_number(existing) and math.isfinite(float(existing))
            else MIN_INTERVAL_BOUND
        )
        new_max = max(MIN_INTERVAL_BOUND, persisted, elapsed)
        if new_max > persisted or "max_interval_seconds" not in meta:
            meta["max_interval_seconds"] = new_max
            self.db.execute(
                "INSERT OR REPLACE INTO settings VALUES ('meta', ?)",
                (json.dumps(meta),),
            )
        self._max_interval_cache = new_max

    def load_sensors(self) -> dict[tuple[str, str], SensorMeta]:
        self._check_cache()
        if self._sensors_cache is not None:
            return dict(self._sensors_cache)
        rows = self.db.execute(
            "SELECT sensor_key, category, sensor_id, ui_group, label, alias, unit, "
            "enabled, pinned, archived, first_seen_ts, last_seen_ts "
            "FROM sensors ORDER BY sensor_key"
        ).fetchall()
        catalog: dict[tuple[str, str], SensorMeta] = {}
        for row in rows:
            meta = SensorMeta(
                sensor_key=row[0],
                category=row[1],
                sensor_id=row[2],
                ui_group=row[3],
                label=row[4],
                alias=row[5],
                unit=row[6],
                enabled=bool(row[7]),
                pinned=bool(row[8]),
                archived=bool(row[9]),
                first_seen_ts=row[10],
                last_seen_ts=row[11],
            )
            catalog[meta.identity] = meta
        self._sensors_cache = catalog
        return dict(catalog)

    def sensors_by_key(self) -> dict[int, SensorMeta]:
        return {meta.sensor_key: meta for meta in self.load_sensors().values()}

    def _upsert_sensors_in_tx(
        self,
        readings: list[SensorReading],
        now_ts: int,
    ) -> dict[tuple[str, str], SensorMeta]:
        catalog = self.load_sensors()
        pinned_per_group: dict[str, int] = {}
        for meta in catalog.values():
            if meta.pinned and not meta.archived:
                pinned_per_group[meta.ui_group] = pinned_per_group.get(meta.ui_group, 0) + 1

        # Returning archived sensors count toward their group's active pinned total immediately.
        unseen_order: list[SensorReading] = []
        seen_unseen: set[tuple[str, str]] = set()
        for reading in readings:
            ident = reading.identity
            existing = catalog.get(ident)
            if existing is None:
                if ident not in seen_unseen:
                    seen_unseen.add(ident)
                    unseen_order.append(reading)
            elif existing.archived and existing.pinned:
                pinned_per_group[reading.ui_group] = pinned_per_group.get(reading.ui_group, 0) + 1

        # Two-pass auto-pinning: prioritize DEFAULT_PINNED_IDS up to MAX_AUTO_PIN_PER_GROUP,
        # then fill sparse/unrecognized groups up to FALLBACK_AUTO_PIN_PER_GROUP.
        auto_pin_map: dict[tuple[str, str], bool] = {}
        for reading in unseen_order:
            if reading.sensor_id.upper() not in DEFAULT_PINNED_IDS:
                continue
            count = pinned_per_group.get(reading.ui_group, 0)
            if count < MAX_AUTO_PIN_PER_GROUP:
                auto_pin_map[reading.identity] = True
                pinned_per_group[reading.ui_group] = count + 1
            else:
                auto_pin_map[reading.identity] = False
        for reading in unseen_order:
            if reading.identity in auto_pin_map:
                continue
            count = pinned_per_group.get(reading.ui_group, 0)
            if count < FALLBACK_AUTO_PIN_PER_GROUP:
                auto_pin_map[reading.identity] = True
                pinned_per_group[reading.ui_group] = count + 1
            else:
                auto_pin_map[reading.identity] = False

        changed = False
        for reading in readings:
            ident = reading.identity
            existing = catalog.get(ident)
            if existing is None:
                auto_pin = auto_pin_map.get(ident, False)
                cur = self.db.execute(
                    "INSERT INTO sensors (category, sensor_id, ui_group, label, alias, unit, "
                    "enabled, pinned, archived, first_seen_ts, last_seen_ts) "
                    "VALUES (?, ?, ?, ?, '', ?, 1, ?, 0, ?, ?)",
                    (
                        reading.category,
                        reading.sensor_id,
                        reading.ui_group,
                        reading.label,
                        reading.unit,
                        1 if auto_pin else 0,
                        now_ts,
                        now_ts,
                    ),
                )
                catalog[ident] = SensorMeta(
                    sensor_key=int(cur.lastrowid),
                    category=reading.category,
                    sensor_id=reading.sensor_id,
                    ui_group=reading.ui_group,
                    label=reading.label,
                    alias="",
                    unit=reading.unit,
                    enabled=True,
                    pinned=auto_pin,
                    archived=False,
                    first_seen_ts=now_ts,
                    last_seen_ts=now_ts,
                )
                changed = True
            else:
                needs_update = (
                    existing.label != reading.label
                    or existing.unit != reading.unit
                    or existing.ui_group != reading.ui_group
                    or existing.archived
                    or now_ts > existing.last_seen_ts
                )
                if needs_update:
                    self.db.execute(
                        "UPDATE sensors SET label=?, unit=?, ui_group=?, archived=0, "
                        "last_seen_ts=? WHERE sensor_key=?",
                        (
                            reading.label,
                            reading.unit,
                            reading.ui_group,
                            max(now_ts, existing.last_seen_ts),
                            existing.sensor_key,
                        ),
                    )
                    catalog[ident] = SensorMeta(
                        sensor_key=existing.sensor_key,
                        category=existing.category,
                        sensor_id=existing.sensor_id,
                        ui_group=reading.ui_group,
                        label=reading.label,
                        alias=existing.alias,
                        unit=reading.unit,
                        enabled=existing.enabled,
                        pinned=existing.pinned,
                        archived=False,
                        first_seen_ts=existing.first_seen_ts,
                        last_seen_ts=max(now_ts, existing.last_seen_ts),
                    )
                    changed = True
        if changed:
            self._sensors_cache = catalog
        return catalog

    def upsert_sensors(
        self,
        readings: list[SensorReading],
        now_ts: int,
    ) -> dict[tuple[str, str], SensorMeta]:
        self._check_cache()
        with self.db:
            catalog = self._upsert_sensors_in_tx(readings, now_ts)
        self._cache_changes = self.db.total_changes
        return dict(catalog)

    def update_sensor_preferences(
        self,
        updates: list[tuple[int, bool, bool, str]],
    ):
        """Batch update (sensor_key, enabled, pinned, alias) in one transaction."""
        self._check_cache()
        with self.db:
            self.db.executemany(
                "UPDATE sensors SET enabled=?, pinned=?, alias=? WHERE sensor_key=?",
                [
                    (1 if en else 0, 1 if pin else 0, alias.strip(), key)
                    for key, en, pin, alias in updates
                ],
            )
        self._sensors_cache = None
        self._cache_changes = self.db.total_changes

    def mark_missing_archived(self, active_identities: set[tuple[str, str]], stale_before_ts: int):
        """Archive sensors absent since stale_before_ts without deleting historical rollups."""
        self._check_cache()
        catalog = self.load_sensors()
        to_archive = [
            meta.sensor_key
            for meta in catalog.values()
            if not meta.archived
            and meta.identity not in active_identities
            and meta.last_seen_ts < stale_before_ts
        ]
        if not to_archive:
            return
        with self.db:
            self.db.executemany(
                "UPDATE sensors SET archived=1 WHERE sensor_key=?",
                [(key,) for key in to_archive],
            )
        self._sensors_cache = None
        self._cache_changes = self.db.total_changes

    def flush_rollups(
        self,
        aggregates: list[MinuteAggregate],
        *,
        readings: list[SensorReading] | None = None,
        now_ts: int | None = None,
    ):
        """Write 1-minute buckets and atomically merge exact 15-minute rollups."""
        if not aggregates and not readings:
            return
        self._check_cache()
        stamp = int(now_ts if now_ts is not None else datetime.now(UTC).timestamp())
        with self.db:
            catalog = (
                self._upsert_sensors_in_tx(readings, stamp) if readings else self.load_sensors()
            )
            rows_1m: list[tuple[int, int, float, float, float, int, float]] = []
            rows_15m: list[tuple[int, int, float, float, float, int]] = []
            for agg in aggregates:
                meta = catalog.get(agg.identity)
                if meta is None or not meta.enabled:
                    continue
                rows_1m.append(
                    (
                        meta.sensor_key,
                        agg.bucket_ts,
                        agg.min_val,
                        agg.max_val,
                        agg.sum_val,
                        agg.sample_count,
                        agg.p95_val,
                    )
                )
                bucket_15m = (agg.bucket_ts // 900) * 900
                rows_15m.append(
                    (
                        meta.sensor_key,
                        bucket_15m,
                        agg.min_val,
                        agg.max_val,
                        agg.sum_val,
                        agg.sample_count,
                    )
                )
            if rows_1m:
                self.db.executemany(
                    "INSERT INTO rollup_1m "
                    "(sensor_key, bucket_ts, min_val, max_val, sum_val, sample_count, p95_val) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(sensor_key, bucket_ts) DO UPDATE SET "
                    "min_val = MIN(rollup_1m.min_val, excluded.min_val), "
                    "max_val = MAX(rollup_1m.max_val, excluded.max_val), "
                    "sum_val = rollup_1m.sum_val + excluded.sum_val, "
                    "sample_count = rollup_1m.sample_count + excluded.sample_count, "
                    "p95_val = MAX(rollup_1m.p95_val, excluded.p95_val)",
                    rows_1m,
                )
                self.db.executemany(
                    "INSERT INTO rollup_15m "
                    "(sensor_key, bucket_ts, min_val, max_val, sum_val, sample_count) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(sensor_key, bucket_ts) DO UPDATE SET "
                    "min_val = MIN(rollup_15m.min_val, excluded.min_val), "
                    "max_val = MAX(rollup_15m.max_val, excluded.max_val), "
                    "sum_val = rollup_15m.sum_val + excluded.sum_val, "
                    "sample_count = rollup_15m.sample_count + excluded.sample_count",
                    rows_15m,
                )
        self._cache_changes = self.db.total_changes

    def append_power(self, current: PowerReading, previous: PowerReading | None):
        self._check_cache()
        elapsed = current.timestamp - previous.timestamp if previous is not None else 0.0
        linked = (
            previous is not None
            and current.signature == previous.signature
            and 0.0 < elapsed <= MAX_GAP_SECONDS
        )
        current_max_interval = self.max_interval_seconds() if linked else MIN_INTERVAL_BOUND
        with self.db:
            latest = self.db.execute("SELECT MAX(ts) FROM power_samples").fetchone()[0]
            if latest is not None and current.timestamp <= latest:
                raise SourceError(
                    "System clock moved backward relative to recorded samples; "
                    "energy integration paused to prevent double counting."
                )
            self.db.execute(
                "INSERT INTO power_samples VALUES (?, ?, ?, ?)",
                (
                    current.timestamp,
                    current.watts,
                    json.dumps(current.components),
                    current.signature,
                ),
            )
            if linked:
                assert previous is not None
                self.db.execute(
                    "INSERT INTO power_intervals VALUES (?, ?, ?, ?)",
                    (
                        previous.timestamp,
                        current.timestamp,
                        previous.watts,
                        current.watts,
                    ),
                )
                self._update_max_interval_in_tx(elapsed, current_bound=current_max_interval)
        start = previous.timestamp if linked and previous is not None else current.timestamp
        for key in list(self._daily_cache):
            _, lower, upper = key
            if start < upper and current.timestamp >= lower:
                del self._daily_cache[key]
        self._cache_changes = self.db.total_changes

    def prune_old_rollups(self, now_ts: int, retention_days: int | None = None) -> int:
        """Delete 1-minute rollups older than retention_days using primary-key range deletes."""
        self._check_cache()
        days = (
            retention_days if retention_days is not None else self.load_settings().retention_days_1m
        )
        cutoff = int(now_ts) - max(1, days) * 86400
        sensor_keys = [
            row[0] for row in self.db.execute("SELECT sensor_key FROM sensors").fetchall()
        ]
        if not sensor_keys:
            return 0
        deleted = 0
        with self.db:
            for key in sensor_keys:
                cur = self.db.execute(
                    "DELETE FROM rollup_1m WHERE sensor_key = ? AND bucket_ts < ?",
                    (key, cutoff),
                )
                deleted += cur.rowcount if cur.rowcount > 0 else 0
        self._cache_changes = self.db.total_changes
        return deleted

    def daily(self, day: date, zone: tzinfo | None = None) -> DayTotal:
        lower, upper = day_bounds(day, zone)
        self._check_cache()
        key = (day, lower, upper)
        if key in self._daily_cache:
            self._daily_cache.move_to_end(key)
            return self._daily_cache[key]
        bound = self.max_interval_seconds()
        rows = self.db.execute(
            "SELECT start, end, w0, w1 FROM power_intervals WHERE start >= ? AND start < ?",
            (lower - bound, upper),
        )
        kwh, seconds = 0.0, 0.0
        for start, end, w0, w1 in rows:
            energy, elapsed = clipped_energy(start, end, w0, w1, lower, upper)
            kwh += energy
            seconds += elapsed
        peak = self.db.execute(
            "SELECT MAX(watts) FROM power_samples WHERE ts >= ? AND ts < ?",
            (lower, upper),
        ).fetchone()[0]
        result = DayTotal(day, kwh, seconds, float(peak or 0.0))
        self._daily_cache[key] = result
        if len(self._daily_cache) > 128:
            self._daily_cache.popitem(last=False)
        return result

    def days(self, end: date, count: int, zone: tzinfo | None = None) -> list[DayTotal]:
        return [self.daily(end - timedelta(days=i), zone) for i in reversed(range(count))]

    def power_points(self, day: date, zone: tzinfo | None = None) -> list[tuple[float, float]]:
        lower, upper = day_bounds(day, zone)
        return self.db.execute(
            "SELECT ts, watts FROM power_samples WHERE ts >= ? AND ts < ? ORDER BY ts",
            (lower, upper),
        ).fetchall()

    def power_intervals(self, day: date, zone: tzinfo | None = None) -> list[tuple[float, float]]:
        lower, upper = day_bounds(day, zone)
        bound = self.max_interval_seconds()
        return [
            (start, end)
            for start, end in self.db.execute(
                "SELECT start, end FROM power_intervals "
                "WHERE start >= ? AND start < ? ORDER BY start",
                (lower - bound, upper),
            )
            if end > lower
        ]

    def power_range(self, start_ts: float, end_ts: float) -> list[tuple[float, float]]:
        return self.db.execute(
            "SELECT ts, watts FROM power_samples WHERE ts >= ? AND ts <= ? ORDER BY ts",
            (start_ts, end_ts),
        ).fetchall()

    def query_total_power(
        self,
        start_ts: float,
        end_ts: float,
        preferred: str = "1m",
        *,
        end_inclusive: bool = False,
    ) -> tuple[str, list[RollupPoint]]:
        """Query combined Total Power (Model) rollups directly from indexed power_samples."""
        return query_total_power_points(
            self.db,
            start_ts,
            end_ts,
            preferred,
            end_inclusive=end_inclusive,
        )

    def resolve_rollup_tier(
        self,
        sensor_keys: Sequence[int],
        start_ts: float,
        end_ts: float,
        preferred: str = "1m",
        *,
        end_inclusive: bool = False,
    ) -> str:
        return resolve_rollup_tier(
            self.db,
            sensor_keys,
            start_ts,
            end_ts,
            preferred,
            end_inclusive=end_inclusive,
        )

    def query_rollups(
        self,
        sensor_keys: list[int],
        start_ts: float,
        end_ts: float,
        *,
        prefer_15m: bool = False,
        end_inclusive: bool = False,
    ) -> tuple[str, dict[int, list[RollupPoint]]]:
        """Query multi-sensor rollups using clustered (sensor_key, bucket_ts) primary keys."""
        preferred = "15m" if prefer_15m else "1m"
        if not sensor_keys:
            return preferred, {}
        tier = self.resolve_rollup_tier(
            sensor_keys,
            start_ts,
            end_ts,
            preferred,
            end_inclusive=end_inclusive,
        )
        result: dict[int, list[RollupPoint]] = {}
        start_i, end_i = int(math.floor(start_ts)), int(math.ceil(end_ts))
        end_op = "<=" if end_inclusive else "<"

        if tier == "15m":
            for key in sensor_keys:
                rows = self.db.execute(
                    "SELECT bucket_ts, min_val, max_val, sum_val, sample_count "
                    "FROM rollup_15m "
                    f"WHERE sensor_key = ? AND bucket_ts >= ? AND bucket_ts {end_op} ? "
                    "ORDER BY bucket_ts",
                    (key, start_i, end_i),
                ).fetchall()
                result[key] = [
                    RollupPoint(
                        bucket_ts=r[0],
                        min_val=r[1],
                        max_val=r[2],
                        avg_val=r[3] / max(1, r[4]),
                        sample_count=r[4],
                        p95_val=None,
                    )
                    for r in rows
                ]
            return "15m", result

        for key in sensor_keys:
            rows = self.db.execute(
                "SELECT bucket_ts, min_val, max_val, sum_val, sample_count, p95_val "
                "FROM rollup_1m "
                f"WHERE sensor_key = ? AND bucket_ts >= ? AND bucket_ts {end_op} ? "
                "ORDER BY bucket_ts",
                (key, start_i, end_i),
            ).fetchall()
            result[key] = [
                RollupPoint(
                    bucket_ts=r[0],
                    min_val=r[1],
                    max_val=r[2],
                    avg_val=r[3] / max(1, r[4]),
                    sample_count=r[4],
                    p95_val=r[5],
                )
                for r in rows
            ]
        return "1m", result

    def day_peak_temps(
        self,
        days: Sequence[date],
        *,
        zone: tzinfo | None = None,
    ) -> dict[date, float | None]:
        """Compute peak recorded temperature per day in a batched primary-key range query."""
        if not days:
            return {}
        unique_days = list(dict.fromkeys(days))
        result: dict[date, float | None] = {d: None for d in unique_days}
        temp_keys = [
            meta.sensor_key for meta in self.load_sensors().values() if meta.ui_group == "thermals"
        ]
        if not temp_keys:
            return result

        bounds = [(d, *day_bounds(d, zone)) for d in unique_days]
        bounds.sort(key=lambda item: item[1])
        starts = [item[1] for item in bounds]
        min_lower = int(math.floor(bounds[0][1]))
        max_upper = int(math.ceil(max(item[2] for item in bounds)))

        for offset in range(0, len(temp_keys), 500):
            chunk = temp_keys[offset : offset + 500]
            placeholders = ",".join("?" for _ in chunk)
            cursor = self.db.execute(
                f"SELECT bucket_ts, max_val FROM rollup_15m "
                f"WHERE sensor_key IN ({placeholders}) AND bucket_ts >= ? AND bucket_ts < ?",
                (*chunk, min_lower, max_upper),
            )
            for bts, val in cursor:
                idx = bisect_right(starts, bts) - 1
                if idx < 0:
                    continue
                day, lower, upper = bounds[idx]
                if lower <= bts < upper:
                    fval = float(val)
                    prev = result[day]
                    if prev is None or fval > prev:
                        result[day] = fval
        return result

    def day_peak_temp(self, day: date, zone: tzinfo | None = None) -> float | None:
        return self.day_peak_temps([day], zone=zone).get(day)


class PowerRecorder:
    """Integrates selected power sensors into exact piecewise-linear kWh intervals."""

    def __init__(self, store: Store):
        self.store = store
        self.previous: PowerReading | None = None

    def break_chain(self):
        self.previous = None

    def record(self, readings: list[SensorReading], at: datetime) -> PowerReading:
        settings = self.store.load_settings()
        if not settings.energy_sensor_ids:
            self.break_chain()
            raise SourceError("Select power sensors in Sensors to track daily energy (kWh).")
        available = {r.sensor_id: r for r in readings if r.category == "pwr"}
        missing = set(settings.energy_sensor_ids) - available.keys()
        if missing:
            self.break_chain()
            raise SourceError(
                "Selected energy sensor(s) currently unavailable: " + ", ".join(sorted(missing))
            )
        if at.tzinfo is None:
            self.break_chain()
            raise ValueError("Sample timestamp must be timezone-aware.")
        components = {key: available[key].value for key in settings.energy_sensor_ids}
        if settings.overhead_watts:
            components["__overhead__"] = settings.overhead_watts
        if any(not math.isfinite(w) or w < 0.0 for w in components.values()):
            self.break_chain()
            raise SourceError("Invalid power sensor reading; interval not accumulated.")
        total = sum(components.values())
        if not math.isfinite(total):
            self.break_chain()
            raise SourceError("Invalid combined power total; interval not accumulated.")
        current = PowerReading(at.timestamp(), total, components, settings.signature)
        if self.previous and current.timestamp <= self.previous.timestamp:
            self.break_chain()
            raise SourceError("System clock moved backward; interval not accumulated.")
        try:
            self.store.append_power(current, self.previous)
        except (sqlite3.Error, SourceError):
            self.break_chain()
            raise
        self.previous = current
        return current
