from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import (
    PERCENTAGE,
    UnitOfElectricCurrent,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTime,
)
from homeassistant.helpers import restore_state
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .entity import SettingEntity

AMPERE = UnitOfElectricCurrent.AMPERE


@dataclass(frozen=True)
class Knob:
    key: str
    name: str
    low: float
    high: float
    step: float
    unit: str | None
    icon: str
    integer: bool = False
    replaces: str | None = None
    """Key of a renamed knob whose restored state seeds this one when it has none of its own."""


KNOBS = (
    Knob("window_min_h", "Window min", 0.25, 24, 0.25, UnitOfTime.HOURS, "mdi:timer-outline"),
    Knob("window_max_h", "Window max", 0.25, 24, 0.25, UnitOfTime.HOURS, "mdi:timer-outline"),
    Knob("electricity_price_ceiling", "Electricity price ceiling", -1, 5, 0.001, None, "mdi:currency-eur"),
    Knob("window_flex_pct", "Window price flex percentage", 0, 100, 1, PERCENTAGE, "mdi:percent-outline"),
    Knob("window_flex_eur", "Window price flex euro", 0, 1, 0.001, None, "mdi:currency-eur"),
    Knob("daily_trip_charge_after_h", "Daily trip charge after hour", 0, 24, 0.25, UnitOfTime.HOURS, "mdi:timer-outline"),
    Knob(
        "daily_trip_charge_before_h",
        "Daily trip charge before hour",
        0,
        24,
        0.25,
        UnitOfTime.HOURS,
        "mdi:timer-outline",
        replaces="daily_trip_deadline_h",
    ),
    Knob("daily_trip_price_flex_pct", "Daily trip price flex percentage", 0, 100, 1, PERCENTAGE, "mdi:percent-outline"),
    Knob("daily_trip_price_flex_eur", "Daily trip price flex euro", 0, 1, 0.001, None, "mdi:currency-eur"),
    Knob("deadline_charge_min_h", "Deadline charge min", 0.25, 24, 0.25, UnitOfTime.HOURS, "mdi:timer-outline"),
    Knob("deadline_charge_max_h", "Deadline charge max", 0.25, 24, 0.25, UnitOfTime.HOURS, "mdi:timer-outline"),
    Knob("deadline_charge_min_slice_h", "Deadline charge min slice", 0.25, 24, 0.25, UnitOfTime.HOURS, "mdi:timer-outline"),
    Knob(
        "deadline_charge_min_pause_saving_pct",
        "Deadline charge min pause saving percentage",
        0,
        100,
        1,
        PERCENTAGE,
        "mdi:percent-outline",
    ),
    Knob("deadline_charge_price_ceiling", "Deadline charge price ceiling", -1, 5, 0.001, None, "mdi:currency-eur"),
    Knob("soc_on_pct", "Surplus SoC on", 0, 100, 1, PERCENTAGE, "mdi:battery-charging-80"),
    Knob("soc_hyst_pct", "Surplus SoC hysteresis", 0, 20, 1, PERCENTAGE, "mdi:battery-minus"),
    Knob("surplus_start_w", "Surplus start leftover", 0, 50000, 50, UnitOfPower.WATT, "mdi:lightning-bolt"),
    Knob("surplus_charging_price_ceiling", "Surplus charging price ceiling", -1, 5, 0.001, None, "mdi:currency-eur"),
    Knob("hold_minutes", "Hold", 1, 120, 1, UnitOfTime.MINUTES, "mdi:timer-outline"),
    Knob("max_a", "Per-charger amp cap", 6, 32, 1, AMPERE, "mdi:current-ac", integer=True),
    Knob("max_1phase_amp", "Surplus max 1-phase amp", 6, 32, 1, AMPERE, "mdi:current-ac", integer=True),
    Knob("group_lot_a", "Group lot (fuse cap)", 6, 64, 1, AMPERE, "mdi:tune", integer=True),
    Knob("solar_enough_kwh", "Enough solar", 0, 500, 1, UnitOfEnergy.KILO_WATT_HOUR, "mdi:solar-power"),
    Knob("offsun_kw", "Off-Sun PV Power Below", 0, 20, 0.1, UnitOfPower.KILO_WATT, "mdi:weather-sunny-off"),
    Knob("after_charge_complete_keep_a", "After charge complete keep amp", 6, 32, 1, AMPERE, "mdi:current-ac", integer=True),
)
PRIORITY = Knob("priority", "priority", 1, 99, 1, None, "mdi:order-numeric-ascending")
HUB_KEYS = tuple(knob.key for knob in KNOBS)
CHARGER_KEYS = (PRIORITY.key,)


async def async_setup_entry(hass, entry, async_add_entities):
    hub = entry.runtime_data
    entities = [KnobNumber(hub, knob) for knob in KNOBS]
    entities += [KnobNumber(hub, PRIORITY, serial) for serial in hub.serials]
    async_add_entities(entities)


class KnobNumber(SettingEntity, RestoreEntity, NumberEntity):
    _attr_mode = NumberMode.BOX

    def __init__(self, hub, knob: Knob, serial: str | None = None):
        super().__init__(hub, "number", knob.key, knob.name, serial)
        self._knob = knob
        self._attr_native_min_value = knob.low
        self._attr_native_max_value = knob.high
        self._attr_native_step = knob.step
        self._attr_native_unit_of_measurement = knob.unit
        self._attr_icon = knob.icon

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is None and self._knob.replaces:
            stored = restore_state.async_get(self.hass).last_states.get(f"number.{DOMAIN}_{self._knob.replaces}")
            last = stored.state if stored is not None else None
        try:
            value = float(last.state) if last is not None else None
        except ValueError:
            value = None
        if value is not None and self.native_min_value <= value <= self.native_max_value:
            self.put(value)

    def put(self, value) -> None:
        super().put(round(value) if self._knob.integer else value)

    @property
    def native_value(self) -> float:
        return self.get()

    async def async_set_native_value(self, value: float) -> None:
        self.change(value)
