from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from core import planner
from core.model import Settings

UTC = timezone.utc
HEL = ZoneInfo("Europe/Helsinki")
SLOT = 900
NOW = datetime(2026, 3, 15, 12, 0, tzinfo=UTC)
BASE = datetime(2026, 3, 15, tzinfo=UTC).timestamp()


def slots(prices, base=BASE, step=SLOT):
    return [(base + i * step, base + (i + 1) * step, p) for i, p in enumerate(prices)]


def pick(
    prices,
    min_h=2,
    max_h=5,
    ceiling=0.2,
    pct=20,
    eur=0.02,
    blocked=(),
    step=SLOT,
    now=NOW,
    daily_h=7,
    daily_pct=5,
    daily_eur=0.03,
    tomorrow_valid=True,
    slice_h=1,
    seen=None,
):
    series = slots(prices, step=step)
    if blocked:
        series = [s for s in series if not any(s[0] < e and s[1] > b for b, e in blocked)]
    knobs = planner.WindowKnobs(min_h, max_h, ceiling, pct, eur, daily_h, daily_pct, daily_eur, slice_h=slice_h)
    charges, _reason = planner.choose_charges(series, now, knobs, tomorrow_valid, seen)
    return [window for charge in charges for window in charge]


def hours(window):
    return round((window[1] - window[0]) / 3600, 2)


def attrs_for(base, today, tomorrow=None):
    def items(start, prices):
        return [
            {
                "start": datetime.fromtimestamp(start + i * SLOT, UTC).isoformat(),
                "end": datetime.fromtimestamp(start + (i + 1) * SLOT, UTC).isoformat(),
                "value": p,
            }
            for i, p in enumerate(prices)
        ]

    out = {"raw_today": items(base, today)}
    if tomorrow:
        out["raw_tomorrow"] = items(tomorrow[0], tomorrow[1])
        out["tomorrow_valid"] = True
    return out


def run_plan(attrs, now=NOW, today_kwh=None, tomorrow_kwh=None, history=None, epoch_seen=None, **knobs):
    settings = Settings(**{"window_flex_pct": 0, "window_flex_eur": 0, **knobs})
    return planner.plan(
        attrs,
        now,
        settings,
        lat=60.17,
        lon=24.94,
        today_kwh=today_kwh,
        tomorrow_kwh=tomorrow_kwh,
        history=history,
        epoch_seen=epoch_seen,
    )


def two_hours(series):
    """(first slot index, slots) of the cheapest 2 h window at any price."""
    chosen = planner.cheapest_runs(series, 7200, 5 * 3600, 7200)
    return series.index(chosen[0]), chosen


def test_window_is_the_cheapest_min_hours():
    first, chosen = two_hours(slots([0.08] * 8 + [0.01] * 8 + [0.07] * 8))
    assert first == 8 and len(chosen) == 8


def test_window_tie_gap_and_weighting():
    assert two_hours(slots([0.03] * 8 + [0.2] * 8 + [0.03] * 8))[0] == 0
    gapped = slots([0.02] * 8) + slots([0.01] * 8, base=BASE + 8 * SLOT + 3600)
    assert two_hours(gapped)[0] == 8
    weighted = [(BASE, BASE + 3600, 0.01), (BASE + 3600, BASE + 7200, 0.10), (BASE + 7200, BASE + 14400, 0.06)]
    first, chosen = two_hours(weighted)
    assert first == 0 and round(planner.weighted_avg(chosen), 4) == 0.055


def test_grow_cheaper_side_under_flex():
    window = pick([0.04] * 4 + [0.05] * 8 + [0.06] * 8)[0]
    assert window[0] == BASE
    assert hours(window) > 2 and window[2] <= 0.07 + 1e-9


def test_no_grow_without_flex_or_when_min_equals_max():
    assert hours(pick([0.01] * 8 + [0.012] * 8, pct=0, eur=0)[0]) == 2
    assert hours(pick([0.04] * 16, pct=0, eur=0)[0]) == 2
    assert hours(pick([0.01] * 8 + [0.012] * 8, max_h=2, pct=50, eur=1)[0]) == 2
    assert hours(pick([0.01] * 8, min_h=0.25, max_h=0.25, pct=50, eur=1)[0]) == 0.25


def test_deep_valley_stays_short():
    window = pick([0.2] * 8 + [0.01] * 8 + [0.2] * 8)[0]
    assert hours(window) == 2 and window[0] == BASE + 8 * SLOT


def test_one_window_even_with_two_nights():
    windows = pick([0.04] * 12 + [0.25] * 48 + [0.01] * 12, daily_pct=0, daily_eur=0)
    assert len(windows) == 1 and windows[0][0] == BASE + 60 * SLOT


def cheap_quarters(*starts, low=0.05, high=0.15):
    """Two days at ``high`` with an hour at ``low`` from each start slot."""
    prices = [high] * 192
    for start in starts:
        prices[start : start + 4] = [low] * 4
    return prices


def starts(windows):
    return [((w[0] - BASE) / SLOT, hours(w)) for w in windows]


def test_a_cheap_window_splits_and_the_min_slice_controls_it():
    night = cheap_quarters(92, 104)  # 23:00 and 02:00
    assert starts(pick(night, pct=0, eur=0)) == [(92, 1), (104, 1)]
    assert starts(pick(night, pct=0, eur=0, slice_h=1.25)) == [(91, 1.25), (103, 1.25)]  # 2.5 h for less than 2 h
    assert starts(pick(night, pct=0, eur=0, slice_h=2)) == [(88, 2)]
    assert starts(pick(night, pct=0, eur=0, slice_h=9)) == [(88, 5)]


