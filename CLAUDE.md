# Control4-Drivers

Custom Control4 DriverWorks drivers in Lua 5.1. Source is in `drivers/<name>/` (`driver.xml` plus `driver.lua`, icons in `www/`). Built, ready-to-import packages are committed in `c4z/`. Helper services and tooling are in `tools/`. See `README.md` for the driver list and per-driver notes.

This repo is public. Never add secrets, tokens, hostnames, IP addresses or personal values (coordinates, addresses). Drivers ship with blank defaults. `python tools/check_public.py` scans for these and CI runs it.

## Build and test
1. `git pull --ff-only`.
2. Edit source under `drivers/<name>/`.
3. For semver drivers, bump the version by hand: the `Driver Version` property `<default>` in the `.xml` and `DRIVER_VERSION` in the `.lua`, same string in both. Scheme is `major.minor.patch`: patch + 1 for every change, never reuse a number. Raise the minor only when the maintainer asks for a new feature set, the major only for a breaking rewrite. For integer-versioned drivers, `tools/build_c4z.py` syncs those two from the bumped `<version>` automatically.
4. `python tools/build_c4z.py <name>` (`--dry-run` checks and reports without writing). It runs the pre-flight checks (`tools/check_c4z.py`), then the c4sim smoke, command and property pumps and the whole simulator test suite, then writes `c4z/<package>.c4z`. It bumps the XML `<version>` (an integer Composer compares) and `<modified>` itself, so never edit those two by hand.
5. Commit the source and the rebuilt `.c4z` together. A bumped source with an unbuilt package counts as untested.

Checks you can run on their own:
- `python tools/check_c4z.py --all` (pre-flight: Lua 5.1 syntax, sandbox APIs, duplicate handlers, command and event params, and that the committed `.c4z` matches the source at HEAD).
- `python tools/test_check_c4z.py`, `python tools/test_check_public.py`.
- `python tools/c4sim/run.py smoke|commands|props|test all` (see `docs/c4sim.md`). c4sim needs `lua` on PATH; the syntax check needs `luac` (`luac5.1` is also used when present). Without them the build prints "c4sim skipped" / a `luac is not on PATH` warning and does not refuse, so a local pass without Lua is not a full pass. `C4SIM_SKIP=1` bypasses the c4sim hook.
- CI (`.github/workflows/ci.yml`) runs the `drivers` job (all of the above, plus `python -m compileall`, shell/JSON syntax checks, `test_build_hook.py`, and repeating `smoke`/`commands`/`props`/`test all` under `lua5.1`), the `bridges` job (bridge helper tests), and the `dls-brain` job (quick DLS brain tests) on every PR and (called by `publish-images.yml`) on every push to `main`; a branch without a PR gets no tests. `check_c4z.py` applies the `S001` public rules to driver folders; the repo-wide `check_public.py` scan runs in the `betterleaks` job (`security.yml`) on every push and PR, and in `publish-images.yml` before publishing on non-PR events. CI runs with `TZ=America/New_York` (the DLS tests pin local-clock times). On Windows do NOT set `TZ` yourself: the C runtime misreads it and DLS tests fail. The Windows clock is already Eastern.

## Driver conventions
- Filenames stay stable across versions. Composer updates a driver in place only when the new `.c4z` has the same file name and a higher XML `<version>`. `PACKAGE_NAMES` in `tools/build_c4z.py` maps folder to package name.
- `driver.xml` starts directly with `<devicedata>` (no XML declaration) or Composer will not parse it.
- Every driver has a read-only `Driver Version` property.
- Secrets: `<type>STRING</type>` plus `<password>true</password>`. Never `<type>PASSWORD</type>`, which crashes Composer's property lookup.
- Every `<command>` `<description>` uses `NAME` once and `PARAM1`..`PARAMn` once each (check CD001, see `docs/composer-update-notes.md`).
- A driver cannot add or remove proxies at runtime. Use a child driver instead.
- The standalone Moen driver needs Control4's `drivers-common-public` (`C4_COMMON_PUBLIC=<clone> python tools/build_c4z.py moen-smart-shower`).
- Say plainly what is untested (not imported in Composer, no hardware test, simulator only). Commit messages say "untested" when it applies.

## Git
- Only tested code with its rebuilt `.c4z` goes to `main`, and only by PR from a `todo/...` branch, merged on green. Never push to `main` directly, force-push it or rewrite it.
- Unfinished or untested code goes to a branch (`wip/<topic>`). Keep `main` clean.
- Commit only files you changed on purpose.

## Do not
- Never write into the Composer driver folder. Install a requested driver through openComposer; if it is not reachable, hand over the built package.
- Never push commands or changes to a live controller without asking the maintainer first, except a driver install they asked for, or a write that is part of work the maintainer requested and that your brief assigns. Reads are fine.
- Do not add third-party ESPHome Control4 drivers here, and do not build, commit, recreate or review copies of them. They live outside this repo.
- Only free or self-built drivers. Never decrypt or modify encrypted vendor drivers.
- Do not touch live hardware or external services from driver work, beyond the installs and writes allowed above.
- Keep summaries short.
