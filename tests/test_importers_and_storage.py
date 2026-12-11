"""Tests for CSV/manual importers and SQLite persistence."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from custom_components.pv_energy_report.const import (
    CAT_EV,
    CAT_HEAT_PUMP,
    IMPORT_MODE_FILL_GAPS,
    IMPORT_MODE_OVERWRITE,
)
from custom_components.pv_energy_report.importers import (
    build_manual_coarse_record,
    parse_generic_csv,
    parse_goe_csv,
)
from custom_components.pv_energy_report.models import StartingBalance, TariffPeriod
from custom_components.pv_energy_report.storage import ReportStorage


def test_parse_goe_csv_german_semicolon_and_wh() -> None:
    """Parse go-e Charging Session Export CSV with semicolon delimiter and Wh column."""
    csv_text = (
        "\ufeffSession ID;Charger Serial;Start Time;Stop Time;Total Energy (Wh)\n"
        "S-1001;GCC-01;01.05.2026 10:00:00;01.05.2026 11:00:00;11000\n"
        "S-1002;GCC-01;02.05.2026 14:15:00;02.05.2026 14:45:00;5500\n"
    )
    res = parse_goe_csv(csv_text)
    assert res.skipped_rows == 0
    assert res.total_kwh == pytest.approx(16.5)
    assert len(res.sessions) == 2
    assert res.sessions[0].session_id == "S-1001"
    assert len(res.sessions[0].slot_allocations) == 4
    assert all(v == pytest.approx(2.75) for v in res.sessions[0].slot_allocations.values())


def test_goe_session_deduplication_and_overwrite(tmp_path: Path) -> None:
    """Re-importing overlapping go-e CSVs never double-counts sessions."""
    storage = ReportStorage(tmp_path / "test.db")
    csv1 = (
        "Session ID,Start Time,Stop Time,Total Energy (kWh)\n"
        "101,2026-06-01 12:00:00,2026-06-01 13:00:00,8.0\n"
    )
    parsed1 = parse_goe_csv(csv1)
    res1 = storage.apply_goe_sessions(parsed1.sessions, mode=IMPORT_MODE_FILL_GAPS)
    assert res1 == {"imported": 1, "skipped_duplicates": 0, "kwh_added": 8.0}

    # Re-import same session + one new session
    csv2 = (
        "Session ID,Start Time,Stop Time,Total Energy (kWh)\n"
        "101,2026-06-01 12:00:00,2026-06-01 13:00:00,8.0\n"
        "102,2026-06-01 14:00:00,2026-06-01 14:30:00,4.0\n"
    )
    parsed2 = parse_goe_csv(csv2)
    res2 = storage.apply_goe_sessions(parsed2.sessions, mode=IMPORT_MODE_FILL_GAPS)
    assert res2 == {"imported": 1, "skipped_duplicates": 1, "kwh_added": 4.0}

    intervals = storage.get_all_intervals()
    total_ev = sum(rec.consumer_kwh.get(CAT_EV, 0.0) for rec in intervals)
    assert total_ev == pytest.approx(12.0)

    # Overwrite mode replaces corrected values cleanly without double-counting
    csv_corrected = (
        "Session ID,Start Time,Stop Time,Total Energy (kWh)\n"
        "101,2026-06-01 12:00:00,2026-06-01 13:00:00,10.0\n"
        "102,2026-06-01 14:00:00,2026-06-01 14:30:00,4.0\n"
    )
    parsed3 = parse_goe_csv(csv_corrected)
    res3 = storage.apply_goe_sessions(parsed3.sessions, mode=IMPORT_MODE_OVERWRITE)
    assert res3["imported"] == 2
    intervals_after = storage.get_all_intervals()
    total_ev_after = sum(rec.consumer_kwh.get(CAT_EV, 0.0) for rec in intervals_after)
    assert total_ev_after == pytest.approx(14.0)


def test_generic_csv_and_manual_bosch_entries(tmp_path: Path) -> None:
    """Verify generic CSV & manual Bosch HomeCom entry with fill_gaps vs overwrite."""
    storage = ReportStorage(tmp_path / "bosch.db")
    csv_text = "Monat;Verbrauch\n2026-10;210,5\n2026-11;340,0\n"
    parsed = parse_generic_csv(csv_text, consumer_key=CAT_HEAT_PUMP)
    assert len(parsed.records) == 2
    assert parsed.total_kwh == pytest.approx(550.5)

    res = storage.save_coarse_records(parsed.records, mode=IMPORT_MODE_FILL_GAPS)
    assert res["imported"] == 2

    # Manual fill_gaps for already populated 2026-11 should skip
    manual = build_manual_coarse_record("2026-11", 360.0, CAT_HEAT_PUMP)
    res_skip = storage.save_coarse_records([manual], mode=IMPORT_MODE_FILL_GAPS)
    assert res_skip["skipped"] == 1

    # Manual overwrite replaces 2026-11
    res_over = storage.save_coarse_records([manual], mode=IMPORT_MODE_OVERWRITE)
    assert res_over["imported"] == 1
    stored = storage.get_coarse_records()
    nov = next(r for r in stored if r.period_start == datetime(2026, 11, 1))
    assert nov.total_kwh == pytest.approx(360.0)


def test_storage_tariffs_and_starting_balances(tmp_path: Path) -> None:
    """Verify persistence of tariffs and starting balances."""
    storage = ReportStorage(tmp_path / "cfg.db")
    storage.ensure_default_tariff(TariffPeriod(date(2025, 1, 1), 0.32, 0.082))
    # ensure_default_tariff does not overwrite existing tariffs
    storage.ensure_default_tariff(TariffPeriod(date(2026, 1, 1), 0.99, 0.99))
    assert len(storage.get_tariffs()) == 1
    assert storage.get_tariffs()[0].import_price_eur == pytest.approx(0.32)

    storage.replace_tariffs(
        [
            TariffPeriod(date(2025, 1, 1), 0.30, 0.08),
            TariffPeriod(date(2026, 1, 1), 0.35, 0.08),
        ]
    )
    assert len(storage.get_tariffs()) == 2

    storage.replace_starting_balances([StartingBalance("total_house", 1000.0, 700.0, 210.0, 50.0)])
    balances = storage.get_starting_balances()
    assert len(balances) == 1
    assert balances[0].pv_kwh == pytest.approx(700.0)
