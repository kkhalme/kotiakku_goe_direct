"""The list of deadline charges of one charger. Pure; no Home Assistant."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace
from datetime import date, datetime

from .model import DeadlineCharge, Settings
from .planner import local_midnight, morning_of, next_morning

DEFAULT_NAME = "Deadline charge"


def deadline_of(due: date | datetime | None, now: datetime, settings: Settings) -> float:
    """A date means its morning, nothing means the next morning."""
    if due is None:
        return next_morning(now, settings)
    if isinstance(due, datetime):
        return (due if due.tzinfo else due.replace(tzinfo=now.tzinfo)).timestamp()
    return morning_of(local_midnight(due, now.tzinfo), settings)


def add(charges: Iterable[DeadlineCharge], by: float, now: datetime, name: str | None = None) -> list[DeadlineCharge]:
    """``charges`` with ``by``, in time order. A deadline already listed only takes a given name."""
    charges = list(charges)
    new = DeadlineCharge(by, now.timestamp(), name or DEFAULT_NAME)
    same = next((charge for charge in charges if charge.uid == new.uid), None)
    if same is not None:
        charges.remove(same)
        new = replace(same, name=name or same.name)
    return sorted([*charges, new], key=lambda charge: charge.by)


def remove(charges: Iterable[DeadlineCharge], uids: Collection[str]) -> list[DeadlineCharge]:
    return [charge for charge in charges if charge.uid not in uids]


def pending(charges: Iterable[DeadlineCharge], now: datetime) -> list[DeadlineCharge]:
    """Without the deadlines that have passed."""
    return [charge for charge in charges if charge.by > now.timestamp()]


def load(rows: Iterable[Mapping] | None) -> list[DeadlineCharge]:
    """Stored rows, as written by ``dataclasses.asdict``."""
    return [DeadlineCharge(float(row["by"]), float(row["since"]), str(row["name"])) for row in rows or ()]