def test_a_pause_never_passes_noon():
    assert starts(pick(cheap_quarters(8, 104), pct=0, eur=0)) == [(4, 2), (100, 2)]  # this night and the next
    assert starts(pick(cheap_quarters(104, 184), pct=0, eur=0)) == [(100, 2)]
    across = cheap_quarters(140, 144)  # 11:00–13:00 tomorrow is one window
    assert starts(pick(across, pct=0, eur=0, daily_pct=0, daily_eur=0)) == [(140, 2)]


def test_a_split_window_grows_around_its_cheap_hours_up_to_the_max():
    prices = cheap_quarters(92, 104, high=0.3)
    prices[91] = prices[96] = prices[108] = 0.06
    assert starts(pick(prices)) == [(91, 1.5), (104, 1.25)]
    assert starts(pick([0.05] * 192)) == [(0, 5), (84, 5)]


def test_a_cheap_window_charges_what_fits_under_the_ceiling():
    assert starts(pick(cheap_quarters(104, high=0.9))) == [(104, 1)]
    assert pick([0.9] * 192) == []


def test_ceiling_abort_and_hard_no():
    assert pick([0.25] * 8 + [0.22] * 8 + [0.3] * 8) == []
    assert pick([0.21] * 8) == []
    assert len(pick([0.2] * 8, pct=0, eur=0)) == 1
    assert pick([0.05] * 8 + [0.25] + [0.05] * 8, pct=50, eur=1)[0][1] == BASE + 8 * SLOT
    assert pick([0.05] * 8 + [0.2] + [0.4] * 8, pct=50, eur=1)[0][1] == BASE + 9 * SLOT
    spike = pick([0.01] * 7 + [0.25] + [0.4] * 8, pct=0, eur=0)
    assert len(spike) == 1 and spike[0][2] < 0.2


def test_grow_sides_and_caps():
    right = pick([0.25] * 8 + [0.02] * 8 + [0.03] * 8)[0]
    assert right[0] == BASE + 8 * SLOT and right[1] > BASE + 16 * SLOT
    equal = pick([0.06] * 8 + [0.04] * 8 + [0.06] * 8, max_h=3)[0]
    assert equal[0] == BASE + 4 * SLOT and hours(equal) == 3
    assert hours(pick([0.04] * 32, max_h=3, pct=50, eur=1)[0]) == 3
    assert hours(pick([0.04] * 16, max_h=2.1, pct=50, eur=1)[0]) == 2
    assert hours(pick([0.04] * 16, max_h=2.25, pct=50, eur=1)[0]) == 2.25
    assert hours(pick([0.1] * 8 + [0.11] * 8, pct=20, eur=0)[0]) > 2
    assert hours(pick([0.1] * 8 + [0.11] * 8, pct=0, eur=0.02)[0]) > 2
    negative = pick([-0.05] * 8 + [-0.04] * 8, pct=0, eur=0.02)[0]
    assert hours(negative) > 2 and negative[2] <= -0.03 + 1e-9


def test_hourly_and_half_hour_native_steps():
    walled = pick([0.1] * 3 + [0.02] * 2 + [0.05] * 3, step=3600)[0]
    assert walled[0] == BASE + 3 * 3600 and hours(walled) == 2
    hourly = pick([0.1] * 2 + [0.03] + [0.02] * 2 + [0.03] * 2, step=3600)[0]
    assert hourly[0] == BASE + 2 * 3600 and hours(hourly) == 5 and (hourly[1] - hourly[0]) % 3600 == 0
    half = pick([0.04] * 4 + [0.05] * 6, max_h=4, pct=50, eur=1, step=1800)[0]
    assert hours(half) == 4 and (half[1] - half[0]) % 1800 == 0


def test_flex_ceiling_stops_the_direction():
    prices = [0.10] * 4 + [0.03] * 4 + [0.02] * 8 + [0.05] + [0.01]
    window = pick(prices)[0]
    assert window[0] == BASE + 4 * SLOT
    assert window[1] == BASE + 16 * SLOT


def test_blocked_hours_split_islands():
    prices = [0.05] * 32 + [0.01] * 32 + [0.05] * 32
    window = pick(prices, blocked=[(BASE + 8 * 3600, BASE + 16 * 3600)])[0]
    assert window[0] == BASE and window[1] <= BASE + 8 * 3600 + 1
    later = pick([0.03] * 8 + [0.01] * 8 + [0.02] * 8, pct=0, eur=0, blocked=[(BASE + 8 * SLOT, BASE + 16 * SLOT)])
    assert later[0][0] == BASE + 16 * SLOT


def test_value_lists_map_onto_local_day():
    now = datetime(2026, 3, 15, 12, tzinfo=HEL)
    day = datetime(2026, 3, 15, tzinfo=HEL).timestamp()
    hourly = planner.price_slots({"today": [0.1] * 24}, now)
    assert len(hourly) == 24 and hourly[0][0] == day and hourly[0][1] - hourly[0][0] == 3600
    half = planner.price_slots({"raw_today": [0.1] * 48}, now)
    assert half[1][0] - half[0][0] == 1800


def test_plan_reasons():
    assert run_plan(None).reason == "no_source"
    assert run_plan({}).reason == "no_slots"
    assert run_plan(attrs_for(BASE, [0.3] * 16)).reason == "no_window"
    assert run_plan(attrs_for(BASE, [0.04] * 16)).reason == "planned"


