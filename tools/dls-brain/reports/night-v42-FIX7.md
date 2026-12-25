STATUS: judge 368/368, targeted 137 passed 0 failed

# Fix round 6b: wake retry gate (REVIEW-NEON-6 BLOCKER 1 / MAJOR 1, OR21)

Change: `tools/dls-brain/dls/sender.py` `_retry_allowed`, the `wake` branch for sensor rooms only.

- Target 0 (unconfirmed off): retried whenever the room is `vacant` or `clearing`, and in `people` while an early-end fade runs (`wake_early_end_start` set). Before, an off in `clearing` without an early-end fade was dropped with no message, and a BUSY there was raised as a "refused" alert.
- Target > 0: retried in `people`, or in `clearing` while an early-end fade runs. Never retried in `vacant` (OR21).
- BUSY goes through the same gate (`refuse` -> `_retry_allowed(busy=True)`), so a BUSY on a step that can be retried is retried, not raised as an alert.

Runs (judge-night venv):
- Judge from the repo root: `tests/judge_night` 368 passed.
- Targeted from `tools/dls-brain`: `tests/test_transitions_and_properties.py tests/judge` 137 passed. `tests/test_sender*.py` does not exist, so it was skipped.
- `tools/check_public.py`: 0 findings.
- Both pytest runs used `--basetemp`. The default temp dir crashed at the end of the session (PermissionError while cleaning `pytest-current`), but this was not a test failure.

Untested: simulator and unit tests only. No controller, no hardware. Nothing written to git.
