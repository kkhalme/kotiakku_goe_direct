# Kotiakku go-e Direct

Home Assistant integration for one to four go-e Gemini chargers behind an Elisa Kotiakku (Huawei hybrid + LUNA). It writes charger `psm` / `lot` / `amp` / `frc` over MQTT from Kotiakku leftover solar, and forces full power during cheap spot-price windows.

- Writes only `go-eCharger/<serial>/{fup,psm,lot,amp,frc}/set`. Never `go-eController/…`, never `ama`, `loe`, `loty` or `lop`.
- Leave chargers in Basic/default mode. Start is `frc=2`, stop is `frc=1`. Neutral (`frc=0`) is never used: in Basic/default it keeps charging.
- Do not also run the old YAML surplus or charge automations; they would fight this.

## Install

Requirements: Home Assistant 2026.10 or newer, the MQTT integration able to publish to `go-eCharger/<serial>/<key>/set`, chargers with MQTT writes allowed (`mcr=false`), load balancing on (`loe=true`), group fuse 50 A.

- **HACS:** ⋮ → Custom repositories → `https://github.com/kkhalme/kotiakku_goe_direct` (Integration) → download **Kotiakku go-e Direct** → restart.
- **Manual:** copy `custom_components/kotiakku_goe_direct` to `<config>/custom_components/` → restart.
- **Git:** clone the repo elsewhere under `<config>` and symlink `custom_components/kotiakku_goe_direct` into `<config>/custom_components/`.

Then **Settings → Devices & services → Add integration → Kotiakku go-e Direct**.

### Upgrading

**2.0.0** renames these entities by itself and keeps their value, history and customisations. An entity id you changed by hand stays. Update your own automations, scripts and dashboards:

| Old | New |
| --- | --- |
| `sensor.kotiakku_goe_direct_window` | `sensor.kotiakku_goe_direct_cheap_window` |
| `binary_sensor.kotiakku_goe_direct_window_active` | `binary_sensor.kotiakku_goe_direct_cheap_window_active` |
| `number.kotiakku_goe_direct_window_min_h` | `number.kotiakku_goe_direct_cheap_window_min_h` |
| `number.kotiakku_goe_direct_window_max_h` | `number.kotiakku_goe_direct_cheap_window_max_h` |

## Configuration

Two pages (also under **Configure**). The first:

- **Spot-price sensor** with `raw_today` / `raw_tomorrow` (HACS Nordpool).
- **Kotiakku SoC, solar power, house power** (house includes the EV).
- **go-e Controller Car-power mean**, used as the EV term only when no charger `nrg` trace exists. Never written to.
- **Solar forecast today / tomorrow** (optional). The daily state is kWh for Enough solar. Solcast `detailedForecast` supplies half-hour power in kW for the off-sun mask. Without that series, the day's kWh is spread by sun elevation.
- **Charger serials 1–4**: the MQTT path `go-eCharger/<serial>`, not an entity id. Charger 1 is required.

The second, **Cars**, is optional and used only for *Car SoC steps* below:

- **Charger zones**: the Home Assistant zone of each charger's parking spot.
- Per car (up to two): **state of charge** sensor, **location** `device_tracker`, **cable connected** `binary_sensor`, and its **SoC steps**. With TeslaMate MQTT those are `battery_level`, a tracker on `location`, and `plugged_in`.
- Saving only step changes applies them at once. Any other change reloads the integration.

Power units come from each sensor's `unit_of_measurement` (W or kW). A sensor without a unit is read as W and logged once.

Car state and charging power come straight from each charger's MQTT topics (`car`, `nrg`). Check that they are retained: `mosquitto_sub -v -t 'go-eCharger/+/car'` should print a value immediately.

## Entities

All on the **Kotiakku go-e Direct** device.

Per charger (`<serial>`):

