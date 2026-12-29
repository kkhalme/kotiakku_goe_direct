from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core.engine import decide, ev_for_window, leftover_w, note_draw, reconciled_reading, window_mean, window_span
from core.model import (
    CAR_CHARGING,
    CAR_COMPLETE,
    CAR_IDLE,
    CAR_WAITCAR,
    DRAW_TRACE_S,
    PHASE_3,
    POLICY_DAILY_TRIP,
    POLICY_FORCE_OFF,
    POLICY_FORCE_ON,
    POLICY_SOLAR_AND_GRID,
    POLICY_SOLAR_PRIORITY,
    ROLE_FULL,
    ROLE_KEEP,
    ROLE_SURPLUS,
    Charger,
    HouseReading,
    Memory,
    Plan,
    Sample,
    Settings,
    Window,
)

HEL = ZoneInfo("Europe/Helsinki")
T0 = datetime(2026, 6, 1, 12, tzinfo=HEL)
HOLD = 15 * 60


def make_plan(windows=(), enough=False):
    return Plan(list(windows), enough=enough)


class Sim:
    def __init__(self, *serials, policy=POLICY_SOLAR_PRIORITY, **knobs):
        serials = serials or ("A",)
        self.settings = Settings(**knobs)
        for slot, serial in enumerate(serials):
            self.settings.policy[serial] = policy
            self.settings.add_charger(serial, slot)
        self.chargers = {s: Charger(s, slot, car=CAR_WAITCAR, nrg_w=0) for slot, s in enumerate(serials)}
        self.memory = Memory()
        self.now = T0
        self.plan = make_plan()
        self.plans = {}
        self.soc = 96.0
        self.usable = True
        self.decision = None

    def car(self, serial, car="same", nrg="same"):
        charger = self.chargers[serial]
        if car != "same":
            charger.car = car
        if nrg != "same":
            charger.nrg_w = nrg
        return self

    def step(self, leftover=None, dt=0, controller=0, house_w=1000):
        self.now += timedelta(seconds=dt)
        sample = None if leftover is None else (leftover + house_w, house_w, controller)
        house = HouseReading(self.soc, self.usable, sample)
        plans = {serial: self.plans.get(serial, self.plan) for serial in self.chargers}
        self.decision = decide(self.settings, list(self.chargers.values()), house, plans, self.now, self.memory)
        self.settings.apply(self.decision.switches)
        return self

    def cmd(self, serial="A"):
        command = self.decision.chargers[serial].command
        return (command.psm, command.amp) if command.on else "off"

    def role(self, serial="A"):
        return self.decision.chargers[serial].role


def test_leftover_formula():
    assert leftover_w(5000, 4000, 3000) == 4000
    assert leftover_w(5000, 800, 3000) == 4200
    assert leftover_w(0, 2000, 0) == -2000


def test_draw_trace_keeps_the_last_point_before_the_window():
    trace = note_draw([], T0, 1000)
    assert note_draw(trace, T0 + timedelta(seconds=5), 1000) is trace
    trace = note_draw(trace, T0 + timedelta(seconds=10), 2000)
    trace = note_draw(trace, T0 + timedelta(seconds=20), 3000)
    late = T0 + timedelta(seconds=10 + DRAW_TRACE_S + 5)
    assert note_draw(trace, late, 4000) == [
        (T0 + timedelta(seconds=10), 2000),
        (T0 + timedelta(seconds=20), 3000),
        (late, 4000),
    ]


def _sample(solar, house, ev, leftover):
    return Sample(T0, solar, house, ev, leftover, 0)


def test_window_mean_matches_the_house_average_not_the_ending_draw():
    start, half, end = T0, T0 + timedelta(seconds=150), T0 + timedelta(seconds=300)
    ramp = [(start, 2000), (half, 7000)]
    assert window_mean(ramp, start, end) == 4500
    assert window_span(ramp, start, end) == 5000
    assert window_mean(ramp + [(end, 0)], start, end) == 4500
    assert ev_for_window(ramp, start, end, 999) == (4500, False)
    assert window_mean([(start + timedelta(seconds=1), 4500)], start, end) is None
    assert ev_for_window([(start + timedelta(seconds=1), 4500)], start, end, 999) == (None, False)
    assert ev_for_window([], start, end, 999) == (999, False)
    steady = [(start - timedelta(seconds=30), 7000)]
    assert window_mean(steady, start, end) == 7000
    assert ev_for_window(steady, start, end, None) == (7000, True)