def test_ticks_do_not_slide_and_finished_window_stays():
    attrs = attrs_for(BASE, [0.02] * 8 + [0.2] * 16 + [0.04] * 8)
    early = run_plan(attrs, now=datetime.fromtimestamp(BASE + 1800, UTC))
    late = run_plan(attrs, now=datetime.fromtimestamp(BASE + 5 * 3600, UTC))
    assert early.windows[0].start == late.windows[0].start
    assert not late.in_window(datetime.fromtimestamp(BASE + 5 * 3600, UTC))


def test_cheaper_tomorrow_is_a_new_environment():
    today = [0.04] * 16
    held = run_plan(attrs_for(BASE, today, (BASE + 86400, [0.10] * 16)))
    assert held.windows[0].start.timestamp() == BASE and len(held.windows) == 2
    switched = run_plan(attrs_for(BASE, today, (BASE + 86400, [0.01] * 16)))
    assert switched.windows[0].start.timestamp() >= BASE + 86400 - 1


def test_followup_when_first_misses_overnight():
    now = datetime.fromtimestamp(BASE + 15 * 3600, UTC)
    today_22 = BASE + 22 * 3600
    tomorrow = BASE + 86400
    morning = [0.01] * 8 + [0.2] * 8
    attrs = attrs_for(BASE, morning, (tomorrow, [0.05] * 16 + [0.2] * 16))
    attrs["raw_today"] += attrs_for(BASE + 21 * 3600, [0.04] * 12)["raw_today"]
    two = run_plan(attrs, now=now, window_flex_pct=20, window_flex_eur=0.02)
    assert len(two.windows) == 2 and two.windows[0].start.timestamp() == BASE
    follow = two.windows[1]
    assert follow.end.timestamp() > tomorrow
    assert follow.start.timestamp() >= BASE + 21 * 3600 - 1

    covered = run_plan(attrs_for(BASE + 21 * 3600, [0.02] * 20, (tomorrow, [0.1] * 16)), now=now)
    assert len(covered.windows) == 1
    ends_at_22 = run_plan(attrs_for(BASE + 20 * 3600, [0.02] * 8, (tomorrow, [0.1] * 16)), now=now)
    assert ends_at_22.windows[0].end.timestamp() == today_22 and len(ends_at_22.windows) == 2
    starts_at_22 = run_plan(attrs_for(today_22, [0.02] * 8, (tomorrow + 7200, [0.1] * 16)), now=now)
    assert len(starts_at_22.windows) == 1
    dear = run_plan(attrs_for(BASE, morning, (tomorrow, [0.4] * 16)), now=now)
    assert len(dear.windows) == 1


def test_overnight_22_is_local_wall_clock():
    now = datetime(2026, 3, 15, 17, tzinfo=HEL)
    day = datetime(2026, 3, 15, tzinfo=HEL).timestamp()
    tomorrow = datetime(2026, 3, 16, tzinfo=HEL).timestamp()
    ends_local_22 = attrs_for(day + 20 * 3600, [0.02] * 8, (tomorrow, [0.1] * 16))
    result = run_plan(ends_local_22, now=now)
    assert result.windows[0].end == datetime(2026, 3, 15, 22, tzinfo=HEL)
    assert len(result.windows) == 2


def test_union_windows_on_the_seam():
    first = planner.Window(datetime.fromtimestamp(1000, UTC), datetime.fromtimestamp(2000, UTC), 0.01)
    second = planner.Window(datetime.fromtimestamp(2000, UTC), datetime.fromtimestamp(3000, UTC), 0.02)
    result = run_plan(None)
    result.windows = [first, second]
    assert result.in_window(datetime.fromtimestamp(2000, UTC))
    result.windows = [first]
    assert not result.in_window(datetime.fromtimestamp(2000, UTC))


@pytest.mark.parametrize("day,count", [(date(2026, 3, 29), 92), (date(2026, 10, 25), 100)])
def test_dst_days_keep_every_slot(day, count):
    start = datetime(day.year, day.month, day.day, tzinfo=HEL)
    end = start + timedelta(days=1)
    items, t = [], start.timestamp()
    while t < end.timestamp() - 1:
        items.append({"start": datetime.fromtimestamp(t, HEL), "end": datetime.fromtimestamp(t + SLOT, HEL), "value": 0.05})
        t += SLOT
    now = start + timedelta(hours=12)
    assert len(planner.price_slots({"raw_today": items}, now)) == count
    assert run_plan({"raw_today": items}, now=now).reason == "planned"


def _day_attrs(day, prices):
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    items = [
        {"start": start + timedelta(seconds=i * SLOT), "end": start + timedelta(seconds=(i + 1) * SLOT), "value": p}
        for i, p in enumerate(prices)
    ]
    return start, items


def test_midnight_keeps_the_window_from_cached_yesterday():
    cheap = [0.01] * 8
    evening_day = date(2026, 3, 15)
    start, today = _day_attrs(evening_day, [0.2] * 88 + cheap)
    _tomorrow_start, tomorrow = _day_attrs(date(2026, 3, 16), cheap + [0.2] * 88)
    evening = datetime(2026, 3, 15, 20, tzinfo=UTC)
    before = run_plan({"raw_today": today, "raw_tomorrow": tomorrow, "tomorrow_valid": True}, now=evening, cheap_window_min_h=4, cheap_window_max_h=4, window_flex_pct=0, window_flex_eur=0)
    assert before.windows[0].start == start.replace(hour=22)
    assert before.windows[0].end == datetime(2026, 3, 16, 2, tzinfo=UTC)
    days = planner.remember_day({}, evening, planner.price_slots({"raw_today": today}, evening), None)
    after_midnight = datetime(2026, 3, 16, 0, 30, tzinfo=UTC)
    after = run_plan({"raw_today": tomorrow}, now=after_midnight, history=days, cheap_window_min_h=4, cheap_window_max_h=4, window_flex_pct=0, window_flex_eur=0)
    assert (after.windows[0].start, after.windows[0].end) == (before.windows[0].start, before.windows[0].end)


