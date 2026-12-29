"""Base entities: one hub device, explicit ids; knobs read from and write to ``hub.settings``."""

from __future__ import annotations

from datetime import datetime

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, NAME
from .core.model import Window
from .hub import Hub, Snapshot


RENAMED = {
    "cheap_window": "window",
    "cheap_window_active": "window_active",
    "cheap_window_min_h": "window_min_h",
    "cheap_window_max_h": "window_max_h",
    "daily_trip_charge_before_h": "daily_trip_deadline_h",
}
"""Old keys of renamed shared entities, by new key. They keep their history, settings and value."""


def unique_id(key: str, serial: str | None = None) -> str:
    return f"{DOMAIN}_{key}_{serial}" if serial else f"{DOMAIN}_{key}"


def iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def window_attrs(window: Window) -> dict:
    return {"start": iso(window.start), "end": iso(window.end), "avg": window.avg}


class HubEntity(CoordinatorEntity[Hub]):
    _attr_has_entity_name = True

    def __init__(self, hub: Hub, platform: str, key: str, name: str, serial: str | None = None):
        super().__init__(hub)
        self.serial = serial
        self._attr_unique_id = unique_id(key, serial)
        self.entity_id = f"{platform}.{self._attr_unique_id}"
        self._attr_name = f"{serial} {name}" if serial else name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, DOMAIN)}, name=NAME, manufacturer="go-e", model="Leftover and charge windows"
        )

    @property
    def snapshot(self) -> Snapshot | None:
        return self.coordinator.data


class SettingEntity(HubEntity):
    """A knob whose value lives in ``hub.settings``, not in the cycle result.

    It must stay available when a cycle fails: Home Assistant drops service calls
    to unavailable entities, and a restored ``unavailable`` state would reset it.
    """

    def __init__(self, hub: Hub, platform: str, key: str, name: str, serial: str | None = None, field: str | None = None):
        super().__init__(hub, platform, key, name, serial)
        self.field = field or key

    @property
    def available(self) -> bool:
        return True

    def get(self):
        value = getattr(self.coordinator.settings, self.field)
        return value if self.serial is None else value.get(self.serial)

    def put(self, value) -> None:
        if self.serial is None:
            setattr(self.coordinator.settings, self.field, value)
        else:
            getattr(self.coordinator.settings, self.field)[self.serial] = value

    def change(self, value) -> None:
        self.put(value)
        self.async_write_ha_state()
        self.coordinator.request()
