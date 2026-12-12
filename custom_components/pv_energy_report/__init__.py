"""PV Energy Report Home Assistant custom integration."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from homeassistant.components import panel_custom
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

try:
    from homeassistant.components.http import StaticPathConfig
except ImportError:  # Home Assistant < 2024.7
    StaticPathConfig = None  # type: ignore[assignment,misc]

from .const import (
    CONF_COMMISSIONING_DATE,
    CONF_INITIAL_FEEDIN_TARIFF,
    CONF_INITIAL_IMPORT_TARIFF,
    DOMAIN,
    PANEL_FRONTEND_URL,
    PANEL_ICON,
    PANEL_STATIC_DIR,
    PANEL_TITLE,
    PANEL_URL,
)
from .coordinator import PvEnergyReportCoordinator, merged_entry_config
from .models import TariffPeriod
from .storage import ReportStorage
from .websocket_api import async_register_websocket_commands

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Register static frontend asset and sidebar custom panel once."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("panel_registered"):
        return

    frontend_dir = Path(__file__).parent / "frontend"
    if StaticPathConfig is not None and hasattr(hass.http, "async_register_static_paths"):
        await hass.http.async_register_static_paths(
            [StaticPathConfig(PANEL_STATIC_DIR, str(frontend_dir), cache_headers=False)]
        )
    else:
        hass.http.register_static_path(PANEL_STATIC_DIR, str(frontend_dir), False)

    if PANEL_FRONTEND_URL not in hass.data.get("frontend_panels", {}):
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=PANEL_FRONTEND_URL,
            webcomponent_name="pv-energy-report-panel",
            sidebar_title=PANEL_TITLE,
            sidebar_icon=PANEL_ICON,
            module_url=PANEL_URL,
            require_admin=False,
        )
    domain_data["panel_registered"] = True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up PV Energy Report from a config entry."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    entries = domain_data.setdefault("entries", {})

    db_path = Path(hass.config.path(".storage", f"{DOMAIN}_{entry.entry_id}.db"))
    storage = await hass.async_add_executor_job(ReportStorage, db_path)

    cfg = merged_entry_config(entry)
    comm_raw = cfg.get(CONF_COMMISSIONING_DATE) or date.today().isoformat()
    comm_date = date.fromisoformat(str(comm_raw))
    default_tariff = TariffPeriod(
        valid_from=comm_date,
        import_price_eur=float(cfg.get(CONF_INITIAL_IMPORT_TARIFF, 0.32)),
        feedin_price_eur=float(cfg.get(CONF_INITIAL_FEEDIN_TARIFF, 0.082)),
    )
    await hass.async_add_executor_job(storage.ensure_default_tariff, default_tariff)

    coordinator = PvEnergyReportCoordinator(hass, entry, storage)
    entries[entry.entry_id] = coordinator

    await _async_register_frontend(hass)
    async_register_websocket_commands(hass)

    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload integration when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).get("entries", {}).pop(entry.entry_id, None)
    return unload_ok
