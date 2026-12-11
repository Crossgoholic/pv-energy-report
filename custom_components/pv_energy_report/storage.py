"""SQLite persistence layer for PV Energy Report."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import date, datetime
from pathlib import Path

from .const import IMPORT_MODE_FILL_GAPS, IMPORT_MODE_OVERWRITE
from .engine import coarse_period_bounds
from .importers import ParsedGoeSession
from .models import (
    CoarseRecord,
    DiagnosticWarning,
    IntervalRecord,
    StartingBalance,
    TariffPeriod,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS intervals (
    slot_start TEXT PRIMARY KEY,
    pv_production_kwh REAL NOT NULL DEFAULT 0.0,
    grid_import_kwh REAL NOT NULL DEFAULT 0.0,
    grid_export_kwh REAL NOT NULL DEFAULT 0.0,
    battery_charge_kwh REAL NOT NULL DEFAULT 0.0,
    battery_discharge_kwh REAL NOT NULL DEFAULT 0.0,
    direct_house_consumption_kwh REAL,
    consumers_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS coarse_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    period_start TEXT NOT NULL,
    granularity TEXT NOT NULL,
    consumer_key TEXT NOT NULL,
    total_kwh REAL NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    pv_kwh REAL,
    grid_import_kwh REAL,
    grid_export_kwh REAL,
    battery_discharge_kwh REAL,
    UNIQUE(period_start, granularity, consumer_key, source)
);

CREATE TABLE IF NOT EXISTS imported_goe_sessions (
    session_id TEXT PRIMARY KEY,
    start_time TEXT NOT NULL,
    stop_time TEXT NOT NULL,
    kwh REAL NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tariffs (
    valid_from TEXT PRIMARY KEY,
    import_price_eur REAL NOT NULL,
    feedin_price_eur REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS starting_balances (
    category_key TEXT PRIMARY KEY,
    total_kwh REAL NOT NULL DEFAULT 0.0,
    pv_kwh REAL NOT NULL DEFAULT 0.0,
    import_savings_eur REAL NOT NULL DEFAULT 0.0,
    feedin_revenue_eur REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS sensor_cursors (
    entity_id TEXT PRIMARY KEY,
    last_state REAL,
    last_updated TEXT,
    last_power_w REAL
);

CREATE TABLE IF NOT EXISTS warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    code TEXT NOT NULL,
    message TEXT NOT NULL
);
"""


