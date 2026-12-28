"""The list of deadline charges of one charger. Pure; no Home Assistant."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace
from datetime import date, datetime

from .model import DeadlineCharge, Settings, Window
from .planner import local_midnight, morning_of, next_morning

DEFAULT_NAME = "Deadline charge"


def deadline_of(due: date | datetime | None, now: datetime, settings: Settings) -> float:
    """A date means its morning, nothing means the next morning."""
    if due is None:
        return next_morning(now, settings)
    if isinstance(due, datetime):
        return (due if due.tzinfo else due.replace(tzinfo=now.tzinfo)).timestamp()
    return morning_of(local_midnight(due, now.tzinfo), settings)


def add(charges: Iterable[DeadlineCharge], by: float, since: float, name: str | None = None) -> list[DeadlineCharge]:
    """``charges`` with ``by``, in time order. A deadline already listed only takes a given name."""
    charges = list(charges)
    new = DeadlineCharge(by, since, name or DEFAULT_NAME)
    same = next((charge for charge in charges if charge.uid == new.uid), None)
    if same is not None:
        charges.remove(same)
        new = replace(same, name=name or same.name)
    return sorted([*charges, new], key=lambda charge: charge.by)


def move(
    charges: Iterable[DeadlineCharge],
    uid: str,
    by: float,
    now: datetime,
    name: str | None,
    windows: Iterable[Window],
) -> list[DeadlineCharge]:
    """``charges`` with the deadline ``uid`` moved to ``by``.

    A charge under way goes on: the request keeps its time when the deadline moves later or
    the planned ``windows`` still fit. Otherwise the time left is planned again from ``now``.
    """
    charges = list(charges)
    old = next((charge for charge in charges if charge.uid == uid), None)
    if old is None or old.uid == str(round(by)):
        return add(charges, by, now.timestamp(), name)
    ends = [window.end.timestamp() for window in windows if window.start.timestamp() < old.by]
    fits = by >= old.by or (bool(ends) and max(ends) <= by)
    return add(remove(charges, [uid]), by, old.since if fits else now.timestamp(), name or old.name)


def remove(charges: Iterable[DeadlineCharge], uids: Collection[str]) -> list[DeadlineCharge]:
    return [charge for charge in charges if charge.uid not in uids]


def pending(charges: Iterable[DeadlineCharge], now: datetime) -> list[DeadlineCharge]:
    """Without the deadlines that have passed."""
    return [charge for charge in charges if charge.by > now.timestamp()]


def load(rows: Iterable[Mapping] | None) -> list[DeadlineCharge]:
    """Stored rows, as written by ``dataclasses.asdict``."""
    return [DeadlineCharge(float(row["by"]), float(row["since"]), str(row["name"])) for row in rows or ()]
