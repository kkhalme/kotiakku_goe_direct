"""Cheap charge-window planner and solar gating. Pure; no Home Assistant.

The plan is a function of prices, when they arrived, forecasts, the off-sun mask
and knobs, never of the wall clock (only via local day boundaries). A cheapest
window that already ended stays the plan, so 15-minute ticks cannot slide it.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from functools import lru_cache
from typing import NamedTuple

from .model import (
    DEADLINE_NO_WINDOW,
    DEADLINE_PARTIAL,
    DEADLINE_PLANNED,
    DEADLINE_WAITING,
    DeadlineCharge,
    Plan,
    Settings,
    SocStep,
    Window,
)

GAP_S = 60
EPS_S = 30
TS_EPS_S = 1
PRICE_EPS = 1e-7
SAMPLE_S = 900
HALF_HOUR_S = 1800
DAY_S = 86400
PAST_DAYS = 2

Slot = tuple[float, float, float]


def local_midnight(day: date, tz: tzinfo) -> datetime:
    return datetime.combine(day, time(0), tzinfo=tz)


def day_start(now: datetime, offset: int = 0) -> datetime:
    """Local midnight ``offset`` days from ``now``."""
    return local_midnight(now.date() + timedelta(days=offset), now.tzinfo)


def _day_bounds(now: datetime, offset: int, days: int = 1) -> tuple[float, float]:
    return day_start(now, offset).timestamp(), day_start(now, offset + days).timestamp()


def _same_ts(a: float, b: float) -> bool:
    return abs(a - b) <= TS_EPS_S


def _on_day(rows: Iterable[Slot], start: float, end: float) -> list[Slot]:
    """Rows that start in ``[start, end)``."""
    return [row for row in rows if start - TS_EPS_S <= row[0] < end - TS_EPS_S]


def _ts(value, tz: tzinfo) -> float | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, datetime):
        try:
            value = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=tz)
    return value.timestamp()


def _price(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _first(item: Mapping, keys):
    for key in keys:
        value = item.get(key)
        if value not in (None, "", []):
            return value
    return None


def _rows(raw) -> list[Slot]:
    """Stored ``(start, end, value)`` rows; malformed and zero-length rows are dropped."""
    rows = []
    for item in raw or []:
        try:
            row = (float(item[0]), float(item[1]), float(item[2]))
        except (TypeError, ValueError, IndexError):
            continue
        if row[1] > row[0]:
            rows.append(row)
    return rows


def weighted_avg(slots: list[Slot]) -> float | None:
    """Duration-weighted mean value of ``slots``."""
    dur = sum(s[1] - s[0] for s in slots)
    return sum(s[2] * (s[1] - s[0]) for s in slots) / dur if dur else None


def _series(raw, day_start: datetime, tz: tzinfo) -> list[Slot]:
    if not raw or not isinstance(raw, (list, tuple)):
        return []
    if isinstance(raw[0], Mapping):
        out = []
        for item in raw:
            start = _ts(_first(item, ("start", "from", "begin")), tz)
            end = _ts(_first(item, ("end", "to", "until")), tz)
            price = _price(_first(item, ("value", "price")))
            if start is not None and end is not None and price is not None and end > start:
                out.append((start, end, price))
        return out
    step = DAY_S // len(raw)
    base = day_start.timestamp()
    out = []
    for i, raw_price in enumerate(raw):
        price = _price(raw_price)
        if price is not None:
            out.append((base + i * step, base + (i + 1) * step, price))
    return out


def price_slots(attrs: Mapping | None, now: datetime) -> list[Slot]:
    if not attrs:
        return []
    tz = now.tzinfo
    slots = _series(_first(attrs, ("raw_today", "today")), day_start(now, 0), tz)
    slots += _series(_first(attrs, ("raw_tomorrow", "tomorrow")), day_start(now, 1), tz)
    return sorted(slots)


def tomorrow_prices_ok(attrs: Mapping | None) -> bool:
    """Nordpool ``tomorrow_valid``. A price tail after midnight is not a published day."""
    flag = (attrs or {}).get("tomorrow_valid")
    return flag is True or str(flag).lower() in ("on", "true")


def remember_day(
    days: dict | None,
    now: datetime,
    live: list[Slot],
    today_kwh: float | None,
    periods=None,
    tomorrow_valid: bool = False,
) -> dict:
    """Cache today's spot slots, solar kWh and forecast periods, and the slots of a published tomorrow.

    Empty curves do not erase a day.
    """
    start, end = _day_bounds(now, 0)
    oldest = day_start(now, -PAST_DAYS).timestamp()
    out = {
        key: entry
        for key, entry in (days or {}).items()
        if isinstance(entry, dict) and (entry.get("start") or 0) >= oldest - TS_EPS_S
    }
    today = _on_day(live, start, end)
    if today:
        key = now.date().isoformat()
        previous = out.get(key) or {}
        kept = _on_day(_rows(periods), start, end) or previous.get("periods") or []
        entry = {
            "start": start,
            "slots": today,
            "kwh": today_kwh if today_kwh is not None else previous.get("kwh"),
        }
        if kept:
            entry["periods"] = kept
        out[key] = entry
    tomorrow = _on_day(live, *_day_bounds(now, 1)) if tomorrow_valid else []
    if tomorrow:
        first = day_start(now, 1)
        out[first.date().isoformat()] = {"start": first.timestamp(), "slots": tomorrow, "kwh": None}
    return out


class CachedDay(NamedTuple):
    start: float
    slots: list[Slot]
    kwh: float | None
    periods: list[Slot]


def _cached_days(days: dict | None) -> list[CachedDay]:
    out = []
    for entry in (days or {}).values():
        if not isinstance(entry, dict) or entry.get("start") is None:
            continue
        kwh = entry.get("kwh")
        out.append(
            CachedDay(
                float(entry["start"]),
                _rows(entry.get("slots")),
                None if kwh is None else float(kwh),
                _rows(entry.get("periods")),
            )
        )
    return out


def _cached_day(cached: list[CachedDay], start: float) -> CachedDay | None:
    return next((day for day in cached if _same_ts(day.start, start)), None)


def known_prices(attrs: Mapping | None, now: datetime, days: dict | None) -> tuple[list[Slot], bool]:
    """Today's and tomorrow's slots and whether tomorrow is published.

    Days the price sensor no longer has come from the cache, so losing it changes no plan.
    """
    live, published = price_slots(attrs, now), tomorrow_prices_ok(attrs)
    cached = _cached_days(days)
    if not _on_day(live, *_day_bounds(now, 0)):
        today = _cached_day(cached, day_start(now).timestamp())
        live = sorted(live + (today.slots if today else []))
    tomorrow = None if published else _cached_day(cached, day_start(now, 1).timestamp())
    if tomorrow is not None:
        live = [slot for slot in live if slot[0] < tomorrow.start - TS_EPS_S] + tomorrow.slots
        published = True
    return live, published


def epoch_curve(live: list[Slot], now: datetime, days: dict | None, tomorrow_valid: bool) -> tuple[list[Slot], int]:
    """Live prices plus cached earlier days. Offset 0 is today+tomorrow; -1 is yesterday+today."""
    cached = _cached_days(days)
    merged = list(live)
    for offset in range(-PAST_DAYS, 0):
        start, end = _day_bounds(now, offset)
        day = _cached_day(cached, start)
        if day is None:
            continue
        merged += [
            slot
            for slot in _on_day(day.slots, start, end)
            if not any(slot[0] < other[1] and slot[1] > other[0] for other in live)
        ]
    merged.sort()
    if not tomorrow_valid and _on_day(merged, *_day_bounds(now, -1)):
        return merged, -1
    return merged, 0


def epoch_day(slots: list[Slot], now: datetime, offset: int, tomorrow_valid: bool) -> float:
    """Local midnight of the epoch's newest searchable day. It moves when prices arrive, not at midnight."""
    newest, following = _day_bounds(now, offset + 1)
    published = tomorrow_valid if offset == 0 else bool(_on_day(slots, newest, following))
    if published:
        return newest
    return day_start(now, offset).timestamp()