def test_update_history_marks_when_a_new_epoch_is_first_seen():
    _start, day15 = _day_attrs(date(2026, 3, 15), [0.1] * 96)
    _next, day16 = _day_attrs(date(2026, 3, 16), [0.2] * 96)
    _after, day17 = _day_attrs(date(2026, 3, 17), [0.3] * 96)
    evening = datetime(2026, 3, 15, 20, tzinfo=UTC)
    days, seen, seen_ts = planner.update_history(
        {"raw_today": day15, "raw_tomorrow": day16, "tomorrow_valid": True}, evening, {}, {}, 12.0
    )
    assert seen_ts is None and days["2026-03-15"]["kwh"] == 12.0
    published = datetime(2026, 3, 16, 14, tzinfo=UTC)
    attrs = {"raw_today": day16, "raw_tomorrow": day17, "tomorrow_valid": True}
    days, seen, seen_ts = planner.update_history(attrs, published, days, seen, None)
    assert seen_ts == published.timestamp() and set(days) == {"2026-03-15", "2026-03-16", "2026-03-17"}
    _days, _seen, later_ts = planner.update_history(attrs, published + timedelta(minutes=15), days, seen, None)
    assert later_ts == published.timestamp()
    assert planner.update_history(None, published, days, seen, None) == (days, seen, seen_ts)  # from the cache
    assert planner.update_history(None, published, {}, seen, None) == ({}, seen, None)


def test_history_view_names_cached_days():
    evening = datetime(2026, 3, 15, 20, tzinfo=UTC)
    _start, today = _day_attrs(date(2026, 3, 15), [0.1] * 48 + [0.3] * 48)
    days = planner.remember_day({}, evening, planner.price_slots({"raw_today": today}, evening), 5.0)
    view = planner.history_view(days, datetime(2026, 3, 16, 1, tzinfo=UTC))
    assert view["yesterday_avg"] == pytest.approx(0.2)
    assert view["raw_today"] == [] and len(view["raw_yesterday"]) == 96
    assert view["days"] == [{"date": "2026-03-15", "kwh": 5.0, "slot_count": 96, "avg": pytest.approx(0.2)}]


def test_history_view_leaves_out_a_published_tomorrow():
    attrs = attrs_for(BASE, [0.1] * 96, (BASE + 86400, [0.2] * 96))
    days, _seen, _ts = planner.update_history(attrs, NOW, {}, {}, None)
    assert list(days) == ["2026-03-15", "2026-03-16"]
    assert [day["date"] for day in planner.history_view(days, NOW)["days"]] == ["2026-03-15"]


def test_new_epoch_keeps_the_rest_of_a_split_charge():
    def day(*hours, low=0.05):
        return [low if any(h <= i / 4 < h + 1 for h in hours) else 0.15 for i in range(96)]

    history = planner.remember_day({}, NOW - timedelta(days=1), slots([0.15] * 96, base=BASE - 86400), None)
    today = day(13.5, 16)
    before = run_plan(attrs_for(BASE, today), history=history)
    assert _spans(before.windows) == [(13.5 * 3600, 14.5 * 3600), (16 * 3600, 17 * 3600)]
    seen = BASE + 14 * 3600
    prices = attrs_for(BASE, today, (BASE + 86400, day(1, 2, low=0.02)))
    after = run_plan(prices, now=datetime.fromtimestamp(seen, UTC), history=history, epoch_seen=seen)
    assert _spans(after.windows) == [*_spans(before.windows), (25 * 3600, 27 * 3600)]

    def shown(hour):
        return (after.next_window(datetime.fromtimestamp(BASE + hour * 3600, UTC)).start.timestamp() - BASE) / 3600

    assert [shown(hour) for hour in (14, 14.5, 16.9, 17, 26, 40)] == [13.5, 16, 16, 25, 25, 25]
    assert run_plan(None).next_window(NOW) is None
    early = run_plan(prices, now=datetime.fromtimestamp(seen, UTC), history=history, epoch_seen=seen - 3600)
    assert _spans(early.windows) == [(25 * 3600, 27 * 3600)]  # neither part had started


def test_hours_before_the_prices_arrived_do_not_count_as_the_nights_charge():
    prices = cheap_quarters(48, 104)  # 12:00 today and 02:00 tomorrow
    flat = {"pct": 0, "eur": 0}
    assert starts(pick(prices, **flat)) == [(48, 1), (104, 1)]
    assert starts(pick(prices, seen=BASE + 11 * 3600, **flat)) == [(48, 1), (104, 1)]
    assert starts(pick(prices, seen=BASE + 14 * 3600, **flat)) == [(48, 1), (100, 2)]
    # A single hour that fits under the ceiling is all there is, and it is still ahead.
    assert starts(pick(cheap_quarters(104, high=0.9), seen=BASE + 14 * 3600, **flat)) == [(104, 1)]


