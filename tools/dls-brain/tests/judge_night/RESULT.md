STATUS: BLOCKED

## Blockers

1. **Missing replay CSV fixture (`tools/dls-brain/tests/judge_night/fixtures/greatroom-presence-replay.csv`)**:
   - Required by `NEON-BRIEF.md` item 3 and used by J3 (replay sub-parts), J5, J7, J8, and J15.
   - Commit `a272ed6` ("Neon judge brief, replay fixture and frozen legacy reference for night-rewrite J1-J16") committed `NEON-BRIEF.md` and `legacy_ref/dls_presence_current.py` only; `fixtures/greatroom-presence-replay.csv` is absent from the repository.
   - Per the brief's rule ("No placeholder data and no invented numbers: every replay span comes from the CSV"), no fake CSV or invented timestamps were created. All five replay tests load `fixtures/greatroom-presence-replay.csv` at runtime and fail with an explicit missing-fixture message until the real CSV is placed there.
2. **Missing DLS 2 Python dependencies (`astral`, `tzdata`) in the local environment**:
   - `tools/dls-brain/requirements.txt` pins `astral==3.2`, `pytest==9.2.0`, `PyYAML==6.0.4`, and `tzdata==2026.6`.
   - This checkout has no `.venv`, the available system Python (`3.15.1`) has `pytest` and `PyYAML` but neither `astral` nor `tzdata`, and network access is disallowed.
   - Consequently, `dls2` consumer cases cannot import `dls.config` / `dls.brain` on this machine until run inside a venv with `tools/dls-brain/requirements.txt` installed. (A local `pytest.ini` was placed in `tools/dls-brain/tests/judge_night/` so `python -m pytest tools/dls-brain/tests/judge_night -q` collects cleanly without failing on parent `tools/dls-brain/tests/conftest.py`'s eager `dls.config` import and without inheriting its `_link_sends_a_on_after_auth` autouse monkeypatch.)

---

## Deliverables Created

All files live under `tools/dls-brain/tests/judge_night/` (nothing outside was modified):

- `INTERFACE.md`: complete public contract for `dls.presence_core`, legacy `dls_presence.py`, and DLS 2 (`dls2rt.adapter`, `dls.config`, `dls.occupancy`, `dls.brain`, `dls.state`), plus CSV schema and fixture hooks.
- `pytest.ini`: isolates `tests/judge_night` as a standalone pytest rootdir.
- `conftest.py`: parametrized `target` (`core`, `legacy`, `dls2`), `consumer` (`legacy`, `dls2`), `rig_factory`, and `j13_golden` fixtures.
- `judge_night_harness.py`: injected-clock rigs (`CoreRig`, `LegacyRig`, `Dls2Rig`), fake `aioesphomeapi` (`APIClient` + binary/sensor/button/number entities), CSV replay loader and ground-truth edge extractor, and v3 house config builder.
- `test_judge_night.py`: J1–J16 (16 test functions, 42 parametrized cases total).
- `make_j13_golden.py` and `fixtures/j13_golden.json`: golden Laundry outputs generated from frozen `legacy_ref/dls_presence_current.py` (VERSION `2.0.1`).
- `RESULT.md`: this report.

---

## Pytest Command & Collection Check

Command:
```
python -m pytest tools/dls-brain/tests/judge_night -v --tb=line -p no:cacheprovider
```

Collection: **42 items collected** (16 test functions J1–J16; J1–J12 parametrized over `core`, `legacy`, `dls2`; J13–J14 over `legacy`, `dls2`; J15 parity across all three; J16 on `dls2`).

---

## Results on Current Tree (41 failed, 1 passed)

Harness fallbacks recorded on current tree:
- `legacy load_rooms did not accept v3 class/presence schema; fell back to legacy RoomCfg`
- `legacy EsphomeWatcher has no clock= kwarg; constructed without clock`

| Test | `core` | `legacy` | `dls2` |
|---|---|---|---|
| J1 `test_j01_night_pir_on_2s` | FAIL — `dls.presence_core` not importable | FAIL (behavioural) — PIR rise at 02:00 emits no `OCC LivingRoom 1` | FAIL (env) — missing `astral` |
| J2 `test_j02_day_pir_on_2s` | FAIL — `dls.presence_core` not importable | FAIL (behavioural) — PIR rise at 15:00 emits no `OCC LivingRoom 1` | FAIL (env) — missing `astral` |
| J3 `test_j03_radar_static_never_on` | FAIL — `dls.presence_core` not importable | FAIL (behavioural) — vacant room turned on at 00:00 without PIR (replay sub-parts also blocked on missing CSV) | FAIL (env) — missing `astral` |
| J4 `test_j04_napper_presence_holds_hours` | FAIL — `dls.presence_core` not importable | FAIL (behavioural) — published `src` is `'esp'` instead of `'presence'` (also trips stuck at 240 min) | FAIL (env) — missing `astral` |
| J5 `test_j05_bedroom_replay_follows_sensor` | FAIL (blocked) — missing replay CSV | FAIL (blocked) — missing replay CSV | FAIL (blocked) — missing replay CSV |
| J6 `test_j06_release_when_both_false` | FAIL — `dls.presence_core` not importable | FAIL (behavioural) — published `src` is `'esp'` instead of `'presence'` (and emits `'clear'` not `'vacant'`, re-triggers on occupancy without PIR) | FAIL (env) — missing `astral` |
| J7 `test_j07_pir_only_cat_burst` | FAIL (blocked) — missing replay CSV | FAIL (blocked) — missing replay CSV | FAIL (blocked) — missing replay CSV |
| J8 `test_j08_ghost_after_real_period_stays_lit` | FAIL (blocked) — missing replay CSV | FAIL (blocked) — missing replay CSV | FAIL (blocked) — missing replay CSV |
| J9 `test_j09_reconnect_latched_ghost_no_on` | FAIL — `dls.presence_core` not importable | FAIL (behavioural) — reconnect with latched ghost (`occupancy=True, motion=False`) turned vacant room on | FAIL (env) — missing `astral` |
| J10 `test_j10_link_drop_while_lit` | FAIL — `dls.presence_core` not importable | FAIL (behavioural) — published `src` stayed `'esp'` instead of `'link_down'` (and old `SRC_UNKNOWN_SEC=180` drops at 3 min) | FAIL (env) — missing `astral` |
| J11 `test_j11_link_down_vacant_and_missing_entity` | FAIL — `dls.presence_core` not importable | FAIL (behavioural) — no `presence_sensor_down` alert raised for `bar_epp` | FAIL (env) — missing `astral` |
| J12 `test_j12_dst_and_midnight` | FAIL — `dls.presence_core` not importable | FAIL (behavioural) — lit room dropped across DST fall-back (old 10 min night stuck rule tripped) | FAIL (env) — missing `astral` |
| J13 `test_j13_laundry_unchanged` | n/a (laundry out of core scope) | **PASS** (expected on current tree — identical to `fixtures/j13_golden.json` from `legacy_ref`) | FAIL (env) — missing `astral` (expected to PASS once `astral`/`tzdata` are installed) |
| J14 `test_j14_removed_keys_rejected` | n/a (config loaders) | FAIL (behavioural) — `load_rooms` silently accepted `night.stuckOnMin`, `restoreHoldSec`, `nightPir` | FAIL (env) — missing `astral` |
| J15 `test_j15_dls1_dls2_parity` | — | FAIL (blocked) — missing replay CSV (single parity test) | — |
| J16 `test_j16_dls2_restart_keeps_lit` | — | — | FAIL (env) — missing `astral` |

Note on J13: J13 is the one test expected to PASS on the current tree (spec section 5, `NEON-BRIEF.md` item 4). `test_j13_laundry_unchanged[legacy]` passes identically against `fixtures/j13_golden.json` on the current tree. `test_j13_laundry_unchanged[dls2]` will likewise pass once `astral` and `tzdata` are available.

---

## Spec Clarifications & Interface Choices Made

1. **`PresenceCore` constructor & method signatures (spec 3.1)**:
   - Spec names `on_binary(sensor, entity, value, t)`, `on_link(sensor, up, t)`, `tick(t)`, `RoomVerdict(occupied, reason)`, and `edges`, but leaves exact class/dataclass names open.
   - Chosen simplest contract in `INTERFACE.md`: `SensorSpec`, `RoomSpec`, `RoomVerdict`, `Edge`, `PresenceCore(rooms, sensors, *, initial_lit=None, log=None)`; `on_binary`/`on_link`/`tick` return `list[Edge]` matching `core.edges`; `on_link` accepts optional `entities: set[str] | None` for connect-time capability checks; `verdict(room)`, `verdicts()`, `alerts`, `is_lit(room)` are read-only views.
2. **Initial states on connect / reconnect (spec 4.1, 4.3, J9)**:
   - On startup and every `on_link(sensor, True, t)`, each entity's previous state resets to *unseen* (not `False`). The first `on_binary` for an entity after connect sets the baseline and never emits an `on` edge (even if `True`). If the room is already lit (reconnect while lit or `initial_lit`), hold/release resumes once fresh states arrive (holding as `unknown` while any declared entity is still unseen/None, releasing only once all declared entities are known `False`).
3. **Legacy `OCC` off-delay boundary (spec 4.2, 7.1, J6)**:
   - In DLS 1, the Control4 Lua driver owns the room off-delay timer; `dls_presence.py` publishes `OCC <roomKey> 0 vacant <token>` immediately on core `release` (and `OCC <roomKey> 1 pir <token>` immediately if PIR rises again). DLS 2 runs its own `clearing` off delay (`off_delay` / `off_delay_night`) before turning lights off, verified in J6 and J7.
4. **Legacy degraded-vacant timing on link drop while lit (spec 4.3, J10)**:
   - Spec 4.3 states: "not released in under 3 min (`UNKNOWN_DEGRADED_SEC`), degraded-vacant after 2 h (`DEGRADED_VACANT_AFTER`)", and J10 requires holding occupied across a 10 min link drop (`reason == "link_down"`). The current `legacy_ref` drops at 3 min (`SRC_UNKNOWN_SEC = 180`). `INTERFACE.md` and J10 require both consumers to hold occupied across the 10 min drop and degrade to vacant after 2 h (`7200 s`).
5. **Legacy `load_rooms` error semantics for removed keys (spec 3.4, J14)**:
   - Current `load_rooms` logs and ignores invalid keys. Spec 3.4 requires the loader to fail with an error naming each removed key (`night.stuckOnMin`, `restoreHoldSec`, `nightPir`). `INTERFACE.md` specifies raising `ValueError` (or a subclass).
6. **DLS 2 published `OccupancyEvent` and `SensorAdapter` unknown/entities hooks (spec 7.2, 9.0)**:
   - Defined `dls.occupancy.OccupancyEvent(time, room_id, state, reason, edge)` exposed via append-only `brain.occupancy_events`, and `SensorAdapter.on_entities(host, binary_ids, lux_ids)` (already called by `EsphomeWatcher`) so tests assert only published outputs and never read private state.
7. **DLS 2 `bedroom_epp` room mapping for J5 / J15 (spec 3.3, 10)**:
   - Until `bedroom_epp` is mapped in production `house.yaml`, J5 and J15 configure `upstairs` in memory as `source: sensor, sensors: [bedroom_epp]` (with `off_delay: 10m`, `off_delay_night: 3m`) to exercise the bedroom replay through DLS 2.

---

## Spec Questions (Nothing Weakened)

- **J10 legacy fault timing vs current `SRC_UNKNOWN_SEC = 180`**: Spec 4.3 and J10 both say "consumer degraded timings as today" AND require holding occupied for a 10 min link drop ("not released in under 3 min (`UNKNOWN_DEGRADED_SEC`), degraded-vacant after 2 h (`DEGRADED_VACANT_AFTER`)"). Today's legacy poller drops at 3 min (`SRC_UNKNOWN_SEC = 180`), while DLS 2 holds until 2 h (`DEGRADED_VACANT_AFTER = 7200`). J10 enforces the 10 min hold and 2 h degraded-vacant on both consumers as written in spec 4.3 / J10; confirm whether legacy should indeed align with DLS 2's 2 h degraded-vacant window.
- **J3 latched-static night span**: Because `fixtures/greatroom-presence-replay.csv` is missing, J3 locates the longest night span (23:00–07:00) on `bar` with latched `occupancy`/`static_presence` and no PIR programmatically from the CSV once present. Once the CSV is added, verify this selects the intended span and confirm exact CSV timestamp/value formatting.

---

## Untested / Pending Once Blockers Clear

1. Inspect `fixtures/greatroom-presence-replay.csv` once committed, verify CSV timestamp/value parsing and exact J3/J5/J7/J8/J15 spans, and confirm J3 (replay), J5, J7, J8, J15 fail for behavioural reasons on the current tree.
2. Run the full suite in a Python environment with `tools/dls-brain/requirements.txt` (`astral`, `tzdata`, `PyYAML`, `pytest`) installed to confirm all `dls2` consumer tests fail for behavioural reasons on the current tree (except J13 passing).