def first_seen(seen: dict | None, epoch_start: float) -> float | None:
    """When the epoch was first seen. ``None`` when unknown or when it is the first epoch on record."""
    first = (seen or {}).get(str(round(epoch_start)))
    earlier = any(float(k) < epoch_start - TS_EPS_S for k in seen or {})
    return float(first) if first is not None and earlier else None


def note_epoch(seen: dict | None, epoch_start: float | None, now: datetime) -> tuple[dict, float | None]:
    """Remember when this epoch was first seen. The first epoch on record carries nothing."""
    seen = dict(seen or {})
    if epoch_start is None:
        return seen, None
    key = str(round(epoch_start))
    if seen.get(key) is None:
        oldest = day_start(now, -PAST_DAYS - 1).timestamp()
        seen = {k: v for k, v in seen.items() if float(k) >= oldest - TS_EPS_S}
        seen[key] = now.timestamp()
    return seen, first_seen(seen, epoch_start)


def update_history(
    attrs: Mapping | None,
    now: datetime,
    days: dict | None,
    seen: dict | None,
    today_kwh: float | None,
    periods=None,
) -> tuple[dict, dict, float | None]:
    """Stored price days and epoch first-seen times after this cycle, plus when the current epoch was first seen."""
    days = remember_day(days, now, price_slots(attrs, now), today_kwh, periods, tomorrow_prices_ok(attrs))
    live, valid = known_prices(attrs, now, days)
    if attrs is None and not live:
        return days, dict(seen or {}), None
    slots, offset = epoch_curve(live, now, days, valid)
    seen, seen_ts = note_epoch(seen, epoch_day(slots, now, offset, valid), now)
    return days, seen, seen_ts