def test_unclosed_pair_keeps_the_previous_base_and_solar_still_moves_surplus():
    # base 1000: house 4000 already contains ev 3000, solar 8000, surplus 7000
    previous = _sample(8000, 4000, 3000, 7000)
    held = reconciled_reading(previous, 8000, 5500, 7000, steady=False)
    assert held == (8000, 4000, 3000)
    assert leftover_w(*held) == 7000
    gap = reconciled_reading(previous, 8000, 2500, 3000, steady=True)
    assert gap == (8000, 4000, 3000)
    assert leftover_w(*gap) == 7000
    solar = reconciled_reading(previous, 9000, None, None, steady=False)
    assert solar == (9000, 4000, 3000)
    assert leftover_w(*solar) == 8000
    late = reconciled_reading(previous, 9000, 5500, None, steady=False)
    assert leftover_w(*late) == 8000


def test_closed_window_and_steady_meter_miss():
    closed = reconciled_reading(None, 8000, 5500, 4500, steady=False)
    assert closed == (8000, 5500, 4500)
    assert leftover_w(*closed) == 7000
    missing = reconciled_reading(None, 8000, 1000, 7000, steady=True)
    assert missing == (8000, 1000, 7000)
    assert leftover_w(*missing) == 7000
    assert reconciled_reading(None, 8000, 5500, 7000, steady=False) is None


def test_controller_unknown_falls_back_to_charger_nrg():
    sim = Sim().car("A", CAR_CHARGING, 3000)
    sim.step(controller=None, leftover=2000, house_w=4000)
    sample = sim.memory.sample
    assert sample.ev_w == 3000 and sample.leftover_w == 5000
    small_house = Sim().car("A", CAR_CHARGING, 3000).step(controller=None, leftover=2000)
    assert small_house.memory.sample.leftover_w == 2000


def test_force_off_never_charges():
    sim = Sim("A", "B", policy=POLICY_FORCE_OFF).step(8000)
    assert sim.cmd("A") == "off" and sim.cmd("B") == "off"


def test_first_start_arms_unplugged_charger_on_preferred_phase():
    sim = Sim().car("A", CAR_IDLE).step(6000)
    assert sim.cmd() == (1, 26)
    assert sim.decision.chargers["A"].command.lot == 50
    assert Sim(surplus_preferred_start_phase=PHASE_3).step(6000).cmd() == (2, 8)


def test_start_needs_soc_and_start_leftover():
    sim = Sim()
    sim.soc = 91
    assert sim.step(8000).cmd() == "off"
    sim.soc = 96
    assert sim.step(1900).cmd() == "off"
    assert sim.step(2000).cmd() == (1, 8)


def test_no_leftover_no_window_is_off():
    assert Sim().step(0).cmd() == "off"


def test_one_phase_holds_before_switching_up():
    sim = Sim().step(5000)
    assert sim.cmd() == (1, 21)
    sim.step(8000)
    assert sim.cmd() == (1, 32)
    assert sim.decision.chargers["A"].phase_hold_until == T0 + timedelta(seconds=HOLD)
    assert sim.step(dt=HOLD - 1).cmd() == (1, 32)
    assert sim.step(dt=1).cmd() == (2, 11)


def test_three_phase_sticks_while_it_can_offer():
    sim = Sim(surplus_preferred_start_phase=PHASE_3).step(8000)
    assert sim.cmd() == (2, 11)
    assert sim.step(6000).cmd() == (2, 8)
    assert sim.step(3000).cmd() == (2, 6)
    assert sim.step(dt=HOLD).cmd() == (1, 13)


def test_phase_hold_cancelled_when_phase_can_offer_again():
    sim = Sim(surplus_preferred_start_phase=PHASE_3).step(8000).step(3000)
    assert sim.decision.chargers["A"].phase_hold_until is not None
    sim.step(6000, dt=60)
    assert sim.cmd() == (2, 8) and sim.decision.chargers["A"].phase_hold_until is None


