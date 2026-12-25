STATUS: judge 235/235, suite 275 passed 0 failed 0 xfail

Fix round for the 7 strict-xfail regressions of `night-v42-MIGRATION.md`. Product code only (`dls/brain.py`, `dls/occupancy.py`). The only test edit is the removal of the 7 `xfail` markers. `tools/check_public.py`: 0 findings. Suite = `tests` without `judge_night` (268 + 7); judge = `tests/judge_night`.

## 1. Restart during a robot run (F13; S6 december_workday seed 56)
Root cause: startup from real state (`Occupancy._settle_room`) turned any room without sensor presence from `robot` to `vacant`. The brain then queued the unlit-at-start vacancy fade (`_fade_off_unlit`), so Laundry got a SET 0 while the robot was still in the room.
Fix: `_settle_room` keeps `robot` occupancy when the room has a robot and the saved `robot_present` is true (the robot state is not a lit flag). `_fade_off_unlit` does nothing for such a room.

## 2. Restart in a held off delay clears the saved Dinner scene (S6 seed 29)
Root cause: the same `_settle_room` ran `clear_room_overrides` for every unlit room at start. The scene hold was lost, so the next PIR sent walk-in and drift over the scene.
Fix: at a real start (`start_room`) a room whose lights are on keeps its scene and hand holds. The return from fallback (`resume_room`) still clears them (startup rule 4.4; judge J11 depends on it).

## 3. Drift in the startup grace (`test_upstairs_restart_holds_until_fallback`, 3 cases)
Root cause: a lit room whose sensors are all down stayed `people` (`link_down`) and the steady-state block in `_step_sensor_room_edges` kept drifting it.
Fix: while every sensor of the room is down (core `room_down_since` set), that block returns early; nothing changes the lit room's lights during the 3 min grace (OR8, 4.4).
Side effect handled: `_enter_fallback` used to send a jump to the target (`home_away_edge`) for a room already `people`. It now does nothing for such a room and the assumed-room drift carries on stepwise. This keeps `test_scenario_december_workday` (restart at 17:40 inside the Upstairs drift) at the same command count and values.

## 4. First fallback wake fade step one second late (`test_december_wake_fade_starts_on_away_edge`)
Root cause: in `Brain.step`, rooms in fallback were stepped before `update_house_presence`, so they saw the Away edge (07:35:00) one tick later (07:35:01). Assumed rooms already ran after it.
Fix: fallback rooms are collected in the sensor-room loop and stepped right after the house update (`_step_sensor_room(..., deferred_fallback=...)`). The fade now starts on the edge.

## Checks
- 7 target tests: pass without markers (3 grace cases, wake edge, F13, S6 29, S6 56).
- Judge `tests/judge_night`: 235 passed (one run caught a J11 break from a too wide fix to 2; narrowed as described).
- Full brain suite: 275 passed in 16 min 43 s.
- Not run: GitHub Actions, presence service suite (no change to it), no hardware.