def history_view(days: dict | None, now: datetime) -> dict:
    """Sensor view of the cached spot days. State is yesterday's average."""
    names = {0: "today", -1: "yesterday", -2: "day_before_yesterday"}
    view = {"yesterday_avg": None, "days": [], **{f"raw_{name}": [] for name in names.values()}}
    starts = {offset: day_start(now, offset).timestamp() for offset in names}
    for key, entry in sorted((days or {}).items()):
        slots = _rows(entry.get("slots"))
        start = entry.get("start")
        if start is None or not slots or start > starts[0] + TS_EPS_S:
            continue
        avg = weighted_avg(slots)
        view["days"].append({"date": key, "kwh": entry.get("kwh"), "slot_count": len(slots), "avg": avg})
        for offset, day_ts in starts.items():
            if not _same_ts(start, day_ts):
                continue
            view[f"raw_{names[offset]}"] = [
                {
                    "start": datetime.fromtimestamp(s, now.tzinfo).isoformat(),
                    "end": datetime.fromtimestamp(e, now.tzinfo).isoformat(),
                    "value": p,
                }
                for s, e, p in slots
            ]
            if offset == -1:
                view["yesterday_avg"] = None if avg is None else round(avg, 6)
    return view


def carry_windows(windows, charges, seen_ts: float | None):
    """What was left of the previous epoch's ``charges`` that had started when this epoch was first seen.

    A charge is a list of windows. Its later ones are kept too, or a pause would cut it short.
    """
    if seen_ts is None:
        return []
    out = []
    started = [charge for charge in charges if any(window[0] <= seen_ts for window in charge)]
    for window in (window for charge in started for window in charge):
        if window[1] <= seen_ts:
            continue
        covered = any(
            c[0] <= window[0] + TS_EPS_S and c[1] >= window[1] - TS_EPS_S for c in list(windows) + out
        )
        if not covered:
            out.append(window)
    return out


def solar_elevation_deg(ts: float, lat: float, lon: float) -> float:
    """Approximate solar elevation (no refraction)."""
    utc = datetime.fromtimestamp(ts, UTC)
    decl = 23.45 * math.sin(math.radians(360.0 / 365.0 * (utc.timetuple().tm_yday - 81)))
    hour = utc.hour + utc.minute / 60.0 + utc.second / 3600.0
    ha = 15.0 * (hour + lon / 15.0 - 12.0)
    lat_r, decl_r = math.radians(lat), math.radians(decl)
    sin_el = math.sin(lat_r) * math.sin(decl_r) + math.cos(lat_r) * math.cos(decl_r) * math.cos(
        math.radians(ha)
    )
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_el))))


def hour_kwh(day: date, tz: tzinfo, kwh: float | None, lat: float, lon: float) -> list[Slot]:
    """Spread a local day's kWh over its hours by sun elevation: (start, end, kwh)."""
    if kwh is None:
        return []
    start = local_midnight(day, tz).timestamp()
    end = local_midnight(day + timedelta(days=1), tz).timestamp()
    weights: dict[int, float] = {}
    t = start
    while t < end - TS_EPS_S:
        hour = int((t - start) // 3600)
        el = solar_elevation_deg(t, lat, lon)
        weights[hour] = weights.get(hour, 0.0) + (math.sin(math.radians(el)) if el > 0 else 0.0)
        t += SAMPLE_S
    total = sum(weights.values())
    energy = max(float(kwh), 0.0)
    return [
        (start + h * 3600, start + (h + 1) * 3600, energy * w / total if total > 0 else 0.0)
        for h, w in weights.items()
    ]


def forecast_periods(raw, tz: tzinfo) -> list[Slot]:
    """Solcast ``detailedForecast`` rows as (start, end, kW). A row lasts 30 minutes and is not stretched."""
    if not isinstance(raw, (list, tuple)):
        return []
    out = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        start = _ts(item.get("period_start"), tz)
        kw = _price(item.get("pv_estimate"))
        if start is None or kw is None:
            continue
        out.append((start, start + HALF_HOUR_S, kw))
    out.sort()
    return out


def _elevation_kw(day: date, tz: tzinfo, kwh: float | None, lat: float, lon: float) -> list[Slot]:
    """Daily kWh spread by sun elevation, as average kW over each hour."""
    return [
        (start, end, energy / ((end - start) / 3600.0) if end > start else 0.0)
        for start, end, energy in hour_kwh(day, tz, kwh, lat, lon)
    ]


def solar_periods(now, today_kwh, tomorrow_kwh, lat, lon, history, live) -> list[Slot]:
    """Live today and tomorrow periods, else cached periods, else the elevation spread."""
    tz = now.tzinfo
    live = list(live or [])
    cached = _cached_days(history)
    out = []
    for offset, kwh in ((0, today_kwh), (1, tomorrow_kwh)):
        own = _on_day(live, *_day_bounds(now, offset))
        out.extend(own or _elevation_kw(day_start(now, offset).date(), tz, kwh, lat, lon))
    for offset in range(-PAST_DAYS, 0):
        start, end = _day_bounds(now, offset)
        day = _cached_day(cached, start)
        if day is None:
            continue
        own = _on_day(day.periods, start, end)
        out.extend(own or _elevation_kw(day_start(now, offset).date(), tz, day.kwh, lat, lon))
    return out


def _slot_kw(slot: Slot, periods: list[Slot]) -> float:
    """Overlap-weighted kW. Minutes with no period count as 0."""
    start, end = slot[0], slot[1]
    dur = end - start
    if dur <= 0:
        return 0.0
    power = 0.0
    for ps, pe, kw in periods:
        overlap = min(end, pe) - max(start, ps)
        if overlap > 0:
            power += kw * overlap
    return power / dur


def mask_slots(slots: list[Slot], periods: list[Slot], limit: float) -> list[Slot]:
    """Drop slots whose forecast kW is at or above ``limit``. Zero removes nothing."""
    if limit <= 0:
        return list(slots)
    return [slot for slot in slots if _slot_kw(slot, periods) < limit]


def blocked_ranges(periods: list[Slot], limit: float) -> list[tuple[float, float]]:
    """Touching over-limit periods, in time order, for the chart."""
    if limit <= 0:
        return []
    ranges = []
    for start, end, kw in sorted(periods, key=lambda period: period[0]):
        if kw < limit or end <= start:
            continue
        if ranges and start <= ranges[-1][1] + TS_EPS_S:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], end))
        else:
            ranges.append((start, end))
    return ranges


