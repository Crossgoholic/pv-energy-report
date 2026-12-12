"""Pure domain calculation engine for PV Energy Report."""

from __future__ import annotations

import calendar
import csv
import io
import math
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from .const import (
    CAT_EV,
    CAT_HEAT_PUMP,
    CAT_OTHER_TOTAL,
    CAT_RESIDUAL,
    CAT_TOTAL_HOUSE,
    CATEGORY_LABELS_DE,
    GRANULARITY_DAY,
    GRANULARITY_HOUR,
    GRANULARITY_MONTH,
    INTERVAL_MINUTES,
    PERIOD_CUSTOM,
    PERIOD_DAY,
    PERIOD_MONTH,
    PERIOD_SINCE_COMMISSIONING,
    PERIOD_YEAR,
)
from .models import (
    AmortizationSummary,
    CategoryBreakdown,
    CoarseRecord,
    DiagnosticWarning,
    IntervalRecord,
    ReportResult,
    SeriesPoint,
    StartingBalance,
    SubConsumerConfig,
    TariffPeriod,
)


def floor_to_slot(dt: datetime, minutes: int = INTERVAL_MINUTES) -> datetime:
    """Round a datetime down to the nearest 15-minute slot boundary."""
    floored_min = (dt.minute // minutes) * minutes
    return dt.replace(minute=floored_min, second=0, microsecond=0)


def split_delta_across_slots(
    start_dt: datetime,
    end_dt: datetime,
    delta_kwh: float,
    minutes: int = INTERVAL_MINUTES,
) -> dict[datetime, float]:
    """Split an energy delta across 15-minute slots proportionally to overlap duration.

    Handles both normal updates crossing a slot boundary and multi-slot outage
    recovery (Ausfall-Glättung) uniformly.
    """
    if delta_kwh <= 0:
        return {}
    if end_dt <= start_dt:
        return {floor_to_slot(end_dt, minutes): delta_kwh}

    total_seconds = (end_dt - start_dt).total_seconds()
    slot = floor_to_slot(start_dt, minutes)
    step = timedelta(minutes=minutes)
    allocations: dict[datetime, float] = {}

    while slot < end_dt:
        slot_end = slot + step
        overlap_start = max(start_dt, slot)
        overlap_end = min(end_dt, slot_end)
        overlap_seconds = (overlap_end - overlap_start).total_seconds()
        if overlap_seconds > 0:
            allocations[slot] = delta_kwh * (overlap_seconds / total_seconds)
        slot = slot_end

    return allocations


def compute_house_balance(record: IntervalRecord) -> tuple[float, float, float, float]:
    """Return (total_house_kwh, pv_total_kwh, pv_direct_kwh, pv_battery_kwh) for a slot.

    Uses direct house consumption if available, otherwise FEMS energy balance.
    Battery discharge is 100% PV-covered (battery is never grid-charged).
    """
    if (
        record.direct_house_consumption_kwh is not None
        and record.direct_house_consumption_kwh >= 0
    ):
        total_house = record.direct_house_consumption_kwh
    else:
        total_house = max(
            0.0,
            record.pv_production_kwh
            + record.grid_import_kwh
            - record.grid_export_kwh
            + record.battery_discharge_kwh
            - record.battery_charge_kwh,
        )

    pv_total = min(total_house, max(0.0, total_house - record.grid_import_kwh))
    pv_battery = min(pv_total, max(0.0, record.battery_discharge_kwh))
    pv_direct = max(0.0, pv_total - pv_battery)
    return total_house, pv_total, pv_direct, pv_battery


def allocate_interval(
    record: IntervalRecord,
) -> tuple[dict[str, tuple[float, float]], DiagnosticWarning | None]:
    """Allocate total and PV kWh for a single 15-minute slot across all consumer keys.

    Returns a mapping `{key: (total_kwh, pv_kwh)}` for `total_house`, `residual`,
    and each measured consumer key present in `record.consumer_kwh`, plus an
    optional `DiagnosticWarning` if measured consumers exceed total house load.
    """
    total_house, pv_total, _, _ = compute_house_balance(record)
    pv_ratio = (pv_total / total_house) if total_house > 0 else 0.0

    measured: dict[str, float] = {
        key: max(0.0, val)
        for key, val in record.consumer_kwh.items()
        if val > 0
    }
    measured_sum = sum(measured.values())

    allocated: dict[str, tuple[float, float]] = {
        CAT_TOTAL_HOUSE: (total_house, pv_total),
    }
    warning: DiagnosticWarning | None = None

    if measured_sum <= total_house or measured_sum <= 0:
        residual_total = max(0.0, total_house - measured_sum)
        allocated[CAT_RESIDUAL] = (residual_total, residual_total * pv_ratio)
        for key, val in measured.items():
            allocated[key] = (val, val * pv_ratio)
    else:
        # Messversatz-Schutz: clamp residual to 0 and scale PV shares proportionally
        # so total allocated PV never exceeds actual house PV consumption.
        allocated[CAT_RESIDUAL] = (0.0, 0.0)
        pv_scale = pv_total / measured_sum if measured_sum > 0 else 0.0
        for key, val in measured.items():
            allocated[key] = (val, val * pv_scale)
        warning = DiagnosticWarning(
            timestamp=record.slot_start.isoformat(),
            code="measurement_offset",
            message=(
                f"Messversatz in {record.slot_start.strftime('%Y-%m-%d %H:%M')}: "
                f"Summe Einzelverbraucher ({measured_sum:.3f} kWh) > "
                f"Gesamtverbrauch ({total_house:.3f} kWh). "
                "Übriger Haushalt auf 0 kWh geklemmt und PV-Anteile proportional gedeckelt."
            ),
        )

    return allocated, warning


def resolve_tariff(target_date: date, tariffs: list[TariffPeriod]) -> TariffPeriod:
    """Return the active tariff period for `target_date`."""
    if not tariffs:
        return TariffPeriod(valid_from=target_date, import_price_eur=0.0, feedin_price_eur=0.0)
    ordered = sorted(tariffs, key=lambda t: t.valid_from)
    active = ordered[0]
    for period in ordered:
        if period.valid_from <= target_date:
            active = period
        else:
            break
    return active


def coarse_period_bounds(period_start: datetime, granularity: str) -> tuple[datetime, datetime]:
    """Return inclusive-start, exclusive-end datetimes for a coarse granularity bucket."""
    if granularity == GRANULARITY_HOUR:
        start = period_start.replace(minute=0, second=0, microsecond=0)
        return start, start + timedelta(hours=1)
    if granularity == GRANULARITY_DAY:
        start = period_start.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start + timedelta(days=1)
    if granularity == GRANULARITY_MONTH:
        start = period_start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        days_in_month = calendar.monthrange(start.year, start.month)[1]
        return start, start + timedelta(days=days_in_month)
    raise ValueError(f"Unsupported granularity: {granularity}")


def expand_coarse_records(
    intervals: list[IntervalRecord],
    coarse_records: list[CoarseRecord],
) -> list[IntervalRecord]:
    """Merge coarse (hour/day/month) records into a slot-aligned working list.

    Coarse consumer values are distributed across slots within their period
    proportionally to house consumption (which preserves the exact finest-common-
    granularity PV ratio: sum(C * (h_i/H) * (pv_i/h_i)) == C * (PV / H)).
    """
    by_slot: dict[datetime, IntervalRecord] = {
        rec.slot_start: IntervalRecord(
            slot_start=rec.slot_start,
            pv_production_kwh=rec.pv_production_kwh,
            grid_import_kwh=rec.grid_import_kwh,
            grid_export_kwh=rec.grid_export_kwh,
            battery_charge_kwh=rec.battery_charge_kwh,
            battery_discharge_kwh=rec.battery_discharge_kwh,
            direct_house_consumption_kwh=rec.direct_house_consumption_kwh,
            consumer_kwh=dict(rec.consumer_kwh),
        )
        for rec in intervals
    }

    # First apply coarse house_balance records if no 15-min slots cover the period
    for coarse in coarse_records:
        if coarse.consumer_key != "house_balance":
            continue
        p_start, p_end = coarse_period_bounds(coarse.period_start, coarse.granularity)
        existing = [s for s in by_slot if p_start <= s < p_end]
        if existing:
            continue
        # Create a single representative slot at period start for coarse-only history
        pv_val = coarse.pv_kwh or 0.0
        grid_imp = (
            coarse.grid_import_kwh
            if coarse.grid_import_kwh is not None
            else max(0.0, coarse.total_kwh - pv_val)
        )
        by_slot[p_start] = IntervalRecord(
            slot_start=p_start,
            pv_production_kwh=pv_val,
            grid_import_kwh=grid_imp,
            grid_export_kwh=coarse.grid_export_kwh or 0.0,
            battery_discharge_kwh=coarse.battery_discharge_kwh or 0.0,
            direct_house_consumption_kwh=coarse.total_kwh,
        )

    # Now distribute coarse consumer entries across house slots in each period
    for coarse in coarse_records:
        if coarse.consumer_key == "house_balance" or coarse.total_kwh <= 0:
            continue
        p_start, p_end = coarse_period_bounds(coarse.period_start, coarse.granularity)
        period_slots = sorted(s for s in by_slot if p_start <= s < p_end)

        if not period_slots:
            rec = by_slot.setdefault(
                p_start,
                IntervalRecord(slot_start=p_start, direct_house_consumption_kwh=coarse.total_kwh),
            )
            rec.consumer_kwh[coarse.consumer_key] = (
                rec.consumer_kwh.get(coarse.consumer_key, 0.0) + coarse.total_kwh
            )
            continue

        weights = {s: compute_house_balance(by_slot[s])[0] for s in period_slots}
        total_weight = sum(weights.values())
        for s in period_slots:
            share = (weights[s] / total_weight) if total_weight > 0 else (1.0 / len(period_slots))
            rec = by_slot[s]
            rec.consumer_kwh[coarse.consumer_key] = (
                rec.consumer_kwh.get(coarse.consumer_key, 0.0) + coarse.total_kwh * share
            )

    return [by_slot[s] for s in sorted(by_slot)]


def resolve_period_range(
    preset: str,
    reference_date: date,
    commissioning_date: date,
    custom_start: date | None = None,
    custom_end: date | None = None,
) -> tuple[date, date]:
    """Resolve inclusive start and end dates for a report period preset."""
    if preset == PERIOD_DAY:
        return reference_date, reference_date
    if preset == PERIOD_MONTH:
        start = reference_date.replace(day=1)
        last_day = calendar.monthrange(reference_date.year, reference_date.month)[1]
        return start, reference_date.replace(day=last_day)
    if preset == PERIOD_YEAR:
        return date(reference_date.year, 1, 1), date(reference_date.year, 12, 31)
    if preset == PERIOD_SINCE_COMMISSIONING:
        return commissioning_date, reference_date
    if preset == PERIOD_CUSTOM:
        start = custom_start or commissioning_date
        end = custom_end or reference_date
        if end < start:
            start, end = end, start
        return start, end
    raise ValueError(f"Unknown period preset: {preset}")


def _bucket_key_and_label(dt: datetime, preset: str, span_days: int) -> tuple[str, str]:
    """Determine chart aggregation bucket key and display label for a slot."""
    if preset == PERIOD_DAY or span_days <= 2:
        bucket = dt.replace(minute=0, second=0, microsecond=0)
        return bucket.isoformat(), bucket.strftime("%H:%M")
    if span_days <= 45:
        bucket = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        return bucket.isoformat(), bucket.strftime("%d.%m.")
    bucket = dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return bucket.isoformat(), bucket.strftime("%Y-%m")


def compute_amortization(
    all_intervals: list[IntervalRecord],
    tariffs: list[TariffPeriod],
    starting_balances: list[StartingBalance],
    commissioning_date: date,
    net_investment_eur: float,
    annual_operating_cost_eur: float,
    as_of_date: date,
) -> AmortizationSummary:
    """Compute cumulative cashflow amortization and 12-month rolling forecast."""
    import_savings = sum(sb.import_savings_eur for sb in starting_balances)
    feedin_revenue = sum(sb.feedin_revenue_eur for sb in starting_balances)

    monthly_yields: dict[tuple[int, int], float] = defaultdict(float)

    for rec in all_intervals:
        rec_date = rec.slot_start.date()
        if rec_date > as_of_date:
            continue
        _, pv_total, _, _ = compute_house_balance(rec)
        tariff = resolve_tariff(rec_date, tariffs)
        slot_import_savings = pv_total * tariff.import_price_eur
        slot_feedin_rev = max(0.0, rec.grid_export_kwh) * tariff.feedin_price_eur
        import_savings += slot_import_savings
        feedin_revenue += slot_feedin_rev
        monthly_yields[(rec_date.year, rec_date.month)] += slot_import_savings + slot_feedin_rev

    gross_yield = import_savings + feedin_revenue
    elapsed_days = max(0, (as_of_date - commissioning_date).days)
    operating_costs = annual_operating_cost_eur * (elapsed_days / 365.25)
    net_yield = gross_yield - operating_costs
    remaining = max(0.0, net_investment_eur - net_yield)

    if net_investment_eur > 0:
        amortization_pct = min(100.0, max(0.0, (net_yield / net_investment_eur) * 100.0))
    else:
        amortization_pct = 100.0 if net_yield >= 0 else 0.0

    # Rolling 12-month average net yield
    cutoff_month_start = (as_of_date.replace(day=1) - timedelta(days=335)).replace(day=1)
    recent_gross = sum(
        val
        for (y, m), val in monthly_yields.items()
        if date(y, m, 1) >= cutoff_month_start
    )
    active_months = max(
        1.0,
        min(12.0, max(1, elapsed_days) / 30.4375),
    )
    if recent_gross > 0:
        avg_monthly_net = (recent_gross / active_months) - (annual_operating_cost_eur / 12.0)
    else:
        total_months = max(1.0, elapsed_days / 30.4375)
        avg_monthly_net = net_yield / total_months

    is_amortized = remaining <= 0.0
    estimated_date: date | None
    if is_amortized:
        estimated_date = as_of_date
    elif avg_monthly_net > 0 and math.isfinite(avg_monthly_net):
        days_left_float = (remaining / avg_monthly_net) * 30.4375
        max_days = min((date.max - as_of_date).days, 36525)
        if 0 <= days_left_float <= max_days:
            estimated_date = as_of_date + timedelta(days=round(days_left_float))
        else:
            estimated_date = None
    else:
        estimated_date = None

    return AmortizationSummary(
        commissioning_date=commissioning_date,
        net_investment_eur=round(net_investment_eur, 2),
        annual_operating_cost_eur=round(annual_operating_cost_eur, 2),
        operating_costs_to_date_eur=round(operating_costs, 2),
        import_savings_eur=round(import_savings, 2),
        feedin_revenue_eur=round(feedin_revenue, 2),
        gross_yield_eur=round(gross_yield, 2),
        net_yield_eur=round(net_yield, 2),
        amortization_pct=round(amortization_pct, 2),
        remaining_eur=round(remaining, 2),
        avg_monthly_net_yield_eur=round(avg_monthly_net, 2),
        estimated_amortization_date=estimated_date,
        is_amortized=is_amortized,
    )


def build_report(
    intervals: list[IntervalRecord],
    coarse_records: list[CoarseRecord],
    tariffs: list[TariffPeriod],
    starting_balances: list[StartingBalance],
    sub_consumers: list[SubConsumerConfig],
    commissioning_date: date,
    net_investment_eur: float,
    annual_operating_cost_eur: float,
    preset: str = PERIOD_MONTH,
    reference_date: date | None = None,
    custom_start: date | None = None,
    custom_end: date | None = None,
    extra_warnings: list[DiagnosticWarning] | None = None,
) -> ReportResult:
    """Build complete report breakdown, chart series, warnings, and amortization summary."""
    ref_date = reference_date or date.today()
    start_date, end_date = resolve_period_range(
        preset, ref_date, commissioning_date, custom_start, custom_end
    )
    span_days = max(1, (end_date - start_date).days + 1)

    merged_slots = expand_coarse_records(intervals, coarse_records)

    amortization = compute_amortization(
        all_intervals=merged_slots,
        tariffs=tariffs,
        starting_balances=starting_balances,
        commissioning_date=commissioning_date,
        net_investment_eur=net_investment_eur,
        annual_operating_cost_eur=annual_operating_cost_eur,
        as_of_date=ref_date,
    )

    start_dt = datetime.combine(start_date, time.min)
    end_dt = datetime.combine(end_date + timedelta(days=1), time.min)

    totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])  # total, pv, savings
    series_map: dict[str, dict[str, dict[str, float]]] = {}
    series_labels: dict[str, str] = {}
    warnings: list[DiagnosticWarning] = list(extra_warnings or [])

    pv_direct_sum = 0.0
    pv_battery_sum = 0.0
    grid_export_sum = 0.0

    include_starting_balances = preset == PERIOD_SINCE_COMMISSIONING or (
        start_date <= commissioning_date
    )
    if include_starting_balances:
        for sb in starting_balances:
            totals[sb.category_key][0] += sb.total_kwh
            totals[sb.category_key][1] += sb.pv_kwh
            totals[sb.category_key][2] += sb.import_savings_eur

    for rec in merged_slots:
        if not (start_dt <= rec.slot_start < end_dt):
            continue
        _, _, pv_direct, pv_battery = compute_house_balance(rec)
        pv_direct_sum += pv_direct
        pv_battery_sum += pv_battery
        grid_export_sum += max(0.0, rec.grid_export_kwh)

        allocated, warning = allocate_interval(rec)
        if warning is not None:
            warnings.append(warning)

        tariff = resolve_tariff(rec.slot_start.date(), tariffs)
        b_key, b_label = _bucket_key_and_label(rec.slot_start, preset, span_days)
        series_labels[b_key] = b_label
        bucket = series_map.setdefault(b_key, {})

        for key, (t_kwh, p_kwh) in allocated.items():
            sav = p_kwh * tariff.import_price_eur
            totals[key][0] += t_kwh
            totals[key][1] += p_kwh
            totals[key][2] += sav

            # Roll up sub-consumers into other_total for stacked chart clarity
            chart_key = CAT_OTHER_TOTAL if key.startswith("other:") else key
            if chart_key not in bucket:
                bucket[chart_key] = {"total_kwh": 0.0, "pv_kwh": 0.0, "grid_kwh": 0.0}
            bucket[chart_key]["total_kwh"] += t_kwh
            bucket[chart_key]["pv_kwh"] += p_kwh
            bucket[chart_key]["grid_kwh"] += max(0.0, t_kwh - p_kwh)

    def make_breakdown(key: str, label: str, children: list[CategoryBreakdown] | None = None) -> CategoryBreakdown:
        t_kwh, p_kwh, sav = totals[key]
        grid_kwh = max(0.0, t_kwh - p_kwh)
        pct = (p_kwh / t_kwh * 100.0) if t_kwh > 0 else 0.0
        return CategoryBreakdown(
            key=key,
            label=label,
            total_kwh=round(t_kwh, 3),
            pv_kwh=round(p_kwh, 3),
            grid_kwh=round(grid_kwh, 3),
            pv_share_pct=round(pct, 1),
            savings_eur=round(sav, 2),
            children=children or [],
        )

    # Build expandable children for Andere Verbraucher
    known_other_keys = {f"other:{sc.consumer_id}": sc.name for sc in sub_consumers}
    for k in totals:
        if k.startswith("other:") and k not in known_other_keys:
            known_other_keys[k] = k.split(":", 1)[1]

    other_children: list[CategoryBreakdown] = []
    other_sum_t = 0.0
    other_sum_p = 0.0
    other_sum_s = 0.0
    for child_key, child_label in known_other_keys.items():
        child_bd = make_breakdown(child_key, child_label)
        other_children.append(child_bd)
        other_sum_t += totals[child_key][0]
        other_sum_p += totals[child_key][1]
        other_sum_s += totals[child_key][2]

    # Include any direct other_total starting balance if present
    totals[CAT_OTHER_TOTAL][0] += other_sum_t
    totals[CAT_OTHER_TOTAL][1] += other_sum_p
    totals[CAT_OTHER_TOTAL][2] += other_sum_s

    categories = [
        make_breakdown(CAT_TOTAL_HOUSE, CATEGORY_LABELS_DE[CAT_TOTAL_HOUSE]),
        make_breakdown(CAT_HEAT_PUMP, CATEGORY_LABELS_DE[CAT_HEAT_PUMP]),
        make_breakdown(CAT_EV, CATEGORY_LABELS_DE[CAT_EV]),
        make_breakdown(CAT_OTHER_TOTAL, CATEGORY_LABELS_DE[CAT_OTHER_TOTAL], other_children),
        make_breakdown(CAT_RESIDUAL, CATEGORY_LABELS_DE[CAT_RESIDUAL]),
    ]

    series = [
        SeriesPoint(
            label=series_labels[b_key],
            bucket_start=b_key,
            categories={
                cat_k: {m_k: round(m_v, 3) for m_k, m_v in metrics.items()}
                for cat_k, metrics in series_map[b_key].items()
            },
        )
        for b_key in sorted(series_map)
    ]

    return ReportResult(
        period_start=start_date.isoformat(),
        period_end=end_date.isoformat(),
        categories=categories,
        series=series,
        amortization=amortization,
        warnings=warnings[-50:],
        pv_direct_kwh=round(pv_direct_sum, 3),
        pv_battery_kwh=round(pv_battery_sum, 3),
        grid_export_kwh=round(grid_export_sum, 3),
    )