def test_soc_hysteresis_then_low_hold_then_off():
    sim = Sim().step(5000)
    sim.soc = 90.5
    assert sim.step(dt=60).cmd() == (1, 21)
    sim.soc = 89.9
    assert sim.step(dt=60).cmd() == (1, 6)
    assert sim.step(dt=HOLD).cmd() == "off"


def test_low_hold_ignores_chatter_and_cancels_at_start_leftover():
    sim = Sim().step(5000)
    assert sim.step(1000).cmd() == (1, 6)
    assert sim.step(1500, dt=60).cmd() == (1, 6)
    assert sim.step(2000, dt=60).cmd() == (1, 8)
    assert sim.decision.chargers["A"].low_hold_until is None


def test_low_hold_keeps_three_phase_then_stops():
    sim = Sim(surplus_preferred_start_phase=PHASE_3).step(8000)
    assert sim.step(1000).cmd() == (2, 6)
    assert sim.step(dt=HOLD - 1).cmd() == (2, 6)
    assert sim.step(dt=1).cmd() == "off"


def test_low_hold_threshold_is_the_6a_minimum():
    sim = Sim().step(5000)
    assert sim.step(1300).cmd() == (1, 6)
    assert sim.decision.chargers["A"].low_hold_until is not None


def test_unusable_holds_then_stops_and_cannot_start():
    sim = Sim().step(5000)
    sim.usable = False
    assert sim.step(dt=60).cmd() == (1, 6)
    assert sim.step(dt=HOLD).cmd() == "off"
    assert sim.step(8000, dt=60).cmd() == "off"


def test_held_sample_does_not_follow_nrg():
    sim = Sim().car("A", CAR_CHARGING, 3700).step(5000)
    assert sim.cmd() == (1, 21)
    sim.car("A", nrg=4800).step(dt=10)
    assert sim.cmd() == (1, 21)


def test_rising_leftover_goes_to_the_higher_car_first():
    sim = Sim("A", "B").car("A", CAR_CHARGING, 0).step(3000)
    assert sim.cmd("A") == (1, 13) and sim.cmd("B") == "off"
    sim.car("A", nrg=13 * 230).step(3000, dt=300)
    sim.step(5500, dt=300)
    assert sim.cmd("A") == (1, 23) and sim.cmd("B") == "off"


def test_fresh_start_reserves_the_offer_during_grace():
    sim = Sim("A", "B").step(6000)
    assert sim.cmd("A") == (1, 26) and sim.cmd("B") == "off"
    assert sim.decision.chargers["A"].reserve_w == 26 * 230
    assert sim.decision.next_wakeup == T0 + timedelta(seconds=120)
    sim.step(dt=120)
    assert sim.cmd("B") == "off" and sim.decision.chargers["B"].start_pending
    assert sim.step(6000, dt=300).cmd("B") == (1, 26)


def test_car_limited_higher_car_releases_the_rest_after_two_reports():
    sim = Sim("A", "B").car("A", CAR_CHARGING, 0).step(12000)
    assert sim.cmd("A") == (2, 17) and sim.cmd("B") == "off"
    sim.car("A", nrg=3680).step(12000, dt=300)
    assert sim.decision.chargers["A"].limited and sim.decision.chargers["A"].reserve_w == 3680
    assert sim.cmd("B") == "off" and sim.decision.chargers["B"].start_pending
    assert sim.step(dt=5).cmd("B") == "off"
    sim.step(5000, dt=300)
    assert sim.cmd("B") == "off" and not sim.decision.chargers["B"].start_pending
    sim.step(12000, dt=300)
    assert sim.cmd("B") == "off"
    assert sim.step(12000, dt=300).cmd("B") == (2, 12)


def test_phase_hold_reserves_the_wanted_phase():
    sim = Sim("A", "B").car("A", CAR_CHARGING, 0).step(7400)
    assert sim.cmd("A") == (1, 32)
    sim.car("A", nrg=7360).step(10000, dt=300)
    assert sim.cmd("A") == (1, 32) and sim.cmd("B") == "off"
    assert sim.decision.chargers["A"].phase_hold_until is not None
    assert sim.decision.chargers["A"].reserve_w == 14 * 690


