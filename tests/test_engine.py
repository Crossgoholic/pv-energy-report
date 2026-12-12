"""Unit tests for the pure PV Energy Report domain calculation engine."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from custom_components.pv_energy_report.const import (
    CAT_EV,
    CAT_HEAT_PUMP,
    CAT_OTHER_TOTAL,
    CAT_RESIDUAL,
    CAT_TOTAL_HOUSE,
    GRANULARITY_MONTH,
    PERIOD_CUSTOM,
    PERIOD_DAY,
    PERIOD_MONTH,
    PERIOD_SINCE_COMMISSIONING,
)
from custom_components.pv_energy_report.engine import (
    allocate_interval,
    build_report,
    compute_amortization,
    compute_house_balance,
    report_to_csv,
    resolve_tariff,
    split_delta_across_slots,
)
from custom_components.pv_energy_report.models import (
    CoarseRecord,
    IntervalRecord,
    StartingBalance,
    SubConsumerConfig,
    TariffPeriod,
)


def test_house_balance_direct_and_fallback() -> None:
    """Verify FEMS balance fallback matches direct consumption and counts battery 100% PV."""
    rec_fallback = IntervalRecord(
        slot_start=datetime(2026, 6, 1, 12, 0),
        pv_production_kwh=4.0,
        grid_import_kwh=0.5,
        grid_export_kwh=1.5,
        battery_charge_kwh=1.0,
        battery_discharge_kwh=0.5,
        direct_house_consumption_kwh=None,
    )
    total, pv_total, pv_direct, pv_battery = compute_house_balance(rec_fallback)
    # 4.0 + 0.5 - 1.5 + 0.5 - 1.0 = 2.5 kWh
    assert total == pytest.approx(2.5)
    # 2.5 - 0.5 grid import = 2.0 kWh PV
    assert pv_total == pytest.approx(2.0)
    assert pv_battery == pytest.approx(0.5)
    assert pv_direct == pytest.approx(1.5)


def test_proportional_allocation_and_residual() -> None:
    """Verify proportional PV allocation across heat pump, EV, other sub-consumers, and residual."""
    rec = IntervalRecord(
        slot_start=datetime(2026, 6, 1, 13, 0),
        grid_import_kwh=2.0,
        direct_house_consumption_kwh=10.0,
        battery_discharge_kwh=2.0,
        consumer_kwh={
            CAT_HEAT_PUMP: 3.0,
            CAT_EV: 4.0,
            "other:pool": 1.0,
        },
    )
    allocated, warning = allocate_interval(rec)
    assert warning is None
    # House PV ratio = (10 - 2) / 10 = 80%
    assert allocated[CAT_TOTAL_HOUSE] == pytest.approx((10.0, 8.0))
    assert allocated[CAT_HEAT_PUMP] == pytest.approx((3.0, 2.4))
    assert allocated[CAT_EV] == pytest.approx((4.0, 3.2))
    assert allocated["other:pool"] == pytest.approx((1.0, 0.8))
    # Residual = 10 - (3 + 4 + 1) = 2 kWh total, 1.6 kWh PV
    assert allocated[CAT_RESIDUAL] == pytest.approx((2.0, 1.6))


def test_measurement_offset_protection_caps_pv_and_clamps_residual() -> None:
    """When measured sum > house total, residual is 0 and PV sum never exceeds house PV."""
    rec = IntervalRecord(
        slot_start=datetime(2026, 6, 1, 14, 0),
        grid_import_kwh=2.0,
        direct_house_consumption_kwh=5.0,  # PV house = 3.0 kWh
        consumer_kwh={
            CAT_HEAT_PUMP: 4.0,
            CAT_EV: 6.0,
        },
    )
    allocated, warning = allocate_interval(rec)
    assert warning is not None
    assert warning.code == "measurement_offset"
    assert allocated[CAT_RESIDUAL] == (0.0, 0.0)
    assert allocated[CAT_HEAT_PUMP][0] == pytest.approx(4.0)
    assert allocated[CAT_EV][0] == pytest.approx(6.0)
    # Sum of allocated consumer PV must equal house PV (3.0 kWh)
    assert allocated[CAT_HEAT_PUMP][1] + allocated[CAT_EV][1] == pytest.approx(3.0)
    assert allocated[CAT_HEAT_PUMP][1] == pytest.approx(1.2)
    assert allocated[CAT_EV][1] == pytest.approx(1.8)


def test_split_delta_across_slots_outage_smoothing() -> None:
    """Verify multi-interval gap splitting allocates proportionally across 15-min slots."""
    start = datetime(2026, 6, 1, 10, 0)
    end = datetime(2026, 6, 1, 11, 0)
    slots = split_delta_across_slots(start, end, 4.0)
    assert len(slots) == 4
    assert all(val == pytest.approx(1.0) for val in slots.values())

    # Partial overlap: 10:05 to 10:20 -> 10 min in 10:00, 5 min in 10:15
    partial = split_delta_across_slots(
        datetime(2026, 6, 1, 10, 5),
        datetime(2026, 6, 1, 10, 20),
        3.0,
    )
    assert partial[datetime(2026, 6, 1, 10, 0)] == pytest.approx(2.0)
    assert partial[datetime(2026, 6, 1, 10, 15)] == pytest.approx(1.0)


def test_coarse_monthly_bosch_allocation_preserves_period_pv_ratio() -> None:
    """Coarse monthly Bosch app entry gets exact monthly house PV ratio."""
    intervals = [
        IntervalRecord(
            slot_start=datetime(2026, 11, 1, 12, 0),
            direct_house_consumption_kwh=600.0,
            grid_import_kwh=300.0,  # 50% PV
        ),
        IntervalRecord(
            slot_start=datetime(2026, 11, 15, 12, 0),
            direct_house_consumption_kwh=400.0,
            grid_import_kwh=300.0,  # 25% PV -> total month = 400 / 1000 = 40% PV
        ),
    ]
    coarse = [
        CoarseRecord(
            period_start=datetime(2026, 11, 1),
            granularity=GRANULARITY_MONTH,
            consumer_key=CAT_HEAT_PUMP,
            total_kwh=300.0,
            source="manual_app",
        )
    ]
    tariffs = [TariffPeriod(date(2026, 1, 1), import_price_eur=0.30, feedin_price_eur=0.08)]
    report = build_report(
        intervals=intervals,
        coarse_records=coarse,
        tariffs=tariffs,
        starting_balances=[],
        sub_consumers=[],
        commissioning_date=date(2026, 1, 1),
        net_investment_eur=10000.0,
        annual_operating_cost_eur=0.0,
        preset=PERIOD_MONTH,
        reference_date=date(2026, 11, 20),
    )
    hp = next(c for c in report.categories if c.key == CAT_HEAT_PUMP)
    assert hp.total_kwh == pytest.approx(300.0)
    assert hp.pv_kwh == pytest.approx(120.0)
    assert hp.pv_share_pct == pytest.approx(40.0)
    assert hp.savings_eur == pytest.approx(36.0)


def test_tariff_periods_and_amortization_forecast() -> None:
    """Verify date-scoped tariffs, starting balances, operating costs, and forecast."""
    tariffs = [
        TariffPeriod(date(2025, 1, 1), import_price_eur=0.30, feedin_price_eur=0.08),
        TariffPeriod(date(2026, 1, 1), import_price_eur=0.40, feedin_price_eur=0.08),
    ]
    assert resolve_tariff(date(2025, 6, 1), tariffs).import_price_eur == 0.30
    assert resolve_tariff(date(2026, 2, 1), tariffs).import_price_eur == 0.40

    intervals = [
        IntervalRecord(
            slot_start=datetime(2026, 2, 1, 12, 0),
            direct_house_consumption_kwh=1000.0,
            grid_import_kwh=0.0,
            grid_export_kwh=500.0,
        ),
    ]
    starting = [
        StartingBalance(
            category_key=CAT_TOTAL_HOUSE,
            total_kwh=500.0,
            pv_kwh=400.0,
            import_savings_eur=120.0,
            feedin_revenue_eur=40.0,
        )
    ]
    amort = compute_amortization(
        all_intervals=intervals,
        tariffs=tariffs,
        starting_balances=starting,
        commissioning_date=date(2025, 1, 1),
        net_investment_eur=1000.0,
        annual_operating_cost_eur=0.0,
        as_of_date=date(2026, 3, 1),
    )
    # 1000 * 0.40 + 120 = 520 savings; 500 * 0.08 + 40 = 80 feedin -> 600 EUR
    assert amort.import_savings_eur == pytest.approx(520.0)
    assert amort.feedin_revenue_eur == pytest.approx(80.0)
    assert amort.net_yield_eur == pytest.approx(600.0)
    assert amort.remaining_eur == pytest.approx(400.0)
    assert amort.amortization_pct == pytest.approx(60.0)
    assert amort.is_amortized is False
    assert amort.estimated_amortization_date is not None


def test_amortization_tiny_yield_does_not_overflow_date() -> None:
    """Tiny initial yield must return None instead of raising OverflowError on date.max."""
    intervals = [
        IntervalRecord(
            slot_start=datetime(2026, 12, 12, 10, 0),
            direct_house_consumption_kwh=0.001,
            grid_import_kwh=0.0,
        )
    ]
    tariffs = [TariffPeriod(date(2026, 12, 12), import_price_eur=0.30, feedin_price_eur=0.08)]
    amort = compute_amortization(
        all_intervals=intervals,
        tariffs=tariffs,
        starting_balances=[],
        commissioning_date=date(2026, 12, 12),
        net_investment_eur=25000.0,
        annual_operating_cost_eur=0.0,
        as_of_date=date(2026, 12, 12),
    )
    assert amort.is_amortized is False
    assert amort.estimated_amortization_date is None


def test_sub_consumers_and_csv_export() -> None:
    """Verify 'Andere Verbraucher' children roll up and CSV export includes children & amortization."""
    intervals = [
        IntervalRecord(
            slot_start=datetime(2026, 7, 10, 12, 0),
            direct_house_consumption_kwh=10.0,
            grid_import_kwh=2.0,
            grid_export_kwh=5.0,
            consumer_kwh={"other:pool": 2.0, "other:klima": 1.0},
        )
    ]
    subs = [
        SubConsumerConfig("pool", "Pool", ["sensor.pool_kwh"]),
        SubConsumerConfig("klima", "Klimaanlage", ["sensor.klima_kwh"]),
    ]
    report = build_report(
        intervals=intervals,
        coarse_records=[],
        tariffs=[TariffPeriod(date(2026, 1, 1), 0.35, 0.08)],
        starting_balances=[],
        sub_consumers=subs,
        commissioning_date=date(2026, 1, 1),
        net_investment_eur=15000.0,
        annual_operating_cost_eur=100.0,
        preset=PERIOD_CUSTOM,
        custom_start=date(2026, 7, 1),
        custom_end=date(2026, 7, 31),
        reference_date=date(2026, 7, 31),
    )
    other = next(c for c in report.categories if c.key == CAT_OTHER_TOTAL)
    assert other.total_kwh == pytest.approx(3.0)
    assert other.pv_kwh == pytest.approx(2.4)
    assert len(other.children) == 2

    csv_text = report_to_csv(report)
    assert "Andere Verbraucher;Pool;2.000;1.600" in csv_text
    assert "Andere Verbraucher;Klimaanlage;1.000;0.800" in csv_text
    assert "Amortisationsgrad (%)" in csv_text

    # Also test day preset
    day_report = build_report(
        intervals=intervals,
        coarse_records=[],
        tariffs=[TariffPeriod(date(2026, 1, 1), 0.35, 0.08)],
        starting_balances=[],
        sub_consumers=subs,
        commissioning_date=date(2026, 1, 1),
        net_investment_eur=15000.0,
        annual_operating_cost_eur=0.0,
        preset=PERIOD_DAY,
        reference_date=date(2026, 7, 10),
    )
    assert len(day_report.series) == 1
    assert day_report.series[0].label == "12:00"

    since_report = build_report(
        intervals=intervals,
        coarse_records=[],
        tariffs=[TariffPeriod(date(2026, 1, 1), 0.35, 0.08)],
        starting_balances=[StartingBalance(CAT_TOTAL_HOUSE, total_kwh=100.0, pv_kwh=80.0, import_savings_eur=28.0)],
        sub_consumers=subs,
        commissioning_date=date(2026, 1, 1),
        net_investment_eur=15000.0,
        annual_operating_cost_eur=0.0,
        preset=PERIOD_SINCE_COMMISSIONING,
        reference_date=date(2026, 7, 10),
    )
    total_cat = next(c for c in since_report.categories if c.key == CAT_TOTAL_HOUSE)
    assert total_cat.total_kwh == pytest.approx(110.0)