- `select.kotiakku_goe_direct_policy_<serial>`: **SolarPriority**, **SolarAndGrid**, **DailyTrip**, **Force on**, **Force off** (default).
- `number.kotiakku_goe_direct_priority_<serial>`: leftover order, 1 is highest; ties go to the earlier charger slot.
- `switch.kotiakku_goe_direct_until_unplug_<serial>`: Force On Until Unplug, 22 kW until that car unplugs.
- `switch.kotiakku_goe_direct_after_charge_complete_keep_enable_<serial>` (default on) and `switch.kotiakku_goe_direct_after_charge_complete_keep_<serial>`: see *Keep* below.
- `todo.kotiakku_goe_direct_deadline_charges_<serial>`: the charger's deadlines, see *Deadline charge*. `button.kotiakku_goe_direct_deadline_charge_add_next_morning_<serial>` adds the next *daily trip charge before hour*, `button.kotiakku_goe_direct_deadline_charge_remove_all_<serial>` empties the list.
- `sensor.kotiakku_goe_direct_role_<serial>`: `full`, `keep`, `surplus` or `off`, with the command, car, nrg, share, hold deadlines, `priced_out`, `parked_car`, `car_soc`, `max_price`, `wait_for_window`, `deadline_charge_by` (the next deadline) and `deadline_charge_status` as attributes. `windows` lists the running and upcoming windows this charger's policy will charge at 22 kW under current conditions (`start`, `end`, `avg`, `trip` for a DailyTrip trip window, and `deadline_charge` for a deadline window). SolarAndGrid has the cheap windows, and DailyTrip also has its trip windows. SolarPriority has the cheap windows only while solar is not enough, so the list empties or refills when Enough solar flips. Force on and Force off have none. Force On Until Unplug does not change the list. A car's SoC step changes the list, see *Car SoC steps*. Deadline windows are added under all three surplus policies.

