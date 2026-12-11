"""CSV and manual data importers for go-e, FEMS, and Bosch HomeCom."""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .const import GRANULARITY_DAY, GRANULARITY_HOUR, GRANULARITY_MONTH
from .engine import split_delta_across_slots
from .models import CoarseRecord


@dataclass(slots=True)
class ParsedGoeSession:
    """Single charging session parsed from go-e Charging Session Export Portal CSV."""

    session_id: str
    start_time: datetime
    stop_time: datetime
    kwh: float
    slot_allocations: dict[datetime, float] = field(default_factory=dict)


@dataclass(slots=True)
class GoeCsvParseResult:
    """Result of parsing a go-e Charging Session Export Portal CSV."""

    sessions: list[ParsedGoeSession]
    total_kwh: float
    skipped_rows: int
    errors: list[str]


@dataclass(slots=True)
class GenericCsvParseResult:
    """Result of parsing a generic daily/monthly/hourly CSV."""

    records: list[CoarseRecord]
    total_kwh: float
    skipped_rows: int
    errors: list[str]


def _detect_delimiter(sample: str) -> str:
    """Detect CSV delimiter among semicolon, comma, and tab."""
    first_line = sample.splitlines()[0] if sample.splitlines() else sample
    counts = {sep: first_line.count(sep) for sep in (";", ",", "\t")}
    best = max(counts, key=lambda k: counts[k])
    return best if counts[best] > 0 else ";"


def _parse_float(raw: str) -> float | None:
    """Parse float supporting both German (1.234,56 / 12,34) and English (12.34) numbers."""
    text = raw.strip().replace("\xa0", "").replace(" ", "")
    if not text:
        return None
    # Strip unit suffixes like "kWh" or "Wh"
    for suffix in ("kWh", "kwh", "KWH", "Wh", "wh"):
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _parse_datetime(raw: str) -> datetime | None:
    """Parse common ISO, German, and go-e portal datetime strings as naive local time."""
    text = raw.strip()
    if not text:
        return None
    # Strip trailing timezone Z or +HH:MM for consistent naive local storage
    if text.endswith("Z"):
        text = text[:-1]
    if "+" in text[10:]:
        text = text[: text.rfind("+")]
    elif len(text) > 19 and text[19] == "-":
        text = text[:19]

    formats = (
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%Y %H:%M",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%Y-%m-%d",
        "%d.%m.%Y",
    )
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _find_column(headers: list[str], candidates: tuple[str, ...]) -> int | None:
    """Find column index matching any candidate header substring/exact match."""
    normalized = [h.strip().lower().lstrip("\ufeff") for h in headers]
    for cand in candidates:
        for idx, col in enumerate(normalized):
            if col == cand:
                return idx
    for cand in candidates:
        for idx, col in enumerate(normalized):
            if cand in col:
                return idx
    return None


