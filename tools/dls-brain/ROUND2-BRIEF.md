# DLS brain round 2 brief (Sol via codex)

Goal: make tools/dls-brain pass the independent judge suite in tools/dls-brain/tests/judge (committed at 939f2bb) while keeping the existing 28 brain tests green, by fixing the brain itself.

Read first: docs/dls2-brief.md (spec v5), tools/dls-brain/tests/judge/JUDGE-REPORT.md and INTERFACE.md, tools/dls-brain/REVIEW-opus.md, REVIEW-sol.md, SPEC-QUESTIONS.md, then the brain code.

Hard rules:
- Do NOT edit, delete, skip, xfail or monkeypatch anything under tools/dls-brain/tests/judge/. Do not change conftest or pytest config to exclude it. The main session diffs that folder against 939f2bb; any change there fails the round.
- Do not edit the existing brain tests to make them pass; if one conflicts with the judge or the spec, leave it failing and explain in the report.
- Edit only tools/dls-brain/ (excluding tests/judge). Nothing under drivers/.
- No git writes at all: no add, commit, stash, checkout, branch, push.
- Implement the interface in INTERFACE.md (SensorLostEvent, RangeEvent, the off_delay_night config key).
- Fix root causes per the spec; no test-shaped special cases (e.g. branching on seeds, script names, or test-only flags).
- Where the judge report lists a spec ambiguity, follow its stated reading unless the spec clearly says otherwise; list each such choice in the report.
- No LAN IPs or home paths in any file.

Run the full suite with tools\dls-brain\.venv\Scripts\python.exe -m pytest from tools/dls-brain (about 13 minutes; use -x or -k on subsets while iterating, full run at the end).

Finish with tools/dls-brain/ROUND2-REPORT.md: each fault ID and what fixed it, final pass/fail counts from the full run, any test still failing and why, ambiguity choices, and anything untested. Last line of stdout: EXIT <status>.
