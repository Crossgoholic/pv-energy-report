"""Data coordinator, live sensor sampling, and HA long-term statistics backfill."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CAT_EV,
    CAT_HEAT_PUMP,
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
    CONF_NET_INVESTMENT,
    CONF_OTHER_CONSUMERS,
    DEFAULT_SCAN_INTERVAL_SECONDS,
    DOMAIN,
    IMPORT_MODE_OVERWRITE,
    INTERVAL_MINUTES,
    PERIOD_DAY,
    PERIOD_SINCE_COMMISSIONING,
)
from .engine import build_report, split_delta_across_slots
from .models import DiagnosticWarning, ReportResult, SubConsumerConfig

_LOGGER = logging.getLogger(__name__)

_POWER_UNITS = {"w", "kw", "mw"}
_ENERGY_FACTORS = {"wh": 0.001, "kwh": 1.0, "mwh": 1000.0}
_POWER_FACTORS_W = {"w": 1.0, "kw": 1000.0, "mw": 1_000_000.0}


def merged_entry_config(entry: ConfigEntry) -> dict[str, Any]:
    """Return entry.data merged with entry.options."""
    return {**entry.data, **entry.options}


def parse_sub_consumers(cfg: dict[str, Any]) -> list[SubConsumerConfig]:
    """Parse configured sub-consumers inside 'Andere Verbraucher'."""
    raw = cfg.get(CONF_OTHER_CONSUMERS, [])
    result: list[SubConsumerConfig] = []
    for item in raw:
        if isinstance(item, dict) and item.get("consumer_id"):
            result.append(
                SubConsumerConfig(
                    consumer_id=str(item["consumer_id"]),
                    name=str(item.get("name") or item["consumer_id"]),
                    entities=list(item.get("entities") or []),
                )
            )
    return result


class PvEnergyReportCoordinator(DataUpdateCoordinator[dict[str, ReportResult]]):
    """Coordinator sampling configured HA entities into 15-min SQLite buckets."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, storage: Any) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL_SECONDS),
        )
        self.entry = entry
        self.storage = storage

    def get_entity_mappings(self) -> tuple[dict[str, str], dict[str, list[str]]]:
        """Return (fems_field_to_entity, consumer_key_to_entities)."""
        cfg = merged_entry_config(self.entry)
        fems_map: dict[str, str] = {}
        field_keys = (
            ("pv_production_kwh", CONF_ENTITY_PV_PRODUCTION),
            ("grid_import_kwh", CONF_ENTITY_GRID_IMPORT),
            ("grid_export_kwh", CONF_ENTITY_GRID_EXPORT),
            ("battery_charge_kwh", CONF_ENTITY_BATTERY_CHARGE),
            ("battery_discharge_kwh", CONF_ENTITY_BATTERY_DISCHARGE),
            ("direct_house_consumption_kwh", CONF_ENTITY_HOUSE_CONSUMPTION),
        )
        for field_name, conf_key in field_keys:
            ent = cfg.get(conf_key)
            if ent:
                fems_map[field_name] = ent

        consumer_map: dict[str, list[str]] = {}
        if cfg.get(CONF_ENTITIES_HEAT_PUMP):
            consumer_map[CAT_HEAT_PUMP] = list(cfg[CONF_ENTITIES_HEAT_PUMP])
        if cfg.get(CONF_ENTITIES_EV):
            consumer_map[CAT_EV] = list(cfg[CONF_ENTITIES_EV])
        for sc in parse_sub_consumers(cfg):
            if sc.entities:
                consumer_map[f"other:{sc.consumer_id}"] = list(sc.entities)

        return fems_map, consumer_map

    async def _async_update_data(self) -> dict[str, ReportResult]:
        """Sample all mapped HA entities and refresh cached summary reports."""
        now = dt_util.now().replace(tzinfo=None)
        await self.hass.async_add_executor_job(self._sample_all_entities_sync, now)
        return await self.hass.async_add_executor_job(self._build_cached_reports_sync, now.date())

    def _sample_all_entities_sync(self, now: datetime) -> None:
        """Read current HA states and accumulate deltas into 15-min slots."""
        fems_map, consumer_map = self.get_entity_mappings()

        for field_name, entity_id in fems_map.items():
            self._sample_single_entity(entity_id, field_name, is_consumer=False, now=now)

        for consumer_key, entities in consumer_map.items():
            for entity_id in entities:
                self._sample_single_entity(entity_id, consumer_key, is_consumer=True, now=now)

    def _sample_single_entity(
        self,
        entity_id: str,
        target_key: str,
        is_consumer: bool,
        now: datetime,
    ) -> None:
        """Compute delta kWh for one HA entity and persist across covered 15-min slots."""
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, ""):
            return

        try:
            raw_value = float(state.state)
        except (ValueError, TypeError):
            return

        unit = str(state.attributes.get("unit_of_measurement") or "kWh").strip().lower()
        state_class = str(state.attributes.get("state_class") or "").strip().lower()

        prev_state, prev_updated, prev_power_w = self.storage.get_sensor_cursor(entity_id)

        if unit in _POWER_UNITS:
            curr_w = raw_value * _POWER_FACTORS_W[unit]
            if prev_updated is not None and prev_power_w is not None and now > prev_updated:
                elapsed_hours = (now - prev_updated).total_seconds() / 3600.0
                avg_w = max(0.0, (prev_power_w + curr_w) / 2.0)
                delta_kwh = (avg_w * elapsed_hours) / 1000.0
                self._write_delta_with_gap_check(
                    entity_id, target_key, is_consumer, prev_updated, now, delta_kwh
                )
            self.storage.set_sensor_cursor(entity_id, raw_value, now, last_power_w=curr_w)
            return

        factor = _ENERGY_FACTORS.get(unit, 1.0)
        curr_kwh = raw_value * factor

        if prev_state is not None and prev_updated is not None and now > prev_updated:
            if curr_kwh >= prev_state:
                delta_kwh = curr_kwh - prev_state
            elif state_class == "total" or curr_kwh < prev_state:
                # Daily/periodic counter reset
                delta_kwh = max(0.0, curr_kwh)
            else:
                delta_kwh = 0.0

            if delta_kwh > 0:
                self._write_delta_with_gap_check(
                    entity_id, target_key, is_consumer, prev_updated, now, delta_kwh
                )

        self.storage.set_sensor_cursor(entity_id, curr_kwh, now, last_power_w=None)

    def _write_delta_with_gap_check(
        self,
        entity_id: str,
        target_key: str,
        is_consumer: bool,
        start_dt: datetime,
        end_dt: datetime,
        delta_kwh: float,
    ) -> None:
        """Distribute energy delta across 15-min slots and log outage smoothing if gap > 1 slot."""
        if delta_kwh <= 0:
            return
        if (end_dt - start_dt) > timedelta(minutes=INTERVAL_MINUTES + 5):
            self.storage.add_warning(
                DiagnosticWarning(
                    timestamp=end_dt.isoformat(),
                    code="sensor_gap_smoothed",
                    message=(
                        f"Sensor-Ausfall-Glättung für {entity_id}: "
                        f"{delta_kwh:.3f} kWh über Zeitraum "
                        f"{start_dt.strftime('%Y-%m-%d %H:%M')}–{end_dt.strftime('%H:%M')} verteilt."
                    ),
                )
            )
        slots = split_delta_across_slots(start_dt, end_dt, delta_kwh)
        for slot_dt, slot_kwh in slots.items():
            self.storage.add_interval_delta(
                slot_dt, target_key, slot_kwh, is_consumer=is_consumer
            )

    def _build_cached_reports_sync(self, ref_date: date) -> dict[str, ReportResult]:
        """Build cached 'today' and 'since_commissioning' reports for HA sensors."""
        return {
            PERIOD_DAY: self.build_report_sync(PERIOD_DAY, ref_date),
            PERIOD_SINCE_COMMISSIONING: self.build_report_sync(PERIOD_SINCE_COMMISSIONING, ref_date),
        }

    def build_report_sync(
        self,
        preset: str,
        reference_date: date | None = None,
        custom_start: date | None = None,
        custom_end: date | None = None,
    ) -> ReportResult:
        """Build a ReportResult synchronously using current storage + config."""
        cfg = merged_entry_config(self.entry)
        comm_raw = cfg.get(CONF_COMMISSIONING_DATE) or date.today().isoformat()
        comm_date = date.fromisoformat(str(comm_raw))
        net_inv = float(cfg.get(CONF_NET_INVESTMENT, 0.0))
        op_cost = float(cfg.get(CONF_ANNUAL_OPERATING_COST, 0.0))
        sub_consumers = parse_sub_consumers(cfg)

        return build_report(
            intervals=self.storage.get_all_intervals(),
            coarse_records=self.storage.get_coarse_records(),
            tariffs=self.storage.get_tariffs(),
            starting_balances=self.storage.get_starting_balances(),
            sub_consumers=sub_consumers,
            commissioning_date=comm_date,
            net_investment_eur=net_inv,
            annual_operating_cost_eur=op_cost,
            preset=preset,
            reference_date=reference_date or dt_util.now().date(),
            custom_start=custom_start,
            custom_end=custom_end,
            extra_warnings=self.storage.get_warnings(),
        )

    async def async_backfill_from_ha_statistics(
        self,
        start_date: date,
        end_date: date,
        mode: str = "fill_gaps",
    ) -> dict[str, int | float]:
        """Import historical hourly statistics from HA Recorder for all mapped entities."""
        fems_map, consumer_map = self.get_entity_mappings()
        entity_targets: list[tuple[str, str, bool]] = [
            (entity_id, field_name, False) for field_name, entity_id in fems_map.items()
        ]
        for consumer_key, entities in consumer_map.items():
            for entity_id in entities:
                entity_targets.append((entity_id, consumer_key, True))

        statistic_ids = {ent for ent, _, _ in entity_targets}
        if not statistic_ids:
            return {"entities": 0, "slots_written": 0, "kwh_added": 0.0}

        start_utc = dt_util.as_utc(datetime.combine(start_date, datetime.min.time()))
        end_utc = dt_util.as_utc(
            datetime.combine(end_date + timedelta(days=1), datetime.min.time())
        )

        stats = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            start_utc,
            end_utc,
            statistic_ids,
            "hour",
            {"energy": "kWh"},
            {"change", "sum"},
        )

        def _apply_stats() -> dict[str, int | float]:
            slots_written = 0
            kwh_added = 0.0
            overwrite = mode == IMPORT_MODE_OVERWRITE

            for entity_id, target_key, is_consumer in entity_targets:
                rows = stats.get(entity_id, [])
                if not rows:
                    continue
                prev_sum: float | None = None
                for row in rows:
                    delta_kwh = row.get("change")
                    if delta_kwh is None:
                        curr_sum = row.get("sum")
                        if curr_sum is not None and prev_sum is not None:
                            delta_kwh = max(0.0, curr_sum - prev_sum)
                        if curr_sum is not None:
                            prev_sum = curr_sum
                    if delta_kwh is None or delta_kwh <= 0:
                        continue

                    row_start = row["start"]
                    if isinstance(row_start, (int, float)):
                        local_start = dt_util.as_local(
                            dt_util.utc_from_timestamp(row_start)
                        ).replace(tzinfo=None)
                    elif isinstance(row_start, datetime):
                        local_start = (
                            dt_util.as_local(row_start).replace(tzinfo=None)
                            if row_start.tzinfo
                            else row_start
                        )
                    else:
                        continue

                    quarter_kwh = float(delta_kwh) / 4.0
                    for q_idx in range(4):
                        slot_dt = local_start + timedelta(minutes=15 * q_idx)
                        self.storage.add_interval_delta(
                            slot_dt,
                            target_key,
                            quarter_kwh,
                            is_consumer=is_consumer,
                            overwrite=overwrite,
                        )
                        slots_written += 1
                    kwh_added += float(delta_kwh)

            return {
                "entities": len(stats),
                "slots_written": slots_written,
                "kwh_added": round(kwh_added, 3),
            }

        result = await self.hass.async_add_executor_job(_apply_stats)
        await self.async_request_refresh()
        return result
