"""Seed the local Home Assistant test instance via official Onboarding & Config Flow APIs."""

from __future__ import annotations

import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from custom_components.pv_energy_report.const import CAT_HEAT_PUMP, IMPORT_MODE_OVERWRITE
from custom_components.pv_energy_report.importers import build_manual_coarse_record, parse_goe_csv
from custom_components.pv_energy_report.models import StartingBalance, TariffPeriod
from custom_components.pv_energy_report.storage import ReportStorage

BASE_URL = "http://127.0.0.1:8123"
HA_CONFIG_DIR = ROOT / ".ha_test_instance"
TEST_USER = "dev"
TEST_PASS = "dev-test-123"


def _req(path: str, method: str = "GET", body: dict | None = None, token: str | None = None) -> dict | list:
    headers = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{BASE_URL}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read().decode()
        return json.loads(raw) if raw else {}


def _wait_for_ha() -> None:
    for _ in range(90):
        try:
            _req("/api/onboarding")
            return
        except Exception:
            time.sleep(1)
    raise RuntimeError("Home Assistant did not respond on http://127.0.0.1:8123 within 90s")


def _authenticate() -> str:
    steps = _req("/api/onboarding")
    done_map = {s["step"]: s["done"] for s in steps}
    auth_code = None

    if not done_map.get("user"):
        res = _req(
            "/api/onboarding/users",
            method="POST",
            body={
                "client_id": BASE_URL + "/",
                "name": "Test Admin",
                "username": TEST_USER,
                "password": TEST_PASS,
                "language": "de",
            },
        )
        auth_code = res["auth_code"]

    if auth_code is None:
        # Already onboarded: obtain token via login flow
        flow = _req(
            "/auth/login_flow",
            method="POST",
            body={"client_id": BASE_URL + "/", "handler": ["homeassistant", None], "redirect_uri": BASE_URL + "/"},
        )
        res = _req(
            f"/auth/login_flow/{flow['flow_id']}",
            method="POST",
            body={"client_id": BASE_URL + "/", "username": TEST_USER, "password": TEST_PASS},
        )
        auth_code = res["result"]

    form = urllib.parse.urlencode(
        {"grant_type": "authorization_code", "code": auth_code, "client_id": BASE_URL + "/"}
    ).encode()
    req = urllib.request.Request(f"{BASE_URL}/auth/token", data=form, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        token = json.loads(resp.read().decode())["access_token"]

    if not done_map.get("core_config"):
        _req("/api/onboarding/core_config", method="POST", body={}, token=token)
    if not done_map.get("analytics"):
        _req("/api/onboarding/analytics", method="POST", body={}, token=token)
    return token


def _ensure_config_entry(token: str) -> str:
    entries = _req("/api/config/config_entries/entry", token=token)
    for entry in entries:
        if entry["domain"] == "pv_energy_report":
            return entry["entry_id"]

    flow = _req(
        "/api/config/config_entries/flow",
        method="POST",
        body={"handler": "pv_energy_report"},
        token=token,
    )
    fid = flow["flow_id"]
    _req(
        f"/api/config/config_entries/flow/{fid}",
        method="POST",
        body={
            "name": "PV Energy Report",
            "commissioning_date": "2025-04-01",
            "net_investment_eur": 18500.0,
            "annual_operating_cost_eur": 120.0,
            "initial_import_tariff_eur": 0.34,
            "initial_feedin_tariff_eur": 0.082,
        },
        token=token,
    )
    _req(
        f"/api/config/config_entries/flow/{fid}",
        method="POST",
        body={
            "entity_pv_production": "sensor.fems_pv_erzeugung",
            "entity_grid_import": "sensor.fems_netzbezug",
            "entity_grid_export": "sensor.fems_netzeinspeisung",
            "entity_battery_charge": "sensor.fems_speicher_ladung",
            "entity_battery_discharge": "sensor.fems_speicher_entladung",
            "entity_house_consumption": "sensor.fems_hausverbrauch",
        },
        token=token,
    )
    _req(
        f"/api/config/config_entries/flow/{fid}",
        method="POST",
        body={
            "entities_heat_pump": [],
            "entities_ev": ["sensor.goe_wallbox_energie"],
            "add_other_consumer": True,
        },
        token=token,
    )
    _req(
        f"/api/config/config_entries/flow/{fid}",
        method="POST",
        body={
            "consumer_name": "Pool",
            "consumer_entities": ["sensor.govee_pool_energie"],
            "add_another": True,
        },
        token=token,
    )
    done = _req(
        f"/api/config/config_entries/flow/{fid}",
        method="POST",
        body={
            "consumer_name": "Klimaanlage",
            "consumer_entities": ["sensor.midea_klimaanlage_energie"],
            "add_another": False,
        },
        token=token,
    )
    return done["result"]["entry_id"]


def _seed_sample_data(entry_id: str) -> None:
    db_path = HA_CONFIG_DIR / ".storage" / f"pv_energy_report_{entry_id}.db"
    storage = ReportStorage(db_path)

    if storage.get_all_intervals():
        return

    storage.replace_tariffs(
        [
            TariffPeriod(date(2025, 4, 1), 0.32, 0.082),
            TariffPeriod(date(2026, 1, 1), 0.35, 0.082),
        ]
    )
    storage.replace_starting_balances(
        [
            StartingBalance("total_house", 6400.0, 4100.0, 1312.0, 390.0),
            StartingBalance("heat_pump", 2200.0, 980.0, 313.6, 0.0),
            StartingBalance("ev", 1450.0, 1120.0, 358.4, 0.0),
            StartingBalance("other:pool", 480.0, 390.0, 124.8, 0.0),
            StartingBalance("other:klimaanlage", 290.0, 245.0, 78.4, 0.0),
        ]
    )

    today = date.today()
    start_day = today - timedelta(days=34)

    # Generate 35 days of realistic 15-min intervals
    for d_idx in range(35):
        day = start_day + timedelta(days=d_idx)
        for slot_idx in range(96):
            slot_dt = datetime.combine(day, datetime.min.time()) + timedelta(minutes=15 * slot_idx)
            hour = slot_dt.hour + slot_dt.minute / 60.0
            solar_curve = max(0.0, math.sin((hour - 6.5) / 11.5 * math.pi)) if 6.5 <= hour <= 18.0 else 0.0
            pv_prod = round(1.35 * solar_curve, 3)
            base_house = 0.18 + (0.12 if 7 <= hour <= 22 else 0.0)
            pool_kwh = 0.22 if 10 <= hour <= 15 else 0.0
            klima_kwh = 0.18 if 12 <= hour <= 17 and d_idx % 2 == 0 else 0.0
            total_house = base_house + pool_kwh + klima_kwh

            if pv_prod >= total_house:
                grid_import = 0.0
                surplus = pv_prod - total_house
                bat_charge = min(0.5, surplus * 0.4)
                grid_export = max(0.0, surplus - bat_charge)
                bat_discharge = 0.0
            else:
                deficit = total_house - pv_prod
                bat_discharge = min(deficit, 0.35) if 17 <= hour <= 23 else 0.0
                grid_import = max(0.0, deficit - bat_discharge)
                bat_charge = 0.0
                grid_export = 0.0

            storage.add_interval_delta(slot_dt, "pv_production_kwh", pv_prod, overwrite=True)
            storage.add_interval_delta(slot_dt, "grid_import_kwh", grid_import, overwrite=True)
            storage.add_interval_delta(slot_dt, "grid_export_kwh", grid_export, overwrite=True)
            storage.add_interval_delta(slot_dt, "battery_charge_kwh", bat_charge, overwrite=True)
            storage.add_interval_delta(slot_dt, "battery_discharge_kwh", bat_discharge, overwrite=True)
            storage.add_interval_delta(slot_dt, "direct_house_consumption_kwh", total_house, overwrite=True)
            if pool_kwh > 0:
                storage.add_interval_delta(slot_dt, "other:pool", pool_kwh, is_consumer=True, overwrite=True)
            if klima_kwh > 0:
                storage.add_interval_delta(slot_dt, "other:klimaanlage", klima_kwh, is_consumer=True, overwrite=True)

    # Import sample go-e charging sessions via CSV parser
    goe_csv_lines = ["Session ID;Start Time;Stop Time;Total Energy (kWh)"]
    for idx, day_off in enumerate((3, 8, 14, 21, 28, 32), start=1):
        d = start_day + timedelta(days=day_off)
        goe_csv_lines.append(
            f"GOE-TEST-{idx};{d.isoformat()} 11:00:00;{d.isoformat()} 14:30:00;18,5"
        )
    parsed_goe = parse_goe_csv("\n".join(goe_csv_lines))
    storage.apply_goe_sessions(parsed_goe.sessions, mode=IMPORT_MODE_OVERWRITE, consumer_key="ev")
    # Ensure FEMS house consumption and PV/grid reflect the EV charging load realistically
    for sess in parsed_goe.sessions:
        for slot_dt, slot_kwh in sess.slot_allocations.items():
            storage.add_interval_delta(slot_dt, "direct_house_consumption_kwh", slot_kwh)
            storage.add_interval_delta(slot_dt, "pv_production_kwh", slot_kwh * 0.75)
            storage.add_interval_delta(slot_dt, "grid_import_kwh", slot_kwh * 0.25)

    # Add manual Bosch HomeCom monthly entry for current month & previous month
    curr_month = today.strftime("%Y-%m")
    prev_month = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    storage.save_coarse_records(
        [
            build_manual_coarse_record(prev_month, 310.0, CAT_HEAT_PUMP),
            build_manual_coarse_record(curr_month, 165.0, CAT_HEAT_PUMP),
        ],
        mode=IMPORT_MODE_OVERWRITE,
    )


def main() -> None:
    _wait_for_ha()
    token = _authenticate()
    entry_id = _ensure_config_entry(token)
    _seed_sample_data(entry_id)
    # Reload entry so coordinator refreshes cached sensor values with seeded DB
    try:
        _req(f"/api/config/config_entries/entry/{entry_id}/reload", method="POST", body={}, token=token)
    except urllib.error.HTTPError:
        pass
    print(f"READY entry_id={entry_id} url={BASE_URL}/pv-energy-report user={TEST_USER} pass={TEST_PASS}")


if __name__ == "__main__":
    main()