def usable_solar_end(periods: list[Slot], now: datetime, limit: float) -> float | None:
    """End of today's last period at or above the limit, or above 0 kW when the limit is 0."""
    floor = limit if limit > 0 else 1e-12
    ends = [pe for _ps, pe, kw in _on_day(periods, *_day_bounds(now, 0)) if kw >= floor]
    return max(ends, default=None)


def _hour_limits(low, high) -> tuple[float, float]:
    """``low`` and ``high`` clamped to 15 min to 24 h, the smaller first."""
    low, high = sorted(min(24.0, max(0.25, float(hours))) for hours in (low, high))
    return low, high


@dataclass(frozen=True)
class WindowKnobs:
    """Window search knobs, already clamped to usable ranges."""

    min_h: float = 2.0
    max_h: float = 5.0
    ceiling: float = 0.2
    flex_pct: float = 20.0
    flex_eur: float = 0.02
    daily_h: float = 7.0
    daily_pct: float = 5.0
    daily_eur: float = 0.03
    daily_after_h: float = 17.0
    slice_h: float = 1.0
    min_saving: float = 0.02

    @classmethod
    def from_settings(cls, settings: Settings) -> WindowKnobs:
        min_h, max_h = _hour_limits(settings.cheap_window_min_h, settings.cheap_window_max_h)
        return cls(
            min_h=min_h,
            max_h=max_h,
            ceiling=float(settings.electricity_price_ceiling),
            flex_pct=max(float(settings.window_flex_pct), 0.0),
            flex_eur=max(float(settings.window_flex_eur), 0.0),
            daily_h=min(24.0, max(0.0, float(settings.daily_trip_charge_before_h))),
            daily_pct=max(float(settings.daily_trip_price_flex_pct), 0.0),
            daily_eur=max(float(settings.daily_trip_price_flex_eur), 0.0),
            daily_after_h=min(24.0, max(0.0, float(settings.daily_trip_charge_after_h))),
            slice_h=max(0.25, float(settings.charge_min_slice_h)),
            min_saving=max(float(settings.charge_min_pause_saving_pct), 0.0) / 100.0,
        )

    @property
    def min_s(self) -> float:
        return self.min_h * 3600.0

    @property
    def max_s(self) -> float:
        return self.max_h * 3600.0

    @property
    def slice_s(self) -> float:
        """Shortest single window. At or above the max it is the max: one unbroken window."""
        return min(self.slice_h * 3600.0, self.max_s)


def _allowance(avg: float, pct: float, eur: float) -> float:
    """The looser of ``pct`` of ``avg`` and ``eur`` (both non-negative)."""
    return max(abs(avg) * pct / 100.0, eur)


def _touching(a: Slot, b: Slot) -> bool:
    """``b`` follows ``a`` without a gap."""
    return b[0] - a[1] <= GAP_S


