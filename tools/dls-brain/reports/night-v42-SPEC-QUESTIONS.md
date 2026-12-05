# Spec questions: presence night rewrite v4.2 (build)

Points where `docs/presence-night-rewrite-spec.md` (v4.2) or `tools/dls-brain/tests/judge_night/INTERFACE.md` left a choice open. In each case I took the safer behaviour (never turn on a light that nothing asked for). Please confirm or overrule.

## Start-up and return

1. **When a room starts.** A sensor room starts (4.3) once the first SNAP is in and every declared entity of its sensors has reported, or the sensor is down, with the existing 30 s ceiling. Until then the core records the sensors but emits no edge. A PIR rise that arrives inside that window is held and lights the room at start only if its lights are off. A room whose sensors are all down starts at once, so the 3 min grace begins at the first brain step (J16).
2. **Lights on, all sensors down at start.** The room counts as lit and is held as `link_down`; nothing is switched off during the grace. After the grace it follows its fallback. (The spec only covers lights on with a sensor that answers.)
3. **A sensor between connect and inventory** (`on_up` seen, entity list not yet) counts as down, and its grace clock keeps running. A first state with no inventory makes it up. This keeps a flapping connect from restarting the 3 min.
4. **Return from fallback (4.4).** The start-up rule runs again for the room: lights on and presence continue the lit period with no edge; lights on and no presence get the vacancy fade (or settle at the wake level while a wake session is open); lights off wait for a PIR rise. A held hand override is cleared when the room is judged vacant.
5. **Entering fallback with `hours`.** In hours and effectively Home: lights go to the room target by the `home_away_edge` transition (3 s fade). Outside hours: the vacancy fade. Overrides are cleared. After that the assumed-room rules run each step. Without `hours`: no command of any kind, the saved room state becomes `vacant`, the robot is ignored (J10).
6. **Late start in a wake ramp.** The first wake command comes up at the clock level `round(level * elapsed / ramp)` with a 1 s fade, whenever the known level is 2 or more below it. After the ramp that is the wake level. This also covers a ramp whose steps were missed for another reason.
7. **Quiet start for the wake quiet end.** It is the instant the room became vacant (release time plus off delay), not the time of the step that noticed it. Otherwise a 30 s step grid moves the fade by up to 30 s (J20).

## Faults and alerts

8. **Unknown entity.** A declared entity that reads unknown makes the sensor down and raises `presence_sensor_down{sensor}`. The baselines of its other entity are kept. The first known value after the unknown is a baseline.
9. **Startup alert noise.** `presence_sensor_down` is raised at the first step for a sensor that has not connected (J16 needs it at once). The runtime does not send it outward (Mailrise, Kuma) for the first 30 s, so a restart does not mail a down and a back message for every healthy sensor.
10. **Offline light.** It is sent nothing at all while it reports `-`, including a vacancy off. When it reports a level again it gets the room's current target at once: `return` (30 s fade) when the target is above zero, `vacancy` otherwise. A light with a hand override keeps its override. A light that was unreadable in the first SNAP also counts as returning when it first answers.

## Configuration

11. **Removed keys fail the whole load** with a `ConfigError` that names the key, at the root, in a sensor, a room, a profile, `daylight`, `robot` and a light entry. The spec allowed scoped refusal; refusing the file is stricter and cannot leave a stale key running. A sensor declaration with no class, or a second declaration of the same host, is refused for that sensor and its rooms only, with an alert that names it.
12. **`presence` is removed only as a block** (root, room, profile). On a sensor it is the declared presence entity and stays valid.
13. **Living Room fallback `hours`** is left out of `house.yaml` (port task, 3.3), so until it is copied in a Living Room with all sensors down does nothing automatic.
14. **`outdoor_estimate` thresholds** are not set in `house.yaml` (they come from shadow-mode data). With none set, the Open-Meteo reading is ignored and the sun curve gives the daylight factor. The 6 h age limit applies only when thresholds are set.
15. **Room lux with several sensors.** The first sensor of the room that has a reading. No room has more than one lux sensor today.
16. **`end_fade_raise`** is allowed on a sensor room that has `hours` (it is used in fallback). It was refused on any non-assumed room before.

## Weather, presence service, tests

17. **Open-Meteo fetch.** Every 10 min from the runtime, over `urllib`, only when `outdoor_estimate` is set. The request carries the house latitude and longitude from the loaded location, as OR13 requires. Nothing is fetched in tests.
18. **Presence service.** `dls_presence.py` is now the DLS 2 instance: the DLS 2 runtime always starts (the `DLS2_ENABLE` switch is gone) and a failed start exits. The 5 min Away debounce is DLS 2's, so `AWAY_AFTER_MIN` is gone. `/state` returns the last household reading and the time of the last `/arrival`, no forced-until. `/arrival` answers 503 when DLS 2 is not running.
19. **Old tests.** Tests that cover removed mechanisms are not migrated here (as briefed). Known: `tools/dls-presence/test_dls_presence*.py` (legacy consumer; the CI line that runs `test_dls_presence.py` will fail until they are migrated), `tools/dls-brain/tests/test_scenarios.py`, `tests/test_state_and_reconcile.py`, `tests/test_curves_and_model.py` (expects light 480 disabled), `tests/test_restart_daylight.py`, `tests/test_transitions_and_properties.py` and six cases in `tests/rt` (`track`, motion window, `next_deadline`).
