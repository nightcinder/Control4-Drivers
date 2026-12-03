# DLS 2 round 3 brief (Sol via codex)

Goal: bring the brain (tools/dls-brain) and the actuator (drivers/dls-actuator) to spec v6 (docs/dls2-brief.md, committed at 51d02b5), so that all judge tests pass, including the new round-3 tests, and the legacy tests pass.

Read first: docs/dls2-brief.md (v6, start with "v6 changes"), tools/dls-brain/tests/judge/JUDGE-R3-REPORT.md (includes the exact config/house.yaml changes and what sim/world.py needs), tools/dls-brain/tests/judge/INTERFACE.md, tools/dls-brain/ROUND2-REPORT.md, then the code.

Work items (all from spec v6 and the Opus re-review):
1. Shadow mode: watch and compute every room, including dls-owned ones; send nothing; keep overrides in memory; never save state.
2. Automation Off blocks SET/CCT in BOTH places: the brain defaults to Automation off until it sees `A on`; the actuator rejects SET/CCT while Automation is Off with `ERR <seq> OFF` (spec v6). Add c4sim tests for the actuator change (tools/c4sim/tests/dls_actuator_protocol_test.lua), bump the actuator to 0.3.0 with all version labels aligned, and run tools/check_c4z.py and the dls-actuator c4sim tests.
3. Persistence: lux samples are not a state change; save state at most once a minute; sample lux only where the spec says.
4. Walk-in after restart uses a median, not one sample.
5. Hand during the end fade per spec v6 (per-room option: bedroom-type no auto-off, shared 1 h hold then fade, below the fade line continues the fade, hand-off stays off).
6. Colour hold until next morning; PIR+presence agreement for lights-on; first-start rulings; everything else in the R3 tests.
7. config/house.yaml to the v6 form exactly as JUDGE-R3-REPORT.md lists. No LAN IPs: use the existing placeholders.
8. sim/world.py: send `A on` after AUTH (see the report).
9. Legacy test fix allowed (only this one): test_scenario_december_workday expects the first wake command at 06:15; spec puts it at 06:16. Update that expectation only and say so in the report.
10. Fix the stale comment at dls/model.py:77.

Hard rules:
- Do NOT edit, delete, skip, xfail or monkeypatch anything under tools/dls-brain/tests/judge/ or tools/dls-brain/tests/conftest.py. Do not change pytest config to exclude tests. The main session diffs these against 51d02b5; any change fails the round.
- No other legacy test edits except item 9.
- Edit only tools/dls-brain/ (outside tests/judge and conftest), drivers/dls-actuator/, tools/c4sim/tests/dls_actuator_protocol_test.lua, c4z/dls-actuator.c4z.
- No git writes at all.
- Fix root causes per the spec; no test-shaped special cases (no branching on seeds, script names, timings or test flags).
- Where the spec is unclear, pick the safer behaviour (never turn a light on or off it was not told to) and list it in the report.
- Run the full brain suite once at the end (python from tools/dls-brain/.venv; with the save fix it should be much faster than the 1h52m of round 2; say how long it took). Use -k subsets while iterating. Do not run more than one full suite at a time.
- No LAN IPs or home paths in any file; run tools/check_public.py.

Finish with tools/dls-brain/ROUND3-REPORT.md: each item and what fixed it, test counts from the final full run with its duration, actuator c4sim counts, anything still failing and why, ambiguity choices, untested items. Last line of stdout: EXIT <status>.