def test_second_car_gets_the_car_limited_remainder():
    sim = Sim("A", "B").car("A", CAR_CHARGING, 10000)
    sim.settings.policy["B"] = POLICY_FORCE_OFF
    sim.step(12000)
    assert sim.cmd("A") == (2, 17)
    sim.settings.policy["B"] = POLICY_SOLAR_PRIORITY
    assert sim.step(dt=1).cmd("B") == "off"
    sim.step(12000, dt=300)
    assert sim.cmd("B") == "off"
    assert sim.step(12000, dt=300).cmd("B") == (1, 8)


def test_idle_higher_priority_holds_its_offer_for_the_grace_then_yields():
    sim = Sim("A", "B").car("B", CAR_CHARGING, 7000).step(8000)
    assert sim.cmd("A") == (2, 11) and sim.cmd("B") == "off"
    sim.step(dt=120)
    assert sim.cmd("A") == (2, 11) and sim.cmd("B") == (2, 11)
    sim.car("A", CAR_CHARGING, 7590).step(dt=5)
    assert sim.cmd("A") == (2, 11) and sim.cmd("B") == (2, 6)
    assert sim.step(dt=HOLD).cmd("B") == "off"


def test_high_taking_everything_does_not_start_second():
    sim = Sim("A", "B").car("A", CAR_CHARGING, 4000)
    sim.settings.policy["B"] = POLICY_FORCE_OFF
    sim.step(4000)
    sim.settings.policy["B"] = POLICY_SOLAR_PRIORITY
    assert sim.step(dt=1).cmd("B") == "off"


def test_expired_low_hold_needs_start_leftover_to_restart():
    sim = Sim("A", "B").car("A", CAR_CHARGING, 6000).car("B", CAR_CHARGING, 1500).step(8000)
    assert sim.cmd("B") == "off"
    assert sim.step(8000, dt=300).cmd("B") == (1, 8)
    assert sim.step(6500, dt=1).cmd("B") == (1, 6)
    assert sim.step(dt=HOLD).cmd("B") == "off"
    assert sim.step(7500, dt=60).cmd("B") == "off"
    assert sim.step(8000, dt=60).cmd("B") == "off"
    assert sim.step(8000, dt=300).cmd("B") == (1, 8)


def test_window_end_keeps_three_phase_for_surplus():
    sim = Sim(policy=POLICY_SOLAR_AND_GRID).car("A", CAR_CHARGING, 11000)
    sim.plan = make_plan([Window(T0 - timedelta(hours=1), T0 + timedelta(minutes=10), 0.02)])
    sim.step(6000)
    assert sim.role() == ROLE_FULL and sim.cmd() == (2, 32)
    sim.step(6000, dt=11 * 60)
    assert sim.role() == ROLE_SURPLUS and sim.cmd() == (2, 8)


def test_cheap_window_is_full_power_even_when_kotiakku_unusable():
    sim = Sim("A", "B")
    sim.plan = make_plan([Window(T0 - timedelta(hours=1), T0 + timedelta(hours=1), 0.02)])
    sim.usable = False
    sim.step()
    assert sim.cmd("A") == (2, 32) and sim.cmd("B") == (2, 32)


def test_enough_solar_skips_solarpriority_window_only():
    window = [Window(T0 - timedelta(hours=1), T0 + timedelta(hours=1), 0.02)]
    sim = Sim("A", "B")
    sim.settings.policy["B"] = POLICY_SOLAR_AND_GRID
    sim.plan = make_plan(window, enough=True)
    sim.step(0)
    assert sim.role("A") == ROLE_SURPLUS and sim.role("B") == ROLE_FULL


