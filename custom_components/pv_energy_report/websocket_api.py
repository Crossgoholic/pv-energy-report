"""WebSocket API endpoints for the PV Energy Report sidebar panel."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import (
    CONF_COMMISSIONING_DATE,
    DOMAIN,
    IMPORT_MODE_FILL_GAPS,
    IMPORT_MODE_OVERWRITE,
    PERIOD_CUSTOM,
    PERIOD_DAY,
    PERIOD_MONTH,
    PERIOD_SINCE_COMMISSIONING,
    PERIOD_YEAR,
)
from .coordinator import PvEnergyReportCoordinator, merged_entry_config, parse_sub_consumers
from .engine import report_to_csv
from .importers import build_manual_coarse_record, parse_generic_csv, parse_goe_csv
from .models import ReportResult, StartingBalance, TariffPeriod


def _get_coordinator(hass: HomeAssistant, entry_id: str | None) -> PvEnergyReportCoordinator | None:
    entries: dict[str, PvEnergyReportCoordinator] = hass.data.get(DOMAIN, {}).get("entries", {})
    if not entries:
        return None
    if entry_id and entry_id in entries:
        return entries[entry_id]
    return next(iter(entries.values()))


def _serialize_report(report: ReportResult) -> dict[str, Any]:
    payload = asdict(report)
    amort = payload["amortization"]
    amort["commissioning_date"] = report.amortization.commissioning_date.isoformat()
    amort["estimated_amortization_date"] = (
        report.amortization.estimated_amortization_date.isoformat()
        if report.amortization.estimated_amortization_date
        else None
    )
    return payload


@callback
def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register all PV Energy Report WebSocket commands once."""
    if hass.data.get(DOMAIN, {}).get("ws_registered"):
        return

    websocket_api.async_register_command(hass, ws_get_report)
    websocket_api.async_register_command(hass, ws_export_csv)
    websocket_api.async_register_command(hass, ws_get_admin_data)
    websocket_api.async_register_command(hass, ws_save_tariffs)
    websocket_api.async_register_command(hass, ws_save_starting_balances)
    websocket_api.async_register_command(hass, ws_import_csv)
    websocket_api.async_register_command(hass, ws_add_manual_entry)
    websocket_api.async_register_command(hass, ws_run_ha_backfill)
    hass.data.setdefault(DOMAIN, {})["ws_registered"] = True


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/get_report",
        vol.Optional("entry_id"): str,
        vol.Optional("preset", default=PERIOD_MONTH): vol.In(
            [PERIOD_DAY, PERIOD_MONTH, PERIOD_YEAR, PERIOD_SINCE_COMMISSIONING, PERIOD_CUSTOM]
        ),
        vol.Optional("reference_date"): str,
        vol.Optional("start_date"): str,
        vol.Optional("end_date"): str,
    }
)
@websocket_api.async_response
async def ws_get_report(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return calculated report for the requested period."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None:
        connection.send_error(msg["id"], "not_found", "Keine PV Energy Report Instanz konfiguriert.")
        return

    ref_date = date.fromisoformat(msg["reference_date"]) if msg.get("reference_date") else None
    c_start = date.fromisoformat(msg["start_date"]) if msg.get("start_date") else None
    c_end = date.fromisoformat(msg["end_date"]) if msg.get("end_date") else None

    report = await hass.async_add_executor_job(
        coord.build_report_sync,
        msg["preset"],
        ref_date,
        c_start,
        c_end,
    )
    connection.send_result(msg["id"], _serialize_report(report))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/export_csv",
        vol.Optional("entry_id"): str,
        vol.Optional("preset", default=PERIOD_MONTH): vol.In(
            [PERIOD_DAY, PERIOD_MONTH, PERIOD_YEAR, PERIOD_SINCE_COMMISSIONING, PERIOD_CUSTOM]
        ),
        vol.Optional("reference_date"): str,
        vol.Optional("start_date"): str,
        vol.Optional("end_date"): str,
    }
)
@websocket_api.async_response
async def ws_export_csv(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Export current report view as semicolon-delimited CSV."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None:
        connection.send_error(msg["id"], "not_found", "Keine PV Energy Report Instanz konfiguriert.")
        return

    ref_date = date.fromisoformat(msg["reference_date"]) if msg.get("reference_date") else None
    c_start = date.fromisoformat(msg["start_date"]) if msg.get("start_date") else None
    c_end = date.fromisoformat(msg["end_date"]) if msg.get("end_date") else None

    report = await hass.async_add_executor_job(
        coord.build_report_sync,
        msg["preset"],
        ref_date,
        c_start,
        c_end,
    )
    csv_content = report_to_csv(report)
    connection.send_result(
        msg["id"],
        {
            "filename": f"pv_energy_report_{report.period_start}_{report.period_end}.csv",
            "csv_content": csv_content,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/get_admin_data",
        vol.Optional("entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_get_admin_data(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return tariffs, starting balances, sub-consumers, and diagnostics for admin tab."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None:
        connection.send_error(msg["id"], "not_found", "Keine PV Energy Report Instanz konfiguriert.")
        return

    def _load() -> dict[str, Any]:
        cfg = merged_entry_config(coord.entry)
        tariffs = [
            {
                "valid_from": t.valid_from.isoformat(),
                "import_price_eur": t.import_price_eur,
                "feedin_price_eur": t.feedin_price_eur,
            }
            for t in coord.storage.get_tariffs()
        ]
        balances = [asdict(sb) for sb in coord.storage.get_starting_balances()]
        sub_consumers = [asdict(sc) for sc in parse_sub_consumers(cfg)]
        warnings = [asdict(w) for w in coord.storage.get_warnings()]
        return {
            "entry_id": coord.entry.entry_id,
            "commissioning_date": str(cfg.get(CONF_COMMISSIONING_DATE, date.today().isoformat())),
            "tariffs": tariffs,
            "starting_balances": balances,
            "other_consumers": sub_consumers,
            "warnings": warnings,
        }

    connection.send_result(msg["id"], await hass.async_add_executor_job(_load))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/save_tariffs",
        vol.Optional("entry_id"): str,
        vol.Required("tariffs"): [
            {
                vol.Required("valid_from"): str,
                vol.Required("import_price_eur"): vol.Coerce(float),
                vol.Required("feedin_price_eur"): vol.Coerce(float),
            }
        ],
    }
)
@websocket_api.async_response
async def ws_save_tariffs(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Save tariff periods."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None:
        connection.send_error(msg["id"], "not_found", "Instanz nicht gefunden.")
        return

    tariffs = [
        TariffPeriod(
            valid_from=date.fromisoformat(t["valid_from"]),
            import_price_eur=float(t["import_price_eur"]),
            feedin_price_eur=float(t["feedin_price_eur"]),
        )
        for t in msg["tariffs"]
    ]
    await hass.async_add_executor_job(coord.storage.replace_tariffs, tariffs)
    await coord.async_request_refresh()
    connection.send_result(msg["id"], {"ok": True, "count": len(tariffs)})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/save_starting_balances",
        vol.Optional("entry_id"): str,
        vol.Required("balances"): [
            {
                vol.Required("category_key"): str,
                vol.Optional("total_kwh", default=0.0): vol.Coerce(float),
                vol.Optional("pv_kwh", default=0.0): vol.Coerce(float),
                vol.Optional("import_savings_eur", default=0.0): vol.Coerce(float),
                vol.Optional("feedin_revenue_eur", default=0.0): vol.Coerce(float),
            }
        ],
    }
)
@websocket_api.async_response
async def ws_save_starting_balances(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Save baseline starting balances."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None:
        connection.send_error(msg["id"], "not_found", "Instanz nicht gefunden.")
        return

    balances = [
        StartingBalance(
            category_key=b["category_key"],
            total_kwh=float(b["total_kwh"]),
            pv_kwh=float(b["pv_kwh"]),
            import_savings_eur=float(b["import_savings_eur"]),
            feedin_revenue_eur=float(b["feedin_revenue_eur"]),
        )
        for b in msg["balances"]
    ]
    await hass.async_add_executor_job(coord.storage.replace_starting_balances, balances)
    await coord.async_request_refresh()
    connection.send_result(msg["id"], {"ok": True, "count": len(balances)})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/import_csv",
        vol.Optional("entry_id"): str,
        vol.Required("import_type"): vol.In(["goe_sessions", "generic"]),
        vol.Required("csv_text"): str,
        vol.Optional("consumer_key", default="heat_pump"): str,
        vol.Optional("mode", default=IMPORT_MODE_FILL_GAPS): vol.In(
            [IMPORT_MODE_FILL_GAPS, IMPORT_MODE_OVERWRITE]
        ),
        vol.Optional("dry_run", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_import_csv(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Preview or apply a go-e session CSV or generic CSV import."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None:
        connection.send_error(msg["id"], "not_found", "Instanz nicht gefunden.")
        return

    import_type = msg["import_type"]
    mode = msg["mode"]
    dry_run = msg["dry_run"]

    if import_type == "goe_sessions":
        parsed = parse_goe_csv(msg["csv_text"])
        if dry_run:
            connection.send_result(
                msg["id"],
                {
                    "dry_run": True,
                    "count": len(parsed.sessions),
                    "total_kwh": parsed.total_kwh,
                    "skipped_rows": parsed.skipped_rows,
                    "errors": parsed.errors[:20],
                    "preview": [
                        {
                            "session_id": s.session_id,
                            "start": s.start_time.isoformat(),
                            "stop": s.stop_time.isoformat(),
                            "kwh": round(s.kwh, 3),
                        }
                        for s in parsed.sessions[:10]
                    ],
                },
            )
            return

        stats = await hass.async_add_executor_job(
            coord.storage.apply_goe_sessions, parsed.sessions, mode, "ev"
        )
        await coord.async_request_refresh()
        connection.send_result(
            msg["id"],
            {"dry_run": False, **stats, "errors": parsed.errors[:20]},
        )
        return

    parsed_gen = parse_generic_csv(msg["csv_text"], consumer_key=msg["consumer_key"])
    if dry_run:
        connection.send_result(
            msg["id"],
            {
                "dry_run": True,
                "count": len(parsed_gen.records),
                "total_kwh": parsed_gen.total_kwh,
                "skipped_rows": parsed_gen.skipped_rows,
                "errors": parsed_gen.errors[:20],
                "preview": [
                    {
                        "period": r.period_start.isoformat(),
                        "granularity": r.granularity,
                        "consumer_key": r.consumer_key,
                        "kwh": round(r.total_kwh, 3),
                    }
                    for r in parsed_gen.records[:10]
                ],
            },
        )
        return

    stats = await hass.async_add_executor_job(
        coord.storage.save_coarse_records, parsed_gen.records, mode
    )
    await coord.async_request_refresh()
    connection.send_result(
        msg["id"],
        {"dry_run": False, **stats, "errors": parsed_gen.errors[:20]},
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/add_manual_entry",
        vol.Optional("entry_id"): str,
        vol.Required("period"): str,
        vol.Required("total_kwh"): vol.Coerce(float),
        vol.Optional("consumer_key", default="heat_pump"): str,
        vol.Optional("granularity"): str,
        vol.Optional("mode", default=IMPORT_MODE_OVERWRITE): vol.In(
            [IMPORT_MODE_FILL_GAPS, IMPORT_MODE_OVERWRITE]
        ),
    }
)
@websocket_api.async_response
async def ws_add_manual_entry(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Save a manual daily or monthly entry (e.g. from Bosch HomeCom app)."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None:
        connection.send_error(msg["id"], "not_found", "Instanz nicht gefunden.")
        return

    try:
        record = build_manual_coarse_record(
            period_str=msg["period"],
            total_kwh=float(msg["total_kwh"]),
            consumer_key=msg["consumer_key"],
            granularity=msg.get("granularity"),
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))
        return

    stats = await hass.async_add_executor_job(
        coord.storage.save_coarse_records, [record], msg["mode"]
    )
    await coord.async_request_refresh()
    connection.send_result(msg["id"], {"ok": True, **stats})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/run_ha_backfill",
        vol.Optional("entry_id"): str,
        vol.Optional("start_date"): str,
        vol.Optional("end_date"): str,
        vol.Optional("mode", default=IMPORT_MODE_FILL_GAPS): vol.In(
            [IMPORT_MODE_FILL_GAPS, IMPORT_MODE_OVERWRITE]
        ),
    }
)
@websocket_api.async_response
async def ws_run_ha_backfill(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Trigger backfill from Home Assistant long-term recorder statistics."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None:
        connection.send_error(msg["id"], "not_found", "Instanz nicht gefunden.")
        return

    cfg = merged_entry_config(coord.entry)
    default_start = date.fromisoformat(str(cfg.get(CONF_COMMISSIONING_DATE, date.today().isoformat())))
    start_d = date.fromisoformat(msg["start_date"]) if msg.get("start_date") else default_start
    end_d = date.fromisoformat(msg["end_date"]) if msg.get("end_date") else date.today()

    stats = await coord.async_backfill_from_ha_statistics(start_d, end_d, mode=msg["mode"])
    connection.send_result(msg["id"], {"ok": True, **stats})
