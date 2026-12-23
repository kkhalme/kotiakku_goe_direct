"""Which tracked car is on which charger, and the SoC step it is in. Pure; no Home Assistant."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence

from .model import CAR_SOC_HYST_PCT, Car, Charger, ChargerMemory, Memory, SocStep

_LOGGER = logging.getLogger(__name__)


def soc_steps(rows: Iterable[Mapping] | None) -> tuple[SocStep, ...]:
    """Stored step rows in SoC order."""
    steps = (
        SocStep(float(row["soc"]), float(row["max_price"]), bool(row.get("wait_for_window", True))) for row in rows or ()
    )
    return tuple(sorted(steps, key=lambda step: step.soc))


def step_at(steps: Iterable[SocStep], soc: float | None) -> SocStep | None:
    """The highest step at or below ``soc``. ``None`` when the SoC is unknown or below every step."""
    if soc is None:
        return None
    return max((step for step in steps if step.soc <= soc), key=lambda step: step.soc, default=None)


def held_soc(held: float | None, soc: float | None) -> float | None:
    """Follow a rising SoC at once, a falling one only after ``CAR_SOC_HYST_PCT``.

    A missing reading keeps the held value, so a sensor gap does not change the step mid-charge.
    """
    if soc is None:
        return held
    if held is None or soc > held or soc <= held - CAR_SOC_HYST_PCT:
        return soc
    return held


def zones_by_serial(data: Mapping, serial_keys: Sequence[str], zone_keys: Sequence[str]) -> dict[str, str]:
    """Configured zones by charger serial."""
    return {
        str(data[key]).strip(): data[zone_key]
        for key, zone_key in zip(serial_keys, zone_keys)
        if data.get(key) and data.get(zone_key)
    }


def moved_zones(old: Mapping, new: Mapping, serial_keys: Sequence[str], zone_keys: Sequence[str]) -> dict[str, str]:
    """``old`` zones under ``new``'s slots: a charger that changed slot keeps its zone."""
    zones = zones_by_serial(old, serial_keys, zone_keys)
    return {zone_key: zones[new[key]] for key, zone_key in zip(serial_keys, zone_keys) if new.get(key) in zones}


def _forget(mem: ChargerMemory) -> None:
    mem.parked_car = mem.car_soc = None


def _arrived(charger: Charger, zone: str, cars: Mapping[str, Car], taken: set[str], zones: set[str]) -> str | None:
    """The one free car that is plugged in and whose first charger zone is this charger's."""
    found = [
        key
        for key, car in cars.items()
        if key not in taken and car.plugged and next((z for z in car.zones if z in zones), None) == zone
    ]
    if len(found) > 1:
        _LOGGER.info("%s: more than one car is plugged in inside %s; none is matched", charger.serial, zone)
    return found[0] if len(found) == 1 else None


def match_cars(chargers: list[Charger], cars: Mapping[str, Car], zones: Mapping[str, str], memory: Memory) -> None:
    """Update the car held on each charger, and its SoC.

    A car is matched when the charger has a car plugged in, the tracked car is in that
    charger's zone and reports its cable connected. It then stays until either end reports
    unplugged, so a moving tracker or a sensor gap cannot swap cars mid-charge. A guest
    matches nothing, even while a tracked car stands unplugged in the zone.
    """
    for charger in chargers:
        mem = memory.of(charger.serial)
        if mem.parked_car is None:
            continue
        car = cars.get(mem.parked_car)
        if car is None or charger.plugged is False or car.plugged is False:
            _LOGGER.info("%s car %s no longer matched", charger.serial, car.name if car else mem.parked_car)
            _forget(mem)
    taken = {held for charger in chargers if (held := memory.of(charger.serial).parked_car) is not None}
    for charger in chargers:
        mem, zone = memory.of(charger.serial), zones.get(charger.serial)
        if mem.parked_car is None and charger.plugged and zone:
            mem.parked_car = _arrived(charger, zone, cars, taken, set(zones.values()))
            if mem.parked_car is not None:
                taken.add(mem.parked_car)
                _LOGGER.info("%s car %s matched", charger.serial, cars[mem.parked_car].name)
        if mem.parked_car is not None:
            mem.car_soc = held_soc(mem.car_soc, cars[mem.parked_car].soc)


def active_step(cars: Mapping[str, Car], mem: ChargerMemory) -> SocStep | None:
    """The step of the car held on this charger. ``None`` leaves the shared price knobs in charge."""
    car = cars.get(mem.parked_car) if mem.parked_car is not None else None
    return None if car is None else step_at(car.steps, mem.car_soc)