@pytest.mark.parametrize(
    ("low", "high", "slice_h", "length"),
    [(1.5, 1.5, 1, 2), (2.5, 2.5, 2.5, 3), (2, 2.5, 2.5, 3), (0.5, 0.75, 1, 1), (2, 5, 1, 5), (2, 2.5, 1, 2)],
)
def test_hourly_prices_round_the_hours_up_to_whole_slots(low, high, slice_h, length):
    windows = pick([0.1] * 48, min_h=low, max_h=high, slice_h=slice_h, step=3600)
    assert windows and all(hours(window) == length for window in windows)


def test_new_epoch_keeps_only_the_window_already_running():
    running = (datetime(2026, 3, 16, 12, tzinfo=UTC).timestamp(), datetime(2026, 3, 16, 16, tzinfo=UTC).timestamp(), 0.05)
    later = (datetime(2026, 3, 16, 22, tzinfo=UTC).timestamp(), datetime(2026, 3, 17, 0, tzinfo=UTC).timestamp(), 0.04)
    kept = planner.carry_windows([], [[running], [later]], datetime(2026, 3, 16, 14, tzinfo=UTC).timestamp())
    assert kept == [running]
    assert planner.carry_windows([], [[running]], None) == []


def test_non_list_price_attributes_are_ignored():
    assert planner.price_slots({"today": 12.5, "raw_tomorrow": "n/a"}, NOW) == []
    assert run_plan({"today": 12.5}).reason == "no_slots"


def test_priced_out_spans_merge_touching_slots_above_the_ceiling():
    spans = planner.priced_out_spans(slots([0.2, 0.3, 0.4, 0.25, 0.3]), 0.25)
    assert [(s, e) for s, e, _avg in spans] == [(BASE + SLOT, BASE + 3 * SLOT), (BASE + 4 * SLOT, BASE + 5 * SLOT)]
    assert spans[0][2] == pytest.approx(0.35)
    gapped = slots([0.3]) + slots([0.3], base=BASE + 2 * SLOT)
    assert len(planner.priced_out_spans(gapped, 0.25)) == 2
    assert planner.priced_out_spans(slots([0.3] * 4), 5) == []


def test_plan_prices_out_surplus_per_slot():
    prices = [0.1] * 48 + [0.3, 0.26, 0.25, 0.3] + [0.1] * 44
    result = run_plan(attrs_for(BASE, prices))
    at = lambda k: datetime.fromtimestamp(BASE + k * SLOT, UTC)
    assert [(w.start, w.end) for w in result.surplus_priced_out] == [(at(48), at(50)), (at(51), at(52))]
    assert result.priced_out_at(NOW).end == at(50)
    assert result.priced_out_at(at(50)) is None
    assert result.next_boundary(NOW) == at(50)
    assert run_plan(attrs_for(BASE, prices), surplus_charging_price_ceiling=0.3).surplus_priced_out == []
    assert run_plan(None).surplus_priced_out == []


def test_priced_out_span_crosses_midnight_from_cached_yesterday():
    _start, today = _day_attrs(date(2026, 3, 15), [0.1] * 95 + [0.4])
    _next, tomorrow = _day_attrs(date(2026, 3, 16), [0.4] + [0.1] * 95)
    evening = datetime(2026, 3, 15, 20, tzinfo=UTC)
    days = planner.remember_day({}, evening, planner.price_slots({"raw_today": today}, evening), None)
    after = run_plan({"raw_today": tomorrow}, now=datetime(2026, 3, 16, 0, 5, tzinfo=UTC), history=days)
    span = after.priced_out_at(datetime(2026, 3, 16, 0, 5, tzinfo=UTC))
    assert span.start == datetime(2026, 3, 15, 23, 45, tzinfo=UTC)
    assert span.end == datetime(2026, 3, 16, 0, 15, tzinfo=UTC)


def _two_nights(early, late):
    prices = [0.25] * 192
    prices[8:16] = [early] * 8
    prices[184:192] = [late] * 8
    return prices


def test_daily_trip_keeps_a_close_earlier_night():
    windows = pick(_two_nights(0.05, 0.04), pct=0, eur=0)
    assert [(w[0], w[1]) for w in windows] == [
        (BASE + 8 * SLOT, BASE + 16 * SLOT),
        (BASE + 184 * SLOT, BASE + 192 * SLOT),
    ]
    result = run_plan(attrs_for(BASE, _two_nights(0.05, 0.04)[:96], (BASE + 86400, _two_nights(0.05, 0.04)[96:])))
    assert result.windows[0].start.timestamp() == BASE + 8 * SLOT
    assert result.windows[1].start.timestamp() == BASE + 184 * SLOT


def test_daily_trip_drops_a_night_beyond_the_allowance():
    windows = pick(_two_nights(0.10, 0.04), pct=0, eur=0)
    assert len(windows) == 1 and windows[0][0] == BASE + 184 * SLOT


def test_daily_trip_overnight_replaces_the_later_night():
    prices = [0.25] * 192
    prices[92:100] = [0.05] * 8
    prices[184:192] = [0.04] * 8
    windows = pick(prices, pct=0, eur=0)
    assert len(windows) == 1
    assert (windows[0][0], windows[0][1]) == (BASE + 92 * SLOT, BASE + 100 * SLOT)


def test_daily_trip_off_keeps_the_cheapest_night():
    windows = pick(_two_nights(0.05, 0.04), pct=0, eur=0, daily_pct=0, daily_eur=0)
    assert len(windows) == 1 and windows[0][0] == BASE + 184 * SLOT


