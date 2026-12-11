"""Home Assistant sensor entities for PV Energy Report."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CAT_EV,
    CAT_HEAT_PUMP,
    CAT_OTHER_TOTAL,
    CAT_RESIDUAL,
    CAT_TOTAL_HOUSE,
    CATEGORY_LABELS_DE,
    DOMAIN,
    NAME,
    PERIOD_DAY,
    PERIOD_SINCE_COMMISSIONING,
)
from .coordinator import PvEnergyReportCoordinator, merged_entry_config, parse_sub_consumers
from .models import CategoryBreakdown, ReportResult


@dataclass(frozen=True)
class _AmortMetricSpec:
    key: str
    name: str
    unit: str | None
    device_class: SensorDeviceClass | None
    state_class: SensorStateClass | None
    extractor: Callable[[ReportResult], Any]


_AMORT_SPECS = (
    _AmortMetricSpec(
        "amortization_pct",
        "Amortisationsgrad",
        PERCENTAGE,
        None,
        SensorStateClass.MEASUREMENT,
        lambda r: r.amortization.amortization_pct,
    ),
    _AmortMetricSpec(
        "amortization_remaining_eur",
        "Amortisation Restbetrag",
        "EUR",
        SensorDeviceClass.MONETARY,
        None,
        lambda r: r.amortization.remaining_eur,
    ),
    _AmortMetricSpec(
        "net_yield_eur",
        "Netto-Gesamtertrag",
        "EUR",
        SensorDeviceClass.MONETARY,
        SensorStateClass.TOTAL,
        lambda r: r.amortization.net_yield_eur,
    ),
    _AmortMetricSpec(
        "import_savings_eur",
        "Einsparung Strombezug",
        "EUR",
        SensorDeviceClass.MONETARY,
        SensorStateClass.TOTAL,
        lambda r: r.amortization.import_savings_eur,
    ),
    _AmortMetricSpec(
        "feedin_revenue_eur",
        "Einspeisevergütung",
        "EUR",
        SensorDeviceClass.MONETARY,
        SensorStateClass.TOTAL,
        lambda r: r.amortization.feedin_revenue_eur,
    ),
    _AmortMetricSpec(
        "estimated_amortization_date",
        "Prognose Amortisationsdatum",
        None,
        SensorDeviceClass.DATE,
        None,
        lambda r: r.amortization.estimated_amortization_date,
    ),
)


def _find_category(report: ReportResult | None, cat_key: str) -> CategoryBreakdown | None:
    if report is None:
        return None
    for cat in report.categories:
        if cat.key == cat_key:
            return cat
        for child in cat.children:
            if child.key == cat_key:
                return child
    return None


class _BasePvReportSensor(CoordinatorEntity[PvEnergyReportCoordinator], SensorEntity):
    """Base entity sharing device info."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: PvEnergyReportCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title or NAME,
            manufacturer="PV Energy Report",
            model="Energy & Amortization Tracker",
        )


class CategoryMetricSensor(_BasePvReportSensor):
    """Energy / PV-share sensor for a consumption category or sub-consumer."""

    def __init__(
        self,
        coordinator: PvEnergyReportCoordinator,
        entry: ConfigEntry,
        category_key: str,
        category_label: str,
        period_key: str,
        metric: str,  # "total_kwh" | "pv_kwh" | "pv_share_pct"
    ) -> None:
        super().__init__(coordinator, entry)
        self._category_key = category_key
        self._period_key = period_key
        self._metric = metric

        period_suffix = "Heute" if period_key == PERIOD_DAY else "Gesamt"
        metric_label = {
            "total_kwh": "Total",
            "pv_kwh": "PV",
            "pv_share_pct": "PV-Anteil",
        }[metric]
        self._attr_name = f"{category_label} {metric_label} ({period_suffix})"
        clean_cat = category_key.replace(":", "_")
        self._attr_unique_id = f"{entry.entry_id}_{clean_cat}_{period_key}_{metric}"

        if metric == "pv_share_pct":
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_icon = "mdi:solar-power"
        else:
            self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
            self._attr_device_class = SensorDeviceClass.ENERGY
            self._attr_state_class = (
                SensorStateClass.TOTAL_INCREASING
                if period_key == PERIOD_DAY
                else SensorStateClass.TOTAL
            )
            self._attr_suggested_display_precision = 2

    @property
    def native_value(self) -> float | None:
        data = self.coordinator.data
        if not data:
            return None
        cat = _find_category(data.get(self._period_key), self._category_key)
        if cat is None:
            return None
        return getattr(cat, self._metric)


class AmortizationMetricSensor(_BasePvReportSensor):
    """Amortization KPI sensor."""

    def __init__(
        self,
        coordinator: PvEnergyReportCoordinator,
        entry: ConfigEntry,
        spec: _AmortMetricSpec,
    ) -> None:
        super().__init__(coordinator, entry)
        self._spec = spec
        self._attr_name = spec.name
        self._attr_unique_id = f"{entry.entry_id}_{spec.key}"
        self._attr_native_unit_of_measurement = spec.unit
        self._attr_device_class = spec.device_class
        self._attr_state_class = spec.state_class
        if spec.unit == "EUR":
            self._attr_suggested_display_precision = 2

    @property
    def native_value(self) -> Any:
        data = self.coordinator.data
        if not data:
            return None
        report = data.get(PERIOD_SINCE_COMMISSIONING)
        if report is None:
            return None
        return self._spec.extractor(report)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up PV Energy Report sensors from a config entry."""
    coordinator: PvEnergyReportCoordinator = hass.data[DOMAIN]["entries"][entry.entry_id]
    cfg = merged_entry_config(entry)

    category_items: list[tuple[str, str]] = [
        (CAT_TOTAL_HOUSE, CATEGORY_LABELS_DE[CAT_TOTAL_HOUSE]),
        (CAT_HEAT_PUMP, CATEGORY_LABELS_DE[CAT_HEAT_PUMP]),
        (CAT_EV, CATEGORY_LABELS_DE[CAT_EV]),
        (CAT_OTHER_TOTAL, CATEGORY_LABELS_DE[CAT_OTHER_TOTAL]),
        (CAT_RESIDUAL, CATEGORY_LABELS_DE[CAT_RESIDUAL]),
    ]
    for sc in parse_sub_consumers(cfg):
        category_items.append((f"other:{sc.consumer_id}", sc.name))

    entities: list[SensorEntity] = []
    for cat_key, cat_label in category_items:
        for period_key in (PERIOD_DAY, PERIOD_SINCE_COMMISSIONING):
            entities.append(
                CategoryMetricSensor(coordinator, entry, cat_key, cat_label, period_key, "total_kwh")
            )
            entities.append(
                CategoryMetricSensor(coordinator, entry, cat_key, cat_label, period_key, "pv_kwh")
            )
        entities.append(
            CategoryMetricSensor(coordinator, entry, cat_key, cat_label, PERIOD_DAY, "pv_share_pct")
        )

    for spec in _AMORT_SPECS:
        entities.append(AmortizationMetricSensor(coordinator, entry, spec))

    async_add_entities(entities)
