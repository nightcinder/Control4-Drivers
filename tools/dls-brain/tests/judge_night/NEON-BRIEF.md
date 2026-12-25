# Neon judge brief: night-rewrite tests (J1-J16)

You write tests only. You do not write or read any implementation of the new core. The model that writes the code will not touch these tests, and you will not touch the code.

## Agreed requirements (the acceptance criteria, in the owner's words)
- "if static radar doesn't see a person, the room is vacant, the lights are off; the room would not stay lit."
- "we should not be building DLS around sensor issues, but fixing the sensor issues": DLS follows the sensor's presence output. Ghosts, latches and missed sleepers are sensor tuning, never a DLS timer, cap, track, anchor, mask or entry zone.
- A PIR rising edge is the only thing that turns an `xy` room on. Radar or presence alone never does, at any hour. Hold is PIR True or the device `occupancy` entity True. Release is both False, then the consumer's normal off delay. No other timers.
- Laundry is out of scope: its behaviour is unchanged.
- Turn-on must feel instant: core edge <= 0.5 s after the event, light command <= 2 s.

## Read first
1. `docs/presence-night-rewrite-spec.md` (v3). Sections 3, 4, 5, 6, 7, 9 and Appendix A. Section 9 is your task list: J1 to J16, each with a scenario and an expected result. Section 9.0 are the rules for every test.
2. `tools/dls-brain/tests/judge/INTERFACE.md`, `judge_harness.py`, `conftest.py`: the conventions of the previous judge round (injected clocks, scripted ground truth, no private fields).
3. `tools/dls-brain/tests/judge_night/fixtures/greatroom-presence-replay.csv`: columns `ts,sensor,entity,value`, local time, only changes, sensors `bar` and `bedroom`, entities `motion` (the PIR), `occupancy`, `static_presence`, `tracking_presence`; 2026-12-02 20:14 to 2026-12-04 08:04. Use it for the replay tests (J3, J5, J7, J8, J15). Find the exact spans named in section 9 in this file yourself; do not invent timestamps.
4. `tools/dls-brain/tests/judge_night/legacy_ref/dls_presence_current.py`: the CURRENT legacy poller, frozen as reference. Use it only to produce J13 golden outputs. Do not edit it.

## Deliverables (all under `tools/dls-brain/tests/judge_night/`; edit nothing outside it)
1. `INTERFACE.md`: the exact public inputs and outputs the builder must provide so your tests can drive them: the `presence_core` API from section 3.1 (module `dls.presence_core`: `on_binary`, `on_link`, `tick`, `RoomVerdict(occupied, reason)`, `edges`), how a test constructs the legacy consumer (`EsphomeWatcher` callbacks with a mock `APIClient`, `Poller.tick()`, a recording transport for OCC lines) and the DLS 2 consumer (`adapter.on_state`, `OccupancyEvent`s, actuator light commands from the sim). Name every fixture hook you need. Keep to what section 9.0 allows. Where the spec leaves an exact signature open, choose the simplest one and write it down; the builder must follow your file.
2. `conftest.py` and `judge_night_harness.py`: one parametrized fixture that runs each test against the core directly, the legacy consumer and the DLS 2 consumer where section 9.0 says so, with injected clocks and a CSV replay driver.
3. `test_judge_night.py`: J1 to J16, one test function per J with the spec's name (for example `test_j03_radar_static_never_on`). For J3 loop every hour 00:00 to 23:00.
4. `fixtures/j13_golden.json` plus `make_j13_golden.py`: golden outputs from `legacy_ref` for the J13 inputs (Laundry room only, a fixed injected clock, a fixed scripted input list: a hallway PIR rise with no radar; radar and PIR together; both clearing). This is the one place you may read and run `legacy_ref`, to record outputs, not to learn the new design. J13 compares the new build's laundry output to the golden file. J13 is the one test that is expected to PASS on the current tree; say so in `RESULT.md`.
5. `RESULT.md`. First line `STATUS: DONE`, `STATUS: BLOCKED` or `STATUS: FAILED`. Then: the pytest command, which tests exist, the result of running them on the current tree (see below), every place the spec was unclear and the choice you made, anything untested.

## Rules
- Drive only public inputs. Assert only published outputs (`src` / `reason`, OCC lines, `OccupancyEvent`, light commands). Never read private fields.
- Scripted ground truth only: the test knows who is in the room; it never asks the code what state it thinks it is in.
- No placeholder data and no invented numbers: every replay span comes from the CSV.
- Timing asserts are mandatory where the spec states them (J1, J2, J7): core edge <= event + 0.5 s, first OCC=1 / `people` / light command <= event + 2.0 s, on an injected clock. Release and hold asserts are mandatory (J4, J6, J8, J10): hold while PIR or `occupancy` is True; release at the instant both are False; the consumer's off delay then runs; a PIR rise inside the delay returns to occupied. Add a no-timer check: advance the clock hours with a static input and assert no edge appears from time alone.
- Replay rule: the CSV holds changes only. Each (sensor, entity) keeps its last value until its next row. Feed rows in timestamp order to `on_binary` / the consumer callbacks, advancing the injected clock to each row's time. Expected values come from the scripted spans in spec section 9 and from the CSV rows themselves (for example the PIR rows), never from the code's output.
- Each test must fail on the current tree, except J13. The core module does not exist yet, so import failures count for the core cases, but for the consumer cases that can run on the old code, show they fail for the behavioural reason (for example J3 or J6). Run them and list pass/fail with the reason in `RESULT.md`. A test that passes on the old code is wrong or redundant: fix or explain it.
- Do not weaken a test to make it easy to pass. If the spec expectation looks wrong, keep the test as written and list it under "spec questions" in `RESULT.md`.
- No git writes at all (no add, commit, stash, checkout, branch, push). No network. No secrets, LAN addresses or home paths in any file (`python tools/check_public.py` must pass).
- Python only, pytest. Run `python -m pytest tools/dls-brain/tests/judge_night -q` to check collection.
- The last line of your stdout is `EXIT <status>`.
