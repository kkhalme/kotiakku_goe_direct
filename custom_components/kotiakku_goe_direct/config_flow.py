from __future__ import annotations

import re

import voluptuous as vol
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    ObjectSelector,
    ObjectSelectorConfig,
    TextSelector,
)

from homeassistant import config_entries

from .const import (
    CAR_FIELDS,
    CONF_CAR_PLUGS,
    CONF_CAR_SOCS,
    CONF_CAR_STEPS,
    CONF_CAR_TRACKERS,
    CONF_CHARGER_SERIALS,
    CONF_CHARGER_ZONES,
    DOMAIN,
    NAME,
    OPTIONAL_ENTITIES,
    REQUIRED_ENTITIES,
    SERIAL_PATTERN,
    STEP_MAX_PRICE,
    STEP_SOC,
    STEP_WAIT,
)
from .core.cars import moved_zones


def _schema() -> vol.Schema:
    sensor = EntitySelector(EntitySelectorConfig(domain="sensor"))
    fields = {vol.Required(key): sensor for key in REQUIRED_ENTITIES}
    fields.update({vol.Optional(key): sensor for key in OPTIONAL_ENTITIES})
    fields[vol.Required(CONF_CHARGER_SERIALS[0])] = TextSelector()
    fields.update({vol.Optional(key): TextSelector() for key in CONF_CHARGER_SERIALS[1:]})
    return vol.Schema(fields)


def _validate(user_input: dict) -> tuple[dict, dict]:
    data = {k: v for k, v in user_input.items() if k not in CONF_CHARGER_SERIALS and v}
    serials = [str(user_input.get(key) or "").strip() for key in CONF_CHARGER_SERIALS]
    serials = [s for s in serials if s]
    if not all(re.fullmatch(SERIAL_PATTERN, s) for s in serials) or not serials:
        return data, {"base": "invalid_serial"}
    if len(set(serials)) != len(serials):
        return data, {"base": "duplicate_serial"}
    data.update(zip(CONF_CHARGER_SERIALS, serials))
    return data, {}


def _box(low: float, high: float, step: float, unit: str | None = None) -> NumberSelector:
    config = NumberSelectorConfig(min=low, max=high, step=step, mode=NumberSelectorMode.BOX)
    if unit:
        config["unit_of_measurement"] = unit
    return NumberSelector(config)


def _cars_schema(data: dict) -> vol.Schema:
    """Two optional cars, and a zone for each configured charger."""
    steps = ObjectSelector(
        ObjectSelectorConfig(
            multiple=True,
            label_field=STEP_SOC,
            description_field=STEP_MAX_PRICE,
            translation_key="soc_steps",
            fields={
                STEP_SOC: {"required": True, "selector": _box(0, 100, 1, "%")},
                STEP_MAX_PRICE: {"required": True, "selector": _box(-1, 5, 0.001)},
                STEP_WAIT: {"default": True, "selector": BooleanSelector()},
            },
        )
    )

    def entity(domain: str) -> EntitySelector:
        return EntitySelector(EntitySelectorConfig(domain=domain))

    fields = {
        vol.Optional(zone): entity("zone") for serial, zone in zip(CONF_CHARGER_SERIALS, CONF_CHARGER_ZONES) if data.get(serial)
    }
    for soc, tracker, plug, step_list in zip(CONF_CAR_SOCS, CONF_CAR_TRACKERS, CONF_CAR_PLUGS, CONF_CAR_STEPS):
        fields[vol.Optional(soc)] = entity("sensor")
        fields[vol.Optional(tracker)] = entity("device_tracker")
        fields[vol.Optional(plug)] = entity("binary_sensor")
        fields[vol.Optional(step_list)] = steps
    return vol.Schema(fields)


def _validate_cars(user_input: dict) -> tuple[dict, dict]:
    """The Cars page with each step list in SoC order, or an error."""
    data = {key: value for key, value in user_input.items() if key in CAR_FIELDS and value}
    zones = [data[key] for key in CONF_CHARGER_ZONES if key in data]
    if len(set(zones)) != len(zones):
        return data, {"base": "duplicate_zone"}
    for soc, tracker, plug, step_list in zip(CONF_CAR_SOCS, CONF_CAR_TRACKERS, CONF_CAR_PLUGS, CONF_CAR_STEPS):
        given = [key for key in (soc, tracker, plug) if key in data]
        if step_list in data or given:
            if len(given) < 3:
                return data, {"base": "incomplete_car"}
            if not zones:
                return data, {"base": "no_zone"}
        steps = [
            {STEP_SOC: step[STEP_SOC], STEP_MAX_PRICE: step[STEP_MAX_PRICE], STEP_WAIT: step.get(STEP_WAIT, True)}
            for step in data.get(step_list, ())
        ]
        if len({step[STEP_SOC] for step in steps}) != len(steps):
            return data, {step_list: "duplicate_step"}
        if steps:
            data[step_list] = sorted(steps, key=lambda step: step[STEP_SOC])
    if CONF_CAR_SOCS[0] in data and data[CONF_CAR_SOCS[0]] == data.get(CONF_CAR_SOCS[1]):
        return data, {"base": "duplicate_car"}
    return data, {}


class KotiakkuGoeDirectConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 2

    def __init__(self) -> None:
        self._data: dict = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return KotiakkuGoeDirectOptionsFlow()

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors = {}
        if user_input is not None:
            data, errors = _validate(user_input)
            if not errors:
                self._data = data
                return await self.async_step_cars()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_schema(), user_input or {}),
            errors=errors,
            last_step=False,
        )

    async def async_step_cars(self, user_input=None):
        errors = {}
        if user_input is not None:
            cars, errors = _validate_cars(user_input)
            if not errors:
                return self.async_create_entry(title=NAME, data={**self._data, **cars})
        return self.async_show_form(
            step_id="cars",
            data_schema=self.add_suggested_values_to_schema(_cars_schema(self._data), user_input or {}),
            errors=errors,
        )


class KotiakkuGoeDirectOptionsFlow(config_entries.OptionsFlow):
    def __init__(self) -> None:
        self._data: dict = {}

    async def async_step_init(self, user_input=None):
        errors = {}
        if user_input is not None:
            data, errors = _validate(user_input)
            if not errors:
                self._data = data
                return await self.async_step_cars()
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(_schema(), user_input or dict(self.config_entry.data)),
            errors=errors,
            last_step=False,
        )

    async def async_step_cars(self, user_input=None):
        errors = {}
        if user_input is not None:
            cars, errors = _validate_cars(user_input)
            if not errors:
                self.hass.config_entries.async_update_entry(self.config_entry, data={**self._data, **cars})
                return self.async_create_entry(title="", data={})
        shown = user_input
        if shown is None:
            old = self.config_entry.data
            shown = {key: value for key, value in old.items() if key not in CONF_CHARGER_ZONES}
            shown |= moved_zones(old, self._data, CONF_CHARGER_SERIALS, CONF_CHARGER_ZONES)
        return self.async_show_form(
            step_id="cars",
            data_schema=self.add_suggested_values_to_schema(_cars_schema(self._data), shown),
            errors=errors,
        )
