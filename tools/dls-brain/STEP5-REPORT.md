# DLS 2 Step 5 Phase 1 builder report

Base commit `f956a69`.

## Built

- `dls2rt` runs the brain on an asyncio thread and receives ESPHome, phone, arrival and robot inputs. The ESPHome adapter shares the legacy subscriptions, resolves sensor hosts from `DLS2_SENSOR_HOSTS`, and accepts lux from a single `lx` entity. FP300 is a stub.
- The actuator link handles AUTH, WATCH, reconcile and periodic SNAP, Automation, feedback, acknowledgments, liveness and reconnects. The link blocks SET and CCT in shadow. The read-only probe watches the enabled lights in the shadow scope and redacts AUTH credentials.
- The runtime handles deadlines, restart recovery, live state saves and shutdown. It records shadow decisions and feedback, batches logs for Loki, and sends Kuma heartbeats and Mailrise messages for alert changes. `shadow/fetch.py` exports time-ordered JSONL with `ts` in Unix nanoseconds, `stream`, `labels` and `line`.
- dls-presence 2.0.0 starts DLS 2 only when `DLS2_ENABLE=1`. The legacy tracker and `rooms.json` continue to feed port 8730, including the existing static range behavior. On port 8731, the enabled runtime adds step age and link state to `/health`. Only step age contributes to staleness. The Dockerfile uses Python 3.12 slim and UID 1000 with six pinned direct dependencies.

## Verification

- Runtime builder and dls-presence suites passed 92 tests and 9 subtests on Python 3.15.1. They exercised the opt-in flag, the shared watcher and HTTP hooks, protocol framing and reconnects over loopback, the real core's shadow output, shutdown, and alert and Loki delivery with fakes.
- The 29 top-level brain tests passed. The core, actuator and house config match `f956a69`. Both judge suites were excluded from this run.
- All 16 changed or new Python files passed Python 3.12 syntax parsing. Both CLI entry points displayed help. The public-file scan found zero matches, and `git diff --check` passed.

## Before shadow deployment

- The tracked `config/house.yaml` has `shadow: false`. The mounted config must set `shadow: true` for the shadow week.
- The running ESPHome client version was unavailable in this workspace. The requirements use the published `aioesphomeapi==46.31.0` provisionally. Compare that pin with the deployed version before building the image. [PyPI release](https://pypi.org/project/aioesphomeapi/46.31.0/)
- Docker was unavailable. Image build and dependency installation, live service integrations, hardware checks and the shadow week remain unverified. The polling fallback remains conditional on CHECK 1.
- The shared memory MCP was unavailable. All changes are in the working tree.