def test_daily_trip_is_full_in_every_window_and_only_it_uses_the_trip_window():
    window = Window(T0 - timedelta(hours=1), T0 + timedelta(hours=1), 0.02)
    trip = Window(T0 + timedelta(hours=3), T0 + timedelta(hours=5), 0.15)
    sim = Sim("A", "B", "C", policy=POLICY_DAILY_TRIP)
    sim.settings.policy["B"] = POLICY_SOLAR_AND_GRID
    sim.settings.policy["C"] = POLICY_SOLAR_PRIORITY
    sim.plan = make_plan([window], enough=True)
    sim.plan.trip_windows = [trip]
    sim.step(0)
    assert [sim.role(s) for s in "ABC"] == [ROLE_FULL, ROLE_FULL, ROLE_SURPLUS]
    assert sim.decision.next_wakeup == window.end
    sim.step(0, dt=2 * 3600)
    assert [sim.role(s) for s in "ABC"] == [ROLE_SURPLUS] * 3
    assert sim.decision.next_wakeup == trip.start
    sim.step(0, dt=3600)
    assert sim.role("A") == ROLE_FULL and sim.cmd("A") == (2, 32)
    assert sim.role("B") == ROLE_SURPLUS and sim.role("C") == ROLE_SURPLUS
    sim.step(0, dt=2 * 3600)
    assert sim.role("A") == ROLE_SURPLUS


def test_charger_windows_follow_the_policy_and_the_current_enough_solar():
    past = Window(T0 - timedelta(hours=3), T0 - timedelta(hours=1), 0.01)
    trip = Window(T0 + timedelta(hours=1), T0 + timedelta(hours=3), 0.15)
    window = Window(T0 + timedelta(hours=5), T0 + timedelta(hours=7), 0.02)
    sim = Sim("A", "B", "C", "D", "E", policy=POLICY_DAILY_TRIP)
    others = (POLICY_SOLAR_AND_GRID, POLICY_SOLAR_PRIORITY, POLICY_FORCE_ON, POLICY_FORCE_OFF)
    for serial, policy in zip("BCDE", others, strict=True):
        sim.settings.policy[serial] = policy
    sim.plan = make_plan([past, window], enough=True)
    sim.plan.trip_windows = [trip]

    def windows(serial):
        return sim.decision.chargers[serial].windows

    sim.step(0)
    assert windows("A") == [trip, window]
    assert windows("B") == [window]
    assert windows("C") == windows("D") == windows("E") == []
    sim.plan.enough = False
    sim.step(0)
    assert windows("C") == [window]
    sim.plan.enough = True
    sim.step(0)
    assert windows("C") == []


def test_until_unplug_does_not_change_charger_windows():
    window = Window(T0 + timedelta(hours=1), T0 + timedelta(hours=3), 0.02)
    sim = Sim("A", "B")
    sim.settings.policy["B"] = POLICY_SOLAR_AND_GRID
    sim.plan = make_plan([window])
    sim.settings.until_unplug.update(A=True, B=True)
    sim.step(0)
    assert sim.role("A") == sim.role("B") == ROLE_FULL
    assert sim.decision.chargers["A"].windows == sim.decision.chargers["B"].windows == [window]
    sim.step(0, dt=4 * 3600)
    assert sim.decision.chargers["A"].windows == []


def test_daily_trip_runs_surplus_outside_windows():
    sim = Sim(policy=POLICY_DAILY_TRIP).step(6000)
    assert sim.role() == ROLE_SURPLUS and sim.cmd() == (1, 26)


def priced_out(start_min, end_min, avg=0.3):
    return Window(T0 + timedelta(minutes=start_min), T0 + timedelta(minutes=end_min), avg)


def test_price_above_surplus_ceiling_stops_at_once_and_restarts_at_the_slot_edge():
    sim = Sim().car("A", CAR_CHARGING, 5000)
    sim.plan.surplus_priced_out = [priced_out(15, 30)]
    assert sim.step(5000).cmd() == (1, 21)
    sim.step(dt=300)
    assert sim.decision.next_wakeup == T0 + timedelta(minutes=15)
    sim.step(dt=600)
    d = sim.decision.chargers["A"]
    assert sim.role() == ROLE_SURPLUS and sim.cmd() == "off"
    assert d.priced_out and d.low_hold_until is None and sim.memory.of("A").cut
    assert sim.decision.next_wakeup == T0 + timedelta(minutes=30)
    sim.car("A", CAR_COMPLETE, 0).step(8000, dt=60).step(dt=120)
    assert sim.cmd() == "off" and not sim.settings.keep.get("A")
    sim.step(dt=12 * 60)
    assert sim.cmd() == (2, 11) and not sim.decision.chargers["A"].priced_out


