"""Tracked cars on chargers and their SoC steps, through the real planner and engine."""

from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from core import planner
from core.cars import active_step, held_soc, match_cars, moved_zones, soc_steps, step_at
from core.engine import decide, note_plugged_at
from core.model import (
    CAR_CHARGING,
    CAR_COMPLETE,
    CAR_IDLE,
    CAR_WAITCAR,
    POLICY_DAILY_TRIP,
    POLICY_FORCE_OFF,
    POLICY_FORCE_ON,
    POLICY_SOLAR_AND_GRID,
    POLICY_SOLAR_PRIORITY,
    ROLE_FULL,
    ROLE_OFF,
    ROLE_SURPLUS,
    Car,
    Charger,
    HouseReading,
    Memory,
    Settings,
    SocStep,
)

HEL = ZoneInfo("Europe/Helsinki")
ZONES = {"A": "zone.a", "B": "zone.b"}
STEPS = (SocStep(0, 0.30), SocStep(30, 0.20), SocStep(80, -1))
EVENING = datetime(2026, 1, 14, 18, tzinfo=HEL)
SURPLUS = (POLICY_SOLAR_PRIORITY, POLICY_SOLAR_AND_GRID, POLICY_DAILY_TRIP)


def attrs_for(now, today, tomorrow):
    def rows(offset, price):
        start = planner.day_start(now, offset)
        at = [start + timedelta(minutes=15 * i) for i in range(97)]
        return [{"start": at[i], "end": at[i + 1], "value": p} for i in range(96) if (p := price(i / 4)) is not None]

    return {"raw_today": rows(0, today), "raw_tomorrow": rows(1, tomorrow), "tomorrow_valid": True}


def dear_tonight(tomorrow_night=0.15):
    """Tonight 0.24, everything else 0.40, and tomorrow 22–24 at ``tomorrow_night``."""
    return attrs_for(
        EVENING,
        lambda h: 0.24 if h >= 23 else 0.40,
        lambda h: 0.24 if h < 6 else tomorrow_night if h >= 22 else 0.40,
    )


class Garage:
    """Two chargers and their tracked cars, planned the way the hub does it."""

    def __init__(self, attrs, policy=POLICY_SOLAR_AND_GRID, now=EVENING, tomorrow_kwh=None, **knobs):
        self.settings = Settings(**knobs)
        self.chargers = {s: Charger(s, slot, car=CAR_IDLE, nrg_w=0) for slot, s in enumerate(ZONES)}
        for s, charger in self.chargers.items():
            self.settings.policy[s] = policy
            self.settings.add_charger(s, charger.slot)
        self.cars, self.memory = {}, Memory()
        self.attrs, self.now, self.tomorrow_kwh = attrs, now, tomorrow_kwh
        self.days, self.seen = {}, {}

    def park(self, serial, key, soc, steps=STEPS):
        self.cars[key] = Car(key, steps, soc, (ZONES[serial], "zone.home"), True)
        self.chargers[serial].car = CAR_WAITCAR
        return self

    def step(self, now=None, leftover=0, house_soc=96):
        self.now = now or self.now
        chargers = list(self.chargers.values())
        match_cars(chargers, self.cars, ZONES, self.memory)
        note_plugged_at(chargers, self.memory, self.now)
        self.days, self.seen, seen = planner.update_history(self.attrs, self.now, self.days, self.seen, None)
        inputs = {"lat": 60.2, "lon": 24.9, "tomorrow_kwh": self.tomorrow_kwh, "history": self.days, "epoch_seen": seen}
        self.plans = {}
        for s in self.chargers:
            step = active_step(self.cars, self.memory.of(s))
            self.plans[s] = (
                planner.step_plan(self.attrs, self.now, self.settings, step, **inputs)
                if step
                else planner.plan(self.attrs, self.now, self.settings, **inputs)
            )
            mem = self.memory.of(s)
            windows, status = planner.deadline_charge_windows(
                self.attrs,
                self.now,
                self.settings,
                mem.deadline_charges,
                plugged_at=mem.plugged_at,
                history=self.days,
                seen=self.seen,
            )
            self.plans[s] = replace(self.plans[s], deadline_charge_windows=windows, deadline_charge_status=status)
        house = HouseReading(house_soc, True, (leftover + 1000, 1000, 0))
        self.decision = decide(self.settings, chargers, house, self.plans, self.now, self.memory)
        self.settings.apply(self.decision.switches)
        return self

    def spans(self, serial="A"):
        return [f"{w.start:%a %H}-{w.end:%H}" for w in self.decision.chargers[serial].windows]

    def role(self, serial="A"):
        return self.decision.chargers[serial].role

    def on(self, serial="A"):
        return self.decision.chargers[serial].command.on


