"""Domain models for PV Energy Report."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime


@dataclass(slots=True)
class SubConsumerConfig:
    """Configuration for a named sub-consumer inside 'Andere Verbraucher'."""

    consumer_id: str
    name: str
    entities: list[str] = field(default_factory=list)


@dataclass(slots=True)
class TariffPeriod:
    """Date-scoped electricity import and feed-in tariffs in EUR/kWh."""

    valid_from: date
    import_price_eur: float
    feedin_price_eur: float


@dataclass(slots=True)
class StartingBalance:
    """Baseline kWh and yield prior to detailed digital records."""

    category_key: str
    total_kwh: float = 0.0
    pv_kwh: float = 0.0
    import_savings_eur: float = 0.0
    feedin_revenue_eur: float = 0.0


@dataclass(slots=True)
class IntervalRecord:
    """Single 15-minute energy interval (all energy values in kWh)."""

    slot_start: datetime
    pv_production_kwh: float = 0.0
    grid_import_kwh: float = 0.0
    grid_export_kwh: float = 0.0
    battery_charge_kwh: float = 0.0
    battery_discharge_kwh: float = 0.0
    direct_house_consumption_kwh: float | None = None
    # Keyed by category_key ("heat_pump", "ev") or sub-consumer key ("other:<id>")
    consumer_kwh: dict[str, float] = field(default_factory=dict)


@dataclass(slots=True)
class CoarseRecord:
    """Coarse (hour/day/month) energy entry for manual app entries or coarse CSVs."""

    period_start: datetime
    granularity: str  # "hour" | "day" | "month"
    consumer_key: str  # e.g. "heat_pump", "ev", "other:<id>", or "house_balance"
    total_kwh: float
    source: str = "manual"
    # Optional explicit house totals for coarse FEMS CSVs
    pv_kwh: float | None = None
    grid_import_kwh: float | None = None
    grid_export_kwh: float | None = None
    battery_discharge_kwh: float | None = None


@dataclass(slots=True)
class CategoryBreakdown:
    """Aggregated energy & savings metrics for a single category or sub-consumer."""

    key: str
    label: str
    total_kwh: float = 0.0
    pv_kwh: float = 0.0
    grid_kwh: float = 0.0
    pv_share_pct: float = 0.0
    savings_eur: float = 0.0
    children: list[CategoryBreakdown] = field(default_factory=list)


@dataclass(slots=True)
class SeriesPoint:
    """Single time-bucket point for stacked charts."""

    label: str
    bucket_start: str
    categories: dict[str, dict[str, float]] = field(default_factory=dict)


@dataclass(slots=True)
class AmortizationSummary:
    """Cashflow-based PV & battery amortization summary."""

    commissioning_date: date
    net_investment_eur: float
    annual_operating_cost_eur: float
    operating_costs_to_date_eur: float
    import_savings_eur: float
    feedin_revenue_eur: float
    gross_yield_eur: float
    net_yield_eur: float
    amortization_pct: float
    remaining_eur: float
    avg_monthly_net_yield_eur: float
    estimated_amortization_date: date | None
    is_amortized: bool


@dataclass(slots=True)
class DiagnosticWarning:
    """Plausibility or sensor-gap diagnostic note."""

    timestamp: str
    code: str
    message: str


@dataclass(slots=True)
class ReportResult:
    """Complete report payload returned to the UI and CSV exporter."""

    period_start: str
    period_end: str
    categories: list[CategoryBreakdown]
    series: list[SeriesPoint]
    amortization: AmortizationSummary
    warnings: list[DiagnosticWarning] = field(default_factory=list)
    pv_direct_kwh: float = 0.0
    pv_battery_kwh: float = 0.0
    grid_export_kwh: float = 0.0
