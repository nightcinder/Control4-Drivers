# DLS Actuator round 2 brief (Sol via codex)

Goal: bring drivers/dls-actuator to spec v5 (docs/dls2-brief.md), sections 9.1 and 11, and fix every major in REVIEW-opus.md and REVIEW-hydrogen.md in this folder.

Read first: docs/dls2-brief.md (sections 9, 9.1, 11, 14 actuator faults), drivers/dls-actuator/REVIEW-opus.md, REVIEW-hydrogen.md, SPEC-QUESTIONS.md, and the existing driver and its c4sim tests.

Rules:
- Edit only files under drivers/dls-actuator/ and its c4sim tests (wherever the existing dls-actuator c4sim tests live). Touch nothing in tools/dls-brain/ (another agent works there).
- No git writes at all: no commit, add, stash, checkout, branch or push.
- Bump the driver to 0.2.0 and keep every version label aligned (Lua DRIVER_VERSION, file header, driver.xml version/description/default Driver Version).
- Composer-visible properties change only via C4:UpdateProperty.
- Every driver.xml command description uses NAME once and PARAMn once each.
- driver.xml starts directly with <devicedata>.
- Add one c4sim test per actuator fault listed in spec section 14 and per review major. Each new test must fail on the current 0.1.0 code; say in the report which ones you checked fail first.
- Run the full dls-actuator c4sim tests and `python tools/check_c4z.py` for this driver. Do not run build_c4z.py output into Composer; building the .c4z into c4z/ is fine.
- No LAN IPs or home paths in any file (tools/check_public.py must pass).
- If the spec is unclear, pick the safer behaviour (never turn a light on or off it was not told to) and list it in drivers/dls-actuator/SPEC-QUESTIONS.md.

Finish with drivers/dls-actuator/ROUND2-REPORT.md: what changed, each fault and its test, test counts, anything untested. Last line of stdout: EXIT <status>.