def parse_goe_csv(csv_text: str) -> GoeCsvParseResult:
    """Parse a CSV exported from the go-e Charging Session Export Portal."""
    cleaned = csv_text.lstrip("\ufeff").strip()
    if not cleaned:
        return GoeCsvParseResult([], 0.0, 0, ["Leere CSV-Datei."])

    delimiter = _detect_delimiter(cleaned)
    reader = csv.reader(io.StringIO(cleaned), delimiter=delimiter)
    rows = list(reader)
    if len(rows) < 2:
        return GoeCsvParseResult([], 0.0, 0, ["CSV enthält keine Datenzeilen."])

    headers = rows[0]
    col_id = _find_column(
        headers,
        ("session id", "session_id", "session number", "sitzungs-id", "sitzungsnummer", "id"),
    )
    col_start = _find_column(
        headers,
        ("start time", "start_time", "startzeit", "beginn", "started", "start"),
    )
    col_stop = _find_column(
        headers,
        ("stop time", "stop_time", "end time", "end_time", "endzeit", "ende", "stopped", "stop"),
    )
    col_energy = _find_column(
        headers,
        (
            "total energy",
            "charged energy",
            "energy (kwh)",
            "energy",
            "geladen",
            "energie",
            "kwh",
        ),
    )

    if col_start is None or col_energy is None:
        return GoeCsvParseResult(
            [],
            0.0,
            len(rows) - 1,
            ["Erforderliche Spalten (Startzeit / Energie) wurden nicht gefunden."],
        )

    energy_in_wh = "(wh)" in headers[col_energy].lower() and "(kwh)" not in headers[col_energy].lower()

    sessions: list[ParsedGoeSession] = []
    errors: list[str] = []
    skipped = 0
    total_kwh = 0.0

    for row_num, row in enumerate(rows[1:], start=2):
        if not row or all(not cell.strip() for cell in row):
            continue
        if len(row) <= max(col_start, col_energy):
            skipped += 1
            errors.append(f"Zeile {row_num}: Zu wenige Spalten.")
            continue

        start_dt = _parse_datetime(row[col_start])
        stop_dt = _parse_datetime(row[col_stop]) if col_stop is not None and col_stop < len(row) else None
        raw_energy = _parse_float(row[col_energy])

        if start_dt is None or raw_energy is None:
            skipped += 1
            errors.append(f"Zeile {row_num}: Ungültiges Datum oder Energiewert.")
            continue

        kwh = raw_energy / 1000.0 if energy_in_wh else raw_energy
        if kwh <= 0:
            skipped += 1
            continue

        if stop_dt is None or stop_dt <= start_dt:
            stop_dt = start_dt + timedelta(minutes=15)

        raw_id = row[col_id].strip() if col_id is not None and col_id < len(row) else ""
        if not raw_id:
            digest = hashlib.sha1(
                f"{start_dt.isoformat()}|{stop_dt.isoformat()}|{kwh:.4f}".encode()
            ).hexdigest()[:12]
            raw_id = f"auto-{digest}"

        slots = split_delta_across_slots(start_dt, stop_dt, kwh)
        sessions.append(
            ParsedGoeSession(
                session_id=raw_id,
                start_time=start_dt,
                stop_time=stop_dt,
                kwh=kwh,
                slot_allocations=slots,
            )
        )
        total_kwh += kwh

    return GoeCsvParseResult(
        sessions=sessions,
        total_kwh=round(total_kwh, 3),
        skipped_rows=skipped,
        errors=errors,
    )


def _parse_period_and_granularity(raw: str, explicit_granularity: str | None = None) -> tuple[datetime, str] | None:
    """Parse period string into (period_start, granularity)."""
    text = raw.strip()
    if not text:
        return None

    # Monthly formats: YYYY-MM or MM.YYYY
    for fmt in ("%Y-%m", "%m.%Y", "%Y/%m"):
        try:
            dt = datetime.strptime(text, fmt)
            return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0), (
                explicit_granularity or GRANULARITY_MONTH
            )
        except ValueError:
            continue

    dt = _parse_datetime(text)
    if dt is None:
        return None

    if explicit_granularity in (GRANULARITY_HOUR, GRANULARITY_DAY, GRANULARITY_MONTH):
        return dt, explicit_granularity

    if len(text) <= 10:
        return dt.replace(hour=0, minute=0, second=0, microsecond=0), GRANULARITY_DAY
    return dt.replace(minute=0, second=0, microsecond=0), GRANULARITY_HOUR