def test_daily_trip_keeps_the_morning_when_tomorrow_prices_are_gone():
    knobs = {"window_flex_pct": 0, "window_flex_eur": 0}
    today = [0.25] * 96
    tomorrow = [0.25] * 96
    tomorrow[8:16] = [0.05] * 8
    tomorrow[88:96] = [0.04] * 8
    _start, today_items = _day_attrs(date(2026, 3, 15), today)
    morning = datetime(2026, 3, 16, 2, tzinfo=UTC)
    _next, tomorrow_items = _day_attrs(date(2026, 3, 16), tomorrow)
    evening = datetime(2026, 3, 15, 18, tzinfo=UTC)
    before = run_plan({"raw_today": today_items, "raw_tomorrow": tomorrow_items, "tomorrow_valid": True}, now=evening, **knobs)
    assert (before.windows[0].start, before.windows[0].end) == (morning, morning.replace(hour=4))
    after = run_plan({"raw_today": tomorrow_items}, now=datetime(2026, 3, 16, 0, 30, tzinfo=UTC), **knobs)
    assert [(w.start, w.end) for w in after.windows] == [(morning, morning.replace(hour=4))]

    dear = [0.25] * 96
    dear[8:16] = [0.10] * 8
    dear[88:96] = [0.04] * 8
    _next, dear_items = _day_attrs(date(2026, 3, 16), dear)
    dropped = run_plan({"raw_today": dear_items}, now=datetime(2026, 3, 16, 0, 30, tzinfo=UTC), **knobs)
    assert len(dropped.windows) == 1 and dropped.windows[0].start == datetime(2026, 3, 16, 22, tzinfo=UTC)


def test_daily_trip_keeps_a_running_window_across_midnight():
    knobs = {"cheap_window_min_h": 3, "cheap_window_max_h": 3, "window_flex_pct": 0, "window_flex_eur": 0}
    today = [0.25] * 96
    today[88:96] = [0.05] * 8
    tomorrow = [0.25] * 96
    tomorrow[0:4] = [0.05] * 4
    tomorrow[84:96] = [0.04] * 12
    _start, today_items = _day_attrs(date(2026, 3, 15), today)
    _next, tomorrow_items = _day_attrs(date(2026, 3, 16), tomorrow)
    evening = datetime(2026, 3, 15, 20, tzinfo=UTC)
    span = (datetime(2026, 3, 15, 22, tzinfo=UTC), datetime(2026, 3, 16, 1, tzinfo=UTC))
    before = run_plan({"raw_today": today_items, "raw_tomorrow": tomorrow_items, "tomorrow_valid": True}, now=evening, **knobs)
    assert (before.windows[0].start, before.windows[0].end) == span
    days = planner.remember_day({}, evening, planner.price_slots({"raw_today": today_items}, evening), None)
    after_midnight = datetime(2026, 3, 16, 0, 30, tzinfo=UTC)
    after = run_plan({"raw_today": tomorrow_items}, now=after_midnight, history=days, **knobs)
    assert (after.windows[0].start, after.windows[0].end) == span
    assert after.in_window(after_midnight)


def test_cet_hour_after_midnight_does_not_drop_the_morning_window():
    """A price tail after midnight is not the next day unless tomorrow_valid is set."""
    knobs = {"cheap_window_min_h": 3, "cheap_window_max_h": 3, "window_flex_pct": 0, "window_flex_eur": 0}
    day = datetime(2026, 10, 5, tzinfo=HEL)
    now = day.replace(minute=34)

    def quarters(start, prices):
        return [
            {
                "start": start + timedelta(minutes=15 * i),
                "end": start + timedelta(minutes=15 * (i + 1)),
                "value": price,
            }
            for i, price in enumerate(prices)
        ]

    today = [0.02] * 96
    today[10:22] = [0.003] * 12
    today[88:96] = [0.0004] * 8
    yesterday = quarters(day - timedelta(days=1), [0.05] * 96)
    evening = (day - timedelta(days=1)).replace(hour=18)
    days = planner.remember_day({}, evening, planner.price_slots({"raw_today": yesterday}, evening), None)
    attrs = {
        "raw_today": quarters(day, today),
        "raw_tomorrow": quarters(day + timedelta(days=1), [0.0] * 4),
        "tomorrow_valid": False,
    }
    morning = day.replace(hour=2, minute=30)
    expected = [(morning, morning.replace(hour=5, minute=30))]
    kept = run_plan(attrs, now=now, history=days, **knobs)
    assert [(window.start, window.end) for window in kept.windows] == expected
    assert kept.epoch_start == day
    assert not kept.tomorrow_ok
    alone = run_plan(attrs, now=now, **knobs)
    assert [(window.start, window.end) for window in alone.windows] == expected
    assert alone.epoch_start == day


def test_daily_trip_deadline_is_local_wall_clock():
    now = datetime(2026, 3, 15, 12, tzinfo=HEL)
    start = datetime(2026, 3, 15, tzinfo=HEL).timestamp()
    today = [0.25] * 96
    today[8:16] = [0.05] * 8
    tomorrow = [0.25] * 96
    tomorrow[28:36] = [0.04] * 8
    result = run_plan(attrs_for(start, today, (start + 86400, tomorrow)), now=now)
    assert result.windows[0].start == datetime(2026, 3, 15, 2, tzinfo=HEL)


def _trip_prices(**spans):
    """Two days at 0.25 with a 0.04 night after the deadline and ``{slot: price}`` 2 h runs."""
    prices = [0.25] * 192
    prices[184:192] = [0.04] * 8
    for start, price in spans.values():
        prices[start : start + 8] = [price] * 8
    return attrs_for(BASE, prices[:96], (BASE + 86400, prices[96:]))