class ReportStorage:
    """Thread-safe SQLite storage for 15-minute buckets, tariffs, and imports."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def add_interval_delta(
        self,
        slot_start: datetime,
        field_name: str,
        delta_kwh: float,
        is_consumer: bool = False,
        overwrite: bool = False,
    ) -> None:
        """Add (or overwrite) energy for a single 15-minute slot."""
        slot_key = slot_start.isoformat()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM intervals WHERE slot_start = ?", (slot_key,)
            ).fetchone()
            if row is None:
                consumers: dict[str, float] = {}
                if is_consumer:
                    consumers[field_name] = delta_kwh
                conn.execute(
                    """
                    INSERT INTO intervals (
                        slot_start, pv_production_kwh, grid_import_kwh, grid_export_kwh,
                        battery_charge_kwh, battery_discharge_kwh,
                        direct_house_consumption_kwh, consumers_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        slot_key,
                        delta_kwh if not is_consumer and field_name == "pv_production_kwh" else 0.0,
                        delta_kwh if not is_consumer and field_name == "grid_import_kwh" else 0.0,
                        delta_kwh if not is_consumer and field_name == "grid_export_kwh" else 0.0,
                        delta_kwh if not is_consumer and field_name == "battery_charge_kwh" else 0.0,
                        delta_kwh if not is_consumer and field_name == "battery_discharge_kwh" else 0.0,
                        delta_kwh if not is_consumer and field_name == "direct_house_consumption_kwh" else None,
                        json.dumps(consumers),
                    ),
                )
                return

            if is_consumer:
                consumers = json.loads(row["consumers_json"] or "{}")
                prev = consumers.get(field_name, 0.0)
                consumers[field_name] = delta_kwh if overwrite else (prev + delta_kwh)
                conn.execute(
                    "UPDATE intervals SET consumers_json = ? WHERE slot_start = ?",
                    (json.dumps(consumers), slot_key),
                )
            else:
                prev = row[field_name]
                new_val = delta_kwh if (overwrite or prev is None) else (prev + delta_kwh)
                conn.execute(
                    f"UPDATE intervals SET {field_name} = ? WHERE slot_start = ?",  # noqa: S608
                    (new_val, slot_key),
                )

    def get_all_intervals(self) -> list[IntervalRecord]:
        """Load all 15-minute intervals sorted chronologically."""
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM intervals ORDER BY slot_start ASC").fetchall()
        return [
            IntervalRecord(
                slot_start=datetime.fromisoformat(row["slot_start"]),
                pv_production_kwh=row["pv_production_kwh"],
                grid_import_kwh=row["grid_import_kwh"],
                grid_export_kwh=row["grid_export_kwh"],
                battery_charge_kwh=row["battery_charge_kwh"],
                battery_discharge_kwh=row["battery_discharge_kwh"],
                direct_house_consumption_kwh=row["direct_house_consumption_kwh"],
                consumer_kwh=json.loads(row["consumers_json"] or "{}"),
            )
            for row in rows
        ]

    def apply_goe_sessions(
        self,
        sessions: list[ParsedGoeSession],
        mode: str = IMPORT_MODE_FILL_GAPS,
        consumer_key: str = "ev",
    ) -> dict[str, int | float]:
        """Import parsed go-e sessions with Session-ID deduplication and fill/overwrite mode."""
        if not sessions:
            return {"imported": 0, "skipped_duplicates": 0, "kwh_added": 0.0}

        now_iso = datetime.now().isoformat()
        imported = 0
        skipped_duplicates = 0
        kwh_added = 0.0

        with self._lock, self._connect() as conn:
            if mode == IMPORT_MODE_OVERWRITE:
                min_start = min(s.start_time for s in sessions).isoformat()
                max_end = max(s.stop_time for s in sessions).isoformat()
                # Clear existing EV values in slots overlapped by the uploaded sessions
                all_slots = sorted({slot for s in sessions for slot in s.slot_allocations})
                for slot in all_slots:
                    slot_key = slot.isoformat()
                    row = conn.execute(
                        "SELECT consumers_json FROM intervals WHERE slot_start = ?",
                        (slot_key,),
                    ).fetchone()
                    if row is not None:
                        consumers = json.loads(row["consumers_json"] or "{}")
                        if consumer_key in consumers:
                            consumers.pop(consumer_key)
                            conn.execute(
                                "UPDATE intervals SET consumers_json = ? WHERE slot_start = ?",
                                (json.dumps(consumers), slot_key),
                            )
                conn.execute(
                    "DELETE FROM imported_goe_sessions WHERE start_time >= ? AND stop_time <= ?",
                    (min_start, max_end),
                )

            existing_ids = {
                row["session_id"]
                for row in conn.execute("SELECT session_id FROM imported_goe_sessions").fetchall()
            }

            for sess in sessions:
                if sess.session_id in existing_ids:
                    skipped_duplicates += 1
                    continue

                sess_written_kwh = 0.0
                for slot, slot_kwh in sess.slot_allocations.items():
                    slot_key = slot.isoformat()
                    row = conn.execute(
                        "SELECT consumers_json FROM intervals WHERE slot_start = ?",
                        (slot_key,),
                    ).fetchone()
                    if row is None:
                        consumers = {consumer_key: slot_kwh}
                        conn.execute(
                            "INSERT INTO intervals (slot_start, consumers_json) VALUES (?, ?)",
                            (slot_key, json.dumps(consumers)),
                        )
                        sess_written_kwh += slot_kwh
                    else:
                        consumers = json.loads(row["consumers_json"] or "{}")
                        if mode == IMPORT_MODE_FILL_GAPS and consumers.get(consumer_key, 0.0) > 0:
                            continue
                        consumers[consumer_key] = consumers.get(consumer_key, 0.0) + slot_kwh
                        conn.execute(
                            "UPDATE intervals SET consumers_json = ? WHERE slot_start = ?",
                            (json.dumps(consumers), slot_key),
                        )
                        sess_written_kwh += slot_kwh

                conn.execute(
                    """
                    INSERT OR REPLACE INTO imported_goe_sessions
                    (session_id, start_time, stop_time, kwh, imported_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        sess.session_id,
                        sess.start_time.isoformat(),
                        sess.stop_time.isoformat(),
                        sess.kwh,
                        now_iso,
                    ),
                )
                existing_ids.add(sess.session_id)
                imported += 1
                kwh_added += sess_written_kwh

        return {
            "imported": imported,
            "skipped_duplicates": skipped_duplicates,
            "kwh_added": round(kwh_added, 3),
        }

    def save_coarse_records(
        self,
        records: list[CoarseRecord],
        mode: str = IMPORT_MODE_FILL_GAPS,
    ) -> dict[str, int | float]:
        """Persist coarse (hour/day/month) records with fill_gaps or overwrite semantics."""
        written = 0
        skipped = 0
        kwh_added = 0.0

        with self._lock, self._connect() as conn:
            for rec in records:
                p_start, p_end = coarse_period_bounds(rec.period_start, rec.granularity)
                existing = conn.execute(
                    """
                    SELECT id FROM coarse_records
                    WHERE period_start = ? AND granularity = ? AND consumer_key = ?
                    """,
                    (p_start.isoformat(), rec.granularity, rec.consumer_key),
                ).fetchone()

                if mode == IMPORT_MODE_FILL_GAPS:
                    if existing is not None:
                        skipped += 1
                        continue
                    # Also skip if 15-min slots already have nonzero values for this consumer
                    if rec.consumer_key != "house_balance":
                        slot_rows = conn.execute(
                            """
                            SELECT consumers_json FROM intervals
                            WHERE slot_start >= ? AND slot_start < ?
                            """,
                            (p_start.isoformat(), p_end.isoformat()),
                        ).fetchall()
                        has_existing_slots = any(
                            json.loads(r["consumers_json"] or "{}").get(rec.consumer_key, 0.0) > 0
                            for r in slot_rows
                        )
                        if has_existing_slots:
                            skipped += 1
                            continue
                else:
                    # Overwrite: clear prior coarse records and 15-min consumer entries in range
                    conn.execute(
                        """
                        DELETE FROM coarse_records
                        WHERE period_start = ? AND granularity = ? AND consumer_key = ?
                        """,
                        (p_start.isoformat(), rec.granularity, rec.consumer_key),
                    )
                    if rec.consumer_key != "house_balance":
                        slot_rows = conn.execute(
                            """
                            SELECT slot_start, consumers_json FROM intervals
                            WHERE slot_start >= ? AND slot_start < ?
                            """,
                            (p_start.isoformat(), p_end.isoformat()),
                        ).fetchall()
                        for s_row in slot_rows:
                            consumers = json.loads(s_row["consumers_json"] or "{}")
                            if rec.consumer_key in consumers:
                                consumers.pop(rec.consumer_key)
                                conn.execute(
                                    "UPDATE intervals SET consumers_json = ? WHERE slot_start = ?",
                                    (json.dumps(consumers), s_row["slot_start"]),
                                )

                conn.execute(
                    """
                    INSERT OR REPLACE INTO coarse_records (
                        period_start, granularity, consumer_key, total_kwh, source,
                        pv_kwh, grid_import_kwh, grid_export_kwh, battery_discharge_kwh
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        p_start.isoformat(),
                        rec.granularity,
                        rec.consumer_key,
                        rec.total_kwh,
                        rec.source,
                        rec.pv_kwh,
                        rec.grid_import_kwh,
                        rec.grid_export_kwh,
                        rec.battery_discharge_kwh,
                    ),
                )
                written += 1
                kwh_added += rec.total_kwh

        return {"imported": written, "skipped": skipped, "kwh_added": round(kwh_added, 3)}

    def get_coarse_records(self) -> list[CoarseRecord]:
        """Return all stored coarse records."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM coarse_records ORDER BY period_start ASC"
            ).fetchall()
        return [
            CoarseRecord(
                period_start=datetime.fromisoformat(row["period_start"]),
                granularity=row["granularity"],
                consumer_key=row["consumer_key"],
                total_kwh=row["total_kwh"],
                source=row["source"],
                pv_kwh=row["pv_kwh"],
                grid_import_kwh=row["grid_import_kwh"],
                grid_export_kwh=row["grid_export_kwh"],
                battery_discharge_kwh=row["battery_discharge_kwh"],
            )
            for row in rows
        ]

    def get_tariffs(self) -> list[TariffPeriod]:
        """Return configured tariff periods sorted by valid_from."""
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM tariffs ORDER BY valid_from ASC").fetchall()
        return [
            TariffPeriod(
                valid_from=date.fromisoformat(row["valid_from"]),
                import_price_eur=row["import_price_eur"],
                feedin_price_eur=row["feedin_price_eur"],
            )
            for row in rows
        ]

    def replace_tariffs(self, tariffs: list[TariffPeriod]) -> None:
        """Replace all configured tariff periods."""
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM tariffs")
            for t in tariffs:
                conn.execute(
                    "INSERT INTO tariffs (valid_from, import_price_eur, feedin_price_eur) VALUES (?, ?, ?)",
                    (t.valid_from.isoformat(), t.import_price_eur, t.feedin_price_eur),
                )

    def ensure_default_tariff(self, default_tariff: TariffPeriod) -> None:
        """Insert an initial tariff period if none exist yet."""
        with self._lock, self._connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM tariffs").fetchone()[0]
            if count == 0:
                conn.execute(
                    "INSERT INTO tariffs (valid_from, import_price_eur, feedin_price_eur) VALUES (?, ?, ?)",
                    (
                        default_tariff.valid_from.isoformat(),
                        default_tariff.import_price_eur,
                        default_tariff.feedin_price_eur,
                    ),
                )

    def get_starting_balances(self) -> list[StartingBalance]:
        """Return all configured baseline starting balances."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM starting_balances ORDER BY category_key ASC"
            ).fetchall()
        return [
            StartingBalance(
                category_key=row["category_key"],
                total_kwh=row["total_kwh"],
                pv_kwh=row["pv_kwh"],
                import_savings_eur=row["import_savings_eur"],
                feedin_revenue_eur=row["feedin_revenue_eur"],
            )
            for row in rows
        ]

    def replace_starting_balances(self, balances: list[StartingBalance]) -> None:
        """Replace all baseline starting balances."""
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM starting_balances")
            for sb in balances:
                conn.execute(
                    """
                    INSERT INTO starting_balances
                    (category_key, total_kwh, pv_kwh, import_savings_eur, feedin_revenue_eur)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        sb.category_key,
                        sb.total_kwh,
                        sb.pv_kwh,
                        sb.import_savings_eur,
                        sb.feedin_revenue_eur,
                    ),
                )

    def get_sensor_cursor(self, entity_id: str) -> tuple[float | None, datetime | None, float | None]:
        """Return (last_state, last_updated, last_power_w) for an entity."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sensor_cursors WHERE entity_id = ?", (entity_id,)
            ).fetchone()
        if row is None:
            return None, None, None
        dt = datetime.fromisoformat(row["last_updated"]) if row["last_updated"] else None
        return row["last_state"], dt, row["last_power_w"]

    def set_sensor_cursor(
        self,
        entity_id: str,
        last_state: float | None,
        last_updated: datetime,
        last_power_w: float | None = None,
    ) -> None:
        """Persist the latest reading cursor for an entity."""
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO sensor_cursors (entity_id, last_state, last_updated, last_power_w)
                VALUES (?, ?, ?, ?)
                """,
                (entity_id, last_state, last_updated.isoformat(), last_power_w),
            )

    def add_warning(self, warning: DiagnosticWarning) -> None:
        """Record a diagnostic warning (keeps latest 200 entries)."""
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO warnings (timestamp, code, message) VALUES (?, ?, ?)",
                (warning.timestamp, warning.code, warning.message),
            )
            conn.execute(
                """
                DELETE FROM warnings
                WHERE id NOT IN (SELECT id FROM warnings ORDER BY id DESC LIMIT 200)
                """
            )

    def get_warnings(self, limit: int = 50) -> list[DiagnosticWarning]:
        """Return most recent diagnostic warnings."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT timestamp, code, message FROM warnings ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            DiagnosticWarning(
                timestamp=row["timestamp"],
                code=row["code"],
                message=row["message"],
            )
            for row in rows
        ]
