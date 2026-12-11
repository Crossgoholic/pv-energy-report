"""Constants for the PV Energy Report integration."""

from __future__ import annotations

DOMAIN = "pv_energy_report"
NAME = "PV Energy Report"
VERSION = "0.1.0"

PANEL_URL = "/pv-energy-report-static/pv-energy-report-panel.js"
PANEL_STATIC_DIR = "/pv-energy-report-static"
PANEL_FRONTEND_URL = "pv-energy-report"
PANEL_TITLE = "PV Report"
PANEL_ICON = "mdi:solar-power-variant"

DB_FILENAME = "pv_energy_report.db"
INTERVAL_MINUTES = 15

# Canonical consumption categories (matching GLOSSARY.md)
CAT_TOTAL_HOUSE = "total_house"
CAT_HEAT_PUMP = "heat_pump"
CAT_EV = "ev"
CAT_OTHER_TOTAL = "other_total"
CAT_RESIDUAL = "residual"

CATEGORY_LABELS_DE = {
    CAT_TOTAL_HOUSE: "Gesamtverbrauch",
    CAT_HEAT_PUMP: "Wärmepumpe",
    CAT_EV: "Elektroauto",
    CAT_OTHER_TOTAL: "Andere Verbraucher",
    CAT_RESIDUAL: "Übriger Haushalt",
}

# Config keys
CONF_COMMISSIONING_DATE = "commissioning_date"
CONF_NET_INVESTMENT = "net_investment_eur"
CONF_ANNUAL_OPERATING_COST = "annual_operating_cost_eur"
CONF_INITIAL_IMPORT_TARIFF = "initial_import_tariff_eur"
CONF_INITIAL_FEEDIN_TARIFF = "initial_feedin_tariff_eur"

# Fenecon FEMS source entities
CONF_ENTITY_PV_PRODUCTION = "entity_pv_production"
CONF_ENTITY_GRID_IMPORT = "entity_grid_import"
CONF_ENTITY_GRID_EXPORT = "entity_grid_export"
CONF_ENTITY_BATTERY_CHARGE = "entity_battery_charge"
CONF_ENTITY_BATTERY_DISCHARGE = "entity_battery_discharge"
CONF_ENTITY_HOUSE_CONSUMPTION = "entity_house_consumption"

# Consumer source entities
CONF_ENTITIES_HEAT_PUMP = "entities_heat_pump"
CONF_ENTITIES_EV = "entities_ev"
CONF_OTHER_CONSUMERS = "other_consumers"

# Import modes
IMPORT_MODE_FILL_GAPS = "fill_gaps"
IMPORT_MODE_OVERWRITE = "overwrite"

# Granularities for coarse/manual records
GRANULARITY_HOUR = "hour"
GRANULARITY_DAY = "day"
GRANULARITY_MONTH = "month"

# Report period presets
PERIOD_DAY = "day"
PERIOD_MONTH = "month"
PERIOD_YEAR = "year"
PERIOD_SINCE_COMMISSIONING = "since_commissioning"
PERIOD_CUSTOM = "custom"

# Coordinator update interval
DEFAULT_SCAN_INTERVAL_SECONDS = 60