def _spans(windows):
    return [(w.start.timestamp() - BASE, w.end.timestamp() - BASE) for w in windows]


@pytest.mark.parametrize("price", [0.15, 0.2])
def test_daily_trip_adds_a_dearer_window_before_the_deadline(price):
    result = run_plan(_trip_prices(night=(100, price)))
    assert _spans(result.windows) == [(184 * SLOT, 192 * SLOT)]
    assert _spans(result.trip_windows) == [(100 * SLOT, 108 * SLOT)]
    assert result.trip_windows[0].avg == pytest.approx(price)
    assert result.next_boundary(NOW).timestamp() == BASE + 100 * SLOT


def test_daily_trip_window_respects_the_electricity_price_ceiling():
    above = run_plan(_trip_prices(night=(100, 0.22)))
    assert _spans(above.windows) == [(184 * SLOT, 192 * SLOT)]
    assert above.trip_windows == []
    raised = run_plan(_trip_prices(night=(100, 0.22)), electricity_price_ceiling=0.22)
    assert _spans(raised.trip_windows) == [(100 * SLOT, 108 * SLOT)]
    assert raised.trip_windows[0].avg == pytest.approx(0.22)


def test_daily_trip_pauses_between_two_cheap_hours():
    attrs = _trip_prices(night=(100, 0.15))
    for item in attrs["raw_tomorrow"][8:12]:
        item["value"] = 0.24
    for item in attrs["raw_tomorrow"][16:20]:
        item["value"] = 0.15
    split = [(100 * SLOT, 104 * SLOT), (112 * SLOT, 116 * SLOT)]
    assert _spans(run_plan(attrs).trip_windows) == split
    whole = run_plan(attrs, charge_min_slice_h=2)
    assert _spans(whole.trip_windows) == [(100 * SLOT, 108 * SLOT)]
    assert _spans(whole.windows) == _spans(run_plan(attrs).windows) == [(184 * SLOT, 192 * SLOT)]


def test_daily_trip_takes_the_one_hour_that_fits_under_the_ceiling():
    attrs = _trip_prices(night=(100, 0.15))
    for item in attrs["raw_tomorrow"][:4] + attrs["raw_tomorrow"][8:12]:
        item["value"] = 0.6
    assert _spans(run_plan(attrs).trip_windows) == [(100 * SLOT, 104 * SLOT)]


def test_daily_trip_range_shorter_than_the_minimum_is_charged_whole():
    attrs = _trip_prices(night=(116, 0.15))  # 05:00-07:00
    assert _spans(run_plan(attrs, daily_trip_charge_after_h=6).trip_windows) == [(120 * SLOT, 124 * SLOT)]
    seen = BASE + 86400 + 6.5 * 3600
    late = run_plan(attrs, now=datetime.fromtimestamp(BASE + 23 * 3600, UTC), epoch_seen=seen)
    assert _spans(late.trip_windows) == [(122 * SLOT, 124 * SLOT)]
    covered = _trip_prices(night=(116, 0.05))
    assert run_plan(covered, daily_trip_charge_after_h=6).trip_windows == []


@pytest.mark.parametrize("lost", [None, {}, {"raw_today": [], "raw_tomorrow": [], "tomorrow_valid": False}])
def test_losing_the_price_sensor_changes_no_plan(lost):
    attrs = _trip_prices(afternoon=(56, 0.05), night=(108, 0.15))
    first = NOW - timedelta(days=1)
    days, seen, _ts = planner.update_history(attrs_for(BASE - 86400, [0.25] * 96), first, {}, {}, None)
    arrived = datetime.fromtimestamp(BASE + 14.25 * 3600, UTC)
    days, seen, seen_ts = planner.update_history(attrs, arrived, days, seen, None)
    before = run_plan(attrs, now=arrived, history=days, epoch_seen=seen_ts)
    assert before.windows and before.trip_windows
    for hour in (20, 23.75, 24.5, 30):
        now = datetime.fromtimestamp(BASE + hour * 3600, UTC)
        days, seen, seen_ts = planner.update_history(lost, now, days, seen, None)
        after = run_plan(lost, now=now, history=days, epoch_seen=seen_ts)
        assert (after.windows, after.trip_windows, after.epoch_seen) == (before.windows, before.trip_windows, before.epoch_seen)


def test_daily_trip_slice_longer_than_the_range_takes_the_range():
    knobs = {"daily_trip_charge_after_h": 3, "charge_min_slice_h": 5}
    short = _trip_prices(night=(110, 0.15))  # the whole range averages 0.20
    assert _spans(run_plan(short, **knobs).trip_windows) == [(108 * SLOT, 124 * SLOT)]
    assert run_plan(short, electricity_price_ceiling=0.19, **knobs).trip_windows == []
    prices = _trip_prices(night=(108, 0.15), dawn=(116, 0.15))  # 03:00-07:00
    knobs |= {"daily_trip_price_flex_pct": 0, "daily_trip_price_flex_eur": 0}
    assert _spans(run_plan(prices, **knobs).trip_windows) == [(108 * SLOT, 124 * SLOT)]


def test_daily_trip_needs_no_extra_window_when_one_already_ends_by_the_deadline():
    result = run_plan(_trip_prices(night=(100, 0.05)))
    assert _spans(result.windows) == [(100 * SLOT, 108 * SLOT)]
    assert result.trip_windows == []