def test_priced_out_blocks_surplus_start_but_not_full_or_keep():
    sim = Sim("A", "B", "C").car("C", CAR_COMPLETE, 0)
    sim.settings.policy["B"] = POLICY_FORCE_ON
    sim.settings.keep["C"] = True
    sim.plan.surplus_priced_out = [priced_out(-15, 15)]
    sim.step(8000)
    assert sim.cmd("A") == "off" and sim.decision.chargers["A"].priced_out
    assert sim.cmd("B") == (2, 32)
    assert sim.role("C") == ROLE_KEEP and sim.cmd("C") == (2, 6)
    assert sim.step(dt=15 * 60).cmd("A") == (2, 11)


def test_keep_never_passes_the_per_charger_amp_cap():
    sim = Sim("A").car("A", CAR_COMPLETE, 0)
    sim.settings.keep["A"] = True
    sim.settings.max_a, sim.settings.after_charge_complete_keep_a = 16, 20
    sim.step(0)
    assert sim.role("A") == ROLE_KEEP and sim.cmd("A") == (2, 16)
    sim.settings.max_a = 32
    sim.step(0)
    assert sim.cmd("A") == (2, 20)


def test_keep_take_uses_the_leftover_pool():
    sim = Sim("A", "B").car("A", CAR_COMPLETE, 3000)
    sim.settings.keep["A"] = True
    sim.step(2000)
    assert sim.role("A") == ROLE_KEEP and sim.cmd("A") == (2, 6)
    assert sim.memory.sample.keep_take_w == 3000 and sim.decision.budget_w == -1000
    assert sim.cmd("B") == "off"


def test_idle_complete_is_skipped_then_keeps_after_60s():
    sim = Sim("A", "B").car("A", CAR_COMPLETE, 0).step(8000)
    assert sim.cmd("A") == "off" and sim.cmd("B") == (2, 11)
    assert sim.decision.next_wakeup == T0 + timedelta(seconds=60)
    sim.step(dt=59)
    assert not sim.settings.keep.get("A")
    sim.step(dt=1)
    assert sim.settings.keep["A"] and sim.role("A") == ROLE_KEEP and sim.cmd("A") == (2, 6)


def test_live_complete_drawing_is_still_eligible():
    sim = Sim().car("A", CAR_COMPLETE, 450).step(8000)
    assert sim.cmd("A") == (2, 11)


def test_interrupt_while_charging_cuts_keep_and_offers_complete():
    sim = Sim().car("A", CAR_CHARGING, 5000).step(5000)
    sim.step(0).step(dt=HOLD)
    assert sim.cmd() == "off" and sim.memory.of("A").cut
    sim.car("A", CAR_COMPLETE, 0).step(8000, dt=60)
    assert sim.cmd() == (2, 11)
    sim.step(dt=120)
    assert not sim.settings.keep.get("A")


def test_resume_after_interrupt_then_self_finish_keeps():
    sim = Sim().car("A", CAR_CHARGING, 5000).step(5000)
    sim.step(0).step(dt=HOLD)
    assert sim.memory.of("A").cut
    sim.step(5000, dt=60)
    assert not sim.memory.of("A").cut
    sim.car("A", CAR_COMPLETE, 0).step(dt=5).step(dt=60)
    assert sim.settings.keep["A"]


def test_manual_keep_off_while_complete_does_not_rearm():
    sim = Sim().car("A", CAR_COMPLETE, 0).step(8000).step(dt=60)
    assert sim.settings.keep["A"]
    sim.settings.keep["A"] = False
    sim.step(dt=1)
    assert sim.memory.of("A").cut and sim.cmd() == (2, 11)
    sim.step(dt=120)
    assert not sim.settings.keep["A"]


def test_manual_keep_off_while_charging_does_not_block_later_auto_on():
    sim = Sim().car("A", CAR_CHARGING, 5000).step(5000)
    sim.settings.keep["A"] = True
    sim.step(dt=1)
    sim.settings.keep["A"] = False
    sim.step(dt=1)
    assert sim.role() == ROLE_SURPLUS and not sim.memory.of("A").cut
    sim.car("A", CAR_COMPLETE, 0).step(dt=1).step(dt=60)
    assert sim.settings.keep["A"]