Shared (windows and priced-out spans here follow the shared price knobs, not a car's SoC step):

- `sensor.kotiakku_goe_direct_cheap_window`: start of the running or next cheap window, or of the last one when all have ended (`end` and `avg` are its own); `windows` (the cheap windows), `trip_windows` (DailyTrip only), `blocked`, `reason`, `tomorrow_ok`, `source_entity` attributes. `binary_sensor.kotiakku_goe_direct_cheap_window_active` is on inside a cheap window.
- `binary_sensor.kotiakku_goe_direct_solar_enough`: SolarPriority skips 22 kW; attributes `gating_day`, `gating_kwh`, `today_kwh`, `tomorrow_kwh`, `usable_end`.
- `sensor.kotiakku_goe_direct_available_surplus`: surplus from the latest Kotiakku average still free for surplus chargers (W).
- `binary_sensor.kotiakku_goe_direct_surplus_priced_out`: on while the spot slot is above the surplus charging price ceiling; attributes `ceiling`, `until`, `avg`, `spans` (upcoming priced-out spans).
- Numbers (defaults): cheap window min / max 2 / 5 h, electricity price ceiling 0.2, window price flex percentage 20 % / 0.02 €, daily trip charge after hour 17 h, daily trip charge before hour 7 h, daily trip price flex percentage 5 % / 0.03 €, deadline charge min / max 4 / 6 h, deadline charge price ceiling 0.30, charge min slice 1 h, charge min pause saving percentage 2 %, SoC on 92 %, SoC hysteresis 2 %, surplus start 2000 W, surplus charging price ceiling 0.25, hold 15 min, per-charger amp cap 32 A, max 1-phase amp 32 A, group lot 50 A, enough solar 40 kWh, Off-Sun PV Power Below 1 kW, keep amp 6 A.
- Selects: keep phase (3-phase), surplus preferred start phase (1-phase).

## Behaviour

### Charger roles

Each charger has one role, first match wins:

1. **full** (`psm=2`, `amp` at the *per-charger amp cap*, `lot=50`, `frc=2`; 22 kW at the default 32 A, which is what 22 kW means below): Force On Until Unplug, **Force on**, **SolarAndGrid** or **DailyTrip** inside a cheap window, **DailyTrip** inside its trip window, **SolarPriority** inside a cheap window when solar is not enough, or any of those three inside a deadline window.
2. **keep** (`psm`/`amp` from the keep knobs, never above the per-charger amp cap, `lot=50`, `frc=2`): the keep switch is on.
3. **surplus**: **SolarPriority**, **SolarAndGrid** or **DailyTrip** outside full power.
4. **off** (`frc=1`): everything else, including **Force off**.

### Charge windows

- Price slots are today's and (after ~14:00) tomorrow's curve. A slot is removed when the forecast power overlapping it, in kW, is at or above *Off-Sun PV Power Below*. Solcast `detailedForecast` (`pv_estimate`) is that power for each half hour. A missing series spreads the day's kWh by sun elevation and uses the same comparison. A day without a forecast is not blocked, and 0 blocks nothing. `blocked` is those ranges for the chart.
- **Planning**: the cheapest price slots that add up to the min, split into several windows where that is clearly cheaper. Each window is at least *charge min slice* (1 h) of consecutive slots and may start at any slot edge. There are three kinds: the cheap windows, DailyTrip's trip windows and deadline charges. All are planned this way, each with its own min, max and price ceiling.
- **Slice**: a larger one gives fewer, longer windows. At *cheap window min* (2 h) or more, a cheap-window charge is one unbroken window of at least the slice. At or above the max it counts as the max. When less time than the slice is left before a deadline, all of it is one window. An affordable stretch shorter than the slice is not used, so a large slice means less charge on dear nights. For a car that does not start again after a pause, set it to the largest min (4 h with the defaults).
- **Pauses**: each pause must make the charge at least *charge min pause saving percentage* (2 %) cheaper than the plan with the fewest pauses. That is about what reheating the battery after a pause takes in freezing weather. 0 pauses for any saving. A pause in the cheap windows never passes noon, so one charge is not spread over two nights.
- **Price ceiling**: every stretch of the slice must average at or under the ceiling, so a short spike does not break a cheap hour, but cheap hours do not pay for a dear one. When less than the min fits, it charges what fits. When nothing fits, there is no window.
- **Growth**: the windows then grow one neighbouring slot at a time, up to the max in total (with hourly prices, the last slot needed for the min or the slice may pass it). Each added slot must be under the price ceiling and under the flex ceiling: the average of the slots chosen first plus the looser of flex % and flex €. Slots beyond such a wall are not entered. The cheap windows take the cheapest neighbour first. Before a deadline, slots after the last window come first, because those cost nothing when the car is already full.
- **Cheap windows** use *cheap window min* / *max* and *electricity price ceiling* over the whole price epoch below.
- **Daily trip flex** moves the cheap windows of every policy, not only DailyTrip's: the cheapest plan that ends by the local deadline (*daily trip charge before hour*) is used when it has as many hours and its average is within the looser of the daily-trip % and €/kWh (defaults 5 % and 0.03 €) of the cheapest plan. The deadline is 07:00 on the second day when Nordpool `tomorrow_valid` is set, and 07:00 this morning when it is not, so a window kept for this morning stays after midnight. Prices that spill past midnight do not publish the next day. Both at 0 keeps the cheapest plan.
- If tomorrow's prices are in, a second charge is planned from tomorrow's slots (its growth may reach back into this evening) when no window overlaps local today 22:00 through the end of tomorrow, or when less than *cheap window min* of the charge was still ahead when the prices arrived.
- **DailyTrip** plans *cheap window min* hours before each deadline, or the whole trip range when it is shorter, as far as the electricity price ceiling allows. The trip range runs from the last *daily trip charge after hour* before the deadline above, so the evening before with 17 → 7, the same morning with 1 → 7, and a whole day when both are equal. It starts no earlier than when this price epoch was first seen. When the cheap windows give less than *cheap window min* inside the range, an afternoon window before 17:00 for example, trip windows are added: the cheapest *cheap window min* hours inside the range, with the same max and ceiling as the cheap windows. They never leave the range and are usually dearer than the cheap windows. Only DailyTrip chargers use them. A trip charge that had started when a new epoch arrived is kept until it ends. DailyTrip otherwise behaves as SolarAndGrid: Enough solar does not skip its windows, because tomorrow's sun comes after the trip.
- The plan depends on prices, when they arrived, forecasts and knobs, not on the clock: a window that has ended stays the plan until the inputs change.
- The search is a two-day price epoch: today + tomorrow once `tomorrow_valid` is set, otherwise yesterday + today from the stored cache. Midnight therefore does not drop a window that crosses midnight. When a new epoch arrives, a window that was already running is kept until it ends; one that had not started is dropped. Published prices are cached, so losing the price sensor later changes no plan. A charge split by a pause counts as one: when its first window had started, the later ones are kept too. `sensor.kotiakku_goe_direct_spot_price_history` exposes that cache (yesterday's average as the state).
- **Enough solar**: the gating day is today until tomorrow's prices are in and today's last period at or above *Off-Sun PV Power Below* has ended (any production when the limit is 0); then tomorrow. Enough means that day's forecast kWh is at least *enough solar*; 0 means never enough.

### Deadline charge

For a morning that needs a long charge. Each charger has its own list of deadlines, and each one is used once: it leaves the list when it has passed.

- **Adding**: press the button for the next morning, or add an item to the to-do list. A due date and time is that moment, a date alone means that day at *daily trip charge before hour*, and no due date means the next morning. A past deadline is refused. The same deadline is listed once.
- **Moving**: change an item's due time. A charge under way goes on when the deadline moves later or the planned windows still fit. Otherwise the full charge is planned again in the time left.
- **Removing**: delete or tick an item, or press the remove-all button.
- **Windows**: planned as in *Charge windows* with *deadline charge min* / *max* (4 / 6 h) and *deadline charge price ceiling*, at 22 kW. *Electricity price ceiling* and a car's SoC step do not apply, and neither do *Enough solar* and the off-sun mask.
- **Waiting for prices**: nothing is planned until prices are published all the way to the deadline (`tomorrow_valid` for a deadline tomorrow), so an evening is not used up before the night's prices are known. Without prices it does not charge.
- **Range**: from the last *daily trip charge after hour* that leaves the minimum (or the min slice, when longer) before the deadline, and never before the request, the arrival of the car or the arrival of the prices. A replugged car gets a new plan for the time left.
- **Policies**: SolarPriority, SolarAndGrid and DailyTrip. The policy's own cheap and trip windows still run, and it applies as usual between and after the deadline windows. **Force off** stays off.
- `deadline_charge_status` is about the next deadline: `waiting_for_prices`, `planned`, `partial` (less than the minimum fits), `no_window` or `force_off`.

### Car SoC steps

Each car has its own list of steps. A step applies from its SoC up to the next step and has:

- **From SoC** (%).
- **Max price**: stands in for *electricity price ceiling* in this charger's windows, their growth and its trip windows. Like that ceiling it limits the average of each slice, so a single slot can cost more; without *wait for window* it limits every slot. A price that never occurs, such as -1, leaves only surplus.
- **Wait for window** (default on): on charges in the cheap windows (and trip windows, see *Raised step*) under the max price. Off charges at 22 kW in every slot at or under it, whatever the windows, *Enough solar* and the off-sun mask say. A slot without a price does not start it.

For example 0 % → 0.30, 30 % → 0.20, 80 % → -1.

- **Which car**: a car is matched when the charger has a car plugged in, the tracked car is in that charger's zone (`in_zones` of its tracker) and its own cable is connected. It stays matched until the charger or the car reports unplugged, so location drift, a sensor gap or a restart does not change it. Two plugged-in cars in one zone match nothing.
- **Guests**: a car that is not matched follows the shared knobs, also when a tracked car stands unplugged in the same zone. The same goes for a car below its first step or without a known SoC.
- **Raised step** (max price above *electricity price ceiling*): follows DailyTrip rules under any of the three surplus policies. A dearer window before the next deadline is used instead of waiting for a cheaper day, and *Enough solar* does not skip it.
- **Step changes**: a rising SoC moves to the next step at once and stops a window that is too dear for it. From a no-wait step to a waiting one, 22 kW stops unless the new step has a window right then, even when the current price is under its max; leftover can carry on. The SoC counts as fallen only after 2 percentage points.
- **Leftover order**: highest max price first, then the priority number. An unplugged charger never goes first because of its price.
- **Surplus price ceiling**: the higher of the shared one and the step's max price, so a car that may buy at 0.30 is not refused leftover at 0.28.
- Force on, Force off, Force On Until Unplug and keep do not follow steps. Two cars at 22 kW share the group fuse as go-e balances it.

### Leftover surplus

- Kotiakku solar, house, and SoC are 5-minute trailing averages. Surplus is the solar average minus the household base. Base is the house average minus the charger draw averaged over those same 5 minutes; the window ends at the house sensor's `last_reported`. Keep chargers' `nrg` is then subtracted.
- That draw is the stepwise mean of go-e `nrg`. Each `nrg` update is stored (about 10 minutes, plus the last older point) and does not move `amp`. One charger's update keeps the others' last known watts. The Controller mean is used only when no `nrg` has been seen. A trace that does not reach the start of the window leaves the last base in place.
- A closed pair (`house >= ev`) sets base to `house − ev`. The meter omits the car only when that draw was steady across the window (max and min within `max(1000, ev/5)`) and house is still below `ev − max(1000, ev/5)`; then base is the house average. Any other gap keeps the last base, and a new solar average still moves surplus by the same amount. SoC does not recompute surplus. Solar and house edges within about 15 s are one publication. Kotiakku data older than 20 minutes (`last_reported`) or unusable counts as unusable.
- A charger starts when data is usable, its share is at least the start leftover (2000 W), and SoC is at least 92 % (or another charger is already on surplus). It keeps running at 1380 W (6 A) or more.
- Chargers are served in priority order, after any car SoC step (see above). Each gets everything still unallocated, then reserves what it was just offered, so the next charger only gets what the higher one cannot use. During a 1-to-3 phase hold it reserves what it will take after the switch. A charger that stays clearly below an offer that has been unchanged for 90 s is car-limited and reserves only its `nrg`. A charger that was turned on but is not taking (`nrg` < 100 W) reserves its offer for 120 s, then yields. Idle Complete (car Complete, `nrg` < 400 W) is skipped unless keep was cut.
- While a higher-priority charger is on, a lower one that is not already taking starts only when two Kotiakku reports in a row leave it at least the start leftover. One report where the lagging house value misses a fresh EV ramp cannot start it.
- **Low hold**: a running charger whose share drops below 1380 W, SoC below 90 %, or unusable data keeps 6 A on its current phase for the hold minutes and then stops. Only a share at the start leftover cancels the hold.
- **Phase**: 3-phase stays while the share holds 6 A on three phases; 1-phase stays until 3-phase would deliver more watts (1-phase amp capped at max 1-phase amp). A first start uses the preferred start phase when both fit. Any phase change waits the hold minutes in both directions (CCS cannot switch phases in-session), while `amp` keeps tracking the share. A charger coming from 22 kW or keep is not a first start.
- **Surplus charging price ceiling**: while the spot slot (15 min, native cadence, no averaging) is above the ceiling, surplus chargers are off (`frc=1`) so the house exports the leftover. They stop at the slot edge without the low hold and start again at the first slot at or under the ceiling under the normal start rules. A slot without a price never stops surplus. Full and keep are unaffected. The stop cuts keep like any HA stop, so a go-e Complete after it does not auto-arm keep. Set the ceiling to 5 to disable.
- `lot` is always the group fuse cap; surplus energy is each charger's `amp`. A leftover-sized `lot` lets go-e load balancing clip the car.

### Keep (after charge complete)

- Auto-on after 60 s of idle Complete when keep enable is on, the policy is not Force off, the charger is not a *steal victim* (another surplus charger with better priority is taking while surplus runs) and keep is not *cut*.
- *Cut* happens when HA stops charging while the car is Charging, WaitCar or Error, or when keep is switched off by hand while plugged. It clears when HA allows charging again before Complete, or on unplug. A cut charger is still offered leftover, so a car that raises its charge limit can leave Complete.
- Keep (and Force On Until Unplug) turn off when that car unplugs. go-e's Complete also appears after a forced stop, which is why cut and steal-victim exist.

### MQTT

- Every trigger waits 2 s for more triggers, then decides all chargers at once.
- A command is skipped when live go-e state already matches. When a known live value contradicts it (for example `frc=1` after an on), it is retried after 30 s; when values are just unknown, it is re-sent at most every 15 minutes.
- On: `fup=false`, `psm`, `lot`, `amp`, `frc=2`. Off: `frc=1`, `fup=false`.

## Smoke checks

| Situation | Expect |
| --- | --- |
| Both policies Force off, leftover 8 kW | `frc=1` on both |
| SolarPriority, car unplugged, leftover 6 kW, first start | `psm=1`, `amp=26`, `frc=2` (preferred 1-phase) |
| Running 1-phase, leftover rises to 8 kW | `psm=1`, `amp=32` for 15 min, then `psm=2`, `amp=11` |
| Running 3-phase, leftover drops to 3 kW | `psm=2`, `amp=6` for 15 min, then `psm=1`, `amp=13` |
| Leftover collapses below 1380 W | 6 A for 15 min, then `frc=1` |
| High priority car-limited at 10 kW of 12 kW (offered 17 A 3-phase) | Second charger gets 2 kW (`psm=1`, `amp=8`) on the second report |
| High priority taking its whole offer, leftover rises 2.5 kW | High's `amp` rises; second stays off |
| Cheap window ends at 3-phase, leftover 6 kW | Surplus continues on 3-phase (`amp=8`), no phase switch |
| SolarPriority window, enough solar | No 22 kW; surplus may run |
| DailyTrip, tonight 0.10, tomorrow night 0.04 (charge after 17 h, before 7 h) | Window tomorrow night, plus a trip window tonight at 22 kW |
| DailyTrip, tonight 0.22, tomorrow night 0.04, price ceiling 0.20 | Window tomorrow night only; no trip window |
| DailyTrip, cheap window 14:00–16:00 and tomorrow night (charge after 17 h) | Both windows, plus a trip window between 17:00 and 07:00 |
| SolarAndGrid, tonight 0.24, tomorrow night 0.15, car at 10 % with a step 0 % → 0.30 | 22 kW tonight until its next step |
| Same night, guest car plugged in beside that car | Window tomorrow night only |
| Car at 85 % with a step 80 % → -1, spot 0.02 | No 22 kW; surplus may run |
| Deadline tomorrow 07:00 added at 10:00 | `waiting_for_prices`, no deadline window until tomorrow's prices are in |
| Same, prices in: 0.25 at 22:45–00:15 and 01:45–04:15, else 0.31 | 22 kW in those two windows only |
| Same, Force off | `force_off`, `frc=1` |
| Car Complete, `nrg` 0 | Not offered leftover; keep after 60 s |
| Surplus running, next slot's spot 0.30 (ceiling 0.25) | `frc=1` at the slot edge, no 6 A hold; back on at the first slot at or under 0.25 |

## Tests

```bash
pip install -r requirements_test.txt
pytest
```

The core (`core/planner.py`, `core/engine.py`, `core/cars.py`, `core/deadline_charge.py`) has no Home Assistant imports, so the tests, including 48 h Finnish year-round simulations, run without Home Assistant.

The same tests run on every pull request, with Home Assistant's and HACS's validation.

## Releases

The version is in `custom_components/kotiakku_goe_direct/manifest.json`. When a change to it reaches `main` and the tests and Home Assistant's validation pass, the release `v<version>` is published with notes from the merged pull requests, and HACS offers it as an update. Other merges wait for the next version.

- **Major** (3.0.0): automations, dashboards or settings must be changed. Describe it under *Upgrading*.
- **Minor** (2.1.0): a new feature or different behaviour.
- **Patch** (2.0.1): a fix.

## Graphs

`homeassistant/dashboards/kotiakku_goe_direct_48h.yaml` is a 48 h spot / window / leftover dashboard (needs HACS apexcharts-card). Edit the leftover sensor ids and the fake serials `111111` / `222222`.