def test_daily_trip_window_stops_at_the_deadline():
    prices = _trip_prices(dawn=(120, 0.03))
    result = run_plan(prices, window_flex_pct=20, window_flex_eur=0.02)
    assert _spans(result.windows) == [(120 * SLOT, 128 * SLOT)]
    # The hour from 05:15 averages 0.195, the one from 05:00 is over the 0.20 ceiling.
    assert _spans(result.trip_windows) == [(117 * SLOT, 124 * SLOT)]


def test_daily_trip_ignores_the_morning_before_the_epoch_was_seen():
    attrs = _trip_prices(morning=(40, 0.10), night=(108, 0.15))
    whole_day = {"daily_trip_charge_after_h": 7}
    assert _spans(run_plan(attrs, **whole_day).trip_windows) == [(40 * SLOT, 48 * SLOT)]
    seen = BASE + 14 * 3600
    result = run_plan(attrs, now=datetime.fromtimestamp(seen, UTC), epoch_seen=seen, **whole_day)
    assert _spans(result.trip_windows) == [(108 * SLOT, 116 * SLOT)]


def test_daily_trip_charges_only_after_the_charge_after_hour():
    attrs = _trip_prices(afternoon=(56, 0.10), night=(108, 0.15))
    assert _spans(run_plan(attrs).trip_windows) == [(108 * SLOT, 116 * SLOT)]
    assert _spans(run_plan(attrs, daily_trip_charge_after_h=7).trip_windows) == [(56 * SLOT, 64 * SLOT)]
    assert _spans(run_plan(attrs, daily_trip_charge_after_h=16.5).trip_windows) == [(108 * SLOT, 116 * SLOT)]


def test_daily_trip_afternoon_window_does_not_count():
    attrs = _trip_prices(afternoon=(56, 0.05), night=(108, 0.15))
    evening = run_plan(attrs)
    assert _spans(evening.windows) == [(56 * SLOT, 64 * SLOT), (184 * SLOT, 192 * SLOT)]
    assert _spans(evening.trip_windows) == [(108 * SLOT, 116 * SLOT)]
    assert run_plan(attrs, daily_trip_charge_after_h=7).trip_windows == []


def test_daily_trip_after_hour_earlier_than_before_hour_is_the_same_morning():
    attrs = _trip_prices(evening=(92, 0.10), night=(104, 0.15))
    assert _spans(run_plan(attrs).trip_windows) == [(92 * SLOT, 100 * SLOT)]
    morning = run_plan(attrs, daily_trip_charge_after_h=1)
    assert _spans(morning.trip_windows) == [(104 * SLOT, 112 * SLOT)]
    assert run_plan(attrs, daily_trip_charge_after_h=6).trip_windows == []


def test_daily_trip_without_prices_or_with_deadline_at_epoch_start():
    assert run_plan(None).trip_windows == []
    assert run_plan({}).trip_windows == []
    unpublished = attrs_for(BASE, [0.25] * 96)
    assert run_plan(unpublished).windows == []
    assert run_plan(unpublished).trip_windows == []
    under = attrs_for(BASE, [0.10] * 96)
    assert _spans(run_plan(under).windows) == [(0, 8 * SLOT)]
    assert run_plan(under).trip_windows == []
    assert run_plan(under, daily_trip_charge_before_h=0).trip_windows == []


def test_daily_trip_window_running_at_publication_is_kept():
    knobs = {"daily_trip_charge_before_h": 16}
    day_before = [0.25] * 96
    today = [0.25] * 96
    today[52:60] = [0.12] * 8
    today[84:92] = [0.04] * 8
    tomorrow = [0.25] * 96
    tomorrow[8:16] = [0.03] * 8
    _s, before_items = _day_attrs(date(2026, 3, 14), day_before)
    _s, today_items = _day_attrs(date(2026, 3, 15), today)
    _s, tomorrow_items = _day_attrs(date(2026, 3, 16), tomorrow)
    evening = datetime(2026, 3, 14, 20, tzinfo=UTC)
    days = planner.remember_day({}, evening, planner.price_slots({"raw_today": before_items}, evening), None)
    trip = (datetime(2026, 3, 15, 13, tzinfo=UTC), datetime(2026, 3, 15, 15, tzinfo=UTC))
    window = (datetime(2026, 3, 15, 21, tzinfo=UTC), datetime(2026, 3, 15, 23, tzinfo=UTC))
    noon = run_plan({"raw_today": today_items}, now=datetime(2026, 3, 15, 12, tzinfo=UTC), history=days, **knobs)
    assert [(w.start, w.end) for w in noon.windows] == [window]
    assert [(w.start, w.end) for w in noon.trip_windows] == [trip]
    published = {"raw_today": today_items, "raw_tomorrow": tomorrow_items, "tomorrow_valid": True}
    seen = datetime(2026, 3, 15, 14, tzinfo=UTC)
    after = run_plan(published, now=seen, history=days, epoch_seen=seen.timestamp(), **knobs)
    assert [(w.start, w.end) for w in after.windows] == [(datetime(2026, 3, 16, 2, tzinfo=UTC), datetime(2026, 3, 16, 4, tzinfo=UTC))]
    assert [(w.start, w.end) for w in after.trip_windows] == [trip]
    assert after.next_boundary(seen) == trip[1]
    assert run_plan(published, now=seen, history=days, **knobs).trip_windows == []


def test_min_hours_clamped_and_swapped():
    result = run_plan(attrs_for(BASE, [0.04] * 32), cheap_window_min_h=5, cheap_window_max_h=2)
    assert round((result.windows[0].end - result.windows[0].start).total_seconds() / 3600, 2) == 2
