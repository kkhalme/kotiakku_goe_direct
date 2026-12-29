from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import binary_sensor, button, number, select, sensor, switch, todo
from .const import DOMAIN
from .entity import RENAMED, unique_id
from .hub import Hub

PLATFORMS = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.TODO,
]
PLATFORM_MODULES = (sensor, binary_sensor, number, select, switch, button, todo)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hub = Hub(hass, entry)
    entry.runtime_data = hub
    _rename_entities(hass)
    _remove_orphaned_entities(hass, entry, hub.serials)
    await hub.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hub.ready = True
    await hub.async_refresh()
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    if not entry.runtime_data.update_steps(dict(entry.data)):
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    await entry.runtime_data.async_stop()
    return unloaded


def _rename_entities(hass: HomeAssistant) -> None:
    """Move registry entries to their new keys. An entity id the user chose stays."""
    registry = er.async_get(hass)
    for platform, module in zip(PLATFORMS, PLATFORM_MODULES, strict=True):
        for key in module.HUB_KEYS:
            if key not in RENAMED:
                continue
            old, new = unique_id(RENAMED[key]), unique_id(key)
            entity_id = registry.async_get_entity_id(platform, DOMAIN, old)
            if entity_id is None or registry.async_get_entity_id(platform, DOMAIN, new):
                continue
            changes = {"new_unique_id": new}
            if entity_id == f"{platform}.{old}" and registry.async_get(f"{platform}.{new}") is None:
                changes["new_entity_id"] = f"{platform}.{new}"
            registry.async_update_entity(entity_id, **changes)


def _remove_orphaned_entities(hass: HomeAssistant, entry: ConfigEntry, serials: list[str]) -> None:
    expected = {unique_id(key) for module in PLATFORM_MODULES for key in module.HUB_KEYS}
    expected |= {unique_id(key, s) for module in PLATFORM_MODULES for key in module.CHARGER_KEYS for s in serials}
    registry = er.async_get(hass)
    for item in er.async_entries_for_config_entry(registry, entry.entry_id):
        if item.unique_id not in expected:
            registry.async_remove(item.entity_id)