@lru_cache(maxsize=256)
def _best_runs(
    slots: tuple[Slot, ...],
    target_s: float,
    max_s: float,
    run_s: float,
    ceiling: float,
    walls: tuple[float, ...],
    pause_cost: float | None,
) -> tuple[float, tuple[Slot, ...]]:
    """The cost and slots of the best plan. ``pause_cost`` ``None`` takes the fewest runs first.

    Cached: the hub plans on every refresh, mostly with the same prices and knobs.
    """

    def rank(cost: float, runs: int) -> tuple:
        return (runs, cost) if pause_cost is None else (round(cost + pause_cost * runs, 9), runs)

    def offer(plans: dict, total: float, plan: tuple) -> None:
        if total not in plans or plan[:2] < plans[total][:2]:
            plans[total] = plan

    # A new run starts after a pause: past the next slot, unless a gap in the slots is the pause.
    n = len(slots)
    resume = [j + 2 if j + 1 < n and _touching(slots[j], slots[j + 1]) else j + 1 for j in range(n)]
    stretch = [sum(slot[0] >= wall - TS_EPS_S for wall in walls) for slot in slots]
    # Total time -> (rank, end index, cost, runs, chosen index ranges as a linked list).
    # ``best`` holds the plans a run starting at ``i`` may continue, ``done`` all of them.
    best: dict[float, tuple] = {0.0: ((0.0, 0), 0, 0.0, 0, None)}
    done = dict(best)
    ending: list[dict[float, tuple]] = [{} for _ in range(n + 1)]
    for i in range(n + 1):
        if 0 < i < n and stretch[i] != stretch[i - 1]:
            best = {0.0: best[0.0]}
        for total, plan in ending[i].items():
            offer(done, total, plan)
            if i < n and stretch[plan[1] - 1] == stretch[i]:
                offer(best, total, plan)
        length = spent = 0.0
        tail, tail_length, tail_spent = i, 0.0, 0.0  # the shortest stretch of ``run_s`` that ends at ``j``
        for j in range(i, n):
            if j > i and not _touching(slots[j - 1], slots[j]):
                break
            shorter = length
            hours, price = (slots[j][1] - slots[j][0]) / 3600.0, slots[j][2]
            length += hours * 3600.0
            spent += price * hours
            tail_length += hours * 3600.0
            tail_spent += price * hours
            if length + EPS_S < run_s:
                continue
            while tail_length - (slots[tail][1] - slots[tail][0]) + EPS_S >= run_s:
                tail_length -= slots[tail][1] - slots[tail][0]
                tail_spent -= slots[tail][2] * (slots[tail][1] - slots[tail][0]) / 3600.0
                tail += 1
            if tail_spent > (ceiling + PRICE_EPS) * tail_length / 3600.0:
                break
            for total, (_rank, _end, cost, runs, chosen) in best.items():
                needed = shorter + EPS_S < run_s or total + shorter + EPS_S < target_s
                if total + EPS_S < target_s and needed and total + length <= max_s + EPS_S:
                    paid = round(cost + spent, 9)
                    plan = (rank(paid, runs + 1), j + 1, paid, runs + 1, (chosen, i, j + 1))
                    offer(ending[min(resume[j], n)], total + length, plan)
            if length + EPS_S >= target_s:
                break
    total = min(done, key=lambda total: (-min(total, target_s), *done[total][:2]))
    _rank, _end, cost, _runs, chosen = done[total]
    out: tuple[Slot, ...] = ()
    while chosen is not None:
        chosen, i, j = chosen
        out = slots[i:j] + out
    return cost, out


def cheapest_runs(
    slots: list[Slot],
    target_s: float,
    max_s: float,
    run_s: float,
    ceiling: float = math.inf,
    min_saving: float = 0.0,
    walls: tuple[float, ...] = (),
) -> list[Slot]:
    """The cheapest slots adding up to ``target_s``, in unbroken runs of at least ``run_s``.

    Every stretch of ``run_s`` averages at or under ``ceiling``. Whole runs may pass the target, never ``max_s``.
    Takes as much time as fits when the target does not. A pause must save ``min_saving`` of
    the cost of the plan with the fewest pauses, and never passes one of the ``walls``
    (timestamps). Equal cost prefers fewer runs, then an earlier end.
    """
    limits = tuple(slots), target_s, max_s, run_s, ceiling, walls
    pause_cost = 0.0
    if min_saving > 0 and run_s < target_s:
        pause_cost = min_saving * abs(_best_runs(*limits, None)[0])
    return list(_best_runs(*limits, pause_cost)[1])


def pick(slots: list[Slot], knobs: WindowKnobs, walls: tuple[float, ...] = ()) -> list[Slot]:
    """The cheapest minimum of charging, or as much as fits, in windows of at least the min slice.

    With long price slots the last slot needed for the minimum or the slice may pass the maximum.
    """
    step = max((slot[1] - slot[0] for slot in slots), default=1.0)
    needed = math.ceil((max(knobs.min_s, knobs.slice_s) - EPS_S) / step) * step
    most = max(knobs.max_s, needed)
    return cheapest_runs(slots, knobs.min_s, most, knobs.slice_s, knobs.ceiling, knobs.min_saving, walls)


def _length(slots: list[Slot]) -> float:
    return sum(slot[1] - slot[0] for slot in slots)