# Steps


def test_steps_are_sorted_and_wait_by_default():
    rows = [{"soc": 30, "max_price": 0.2}, {"soc": 0, "max_price": 0.3, "wait_for_window": False}]
    assert soc_steps(rows) == (SocStep(0, 0.3, False), SocStep(30, 0.2, True))
    assert soc_steps(None) == ()


@pytest.mark.parametrize(("soc", "price"), [(0, 0.3), (29.9, 0.3), (30, 0.2), (79, 0.2), (80, -1), (100, -1)])
def test_a_step_applies_from_its_soc_up(soc, price):
    assert step_at(STEPS, soc).max_price == price


def test_no_step_below_the_first_one_or_without_a_soc():
    assert step_at((SocStep(20, 0.1),), 19) is None
    assert step_at(STEPS, None) is None
    assert step_at((), 50) is None


def test_held_soc_rises_at_once_and_falls_after_two_points():
    assert held_soc(None, 29) == 29
    assert held_soc(29, 30) == 30
    assert held_soc(30, 29) == 30
    assert held_soc(30, 28) == 28
    assert held_soc(30, None) == 30
    assert held_soc(None, None) is None


# Matching


def matched(garage):
    match_cars(list(garage.chargers.values()), garage.cars, ZONES, garage.memory)
    return garage.memory.of("A").parked_car, garage.memory.of("B").parked_car


def test_cars_match_the_charger_whose_zone_they_are_in():
    garage = Garage(None).park("B", "x", 50).park("A", "y", 20)
    assert matched(garage) == ("y", "x")


def test_a_guest_matches_nothing_even_beside_a_parked_tracked_car():
    garage = Garage(None).park("A", "x", 10)
    garage.cars["x"].plugged = False
    assert matched(garage) == (None, None)
    garage.cars["x"].plugged = None
    assert matched(garage) == (None, None)
    garage.cars["x"].plugged = True
    assert matched(garage) == ("x", None)


def test_a_guest_on_the_other_charger_does_not_take_the_match():
    garage = Garage(None).park("A", "x", 10)
    garage.chargers["B"].car = CAR_CHARGING
    assert matched(garage) == ("x", None)


def test_a_match_survives_gps_drift_and_sensor_gaps_until_unplugged():
    garage = Garage(None).park("A", "x", 10)
    garage.chargers["B"].car = CAR_WAITCAR
    assert matched(garage) == ("x", None)
    car = garage.cars["x"]
    car.zones, car.plugged, car.soc = ("zone.b",), None, None
    garage.chargers["A"].car = None
    assert matched(garage) == ("x", None)
    assert garage.memory.of("A").car_soc == 10
    garage.chargers["A"].car = CAR_IDLE
    garage.chargers["B"].car = CAR_IDLE
    assert matched(garage) == (None, None)
    assert garage.memory.of("A").car_soc is None


def test_the_match_drops_when_the_cars_own_cable_is_disconnected():
    garage = Garage(None).park("A", "x", 10)
    assert matched(garage) == ("x", None)
    garage.cars["x"].plugged = False
    assert matched(garage) == (None, None)


