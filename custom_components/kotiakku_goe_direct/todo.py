from __future__ import annotations

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from .core import deadline_charge
from .entity import HubEntity

HUB_KEYS = ()
CHARGER_KEYS = ("deadline_charges",)


async def async_setup_entry(hass, entry, async_add_entities):
    hub = entry.runtime_data
    async_add_entities(DeadlineCharges(hub, serial) for serial in hub.serials)


class DeadlineCharges(HubEntity, TodoListEntity):
    """The charger's deadlines. An item's due time is its deadline; ticking it removes it."""

    _attr_icon = "mdi:battery-clock"
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
        | TodoListEntityFeature.SET_DUE_DATE_ON_ITEM
        | TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM
    )

    def __init__(self, hub, serial):
        super().__init__(hub, "todo", CHARGER_KEYS[0], "Deadline charges", serial)

    @property
    def available(self) -> bool:
        return True

    @property
    def todo_items(self) -> list[TodoItem]:
        return [
            TodoItem(
                uid=charge.uid,
                summary=charge.name,
                status=TodoItemStatus.NEEDS_ACTION,
                due=dt_util.as_local(dt_util.utc_from_timestamp(charge.by)),
            )
            for charge in self.coordinator.deadline_charges(self.serial)
        ]

    async def async_create_todo_item(self, item: TodoItem) -> None:
        await self._replace(None, item)

    async def async_update_todo_item(self, item: TodoItem) -> None:
        if item.status == TodoItemStatus.COMPLETED:
            await self.async_delete_todo_items([item.uid])
        else:
            await self._replace(item.uid, item)

    async def async_delete_todo_items(self, uids: list[str]) -> None:
        hub = self.coordinator
        await hub.async_set_deadline_charges(
            self.serial, deadline_charge.remove(hub.deadline_charges(self.serial), uids)
        )

    async def _replace(self, uid: str | None, item: TodoItem) -> None:
        """Add ``item``, or change the entry ``uid`` to it."""
        hub, now = self.coordinator, dt_util.now()
        by = deadline_charge.deadline_of(item.due, now, hub.settings)
        if by <= now.timestamp():
            raise ServiceValidationError("The deadline has already passed")
        charges = hub.deadline_charges(self.serial)
        if uid is None:
            charges = deadline_charge.add(charges, by, now.timestamp(), item.summary)
        else:
            windows = self.snapshot.plans[self.serial].deadline_charge_windows if self.snapshot else []
            charges = deadline_charge.move(charges, uid, by, now, item.summary, windows)
        await hub.async_set_deadline_charges(self.serial, charges)