def parse_generic_csv(
    csv_text: str,
    consumer_key: str,
    source: str = "csv",
) -> GenericCsvParseResult:
    """Parse a generic daily/monthly/hourly CSV for Bosch, FEMS, or other consumers."""
    cleaned = csv_text.lstrip("\ufeff").strip()
    if not cleaned:
        return GenericCsvParseResult([], 0.0, 0, ["Leere CSV-Datei."])

    delimiter = _detect_delimiter(cleaned)
    rows = list(csv.reader(io.StringIO(cleaned), delimiter=delimiter))
    if len(rows) < 2:
        return GenericCsvParseResult([], 0.0, 0, ["CSV enthält keine Datenzeilen."])

    headers = rows[0]
    col_date = _find_column(
        headers,
        ("datum", "date", "timestamp", "zeitraum", "zeit", "monat", "month", "period"),
    )
    col_gran = _find_column(headers, ("granularity", "auflösung", "intervall"))
    col_kwh = _find_column(
        headers,
        ("total_kwh", "gesamtverbrauch", "verbrauch", "kwh", "energy", "wert", "value"),
    )
    col_pv = _find_column(headers, ("pv_kwh", "pv_verbrauch", "pv"))
    col_grid_in = _find_column(headers, ("grid_import_kwh", "netzbezug"))
    col_grid_out = _find_column(headers, ("grid_export_kwh", "netzeinspeisung", "einspeisung"))
    col_bat_dis = _find_column(headers, ("battery_discharge_kwh", "speicherentladung"))

    if col_date is None or col_kwh is None:
        return GenericCsvParseResult(
            [],
            0.0,
            len(rows) - 1,
            ["Erforderliche Spalten (Datum/Monat und kWh/Verbrauch) nicht gefunden."],
        )

    records: list[CoarseRecord] = []
    errors: list[str] = []
    skipped = 0
    total_kwh = 0.0

    for row_num, row in enumerate(rows[1:], start=2):
        if not row or all(not cell.strip() for cell in row):
            continue
        if len(row) <= max(col_date, col_kwh):
            skipped += 1
            errors.append(f"Zeile {row_num}: Zu wenige Spalten.")
            continue

        explicit_gran = (
            row[col_gran].strip().lower()
            if col_gran is not None and col_gran < len(row) and row[col_gran].strip()
            else None
        )
        parsed_period = _parse_period_and_granularity(row[col_date], explicit_gran)
        val_kwh = _parse_float(row[col_kwh])
        if parsed_period is None or val_kwh is None or val_kwh < 0:
            skipped += 1
            errors.append(f"Zeile {row_num}: Ungültiger Zeitraum oder kWh-Wert.")
            continue

        p_start, gran = parsed_period
        records.append(
            CoarseRecord(
                period_start=p_start,
                granularity=gran,
                consumer_key=consumer_key,
                total_kwh=val_kwh,
                source=source,
                pv_kwh=_parse_float(row[col_pv]) if col_pv is not None and col_pv < len(row) else None,
                grid_import_kwh=(
                    _parse_float(row[col_grid_in])
                    if col_grid_in is not None and col_grid_in < len(row)
                    else None
                ),
                grid_export_kwh=(
                    _parse_float(row[col_grid_out])
                    if col_grid_out is not None and col_grid_out < len(row)
                    else None
                ),
                battery_discharge_kwh=(
                    _parse_float(row[col_bat_dis])
                    if col_bat_dis is not None and col_bat_dis < len(row)
                    else None
                ),
            )
        )
        total_kwh += val_kwh

    return GenericCsvParseResult(
        records=records,
        total_kwh=round(total_kwh, 3),
        skipped_rows=skipped,
        errors=errors,
    )


def build_manual_coarse_record(
    period_str: str,
    total_kwh: float,
    consumer_key: str = "heat_pump",
    granularity: str | None = None,
) -> CoarseRecord:
    """Create a validated CoarseRecord from a manual UI entry (e.g. Bosch HomeCom app)."""
    if total_kwh < 0:
        raise ValueError("Verbrauchswert muss >= 0 kWh sein.")
    parsed = _parse_period_and_granularity(period_str, granularity)
    if parsed is None:
        raise ValueError(f"Ungültiges Datum/Monatsformat: {period_str!r}")
    p_start, resolved_gran = parsed
    return CoarseRecord(
        period_start=p_start,
        granularity=resolved_gran,
        consumer_key=consumer_key,
        total_kwh=float(total_kwh),
        source="manual_app",
    )