def grow(slots: list[Slot], chosen: list[Slot], knobs: WindowKnobs, later_first: bool = False) -> list[Slot]:
    """Extend the chosen runs one neighbouring slot at a time, up to the maximum in total.

    The cheapest neighbour goes first. Each added slot is itself under the ceiling and within the flex
    of the chosen average. ``later_first`` extends after the last run before anything else:
    ahead of a deadline those slots cost nothing when the car is already full.
    """
    if not chosen or (knobs.flex_pct <= 0 and knobs.flex_eur <= 0):
        return chosen
    avg = weighted_avg(chosen)
    allowed = min(knobs.ceiling, avg + _allowance(avg, knobs.flex_pct, knobs.flex_eur))
    picked = set(chosen)
    total = _length(chosen)
    while True:
        last = max(picked)
        options = [
            (later_first and slot < last, slot[2], slot)
            for k, slot in enumerate(slots)
            if slot not in picked
            and slot[2] <= allowed + PRICE_EPS
            and total + slot[1] - slot[0] <= knobs.max_s + EPS_S
            and (
                (k > 0 and slots[k - 1] in picked and _touching(slots[k - 1], slot))
                or (k + 1 < len(slots) and slots[k + 1] in picked and _touching(slot, slots[k + 1]))
            )
        ]
        if not options:
            return sorted(picked)
        slot = min(options)[2]
        picked.add(slot)
        total += slot[1] - slot[0]


def charge_before(slots: list[Slot], start: float, end: float, knobs: WindowKnobs) -> tuple[list[Slot], bool]:
    """The slots to charge in between ``start`` and ``end``, and whether they reach the minimum."""
    usable = [slot for slot in slots if slot[0] >= start - TS_EPS_S and slot[1] <= end + EPS_S]
    # When less time than the slice is left, all of it is one window.
    chosen = pick(usable, replace(knobs, slice_h=min(knobs.slice_h, _length(usable) / 3600.0)))
    return grow(usable, chosen, knobs, later_first=True), _length(chosen) + EPS_S >= knobs.min_s


