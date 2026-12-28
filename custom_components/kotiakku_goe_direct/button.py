from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.util import dt as dt_util

from .core import deadline_charge
from .core.planner import next_morning
from .entity import HubEntity


async def async_setup_entry(hass, entry, async_add_entities):
    hub = entry.runtime_data
    async_add_entities(cls(hub, serial) for serial in hub.serials for cls in CHARGER_BUTTONS)


class DeadlineButton(HubEntity, ButtonEntity):
    """Edits the charger's deadline list. Stays available when a cycle fails."""

    KEY = NAME = ""

    def __init__(self, hub, serial):
        super().__init__(hub, "button", self.KEY, self.NAME, serial)

    @property
    def available(self) -> bool:
        return True


class AddNextMorning(DeadlineButton):
    KEY = "deadline_charge_add_next_morning"
    NAME = "Deadline charge add next morning"
    _attr_icon = "mdi:battery-clock"

    async def async_press(self) -> None:
        hub, now = self.coordinator, dt_util.now()
        charges = deadline_charge.add(hub.deadline_charges(self.serial), next_morning(now, hub.settings), now.timestamp())
        await hub.async_set_deadline_charges(self.serial, charges)


class RemoveAll(DeadlineButton):
    KEY = "deadline_charge_remove_all"
    NAME = "Deadline charge remove all"
    _attr_icon = "mdi:playlist-remove"

    async def async_press(self) -> None:
        await self.coordinator.async_set_deadline_charges(self.serial, [])


CHARGER_BUTTONS = (AddNextMorning, RemoveAll)
HUB_KEYS = ()
CHARGER_KEYS = tuple(cls.KEY for cls in CHARGER_BUTTONS)
