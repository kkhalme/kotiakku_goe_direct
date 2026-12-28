"""Deadline charges: the slot search, the wait for prices, the list, and the roles they lead to."""

import itertools
import random
from dataclasses import asdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from core import deadline_charge, planner
from core.model import (
    CAR_CHARGING,
    CAR_IDLE,
    CAR_WAITCAR,
    POLICY_DAILY_TRIP,
    POLICY_FORCE_OFF,
    POLICY_SOLAR_AND_GRID,
    POLICY_SOLAR_PRIORITY,
    ROLE_FULL,
    ROLE_OFF,
    ROLE_SURPLUS,
    DeadlineCharge,
    Settings,
)
from test_cars import Garage, attrs_for

HEL = ZoneInfo("Europe/Helsinki")
Q = 900
MORNING = datetime(2026, 1, 14, 10, tzinfo=HEL)
AFTERNOON = datetime(2026, 1, 14, 14, tzinfo=HEL)
BY = datetime(2026, 1, 15, 7, tzinfo=HEL)
NO_FLEX = {"window_flex_pct": 0, "window_flex_eur": 0}


def quarter_slots(prices, step=Q):
    return [(i * step, (i + 1) * step, p) for i, p in enumerate(prices)]


def total(slots):
    return sum(e - s for s, e, _ in slots)