def test_overlapping_zones_use_the_best_one_and_two_cars_in_one_zone_match_nothing():
    garage = Garage(None).park("A", "x", 10)
    garage.chargers["B"].car = CAR_WAITCAR
    garage.cars["x"].zones = ("zone.home", "zone.b", "zone.a")
    assert matched(garage) == (None, "x")
    crowded = Garage(None).park("A", "x", 10).park("A", "y", 20)
    assert matched(crowded) == (None, None)


def test_a_replacement_car_does_not_inherit_the_soc():
    garage = Garage(None).park("A", "x", 85)
    matched(garage)
    garage.chargers["A"].car = CAR_IDLE
    matched(garage)
    garage.cars["x"].plugged = False
    garage.park("A", "y", 10)
    assert matched(garage) == ("y", None)
    assert garage.memory.of("A").car_soc == 10


def test_a_charger_that_changes_slot_keeps_its_zone():
    serials, zones = ("s1", "s2", "s3"), ("z1", "z2", "z3")
    old = {"s1": "A", "s2": "B", "s3": "C", "z1": "zone.a", "z2": "zone.b", "z3": "zone.c"}
    assert moved_zones(old, {"s1": "A", "s2": "C"}, serials, zones) == {"z1": "zone.a", "z2": "zone.c"}
    assert moved_zones(old, {"s1": "B", "s2": "A"}, serials, zones) == {"z1": "zone.b", "z2": "zone.a"}
    assert moved_zones(old, {"s1": "A", "s2": "new"}, serials, zones) == {"z1": "zone.a"}


# Charging


@pytest.mark.parametrize("policy", SURPLUS)
def test_a_raised_step_charges_tonight_instead_of_waiting_for_a_cheaper_day(policy):
    garage = Garage(dear_tonight(), policy, tomorrow_kwh=60).park("A", "low", 10).park("B", "mid", 50).step()
    assert garage.spans("A") == ["Wed 23-04", "Thu 22-00"]
    assert "Wed 23-04" not in garage.spans("B")
    garage.step(EVENING.replace(hour=23))
    assert garage.role("A") == ROLE_FULL and garage.role("B") == ROLE_SURPLUS


def test_a_raised_step_ignores_enough_solar_and_a_normal_step_does_not():
    now = datetime(2026, 6, 10, 23, tzinfo=HEL)
    night = attrs_for(now, lambda h: 0.10 if h >= 22 else 0.30, lambda h: 0.10 if h < 5 else 0.30)
    garage = Garage(night, POLICY_SOLAR_PRIORITY, now, tomorrow_kwh=60).park("A", "low", 10).park("B", "mid", 50).step()
    assert garage.plans["A"].enough and garage.plans["B"].enough
    assert garage.role("A") == ROLE_FULL and garage.role("B") == ROLE_SURPLUS


def test_reaching_the_next_step_stops_the_dear_window_and_a_small_drop_does_not_restart_it():
    garage = Garage(dear_tonight()).park("A", "x", 29).step(EVENING.replace(hour=23))
    assert garage.role() == ROLE_FULL
    for soc, role in ((30, ROLE_SURPLUS), (29, ROLE_SURPLUS), (None, ROLE_SURPLUS), (28, ROLE_FULL)):
        garage.cars["x"].soc = soc
        assert garage.step(garage.now + timedelta(minutes=5)).role() == role, soc


def test_a_sensor_gap_does_not_interrupt_a_dear_window():
    garage = Garage(dear_tonight()).park("A", "x", 15).step(EVENING.replace(hour=23))
    garage.cars["x"] = Car("x", STEPS)
    assert garage.step(garage.now + timedelta(minutes=5)).role() == ROLE_FULL


@pytest.mark.parametrize("policy", SURPLUS)
def test_a_very_low_price_leaves_only_surplus(policy):
    cheap = attrs_for(EVENING, lambda h: 0.02, lambda h: 0.02)
    garage = Garage(cheap, policy).park("A", "full", 85).step(leftover=6000)
    assert garage.spans() == []
    assert garage.role() == ROLE_SURPLUS and garage.on()