def report_to_csv(report: ReportResult) -> str:
    """Serialize a ReportResult into a semicolon-delimited UTF-8 CSV (Excel DE friendly)."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(
        [
            "Zeitraum Start",
            "Zeitraum Ende",
            "Kategorie",
            "Unterkategorie",
            "Verbrauch Total (kWh)",
            "Verbrauch PV (kWh)",
            "Netzbezug (kWh)",
            "PV-Anteil (%)",
            "Einsparung (EUR)",
        ]
    )

    for cat in report.categories:
        writer.writerow(
            [
                report.period_start,
                report.period_end,
                cat.label,
                "",
                f"{cat.total_kwh:.3f}",
                f"{cat.pv_kwh:.3f}",
                f"{cat.grid_kwh:.3f}",
                f"{cat.pv_share_pct:.1f}",
                f"{cat.savings_eur:.2f}",
            ]
        )
        for child in cat.children:
            writer.writerow(
                [
                    report.period_start,
                    report.period_end,
                    cat.label,
                    child.label,
                    f"{child.total_kwh:.3f}",
                    f"{child.pv_kwh:.3f}",
                    f"{child.grid_kwh:.3f}",
                    f"{child.pv_share_pct:.1f}",
                    f"{child.savings_eur:.2f}",
                ]
            )

    writer.writerow([])
    amort = report.amortization
    writer.writerow(["Amortisation", "Wert"])
    writer.writerow(["Netto-Investitionskosten (EUR)", f"{amort.net_investment_eur:.2f}"])
    writer.writerow(["Eingesparte Bezugskosten (EUR)", f"{amort.import_savings_eur:.2f}"])
    writer.writerow(["Einspeisevergütung (EUR)", f"{amort.feedin_revenue_eur:.2f}"])
    writer.writerow(["Betriebskosten bisher (EUR)", f"{amort.operating_costs_to_date_eur:.2f}"])
    writer.writerow(["Netto-Gesamtertrag (EUR)", f"{amort.net_yield_eur:.2f}"])
    writer.writerow(["Amortisationsgrad (%)", f"{amort.amortization_pct:.2f}"])
    writer.writerow(["Restbetrag (EUR)", f"{amort.remaining_eur:.2f}"])
    writer.writerow(
        [
            "Prognose Amortisationsdatum",
            amort.estimated_amortization_date.isoformat()
            if amort.estimated_amortization_date
            else "nicht prognostizierbar",
        ]
    )
    return buf.getvalue()