def runs(slots):
    return [(int(s // Q), int(e // Q)) for s, e, _ in planner.joined(slots)]


# The slot search


def cost_of(chosen):
    return sum(price * (end - start) / 3600 for start, end, price in chosen)


def stretches(slots, length):
    """Every unbroken stretch of ``length`` seconds in ``slots``."""
    count = length // Q
    for k in range(len(slots) - count + 1):
        if slots[k + count - 1][1] - slots[k][0] == length:
            yield slots[k : k + count]


def under(slots, length, ceiling):
    return all(planner.weighted_avg(part) <= ceiling + 1e-9 for part in stretches(slots, length))


def brute_force(slots, target, most, block, saving, ceiling, walls):
    """Best (time up to the target, cost with pauses) over every subset of ``slots``."""
    plans = []
    for keep in itertools.product((False, True), repeat=len(slots)):
        chosen = [s for s, k in zip(slots, keep) if k]
        spans = planner.joined(chosen)
        if any(a[1] <= wall <= b[0] for a, b in itertools.pairwise(spans) for wall in walls):
            continue
        if total(chosen) <= most and all(e - s >= block for s, e, _ in spans) and under(chosen, block, ceiling):
            plans.append((-min(total(chosen), target), len(spans), cost_of(chosen)))
    longest = min(plans)[0]
    plans = [plan for plan in plans if plan[0] == longest]
    pause = saving * abs(min(plans)[2])
    return longest, min(cost + pause * count for _time, count, cost in plans)


@pytest.mark.parametrize(
    ("target", "most", "block"),
    [(8, 8, 4), (8, 12, 4), (8, 8, 1), (7, 9, 2), (7, 9, 5), (7, 10, 5), (4, 8, 6), (6, 6, 6)],
)
@pytest.mark.parametrize("ceiling", [1, 0.12, 0.06])
@pytest.mark.parametrize(("seed", "saving"), [(0, 0), (1, 0.05), (2, 0.3), (3, 0.05)])
def test_cheapest_runs_matches_brute_force(seed, saving, ceiling, target, most, block):
    rng = random.Random(f"{seed} {target} {most} {block}")
    # A negative price would make the brute force pass the target for profit.
    lowest = -0.02 if most == target else 0.02
    slots = quarter_slots([rng.choice([lowest, 0.01, 0.05, 0.1, 0.2, 0.3]) for _ in range(12)])
    if seed in (0, 3):
        del slots[rng.randrange(3, 9)]
    walls = (6 * Q,) if seed >= 2 else ()
    limits = target * Q, most * Q, block * Q
    chosen = planner.cheapest_runs(slots, *limits, ceiling, saving, walls)
    longest, best = brute_force(slots, *limits, saving, ceiling, walls)
    fewest = planner.cheapest_runs(slots, *limits, ceiling, 1000, walls)
    pause = saving * abs(cost_of(fewest))
    assert total(chosen) <= most * Q and under(chosen, block * Q, ceiling)
    assert -min(total(chosen), target * Q) == longest
    assert cost_of(chosen) + pause * len(runs(chosen)) == pytest.approx(best, abs=1e-6)


def search(slots, target_h=4):
    return planner.cheapest_runs(slots, target_h * 3600, 6 * 3600, 3600)


def test_windows_cross_hour_edges_and_need_not_be_whole_hours():
    prices = [0.2] * 40
    prices[7:12] = [0.02] * 5  # 01:45–03:00
    prices[21:32] = [0.03] * 11  # 05:15–08:00
    assert runs(search(quarter_slots(prices))) == [(7, 12), (21, 32)]


def test_a_dip_shorter_than_an_hour_does_not_make_a_window_of_its_own():
    prices = [0.1] * 40
    prices[30:33] = [0.09] * 3
    prices[0:16] = [0.05] * 16
    assert runs(search(quarter_slots(prices))) == [(0, 16)]


@pytest.mark.parametrize("scale", [0.1, 1, 10])
def test_a_pause_must_save_its_share_at_any_price_level(scale):
    def windows(bump, saving):
        prices = [0.3] * 8 + [0.1] * 8 + [0.1 + bump] * 4 + [0.1] * 8 + [0.3] * 8
        slots = quarter_slots([price * scale for price in prices])
        return len(runs(planner.cheapest_runs(slots, 4 * 3600, 4 * 3600, 3600, min_saving=saving)))

    assert windows(0.01, 0) == 2
    assert windows(0.01, 0.05) == 1  # skipping the bump saves about 2 %
    assert windows(0.05, 0.05) == 2  # about 12 %
    assert windows(0.05, 0.3) == 1


def test_equal_cost_is_one_early_window():
    assert runs(search(quarter_slots([0.1] * 56))) == [(0, 16)]


def test_hourly_prices_and_nothing_to_choose_from():
    hourly = quarter_slots([0.3, 0.1, 0.3, 0.05, 0.05, 0.3, 0.1], step=3600)
    assert total(search(hourly)) == 4 * 3600
    assert search([], 1) == []
    assert search(quarter_slots([0.1] * 3), 1) == []


# Planning


def charge(by=BY, since=MORNING):
    return DeadlineCharge(by.timestamp(), since.timestamp(), "x")


def planned(attrs, now=AFTERNOON, charges=None, plugged_at=None, history=None, seen=None, **knobs):
    windows, status = planner.deadline_charge_windows(
        attrs,
        now,
        Settings(**{**NO_FLEX, **knobs}),
        [charge()] if charges is None else charges,
        plugged_at=plugged_at,
        history=history,
        seen=seen,
    )
    return [f"{w.start:%a %H:%M}-{w.end:%H:%M}" for w in windows], status


def night(cheap=lambda h: 1 <= h < 5, low=0.25, high=0.28):
    """14 Jan 24 h and 15 Jan; ``cheap`` takes the hour of the 15th, negative for the evening before."""

    def price(h):
        return low if cheap(h) else high

    return attrs_for(AFTERNOON, lambda h: price(h - 24), price)


def test_charges_above_the_shared_ceiling_and_up_to_its_own():
    assert planned(night()) == (["Thu 01:00-05:00"], "planned")
    assert planned(night(low=0.30, high=0.31)) == (["Thu 01:00-05:00"], "planned")


def test_splits_when_that_is_clearly_cheaper():
    def attrs(high):
        return night(lambda h: -1.25 <= h < 0.25 or 1.75 <= h < 4.25, high=high)

    split = ["Wed 22:45-00:15", "Thu 01:45-04:15"]
    assert planned(attrs(0.30)) == (split, "planned")
    assert planned(attrs(0.28)) == (split, "planned")  # saves about 4 %
    assert planned(attrs(0.26)) == (["Wed 22:45-02:45"], "planned")  # would save 1.5 %
    assert planned(attrs(0.26), charge_min_pause_saving_pct=0) == (split, "planned")


def test_partial_and_no_window_when_the_cap_is_too_low():
    attrs = night(lambda h: -3 <= h < -2 or 2 <= h < 3.5 or 5 <= h < 5.75, high=0.5)
    assert planned(attrs) == (["Wed 21:00-22:00", "Thu 02:00-03:30"], "partial")
    assert planned(night(low=0.35, high=0.4)) == ([], "no_window")


def test_the_cap_is_on_the_average_of_each_slice():
    def spike(price, slots=1):
        """0.25 from 01:00 to 05:00 with a spike from 03:00, 1.00 around it."""
        peak = 3 + slots / 4
        return attrs_for(AFTERNOON, lambda h: 1, lambda h: price if 3 <= h < peak else 0.25 if 1 <= h < 5 else 1)

    assert planned(spike(0.45)) == (["Thu 01:00-05:00"], "planned")  # any hour with it averages 0.30
    assert planned(spike(0.46)) == (["Thu 01:00-03:00", "Thu 03:15-05:00"], "partial")
    assert planned(spike(0.46), charge_min_slice_h=2)[0] == ["Thu 01:00-05:00"]
    # A dear hour is skipped however cheap the rest is; a slice on either side takes one quarter of it.
    assert planned(spike(0.45, slots=4)) == (["Thu 01:00-03:15", "Thu 03:45-05:00"], "partial")
    assert planned(spike(0.46, slots=4)) == (["Thu 01:00-03:00", "Thu 04:00-05:00"], "partial")


@pytest.mark.parametrize(
    ("slice_h", "windows"),
    [
        (0.25, ["Wed 21:30-22:00", "Wed 23:00-00:00", "Thu 01:30-04:00"]),
        (1, ["Wed 23:00-00:00", "Thu 01:00-04:00"]),
        (2, ["Wed 23:00-01:00", "Thu 01:30-03:30"]),
        (4, ["Wed 23:00-03:00"]),
        (5, ["Wed 23:00-04:00"]),
        (6, ["Wed 21:30-03:30"]),
        (20, ["Wed 21:30-03:30"]),
    ],
)
def test_the_min_slice_knob_sets_the_shortest_window(slice_h, windows):
    def price(h):
        """0.10 at 21:30–22, 23–24 and 01:30–04, 0.20 between the last two, 0.25 between the first two."""
        cheap = -2.5 <= h < -2 or -1 <= h < 0 or 1.5 <= h < 4
        return 0.1 if cheap else 0.2 if 0 <= h < 1.5 else 0.25 if -2 <= h < -1 else 0.29

    attrs = attrs_for(AFTERNOON, lambda h: price(h - 24), price)
    assert planned(attrs, charge_min_slice_h=slice_h) == (windows, "planned")


def test_a_large_slice_never_passes_the_max_and_needs_a_stretch_of_its_length():
    attrs = night(lambda h: -6 <= h < -2.5 or 2 <= h < 5.5, high=1)  # two stretches of 3.5 h
    assert planned(attrs, charge_min_slice_h=3.5) == (["Wed 18:00-21:30"], "partial")
    assert planned(attrs, charge_min_slice_h=3.5, deadline_charge_max_h=7)[1] == "planned"
    assert planned(attrs, charge_min_slice_h=3) == (["Wed 18:00-21:00", "Thu 02:00-05:00"], "planned")
    assert planned(attrs, charge_min_slice_h=4) == ([], "no_window")


def test_a_two_hour_minimum_is_one_window_or_two_of_an_hour():
    attrs = night(lambda h: -2 <= h < -1 or 3 <= h < 4)
    two = {"deadline_charge_min_h": 2}
    assert planned(night(), **two) == (["Thu 01:00-03:00"], "planned")
    assert planned(attrs, **two) == (["Wed 22:00-23:00", "Thu 03:00-04:00"], "planned")
    assert planned(attrs, **two, charge_min_slice_h=2) == (["Wed 21:00-23:00"], "planned")
    assert planned(attrs, **two, charge_min_slice_h=3) == (["Wed 20:00-23:00"], "planned")
    flex = {"window_flex_pct": 20, "window_flex_eur": 0.02}
    assert planned(night(high=0.4), **two, **flex) == (["Thu 01:00-05:00"], "planned")


def test_grows_to_the_max_within_the_flex_and_under_the_cap():
    def attrs(shoulder):
        return attrs_for(AFTERNOON, lambda h: 0.5, lambda h: 0.25 if 1 <= h < 5 else shoulder if h < 7 else 0.5)

    flex = {"window_flex_pct": 20, "window_flex_eur": 0.02}
    assert planned(attrs(0.28), **flex) == (["Thu 01:00-07:00"], "planned")
    assert planned(attrs(0.28), deadline_charge_price_ceiling=0.27, **flex) == (["Thu 01:00-05:00"], "planned")
    assert planned(attrs(0.31), deadline_charge_price_ceiling=1, **flex) == (["Thu 01:00-05:00"], "planned")
    assert planned(attrs(0.28), deadline_charge_max_h=4, **flex) == (["Thu 01:00-05:00"], "planned")


def test_grows_after_the_cheap_slots_before_it_grows_ahead_of_them():
    def attrs(after):
        return attrs_for(AFTERNOON, lambda h: 0.5, lambda h: 0.25 if 2 <= h < 6 else after if h >= 6 else 0.26)

    flex = {"window_flex_pct": 20, "window_flex_eur": 0.02}
    assert planned(attrs(0.29), **flex) == (["Thu 01:00-07:00"], "planned")
    assert planned(attrs(0.4), **flex) == (["Thu 00:00-06:00"], "planned")


def test_min_and_max_can_be_given_in_either_order():
    assert planned(night(), deadline_charge_min_h=6, deadline_charge_max_h=4) == (["Thu 01:00-05:00"], "planned")


@pytest.mark.parametrize("evening", [0.01, 0.29, 0.9])
def test_nothing_is_planned_before_the_prices_reach_the_deadline(evening):
    attrs = {**attrs_for(AFTERNOON, lambda h: evening, lambda h: 0.1), "raw_tomorrow": [], "tomorrow_valid": False}
    for hour in (10, 13, 17, 20, 23):
        now = MORNING.replace(hour=hour)
        assert planned(attrs, now=now) == ([], "waiting_for_prices")
        assert planned(attrs, now=now, daily_trip_charge_after_h=12) == ([], "waiting_for_prices")


def test_a_price_tail_past_midnight_is_not_a_published_day():
    attrs = {**night(), "tomorrow_valid": False}
    assert planned(attrs) == ([], "waiting_for_prices")
    assert planned(None) == planned({}) == ([], "waiting_for_prices")


def test_a_deadline_days_ahead_waits_while_the_next_one_is_planned():
    later = BY + timedelta(days=2)
    assert planned(night(), charges=[charge(later)]) == ([], "waiting_for_prices")
    assert planned(night(), charges=[charge(later), charge()]) == (["Thu 01:00-05:00"], "planned")


def test_late_prices_are_planned_from_their_arrival():
    attrs = night(lambda h: -7 <= h < -3 or 3 <= h < 7, low=0.1)
    attrs["raw_today"][76:84] = [{**slot, "value": 0.05} for slot in attrs["raw_today"][76:84]]  # 19–21
    day = datetime(2026, 1, 14, tzinfo=HEL)

    def seen(at):
        return {str(round(day.timestamp())): 1.0, str(round((day + timedelta(days=1)).timestamp())): at.timestamp()}

    assert planned(attrs, seen=seen(AFTERNOON)) == (["Wed 17:00-21:00"], "planned")
    late = MORNING.replace(hour=19, minute=30)
    windows, status = planned(attrs, now=late, seen=seen(late))
    assert status == "planned" and windows == ["Wed 19:30-21:00", "Thu 03:00-05:30"]


def test_the_range_starts_at_the_last_charge_after_hour_that_leaves_the_minimum():
    cheap_afternoon = night(lambda h: -9 <= h < -5, low=0.1)  # 15–19
    assert planned(cheap_afternoon)[0][0] == "Wed 17:00-21:00"
    assert planned(cheap_afternoon, daily_trip_charge_after_h=15)[0] == ["Wed 15:00-19:00"]
    evening = BY.replace(hour=18)
    start = planner._deadline_range_start(evening, 4 * 3600, 17)
    assert datetime.fromtimestamp(start, HEL) == MORNING.replace(hour=17)
    start = planner._deadline_range_start(evening.replace(hour=21), 4 * 3600, 17)
    assert datetime.fromtimestamp(start, HEL) == BY.replace(hour=17)
    start = planner._deadline_range_start(BY, 24 * 3600, 24)
    assert datetime.fromtimestamp(start, HEL) == datetime(2026, 1, 14, tzinfo=HEL)


def test_a_late_request_or_arrival_takes_the_time_left_from_the_next_slot():
    late = BY.replace(hour=4, minute=5)
    today = attrs_for(late, lambda h: 0.25, lambda h: 0.25)
    assert planned(today, now=late, charges=[charge(since=late)]) == (["Thu 04:15-07:00"], "partial")
    assert planned(today, now=late, plugged_at=late.timestamp()) == (["Thu 04:15-07:00"], "partial")
    last = BY - timedelta(minutes=50)
    assert planned(today, now=last, charges=[charge(since=last)]) == (["Thu 06:15-07:00"], "partial")


def test_a_slice_longer_than_the_time_left_takes_all_of_it():
    late = {"plugged_at": BY.replace(hour=1, minute=30).timestamp(), "charge_min_slice_h": 6}
    assert planned(night(high=0.25), **late) == (["Thu 01:30-07:00"], "planned")
    late["plugged_at"] = BY.replace(hour=4).timestamp()
    assert planned(night(high=0.25), **late) == (["Thu 04:00-07:00"], "partial")


def test_two_deadlines_on_one_day_merge_and_two_nights_do_not():
    same_day = [charge(), charge(BY.replace(hour=9))]
    assert planned(night(), charges=same_day) == (["Thu 01:00-05:00"], "planned")
    attrs = night(lambda h: 1 <= h < 5 or h >= 20)
    evening = charge(BY.replace(hour=23, minute=59))
    assert planned(attrs, charges=[charge(), evening])[0] == ["Thu 01:00-05:00", "Thu 19:45-23:45"]


def test_dst_nights_keep_the_wall_clock_range_and_the_total():
    for day in (datetime(2026, 3, 28, 14, tzinfo=HEL), datetime(2026, 10, 24, 14, tzinfo=HEL)):
        start = planner.day_start(day)
        quarters = int((planner.day_start(day, 2).timestamp() - start.timestamp()) / Q)
        rows = [
            {"start": start.timestamp() + i * Q, "end": start.timestamp() + (i + 1) * Q, "value": 0.2}
            for i in range(quarters)
        ]
        by = planner.day_start(day, 1).replace(hour=7)
        windows, status = planner.deadline_charge_windows(
            {"raw_today": rows, "tomorrow_valid": True},
            day,
            Settings(**NO_FLEX, deadline_charge_min_h=13, deadline_charge_max_h=13),
            [charge(by, day)],
        )
        assert status == "planned" and windows[0].start.hour == 17
        assert sum(w.end.timestamp() - w.start.timestamp() for w in windows) == 13 * 3600
        assert windows[-1].end.timestamp() <= by.timestamp()


# The list


def test_next_morning_follows_the_charge_before_knob():
    assert planner.next_morning(MORNING, Settings()) == BY.timestamp()
    assert planner.next_morning(BY - timedelta(minutes=1), Settings()) == BY.timestamp()
    assert planner.next_morning(BY, Settings()) == (BY + timedelta(days=1)).timestamp()
    midnight = datetime(2026, 1, 15, tzinfo=HEL).timestamp()
    for hour in (0, 24):
        assert planner.next_morning(MORNING, Settings(daily_trip_charge_before_h=hour)) == midnight


def test_due_may_be_a_moment_a_date_or_nothing():
    knobs = Settings(daily_trip_charge_before_h=6.5)
    assert deadline_charge.deadline_of(BY, MORNING, knobs) == BY.timestamp()
    assert deadline_charge.deadline_of(BY.replace(tzinfo=None), MORNING, knobs) == BY.timestamp()
    half_past_six = datetime(2026, 1, 20, 6, 30, tzinfo=HEL).timestamp()
    assert deadline_charge.deadline_of(date(2026, 1, 20), MORNING, knobs) == half_past_six
    assert deadline_charge.deadline_of(None, MORNING, knobs) == BY.replace(hour=6, minute=30).timestamp()


def test_list_adds_once_in_order_and_removes_one_by_one():
    later = (BY + timedelta(days=1)).timestamp()
    charges = deadline_charge.add([], later, MORNING.timestamp(), "Airport")
    charges = deadline_charge.add(charges, BY.timestamp(), MORNING.timestamp())
    assert [c.name for c in charges] == ["Deadline charge", "Airport"]
    again = deadline_charge.add(charges, later, AFTERNOON.timestamp())
    assert again == charges
    renamed = deadline_charge.add(charges, later, AFTERNOON.timestamp(), "Ferry")[1]
    assert (renamed.name, renamed.since) == ("Ferry", MORNING.timestamp())
    assert deadline_charge.remove(charges, [charges[1].uid]) == charges[:1]
    assert deadline_charge.pending(charges, BY) == charges[1:]
    assert deadline_charge.load([asdict(c) for c in charges]) == charges
    assert deadline_charge.load(None) == []


def test_moving_a_deadline_keeps_a_charge_under_way():
    now = BY.replace(hour=2, minute=5)
    windows = [planner.Window(BY.replace(hour=1), BY.replace(hour=5), 0.25)]
    ferry = DeadlineCharge((BY + timedelta(days=2)).timestamp(), MORNING.timestamp(), "Ferry")

    def moved(by, windows=windows, name="Later"):
        out = deadline_charge.move([charge(), ferry], charge().uid, by.timestamp(), now, name, windows)
        assert len(out) == 2 and ferry in out
        return next((c.by, c.since, c.name) for c in out if c is not ferry)

    later, fits, early = BY.replace(minute=30), BY.replace(hour=5), BY.replace(hour=4, minute=45)
    assert moved(later) == (later.timestamp(), MORNING.timestamp(), "Later")
    assert moved(fits) == (fits.timestamp(), MORNING.timestamp(), "Later")
    assert moved(early) == (early.timestamp(), now.timestamp(), "Later")  # planned again from now
    assert moved(fits, windows=[])[1] == now.timestamp()
    assert moved(BY, name="Renamed") == (BY.timestamp(), MORNING.timestamp(), "Renamed")
    assert planned(night(), now, [DeadlineCharge(*moved(later))])[0] == ["Thu 01:00-05:00"]
    assert deadline_charge.move([], "gone", later.timestamp(), now, "New", [])[0].since == now.timestamp()


# Whole nights through the engine


class Trip(Garage):
    """A ``Garage`` stepped every 15 minutes, with prices published at 14:00 and a midnight roll-over."""

    def __init__(self, policy, attrs=None, **knobs):
        super().__init__(None, policy=policy, now=MORNING, **{**NO_FLEX, **knobs})
        self.all, self.full, self.lost = attrs or night(high=0.29), [], False
        self.chargers["A"].car = CAR_WAITCAR

    def ask(self, serial="A"):
        mem = self.memory.of(serial)
        mem.deadline_charges = deadline_charge.add(mem.deadline_charges, BY.timestamp(), self.now.timestamp())
        return self

    def until(self, end):
        while self.now < end:
            if self.now.day == 15:
                self.attrs = {"raw_today": self.all["raw_tomorrow"], "tomorrow_valid": False}
            else:
                valid = self.now >= AFTERNOON
                self.attrs = {**self.all, "tomorrow_valid": valid, "raw_tomorrow": self.all["raw_tomorrow"] if valid else []}
            if self.lost:
                self.attrs = {}
            for s in self.chargers:
                mem = self.memory.of(s)
                mem.deadline_charges = deadline_charge.pending(mem.deadline_charges, self.now)
            self.step(self.now)
            if self.role() == ROLE_FULL:
                self.full.append(f"{self.now:%H:%M}")
            self.now += timedelta(minutes=15)
        return self


FOUR_HOURS = [f"{h:02}:{m:02}" for h in range(1, 5) for m in (0, 15, 30, 45)]


@pytest.mark.parametrize("policy", [POLICY_SOLAR_PRIORITY, POLICY_SOLAR_AND_GRID, POLICY_DAILY_TRIP])
def test_every_surplus_policy_charges_the_night_and_then_goes_back(policy):
    trip = Trip(policy, tomorrow_kwh=100).ask().until(BY + timedelta(hours=3))
    assert trip.full == FOUR_HOURS
    assert trip.memory.of("A").deadline_charges == [] and trip.role() == ROLE_SURPLUS
    assert trip.plans["A"].deadline_charge_status is None


def test_nothing_starts_early_when_the_charge_after_hour_is_before_the_prices():
    attrs = attrs_for(AFTERNOON, lambda h: 0.21, lambda h: 0.25)
    trip = Trip(POLICY_DAILY_TRIP, attrs, daily_trip_charge_after_h=10).ask().until(AFTERNOON)
    assert trip.full == [] and trip.plans["A"].deadline_charge_status == "waiting_for_prices"
    trip.until(BY)
    assert trip.full[0] == "14:00" and len(trip.full) == 16


def test_force_off_and_the_other_charger_stay_out_of_it():
    trip = Trip(POLICY_FORCE_OFF).ask().until(BY)
    assert trip.full == [] and trip.role() == ROLE_OFF
    trip = Trip(POLICY_SOLAR_AND_GRID).ask("B").until(BY)
    assert trip.full == [] and trip.plans["B"].deadline_charge_windows


def test_a_surplus_only_soc_step_does_not_stop_it():
    trip = Trip(POLICY_SOLAR_AND_GRID).park("A", "car", 85).ask().until(BY)
    assert trip.plans["A"].max_price == -1 and trip.full == FOUR_HOURS


def test_split_windows_follow_the_policy_in_between():
    attrs = night(lambda h: -1.25 <= h < 0.25 or 1.75 <= h < 4.25, high=0.30)
    trip = Trip(POLICY_SOLAR_PRIORITY, attrs).ask().until(BY.replace(hour=1))
    assert trip.role() == ROLE_SURPLUS and len(trip.full) == 6
    trip.until(BY)
    assert len(trip.full) == 16 and trip.full[6] == "01:45"


def test_replugging_replans_the_time_left():
    trip = Trip(POLICY_SOLAR_AND_GRID).ask().until(BY.replace(hour=2))
    trip.chargers["A"].car = CAR_IDLE
    trip.until(BY.replace(hour=4))
    trip.full, trip.chargers["A"].car = [], CAR_CHARGING
    trip.until(BY)
    assert trip.plans["A"].deadline_charge_status == "partial"
    assert (trip.full[0], trip.full[-1], len(trip.full)) == ("04:00", "06:45", 12)


def test_losing_the_price_sensor_after_midnight_keeps_the_window():
    trip = Trip(POLICY_SOLAR_AND_GRID).ask().until(BY.replace(hour=2))
    trip.lost = True
    assert trip.until(BY).full == FOUR_HOURS


@pytest.mark.parametrize("lost_at", [AFTERNOON + timedelta(hours=1), BY.replace(day=14, hour=23, minute=30)])
def test_losing_the_price_sensor_before_midnight_keeps_the_night(lost_at):
    trip = Trip(POLICY_SOLAR_AND_GRID).ask().until(lost_at)
    trip.lost = True
    assert trip.until(BY).full == FOUR_HOURS


def test_losing_only_tomorrows_prices_keeps_the_night():
    attrs = night()
    now = BY.replace(day=14, hour=20)
    days, _seen, _ts = planner.update_history(attrs, now, {}, {}, None)
    tail = {**attrs, "raw_tomorrow": attrs["raw_tomorrow"][:4], "tomorrow_valid": False}
    assert planned(tail, now, history=days) == (["Thu 01:00-05:00"], "planned")
    assert planned(tail, now) == ([], "waiting_for_prices")