def test_a_guest_gets_the_shared_price_ceiling_beside_a_low_parked_car():
    garage = Garage(dear_tonight()).park("A", "x", 10)
    garage.cars["x"].plugged = False
    garage.step(EVENING.replace(hour=23))
    assert garage.role() == ROLE_SURPLUS and garage.spans() == ["Thu 22-00"]


def test_force_policies_do_not_follow_steps():
    now = EVENING.replace(hour=23)
    for steps in (STEPS, (SocStep(0, 0.30, False),)):
        assert Garage(dear_tonight(), POLICY_FORCE_OFF).park("A", "x", 10, steps).step(now).role() == ROLE_OFF
        assert Garage(dear_tonight(), POLICY_FORCE_ON).park("A", "x", 90, steps).step(now).role() == ROLE_FULL


# wait_for_window off


def test_without_waiting_it_charges_in_every_affordable_slot():
    attrs = attrs_for(EVENING, lambda h: 0.28 if 18 <= h < 20 else 0.40 if h < 22 else 0.08, lambda h: 0.08)
    now_steps, wait_steps = (SocStep(0, 0.30, False),), (SocStep(0, 0.30, True),)
    garage = Garage(attrs).park("A", "now", 10, now_steps).park("B", "wait", 10, wait_steps).step()
    assert garage.role("A") == ROLE_FULL and garage.role("B") == ROLE_SURPLUS
    assert garage.decision.next_wakeup == EVENING.replace(hour=20)
    assert garage.step(EVENING.replace(hour=20)).role("A") == ROLE_SURPLUS
    assert garage.step(EVENING.replace(hour=22)).role("A") == ROLE_FULL


def _finish_no_wait_step(price, next_step, leftover=0, hour=21):
    """A car charging in a no-wait step at ``hour`` reaches ``next_step``. The night is cheap from 23."""
    attrs = attrs_for(EVENING, lambda h: 0.05 if h >= 23 else price, lambda h: 0.05 if h < 6 else 0.40)
    garage = Garage(attrs).park("A", "x", 29, (SocStep(0, 0.30, False), next_step))
    assert garage.step(EVENING.replace(hour=hour)).role() == ROLE_FULL
    garage.chargers["A"].car, garage.chargers["A"].nrg_w = CAR_CHARGING, 11000
    garage.cars["x"].soc = 30
    return garage.step(garage.now + timedelta(minutes=5), leftover=leftover)


@pytest.mark.parametrize("price", [0.28, 0.15])
def test_a_waiting_step_after_a_no_wait_step_stops_until_its_window(price):
    garage = _finish_no_wait_step(price, SocStep(30, 0.20))
    assert not garage.on()
    assert garage.step(EVENING.replace(hour=22, minute=45)).role() == ROLE_SURPLUS
    assert garage.step(EVENING.replace(hour=23)).role() == ROLE_FULL


def test_a_waiting_step_after_a_no_wait_step_goes_on_inside_its_window():
    assert _finish_no_wait_step(0.28, SocStep(30, 0.20), hour=23).role() == ROLE_FULL


def test_a_waiting_step_after_a_no_wait_step_continues_on_surplus():
    garage = _finish_no_wait_step(0.15, SocStep(30, 0.20), leftover=6000)
    assert garage.role() == ROLE_SURPLUS and garage.on()


def test_without_waiting_sun_and_enough_solar_do_not_hold_it_back():
    noon = datetime(2026, 6, 10, 12, tzinfo=HEL)
    attrs = attrs_for(noon, lambda h: 0.05, lambda h: 0.05)
    garage = Garage(attrs, POLICY_SOLAR_PRIORITY, noon, tomorrow_kwh=60)
    assert garage.park("A", "x", 10, (SocStep(0, 0.10, False),)).step().role() == ROLE_FULL


def test_without_waiting_an_unknown_price_does_not_start_it():
    attrs = attrs_for(EVENING, lambda h: None if h >= 18 else 0.05, lambda h: 0.05)
    assert Garage(attrs).park("A", "x", 10, (SocStep(0, 0.30, False),)).step().role() == ROLE_SURPLUS