def _daily_deadline(day: datetime, hours: float) -> float:
    """Local wall-clock ``hours`` on ``day``. 24 is the following midnight."""
    minutes = round(min(24.0, max(0.0, hours)) * 60)
    if minutes >= 24 * 60:
        return day_start(day, 1).timestamp()
    return day_start(day, 0).replace(hour=minutes // 60, minute=minutes % 60).timestamp()


def _trip_day(now: datetime, tomorrow_valid: bool) -> datetime:
    """Local midnight of the daily-trip deadline day: the epoch's second day when published, else its first."""
    return day_start(now, 1 if tomorrow_valid else 0)


def _trip_range(now: datetime, knobs: WindowKnobs, tomorrow_valid: bool) -> tuple[float, float]:
    """(start, deadline) of the epoch anchored at ``now``.

    The start is the last charge-after hour before the deadline; equal hours span a day.
    """
    day = _trip_day(now, tomorrow_valid)
    start_day = day if knobs.daily_after_h < knobs.daily_h else day_start(day, -1)
    return _daily_deadline(start_day, knobs.daily_after_h), _daily_deadline(day, knobs.daily_h)


def _covered_s(windows, lo: float, hi: float) -> float:
    spans = sorted((max(s, lo), min(e, hi)) for s, e, *_ in windows if min(e, hi) > max(s, lo))
    total, reach = 0.0, lo
    for start, end in spans:
        if end > reach:
            total += end - max(start, reach)
            reach = end
    return total


def trip_windows(slots, now, windows, knobs: WindowKnobs, tomorrow_valid: bool, seen: float | None = None) -> list[Slot]:
    """Extra (start_ts, end_ts, avg) windows in the daily-trip range.

    Needed only when ``windows`` give less than ``min_h``, or than the whole range when it is
    shorter, between the charge-after hour (or ``seen``, when later) and the charge-before deadline.
    """
    start, deadline = _trip_range(now, knobs, tomorrow_valid)
    lo = start if seen is None else max(start, seen)
    if _covered_s(windows, lo, deadline) + EPS_S >= min(knobs.min_s, deadline - lo):
        return []
    return joined(charge_before(slots, lo, deadline, knobs)[0])


def choose_charges(
    slots: list[Slot], now: datetime, knobs: WindowKnobs, tomorrow_valid: bool, seen: float | None = None
) -> tuple[list[list[Slot]], str]:
    """Up to two charges, each a list of (start_ts, end_ts, avg) windows, and a reason code.

    The second is planned inside tomorrow when the first misses the coming night, or when too
    little of it was left at ``seen``, the arrival of the prices.

    A pause never passes noon. The two days searched hold more than one night, and a charge
    split over two of them would leave the car short on both.
    """
    if not slots:
        return [], "no_slots"
    noons = tuple(day_start(now, offset).replace(hour=12).timestamp() for offset in (0, 1))
    chosen = pick(slots, knobs, noons)
    if not chosen:
        return [], "no_window"
    today_22 = day_start(now, 0).replace(hour=22).timestamp()
    tomorrow, day_after = _day_bounds(now, 1)
    if knobs.daily_pct > 0 or knobs.daily_eur > 0:
        # As much charge ending by the daily-trip deadline, when it is within the looser price allowance.
        deadline = _daily_deadline(_trip_day(now, tomorrow_valid), knobs.daily_h)
        early = pick([s for s in slots if s[1] <= deadline + EPS_S], knobs, noons)
        avg = weighted_avg(chosen)
        limit = avg + _allowance(avg, knobs.daily_pct, knobs.daily_eur) + PRICE_EPS
        if early and _length(early) + EPS_S >= min(_length(chosen), knobs.min_s) and weighted_avg(early) <= limit:
            chosen = early
    charge = grow(slots, chosen, knobs)
    overnight = any(s[0] < day_after and s[1] > today_22 for s in charge)
    ahead = _length([s for s in charge if seen is None or s[0] >= seen - TS_EPS_S])
    follow = []
    if tomorrow_valid and not (overnight and ahead + EPS_S >= min(_length(charge), knobs.min_s)):
        follow = grow(slots, pick([s for s in slots if tomorrow - TS_EPS_S <= s[0] < day_after], knobs, noons), knobs)
        charge = [s for s in charge if s not in follow]
    return [joined(part) for part in (charge, follow) if part], "planned"


def joined(slots: Iterable[Slot]) -> list[Slot]:
    """(start, end, avg) of each run of touching slots."""
    return _price_runs(slots, lambda _price: True)


def _price_runs(slots: Iterable[Slot], wanted: Callable[[float], bool]) -> list[Slot]:
    """(start, end, avg) runs of touching slots with a ``wanted`` price. A missing slot splits a run."""
    runs: list[list[Slot]] = []
    for slot in sorted(slots):
        if not wanted(slot[2]):
            continue
        if runs and _touching(runs[-1][-1], slot):
            runs[-1].append(slot)
        else:
            runs.append([slot])
    return [(run[0][0], run[-1][1], weighted_avg(run)) for run in runs]


def priced_out_spans(slots: list[Slot], ceiling: float) -> list[Slot]:
    """Runs priced above ``ceiling``. An unknown price never stops surplus."""
    return _price_runs(slots, lambda price: price > ceiling + PRICE_EPS)


def affordable_spans(slots: list[Slot], ceiling: float) -> list[Slot]:
    """Runs priced at or under ``ceiling``. An unknown price never starts charging."""
    return _price_runs(slots, lambda price: price <= ceiling + PRICE_EPS)


def plan(
    attrs: Mapping | None,
    now: datetime,
    settings: Settings,
    *,
    lat: float,
    lon: float,
    today_kwh: float | None = None,
    tomorrow_kwh: float | None = None,
    history: dict | None = None,
    epoch_seen: float | None = None,
    periods=None,
) -> Plan:
    knobs = WindowKnobs.from_settings(settings)
    limit = float(settings.offsun_kw)
    live, published = known_prices(attrs, now, history)
    no_source = attrs is None and not live
    slots, offset = ([], 0) if no_source else epoch_curve(live, now, history, published)
    forecast = solar_periods(now, today_kwh, tomorrow_kwh, lat, lon, history, periods)

    def next_published(anchor_offset: int) -> bool:
        """Wall-clock tomorrow follows ``tomorrow_valid``. An earlier day follows its slots."""
        if anchor_offset == 0:
            return published
        return bool(_on_day(slots, *_day_bounds(now, anchor_offset + 1)))

    def epoch_at(anchor_offset: int):
        """(searchable slots, noon anchor, next-day published) for the epoch starting ``anchor_offset`` days away."""
        searchable = mask_slots(_on_day(slots, *_day_bounds(now, anchor_offset, days=2)), forecast, limit)
        return searchable, day_start(now, anchor_offset).replace(hour=12), next_published(anchor_offset)

    carried, trips = [], []
    if no_source:
        windows, reason = [], "no_source"
    else:
        search, anchor, valid = epoch_at(offset)
        charges, reason = choose_charges(search, anchor, knobs, valid, epoch_seen)
        windows = [window for charge in charges for window in charge]
        previous_trips = []
        if epoch_seen is not None:
            earlier, earlier_anchor, earlier_valid = epoch_at(offset - 1)
            # Prices arrive at about the same time every day.
            previous, _reason = choose_charges(earlier, earlier_anchor, knobs, earlier_valid, epoch_seen - DAY_S)
            flat = [window for charge in previous for window in charge]
            previous_trips = trip_windows(earlier, earlier_anchor, flat, knobs, earlier_valid)
            carried = carry_windows(windows, previous, epoch_seen)
            if carried and not windows:
                reason = "planned"
            windows = sorted(windows + carried)
        trips = trip_windows(search, anchor, windows, knobs, valid, epoch_seen)
        trips = sorted(trips + carry_windows(windows + trips, [previous_trips], epoch_seen))
    priced_out = priced_out_spans(slots, float(settings.surplus_charging_price_ceiling))
    epoch_ts = None if no_source else epoch_day(slots, now, offset, published)
    usable_end = usable_solar_end(forecast, now, limit)
    use_tomorrow = published and (usable_end is None or now.timestamp() >= usable_end)
    gating_kwh = tomorrow_kwh if use_tomorrow else today_kwh
    enough_kwh = float(settings.solar_enough_kwh)

    def dt(ts):
        return datetime.fromtimestamp(ts, now.tzinfo)

    return Plan(
        windows=[Window(dt(s), dt(e), avg) for s, e, avg in windows],
        blocked=[(dt(s), dt(e)) for s, e in blocked_ranges(forecast, limit)],
        reason=reason,
        tomorrow_ok=published,
        today_kwh=today_kwh,
        tomorrow_kwh=tomorrow_kwh,
        usable_end=None if usable_end is None else dt(usable_end),
        gating_day="tomorrow" if use_tomorrow else "today",
        gating_kwh=gating_kwh,
        enough=enough_kwh > 0 and gating_kwh is not None and gating_kwh >= enough_kwh,
        epoch_start=None if epoch_ts is None else dt(epoch_ts),
        epoch_seen=None if epoch_seen is None else dt(epoch_seen),
        carried=len(carried),
        surplus_priced_out=[Window(dt(s), dt(e), avg) for s, e, avg in priced_out],
        trip_windows=[Window(dt(s), dt(e), avg) for s, e, avg in trips],
        affordable=[Window(dt(s), dt(e), avg) for s, e, avg in affordable_spans(slots, knobs.ceiling)],
        max_price=knobs.ceiling,
    )


def step_plan(attrs: Mapping | None, now: datetime, settings: Settings, step: SocStep, **inputs) -> Plan:
    """The plan for a car in ``step``: its max price stands in for the electricity price ceiling.

    Surplus is never priced out below what the car may pay for grid power.
    """
    ceiling = float(settings.electricity_price_ceiling)
    stepped = replace(
        settings,
        electricity_price_ceiling=step.max_price,
        surplus_charging_price_ceiling=max(settings.surplus_charging_price_ceiling, step.max_price),
    )
    result = plan(attrs, now, stepped, **inputs)
    result.raised = step.max_price > ceiling
    result.wait_for_window = step.wait_for_window
    return result


def morning_of(day: datetime, settings: Settings) -> float:
    """The daily-trip charge-before hour on ``day``'s local date."""
    return _daily_deadline(day, float(settings.daily_trip_charge_before_h))


def next_morning(now: datetime, settings: Settings) -> float:
    """The first daily-trip charge-before hour after ``now``."""
    mornings = (morning_of(day_start(now, offset), settings) for offset in range(-1, 3))
    return next(ts for ts in mornings if ts > now.timestamp())


def _deadline_range_start(by: datetime, min_s: float, after_h: float) -> float:
    """The last daily-trip charge-after hour that leaves at least ``min_s`` before ``by``."""
    latest = by.timestamp() - min_s
    starts = (_daily_deadline(day_start(by, -offset), after_h) for offset in range(4))
    return next(ts for ts in starts if ts <= latest + EPS_S)


def _known_until(slots: list[Slot], by: float, now: datetime, tomorrow_valid: bool) -> bool:
    """Prices are published up to ``by``. A price tail after midnight is not a published day."""
    if by > day_start(now, 1).timestamp() + TS_EPS_S and not tomorrow_valid:
        return False
    return any(slot[0] < by - TS_EPS_S and slot[1] >= by - EPS_S for slot in slots)


def deadline_charge_windows(
    attrs: Mapping | None,
    now: datetime,
    settings: Settings,
    charges: Iterable[DeadlineCharge],
    *,
    plugged_at: float | None = None,
    history: dict | None = None,
    seen: dict | None = None,
) -> tuple[list[Window], str | None]:
    """Windows for all ``charges`` and the status of the earliest one.

    Each deadline is a ``charge_before`` with its own hours and price ceiling. Nothing is
    planned until prices are known up to the deadline. The range starts at fixed moments
    (charge-after hour, request, arrival of the car or of the prices), so the windows do
    not slide.
    """
    live, published = known_prices(attrs, now, history)
    slots, _offset = epoch_curve(live, now, history, published)
    min_h, max_h = _hour_limits(settings.deadline_charge_min_h, settings.deadline_charge_max_h)
    ceiling = float(settings.deadline_charge_price_ceiling)
    knobs = replace(WindowKnobs.from_settings(settings), min_h=min_h, max_h=max_h, ceiling=ceiling)
    picked: set[Slot] = set()
    statuses = []
    for charge in sorted(charges, key=lambda charge: charge.by):
        if not _known_until(slots, charge.by, now, published):
            statuses.append(DEADLINE_WAITING)
            continue
        by = datetime.fromtimestamp(charge.by, now.tzinfo)
        priced_at = first_seen(seen, day_start(datetime.fromtimestamp(charge.by - 1, now.tzinfo)).timestamp())
        start = max(
            _deadline_range_start(by, max(knobs.min_s, knobs.slice_s), knobs.daily_after_h),
            charge.since,
            plugged_at or 0.0,
            priced_at or 0.0,
        )
        chosen, enough = charge_before(slots, start, charge.by, knobs)
        statuses.append(DEADLINE_PLANNED if enough else DEADLINE_PARTIAL if chosen else DEADLINE_NO_WINDOW)
        picked.update(chosen)
    windows = [
        Window(datetime.fromtimestamp(s, now.tzinfo), datetime.fromtimestamp(e, now.tzinfo), avg)
        for s, e, avg in joined(picked)
    ]
    return windows, statuses[0] if statuses else None