def test_steal_victim_never_arms_keep():
    sim = Sim("A", "B").car("A", CAR_CHARGING, 5000).car("B", CAR_COMPLETE, 0)
    sim.step(8000).step(dt=60).step(dt=60)
    assert not sim.settings.keep.get("B")
    better = Sim("A", "B").car("B", CAR_CHARGING, 5000).car("A", CAR_COMPLETE, 0)
    better.step(8000).step(dt=60)
    assert better.settings.keep["A"]


def test_force_off_and_enable_off_skip_auto_on_but_manual_works():
    sim = Sim(policy=POLICY_FORCE_OFF).car("A", CAR_COMPLETE, 0).step().step(dt=120)
    assert not sim.settings.keep.get("A")
    sim = Sim().car("A", CAR_COMPLETE, 0)
    sim.settings.keep_enable["A"] = False
    sim.step().step(dt=120)
    assert not sim.settings.keep.get("A")
    sim.settings.keep["A"] = True
    assert sim.step(dt=1).role() == ROLE_KEEP


def test_until_unplug_survives_complete_and_unknown_car():
    sim = Sim(policy=POLICY_FORCE_OFF).car("A", CAR_CHARGING, 11000)
    sim.settings.until_unplug["A"] = True
    assert sim.step().cmd() == (2, 32)
    assert sim.car("A", CAR_COMPLETE, 0).step(dt=60).role() == ROLE_FULL
    assert sim.car("A", None).step(dt=60).role() == ROLE_FULL
    sim.car("A", CAR_IDLE).step(dt=60)
    assert sim.decision.switches == {"A": {"until_unplug": False}}
    assert sim.cmd() == "off"


def test_unplug_during_restart_is_detected_from_persisted_state():
    sim = Sim(policy=POLICY_FORCE_OFF).car("A", CAR_IDLE)
    sim.settings.until_unplug["A"] = True
    sim.memory.of("A").last_plugged = True
    sim.step()
    assert not sim.settings.until_unplug["A"]


def test_manual_keep_while_unplugged_waits_for_plug():
    sim = Sim().car("A", CAR_IDLE)
    sim.settings.keep["A"] = True
    assert sim.step().role() == ROLE_KEEP
    assert sim.car("A", CAR_WAITCAR).step(dt=1).role() == ROLE_KEEP
    sim.car("A", CAR_IDLE).step(dt=1)
    assert not sim.settings.keep["A"]


def test_unknown_car_never_arms_keep():
    sim = Sim().car("A", None, 0).step().step(dt=120)
    assert not sim.settings.keep.get("A")


def test_priority_ties_break_by_slot():
    sim = Sim("A", "B").car("A", CAR_CHARGING, 8000).car("B", CAR_CHARGING, 8000)
    sim.settings.priority["B"] = 1
    sim.step(8000)
    assert sim.cmd("A") == (2, 11)
    assert sim.cmd("B") == "off"


def test_next_wakeup_defaults_to_after_midnight():
    sim = Sim().step(0)
    assert sim.decision.next_wakeup == datetime(2026, 6, 2, 0, 0, 30, tzinfo=HEL)


def test_each_charger_follows_its_own_plan():
    sim = Sim("A", "B", policy=POLICY_SOLAR_AND_GRID)
    window = Window(T0 - timedelta(hours=1), T0 + timedelta(hours=1), 0.02)
    sim.plans["B"] = make_plan([window])
    sim.step(0)
    assert (sim.role("A"), sim.role("B")) == ("surplus", ROLE_FULL)
    assert sim.decision.chargers["A"].windows == [] and sim.decision.chargers["B"].windows == [window]
    assert sim.decision.next_wakeup == window.end


def test_surplus_price_ceiling_is_per_charger():
    sim = Sim("A", "B")
    sim.plans["A"] = Plan(surplus_priced_out=[Window(T0 - timedelta(hours=1), T0 + timedelta(hours=1), 0.3)])
    sim.step(6000)
    assert sim.cmd("A") == "off" and sim.decision.chargers["A"].priced_out
    assert sim.cmd("B") != "off" and not sim.decision.chargers["B"].priced_out
