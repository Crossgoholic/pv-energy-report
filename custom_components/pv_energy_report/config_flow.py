"""Config flow and Options flow for PV Energy Report."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .const import (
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
    NAME,
)

_ENTITY_SINGLE = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="sensor", multiple=False)
)
_ENTITY_MULTI = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="sensor", multiple=True)
)


def _slugify_consumer(name: str, existing_ids: set[str]) -> str:
    """Create a stable unique consumer_id slug from a display name."""
    base = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_") or "device"
    candidate = base
    suffix = 2
    while candidate in existing_ids:
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def _base_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    d = defaults or {}
    return vol.Schema(
        {
            vol.Required("name", default=d.get("name") or NAME): str,
            vol.Required(
                CONF_COMMISSIONING_DATE,
                default=str(d.get(CONF_COMMISSIONING_DATE) or date.today().isoformat()),
            ): selector.DateSelector(),
            vol.Required(
                CONF_NET_INVESTMENT,
                default=d.get(CONF_NET_INVESTMENT, 20000.0),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=500000, step=10, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Optional(
                CONF_ANNUAL_OPERATING_COST,
                default=d.get(CONF_ANNUAL_OPERATING_COST, 0.0),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=50000, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Required(
                CONF_INITIAL_IMPORT_TARIFF,
                default=d.get(CONF_INITIAL_IMPORT_TARIFF, 0.32),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=5, step=0.001, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Required(
                CONF_INITIAL_FEEDIN_TARIFF,
                default=d.get(CONF_INITIAL_FEEDIN_TARIFF, 0.082),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=5, step=0.001, mode=selector.NumberSelectorMode.BOX)
            ),
        }
    )


def _fems_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    d = defaults or {}
    fields: dict[Any, Any] = {}
    for key, required in (
        (CONF_ENTITY_PV_PRODUCTION, True),
        (CONF_ENTITY_GRID_IMPORT, True),
        (CONF_ENTITY_GRID_EXPORT, True),
        (CONF_ENTITY_BATTERY_CHARGE, False),
        (CONF_ENTITY_BATTERY_DISCHARGE, False),
        (CONF_ENTITY_HOUSE_CONSUMPTION, False),
    ):
        marker = vol.Required if required else vol.Optional
        validator = _ENTITY_SINGLE if required else vol.Any(None, _ENTITY_SINGLE)
        if d.get(key):
            fields[marker(key, default=d[key])] = validator
        else:
            fields[marker(key)] = validator
    return vol.Schema(fields)


def _consumers_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    d = defaults or {}
    return vol.Schema(
        {
            vol.Optional(
                CONF_ENTITIES_HEAT_PUMP,
                default=d.get(CONF_ENTITIES_HEAT_PUMP) or [],
            ): _ENTITY_MULTI,
            vol.Optional(
                CONF_ENTITIES_EV,
                default=d.get(CONF_ENTITIES_EV) or [],
            ): _ENTITY_MULTI,
            vol.Optional("add_other_consumer", default=False): bool,
        }
    )


class PvEnergyReportConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle config flow for PV Energy Report."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._other_consumers: list[dict[str, Any]] = []

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Step 1: Basic plant & amortization configuration."""
        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_fems()
        return self.async_show_form(step_id="user", data_schema=_base_schema())

    async def async_step_fems(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Step 2: Fenecon FEMS entities."""
        if user_input is not None:
            cleaned = {k: v for k, v in user_input.items() if v is not None}
            self._data.update(cleaned)
            return await self.async_step_consumers()
        return self.async_show_form(step_id="fems", data_schema=_fems_schema())

    async def async_step_consumers(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Step 3: Heat pump & EV entities plus option to add named 'Andere Verbraucher'."""
        if user_input is not None:
            payload = dict(user_input)
            add_other = bool(payload.pop("add_other_consumer", False))
            self._data.update(payload)
            if add_other:
                return await self.async_step_other_consumer()
            self._data[CONF_OTHER_CONSUMERS] = self._other_consumers
            return self.async_create_entry(
                title=self._data.get("name", NAME),
                data=self._data,
            )
        return self.async_show_form(step_id="consumers", data_schema=_consumers_schema())

    async def async_step_other_consumer(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Step 4 (repeatable): Add a named sub-consumer (e.g. Pool, Klimaanlage)."""
        if user_input is not None:
            existing_ids = {item["consumer_id"] for item in self._other_consumers}
            name = user_input["consumer_name"].strip()
            self._other_consumers.append(
                {
                    "consumer_id": _slugify_consumer(name, existing_ids),
                    "name": name,
                    "entities": list(user_input.get("consumer_entities", [])),
                }
            )
            if user_input.get("add_another"):
                return await self.async_step_other_consumer()
            self._data[CONF_OTHER_CONSUMERS] = self._other_consumers
            return self.async_create_entry(
                title=self._data.get("name", NAME),
                data=self._data,
            )

        schema = vol.Schema(
            {
                vol.Required("consumer_name"): str,
                vol.Required("consumer_entities"): _ENTITY_MULTI,
                vol.Optional("add_another", default=False): bool,
            }
        )
        return self.async_show_form(step_id="other_consumer", data_schema=schema)

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> PvEnergyReportOptionsFlow:
        """Return the options flow handler."""
        if hasattr(config_entries.OptionsFlow, "config_entry"):
            return PvEnergyReportOptionsFlow()
        return PvEnergyReportOptionsFlow(config_entry)


class PvEnergyReportOptionsFlow(config_entries.OptionsFlow):
    """Handle options flow to adjust plant economics and entity mappings."""

    def __init__(self, config_entry: config_entries.ConfigEntry | None = None) -> None:
        self._legacy_entry = config_entry
        self._options: dict[str, Any] = {}
        self._other_consumers: list[dict[str, Any]] = []

    def _entry(self) -> config_entries.ConfigEntry:
        return self._legacy_entry if self._legacy_entry is not None else self.config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Options Step 1: Plant economics & commissioning date."""
        if not self._options:
            entry = self._entry()
            self._options = {**entry.data, **entry.options}
            self._other_consumers = list(self._options.get(CONF_OTHER_CONSUMERS) or [])
        if user_input is not None:
            self._options.update(user_input)
            return await self.async_step_fems()
        return self.async_show_form(step_id="init", data_schema=_base_schema(self._options))

    async def async_step_fems(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Options Step 2: Update FEMS source entities."""
        if user_input is not None:
            for key in (
                CONF_ENTITY_BATTERY_CHARGE,
                CONF_ENTITY_BATTERY_DISCHARGE,
                CONF_ENTITY_HOUSE_CONSUMPTION,
            ):
                if user_input.get(key) is None:
                    self._options.pop(key, None)
            cleaned = {k: v for k, v in user_input.items() if v is not None}
            self._options.update(cleaned)
            return await self.async_step_consumers()
        return self.async_show_form(step_id="fems", data_schema=_fems_schema(self._options))

    async def async_step_consumers(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Options Step 3: Update Heat pump / EV and optionally add/reset sub-consumers."""
        if user_input is not None:
            payload = dict(user_input)
            add_other = bool(payload.pop("add_other_consumer", False))
            reset_other = bool(payload.pop("reset_other_consumers", False))
            self._options.update(payload)
            if reset_other:
                self._other_consumers = []
            if add_other:
                return await self.async_step_other_consumer()
            self._options[CONF_OTHER_CONSUMERS] = self._other_consumers
            return self.async_create_entry(title="", data=self._options)

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_ENTITIES_HEAT_PUMP,
                    default=self._options.get(CONF_ENTITIES_HEAT_PUMP) or [],
                ): _ENTITY_MULTI,
                vol.Optional(
                    CONF_ENTITIES_EV,
                    default=self._options.get(CONF_ENTITIES_EV) or [],
                ): _ENTITY_MULTI,
                vol.Optional("reset_other_consumers", default=False): bool,
                vol.Optional("add_other_consumer", default=False): bool,
            }
        )
        return self.async_show_form(step_id="consumers", data_schema=schema)

    async def async_step_other_consumer(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Options Step 4: Add a named sub-consumer."""
        if user_input is not None:
            existing_ids = {item["consumer_id"] for item in self._other_consumers}
            name = user_input["consumer_name"].strip()
            self._other_consumers.append(
                {
                    "consumer_id": _slugify_consumer(name, existing_ids),
                    "name": name,
                    "entities": list(user_input.get("consumer_entities", [])),
                }
            )
            if user_input.get("add_another"):
                return await self.async_step_other_consumer()
            self._options[CONF_OTHER_CONSUMERS] = self._other_consumers
            return self.async_create_entry(title="", data=self._options)

        schema = vol.Schema(
            {
                vol.Required("consumer_name"): str,
                vol.Required("consumer_entities"): _ENTITY_MULTI,
                vol.Optional("add_another", default=False): bool,
            }
        )
        return self.async_show_form(step_id="other_consumer", data_schema=schema)
