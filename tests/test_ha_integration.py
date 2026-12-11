"""Integration tests exercising HA coordinator, sensors, config flow, and WebSocket API."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import frame
from homeassistant.util import dt as dt_util

from custom_components.pv_energy_report.config_flow import PvEnergyReportConfigFlow
from custom_components.pv_energy_report.const import (
    CAT_EV,
    CAT_OTHER_TOTAL,
    CAT_TOTAL_HOUSE,
    CONF_ANNUAL_OPERATING_COST,
    CONF_COMMISSIONING_DATE,
    CONF_ENTITIES_EV,
    CONF_ENTITIES_HEAT_PUMP,
    CONF_ENTITY_BATTERY_CHARGE,
    CONF_ENTITY_BATTERY_DISCHARGE,
    CONF_ENTITY_GRID_EXPORT,
    CONF_ENTITY_GRID_IMPORT,
    CONF_ENTITY_HOUSE_CONSUMPTION,
    CONF_ENTITY_PV_PRODUCTION,
    CONF_INITIAL_FEEDIN_TARIFF,
    CONF_INITIAL_IMPORT_TARIFF,
    CONF_NET_INVESTMENT,
    CONF_OTHER_CONSUMERS,
    DOMAIN,
    PERIOD_DAY,
    PERIOD_SINCE_COMMISSIONING,
)
from custom_components.pv_energy_report.coordinator import PvEnergyReportCoordinator
from custom_components.pv_energy_report.models import TariffPeriod
from custom_components.pv_energy_report.sensor import async_setup_entry as async_setup_sensors
from custom_components.pv_energy_report.storage import ReportStorage
from custom_components.pv_energy_report.websocket_api import (
    ws_add_manual_entry,
    ws_export_csv,
    ws_get_admin_data,
    ws_get_report,
    ws_import_csv,
    ws_save_starting_balances,
    ws_save_tariffs,
)


def _make_config_entry(entry_id: str, data: dict) -> ConfigEntry:
    """Construct a real Home Assistant ConfigEntry for tests."""
    return ConfigEntry(
        version=1,
        minor_version=1,
        domain=DOMAIN,
        title=data.get("name", "PV Energy Report"),
        data=data,
        options={},
        source="user",
        entry_id=entry_id,
        unique_id=entry_id,
        discovery_keys=MappingProxyType({}),
        subentries_data=None,
    )


def test_config_flow_slugify_and_steps() -> None:
    """Verify ConfigFlow multi-step state accumulation including repeatable other_consumer."""

    async def _run() -> None:
        flow = PvEnergyReportConfigFlow()
        res1 = await flow.async_step_user(
            {
                "name": "Mein PV Report",
                CONF_COMMISSIONING_DATE: "2026-01-01",
                CONF_NET_INVESTMENT: 18000.0,
                CONF_ANNUAL_OPERATING_COST: 0.0,
                CONF_INITIAL_IMPORT_TARIFF: 0.34,
                CONF_INITIAL_FEEDIN_TARIFF: 0.082,
            }
        )
        assert res1["type"] == "form"
        assert res1["step_id"] == "fems"

        res2 = await flow.async_step_fems(
            {
                CONF_ENTITY_PV_PRODUCTION: "sensor.fems_pv",
                CONF_ENTITY_GRID_IMPORT: "sensor.fems_grid_in",
                CONF_ENTITY_GRID_EXPORT: "sensor.fems_grid_out",
            }
        )
        assert res2["step_id"] == "consumers"

        res3 = await flow.async_step_consumers(
            {
                CONF_ENTITIES_HEAT_PUMP: [],
                CONF_ENTITIES_EV: ["sensor.goe_kwh"],
                "add_other_consumer": True,
            }
        )
        assert res3["step_id"] == "other_consumer"

        res4 = await flow.async_step_other_consumer(
            {
                "consumer_name": "Pool",
                "consumer_entities": ["sensor.govee_pool"],
                "add_another": True,
            }
        )
        assert res4["step_id"] == "other_consumer"

        res5 = await flow.async_step_other_consumer(
            {
                "consumer_name": "Klimaanlage",
                "consumer_entities": ["sensor.midea_ac_w"],
                "add_another": False,
            }
        )
        assert res5["type"] == "create_entry"
        others = res5["data"][CONF_OTHER_CONSUMERS]
        assert [o["consumer_id"] for o in others] == ["pool", "klimaanlage"]

    asyncio.run(_run())


async def test_coordinator_sampling_sensors_and_gap(tmp_path: Path) -> None:
    """Verify coordinator samples kWh counters, W power sensors, detects gaps, and feeds sensors."""
    hass = HomeAssistant(str(tmp_path))
    frame.async_setup(hass)
    try:
        storage = ReportStorage(tmp_path / "coord.db")
        storage.ensure_default_tariff(TariffPeriod(dt_util.now().date(), 0.35, 0.08))

        entry = _make_config_entry(
            "entry_1",
            {
                "name": "Test PV",
                CONF_COMMISSIONING_DATE: "2026-01-01",
                CONF_NET_INVESTMENT: 10000.0,
                CONF_ANNUAL_OPERATING_COST: 0.0,
                CONF_ENTITY_PV_PRODUCTION: "sensor.fems_pv",
                CONF_ENTITY_GRID_IMPORT: "sensor.fems_grid_in",
                CONF_ENTITY_GRID_EXPORT: "sensor.fems_grid_out",
                CONF_ENTITY_BATTERY_CHARGE: "sensor.fems_bat_ch",
                CONF_ENTITY_BATTERY_DISCHARGE: "sensor.fems_bat_dis",
                CONF_ENTITY_HOUSE_CONSUMPTION: "sensor.fems_house",
                CONF_ENTITIES_EV: ["sensor.goe_total"],
                CONF_OTHER_CONSUMERS: [
                    {"consumer_id": "klima", "name": "Klimaanlage", "entities": ["sensor.midea_power"]}
                ],
            },
        )
        coord = PvEnergyReportCoordinator(hass, entry, storage)
        hass.data[DOMAIN] = {"entries": {entry.entry_id: coord}}

        t0 = datetime(2026, 6, 15, 12, 0)
        hass.states.async_set("sensor.fems_pv", "100.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.fems_grid_in", "50.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.fems_grid_out", "20.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.fems_bat_ch", "10.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.fems_bat_dis", "10.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.fems_house", "130.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.goe_total", "200.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.midea_power", "1000", {"unit_of_measurement": "W"})

        coord._sample_all_entities_sync(t0)

        # Advance 30 minutes (> 15 min triggers Ausfall-Glättung warning)
        t1 = t0 + timedelta(minutes=30)
        hass.states.async_set("sensor.fems_pv", "104.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.fems_grid_in", "51.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.fems_grid_out", "21.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.fems_house", "134.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.goe_total", "202.0", {"unit_of_measurement": "kWh", "state_class": "total_increasing"})
        hass.states.async_set("sensor.midea_power", "1000", {"unit_of_measurement": "W"})

        coord._sample_all_entities_sync(t1)

        report = coord.build_report_sync(PERIOD_DAY, reference_date=t0.date())
        since = coord.build_report_sync(PERIOD_SINCE_COMMISSIONING, reference_date=t0.date())
        coord.async_set_updated_data({PERIOD_DAY: report, PERIOD_SINCE_COMMISSIONING: since})

        house = next(c for c in report.categories if c.key == CAT_TOTAL_HOUSE)
        ev = next(c for c in report.categories if c.key == CAT_EV)
        other = next(c for c in report.categories if c.key == CAT_OTHER_TOTAL)

        assert house.total_kwh == pytest.approx(4.0)
        assert house.pv_kwh == pytest.approx(3.0)
        assert ev.total_kwh == pytest.approx(2.0)
        assert ev.pv_kwh == pytest.approx(1.5)
        assert other.total_kwh == pytest.approx(0.5)
        assert other.pv_kwh == pytest.approx(0.375)
        assert any(w.code == "sensor_gap_smoothed" for w in storage.get_warnings())

        assert since.amortization.import_savings_eur == pytest.approx(1.05)
        assert since.amortization.feedin_revenue_eur == pytest.approx(0.08)

        # Verify sensor entities instantiate and return expected native values
        added_entities = []
        await async_setup_sensors(hass, entry, added_entities.extend)
        # 6 categories (5 core + 1 sub-consumer) * 5 metrics + 6 amortization sensors = 36
        assert len(added_entities) == 36
        by_uid = {e.unique_id: e for e in added_entities}
        assert by_uid["entry_1_total_house_day_total_kwh"].native_value == pytest.approx(4.0)
        assert by_uid["entry_1_other_klima_day_pv_kwh"].native_value == pytest.approx(0.375)
        assert by_uid["entry_1_import_savings_eur"].native_value == pytest.approx(1.05)
    finally:
        await hass.async_stop()


class _FakeWSConnection:
    """Captures WebSocket command responses."""

    def __init__(self) -> None:
        self.results: list[tuple[int, dict]] = []
        self.errors: list[tuple[int, str, str]] = []

    def send_result(self, msg_id: int, payload: dict) -> None:
        self.results.append((msg_id, payload))

    def send_error(self, msg_id: int, code: str, message: str) -> None:
        self.errors.append((msg_id, code, message))


async def test_websocket_handlers_end_to_end(tmp_path: Path) -> None:
    """Exercise WebSocket handlers for Bosch manual entry, go-e CSV, tariffs, balances, and export."""
    hass = HomeAssistant(str(tmp_path))
    frame.async_setup(hass)
    try:
        storage = ReportStorage(tmp_path / "ws.db")
        storage.ensure_default_tariff(TariffPeriod(dt_util.now().date(), 0.30, 0.08))
        entry = _make_config_entry(
            "entry_ws",
            {
                "name": "WS PV",
                CONF_COMMISSIONING_DATE: "2026-01-01",
                CONF_NET_INVESTMENT: 12000.0,
                CONF_ANNUAL_OPERATING_COST: 0.0,
            },
        )
        coord = PvEnergyReportCoordinator(hass, entry, storage)
        hass.data[DOMAIN] = {"entries": {entry.entry_id: coord}}

        storage.add_interval_delta(datetime(2026, 6, 1, 12, 0), "direct_house_consumption_kwh", 20.0)
        storage.add_interval_delta(datetime(2026, 6, 1, 12, 0), "grid_import_kwh", 5.0)
        storage.add_interval_delta(datetime(2026, 6, 1, 12, 0), "grid_export_kwh", 10.0)

        conn = _FakeWSConnection()

        # Save tariffs & starting balances
        await ws_save_tariffs.__wrapped__(
            hass,
            conn,  # type: ignore[arg-type]
            {
                "id": 10,
                "type": f"{DOMAIN}/save_tariffs",
                "tariffs": [{"valid_from": "2026-01-01", "import_price_eur": 0.30, "feedin_price_eur": 0.08}],
            },
        )
        await ws_save_starting_balances.__wrapped__(
            hass,
            conn,  # type: ignore[arg-type]
            {
                "id": 11,
                "type": f"{DOMAIN}/save_starting_balances",
                "balances": [
                    {
                        "category_key": "total_house",
                        "total_kwh": 100.0,
                        "pv_kwh": 70.0,
                        "import_savings_eur": 21.0,
                        "feedin_revenue_eur": 4.0,
                    }
                ],
            },
        )
        await ws_get_admin_data.__wrapped__(
            hass,
            conn,  # type: ignore[arg-type]
            {"id": 12, "type": f"{DOMAIN}/get_admin_data"},
        )
        assert len(conn.results[-1][1]["tariffs"]) == 1
        assert len(conn.results[-1][1]["starting_balances"]) == 1

        # Manual Bosch HomeCom monthly entry
        await ws_add_manual_entry.__wrapped__(
            hass,
            conn,  # type: ignore[arg-type]
            {
                "id": 1,
                "type": f"{DOMAIN}/add_manual_entry",
                "period": "2026-06",
                "total_kwh": 8.0,
                "consumer_key": "heat_pump",
                "mode": "overwrite",
            },
        )
        assert conn.results[-1][1]["ok"] is True

        # go-e CSV dry run + import
        csv_goe = "Session ID,Start Time,Stop Time,Total Energy (kWh)\nS1,2026-06-01 12:00:00,2026-06-01 12:15:00,4.0\n"
        await ws_import_csv.__wrapped__(
            hass,
            conn,  # type: ignore[arg-type]
            {
                "id": 20,
                "type": f"{DOMAIN}/import_csv",
                "import_type": "goe_sessions",
                "csv_text": csv_goe,
                "consumer_key": "ev",
                "mode": "fill_gaps",
                "dry_run": True,
            },
        )
        assert conn.results[-1][1]["dry_run"] is True
        assert conn.results[-1][1]["count"] == 1

        await ws_import_csv.__wrapped__(
            hass,
            conn,  # type: ignore[arg-type]
            {
                "id": 2,
                "type": f"{DOMAIN}/import_csv",
                "import_type": "goe_sessions",
                "csv_text": csv_goe,
                "consumer_key": "ev",
                "mode": "fill_gaps",
                "dry_run": False,
            },
        )
        assert conn.results[-1][1]["imported"] == 1

        # Get report for 2026-06
        await ws_get_report.__wrapped__(
            hass,
            conn,  # type: ignore[arg-type]
            {
                "id": 3,
                "type": f"{DOMAIN}/get_report",
                "preset": "month",
                "reference_date": "2026-06-15",
            },
        )
        report_payload = conn.results[-1][1]
        cats = {c["key"]: c for c in report_payload["categories"]}
        assert cats["heat_pump"]["total_kwh"] == pytest.approx(8.0)
        assert cats["heat_pump"]["pv_kwh"] == pytest.approx(6.0)
        assert cats["ev"]["total_kwh"] == pytest.approx(4.0)
        assert cats["ev"]["pv_kwh"] == pytest.approx(3.0)
        assert cats["residual"]["total_kwh"] == pytest.approx(8.0)

        # Export CSV
        await ws_export_csv.__wrapped__(
            hass,
            conn,  # type: ignore[arg-type]
            {
                "id": 4,
                "type": f"{DOMAIN}/export_csv",
                "preset": "month",
                "reference_date": "2026-06-15",
            },
        )
        assert "Wärmepumpe" in conn.results[-1][1]["csv_content"]
        assert not conn.errors
    finally:
        await hass.async_stop()


async def test_options_flow_updates_sub_consumers(tmp_path: Path) -> None:
    """Verify OptionsFlow preserves or extends other_consumers cleanly."""
    from unittest.mock import PropertyMock, patch

    entry = _make_config_entry(
        "entry_opt",
        {
            "name": "Opt PV",
            CONF_COMMISSIONING_DATE: "2026-01-01",
            CONF_NET_INVESTMENT: 15000.0,
            CONF_ANNUAL_OPERATING_COST: 0.0,
            CONF_INITIAL_IMPORT_TARIFF: 0.32,
            CONF_INITIAL_FEEDIN_TARIFF: 0.082,
            CONF_ENTITY_PV_PRODUCTION: "sensor.pv",
            CONF_ENTITY_GRID_IMPORT: "sensor.in",
            CONF_ENTITY_GRID_EXPORT: "sensor.out",
            CONF_OTHER_CONSUMERS: [
                {"consumer_id": "pool", "name": "Pool", "entities": ["sensor.pool"]}
            ],
        },
    )
    flow = PvEnergyReportConfigFlow.async_get_options_flow(entry)
    with patch.object(type(flow), "config_entry", new_callable=PropertyMock, return_value=entry):
        s1 = await flow.async_step_init()
        assert s1["step_id"] == "init"
        s2 = await flow.async_step_init(
            {
                "name": "Opt PV",
                CONF_COMMISSIONING_DATE: "2026-01-01",
                CONF_NET_INVESTMENT: 16000.0,
                CONF_ANNUAL_OPERATING_COST: 50.0,
                CONF_INITIAL_IMPORT_TARIFF: 0.32,
                CONF_INITIAL_FEEDIN_TARIFF: 0.082,
            }
        )
        assert s2["step_id"] == "fems"
        s3 = await flow.async_step_fems(
            {
                CONF_ENTITY_PV_PRODUCTION: "sensor.pv",
                CONF_ENTITY_GRID_IMPORT: "sensor.in",
                CONF_ENTITY_GRID_EXPORT: "sensor.out",
            }
        )
        assert s3["step_id"] == "consumers"
        s4 = await flow.async_step_consumers(
            {
                CONF_ENTITIES_HEAT_PUMP: [],
                CONF_ENTITIES_EV: [],
                "reset_other_consumers": False,
                "add_other_consumer": True,
            }
        )
        assert s4["step_id"] == "other_consumer"
        s5 = await flow.async_step_other_consumer(
            {
                "consumer_name": "Klimaanlage",
                "consumer_entities": ["sensor.ac"],
                "add_another": False,
            }
        )
        assert s5["type"] == "create_entry"
        assert [c["consumer_id"] for c in s5["data"][CONF_OTHER_CONSUMERS]] == [
            "pool",
            "klimaanlage",
        ]