# Surplus


def test_surplus_goes_to_the_lower_step_first_then_by_priority():
    garage = Garage(attrs_for(EVENING, lambda h: 0.4, lambda h: 0.4), surplus_charging_price_ceiling=5)
    garage.park("A", "a", 50).park("B", "b", 20).step(leftover=3000)
    assert (garage.on("A"), garage.on("B")) == (False, True)
    garage.memory = Memory()
    garage.cars["b"].soc = 60
    garage.step(leftover=3000)
    assert (garage.on("A"), garage.on("B")) == (True, False)
    garage.memory = Memory()
    garage.cars["a"].soc = 85
    garage.step(leftover=3000)
    assert (garage.on("A"), garage.on("B")) == (False, True)


def test_a_guest_ranks_between_a_raised_and_a_surplus_only_car():
    garage = Garage(attrs_for(EVENING, lambda h: 0.4, lambda h: 0.4), surplus_charging_price_ceiling=5)
    garage.chargers["B"].car = CAR_WAITCAR
    garage.park("A", "a", 85).step(leftover=3000)
    assert (garage.on("A"), garage.on("B")) == (False, True)


def test_surplus_is_not_priced_out_below_what_the_car_may_pay_for_grid_power():
    attrs = attrs_for(EVENING, lambda h: 0.28, lambda h: 0.02 if h >= 22 else 0.28)
    garage = Garage(attrs, daily_trip_charge_after_h=23).park("A", "low", 10).park("B", "full", 85)
    garage.step(leftover=8000)
    assert garage.role("A") == ROLE_SURPLUS and garage.on("A")
    assert garage.decision.chargers["B"].priced_out and not garage.on("B")


def test_an_empty_charger_does_not_outrank_a_surplus_only_car():
    garage = Garage(attrs_for(EVENING, lambda h: 0.4, lambda h: 0.4), surplus_charging_price_ceiling=5)
    assert garage.park("A", "a", 85).step(leftover=3000).on("A") and not garage.on("B")


def test_a_low_car_that_is_complete_yields_surplus():
    garage = Garage(attrs_for(EVENING, lambda h: 0.4, lambda h: 0.4), surplus_charging_price_ceiling=5)
    garage.park("A", "a", 50).park("B", "b", 20)
    garage.chargers["B"].car = CAR_COMPLETE
    garage.step(leftover=3000)
    assert (garage.on("A"), garage.on("B")) == (True, False)


# Whole nights


@pytest.mark.parametrize("wait", [True, False])
def test_two_days_from_ten_percent_never_pays_more_than_the_step(wait):
    attrs = dear_tonight(tomorrow_night=0.05)
    steps = (SocStep(0, 0.30, wait), SocStep(30, 0.20), SocStep(80, -1))
    garage = Garage(attrs).park("A", "x", 10.0, steps)
    price = {s["start"]: s["value"] for s in attrs["raw_today"] + attrs["raw_tomorrow"]}
    paid, now = [], EVENING
    while now < EVENING + timedelta(hours=30):
        if now.date() > EVENING.date():
            garage.attrs = {"raw_today": attrs["raw_tomorrow"], "tomorrow_valid": False}
        garage.step(now)
        if garage.role() == ROLE_FULL:
            soc = garage.cars["x"].soc
            paid.append((soc, price[now]))
            garage.chargers["A"].nrg_w, garage.chargers["A"].car = 11000, CAR_CHARGING
            garage.cars["x"].soc = soc + 11 * 0.25 / 75 * 100
        else:
            garage.chargers["A"].nrg_w, garage.chargers["A"].car = 0, CAR_WAITCAR
        now += timedelta(minutes=15)
    assert all(p <= step_at(steps, soc).max_price for soc, p in paid)
    assert {p for soc, p in paid if soc < 30} == {0.24} and {p for soc, p in paid if soc >= 30} == {0.05}
    assert 30 < garage.cars["x"].soc < 80
