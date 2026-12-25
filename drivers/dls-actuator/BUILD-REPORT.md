# DLS Actuator 0.1.0 build report

Built the Lua DriverWorks actuator and its Composer XML. The driver authenticates one brain over TCP, reports watched proxy variables and keypad scenes, and sends only brain-requested level and colour commands. The queue enforces command spacing, priority, and replacement. Disconnect and takeover discard pending work. Composer exposes Automation On and Off, and the driver publishes status, errors, a five-minute heartbeat, and an optional Loki version beacon.

The driver starts with Automation Off. Unresolved protocol and platform cases and the conservative behavior used for each are recorded in [SPEC-QUESTIONS.md](SPEC-QUESTIONS.md).

## Verification

These PowerShell commands ran from the repository root.

```powershell
python -B tools/c4sim/run.py test dls_actuator_protocol
$env:TEMP = (Resolve-Path drivers/dls-actuator).Path
$env:TMP = $env:TEMP
python -B tools/check_c4z.py drivers/dls-actuator
python -B tools/build_c4z.py --dry-run dls-actuator
```

- Actuator simulator suite exited 0 with `c4sim dls-actuator-protocol: 19 passed, 0 failed`. The first run had 18 passes and one failed assertion that counted cancelled timers. The final suite checks after the simulator removes cancelled timers.
- Pre-flight exited 0 with `1 checked, 0 with failures`. It emitted one L009 warning for `C4:GetDriverConfigInfo`, the guarded XML version lookup reused from the previous driver.
- Packaging dry run exited 0. Smoke, all three Composer commands, and property checks passed. The full simulator suite reported `457 passed`. The script reported `would build c4z\dls-actuator.c4z`.

## Not done

The build brief limits writes to the two allowed directories, so packaging stopped at the dry run and the files are uncommitted. Verification used Lua 5.4.5. A separate Lua 5.1 compiler was unavailable on PATH. Composer import, Director socket behavior, physical light behavior, and delivery to a live Loki endpoint were untested. A dedicated Navigator control was left open in specification question 7.
